"""CompanyRuntime: wires departments, workforce, research, review board,
risk engine, execution gateway and the paper broker into one loop.

PAPER ONLY. There is no code path here that builds a LIVE order: every
OrderRequest below is created with Environment.PAPER, and the risk config
keeps live_trading_enabled=False (a hard default in titan.config).
"""
from __future__ import annotations

import json
import os
import random
import secrets as pysecrets
import threading
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

from titan.adapters.notify import Notification, Notifier
from titan.adapters.paper import PaperBroker
from titan.company.departments import DEPARTMENTS
from titan.company.functions import build_handlers
from titan.company.improvement import StrategyRegistry
from titan.company.review import run_board
from titan.company.workforce import Workforce, seed_registry
from titan.config import AccountRiskConfig, SystemRiskConfig, USD_SAR_PEG
from titan.domain.models import (AccountSnapshot, Environment, Instrument, Intent, Market, OrderRequest, OrderType,
                                 Position, Side)
from titan.execution.gateway import ExecutionGateway
from titan.llm.router import ModelRouter
from titan.market.feeds import BinancePublic, EdgarFacts, FeedError, StooqDaily
from titan.risk.engine import RiskEngine
from titan.risk.state import AccountState, RiskState
from titan.scheduling.sessions import SessionCalendar
from titan.store import db
from titan.store.db import Store, iso

ACCOUNT = "paper-crypto"
# Paper allocation inside the approved 5,000 SAR planning cap. The real split
# across markets is still the owner's decision (ADR-001).
PAPER_ALLOCATION_SAR = Decimal("2000")
ABYAN_ACCOUNT = "abyan-paper"
# USDT is treated as USD at the SAMA peg for PAPER valuation only (declared assumption).
USDT_SAR = USD_SAR_PEG
MARK_MAX_AGE_S = 300          # a quote older than this is not used to mark a position
RESTING_TTL_S = 900           # unfilled paper limit entries are cancelled after this
WATCHLIST = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT"]
US_WATCH = ["AAPL", "MSFT", "NVDA", "SPY"]


class StoreNotifier(Notifier):
    def __init__(self, store: Store, telegram=None):
        self.store, self.telegram = store, telegram

    def send(self, n: Notification) -> None:
        self.store.notify(n.kind.value, n.title, n.body, n.simulated)
        if self.telegram:
            threading.Thread(target=self.telegram, args=(n.render(),), daemon=True).start()


class CompanyRuntime:
    def __init__(self, data_dir: str | Path = "data", bind_host: str = "127.0.0.1", interval: str = "15m",
                 binance: BinancePublic | None = None, stooq: StooqDaily | None = None, max_workers: int = 8,
                 secret_store=None, seed: int | None = None, cloud: bool = False, free_data=None,
                 etoro_client=None, etoro_allocation: Decimal | None = None, etoro_markets=None):
        self.data_dir = Path(data_dir)
        self.store = db.open_store(data_dir)        # PostgreSQL when DATABASE_URL is set, else SQLite
        self.bind_host = bind_host
        self.cloud = cloud                 # cloud deployment: security audit checks the cloud guard instead
        self.interval = interval
        self.interval_s = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}[interval]
        self.bars_per_year = int(365 * 24 * 3600 / self.interval_s)
        self.binance = binance or BinancePublic()
        self._secrets = secret_store
        # Market data priority: paid/licensed source when its key is set, else the free
        # yfinance provider (delayed, monitoring only), else Stooq.
        from titan.market.free import FreeMarketDataProvider, paid_sources, yahoo_available
        self.paid_data = paid_sources(secret_store)
        if free_data is None and os.environ.get("TITAN_FREE_DATA", "1") != "0" and yahoo_available():
            free_data = FreeMarketDataProvider()
        self.free = free_data
        if stooq is None and self.secrets_has("alpha_vantage_key"):
            from titan.market.feeds import AlphaVantageDaily
            stooq = AlphaVantageDaily(secret_store.get("alpha_vantage_key"))
        if stooq is None and self.free is not None:
            stooq = self.free
        self.stooq = stooq or StooqDaily()
        self.us_source = getattr(self.stooq, "name", None) or type(self.stooq).__name__
        self.sec_ua = os.environ.get("TITAN_SEC_UA")
        self.edgar = EdgarFacts(self.sec_ua)
        self._secrets = secret_store
        self.rng = random.Random(seed)
        self.quotes, self.bars, self.bars_ok, self.forecasts, self.us_bars = {}, {}, {}, {}, {}
        self.eq_bars: dict = {}            # daily bars of equities/indices from the free feed (not crypto bars)
        self.cycle_no = 0
        self.last_cycle: dict = {}
        self.running = False
        self._lock = threading.RLock()

        from titan.research.lab import ensure_schema
        ensure_schema(self.store)
        self.research_symbols = list(WATCHLIST)
        t0 = time.perf_counter()
        n = seed_registry(self.store)
        self.store.put("registry_seed_ms", int((time.perf_counter() - t0) * 1000))
        self.registry = StrategyRegistry(self.store)
        self.router = ModelRouter(self.store)

        # ---- risk + execution (existing TITAN AI trust boundary, unchanged)
        acct = AccountRiskConfig(ACCOUNT, "paper", frozenset({Market.CRYPTO_SPOT}), PAPER_ALLOCATION_SAR,
                                 max_position_pct=Decimal("0.20"), risk_per_trade_pct=Decimal("0.005"),
                                 daily_loss_limit_pct=Decimal("0.02"), max_drawdown_pct=Decimal("0.10"),
                                 max_spread_bps=Decimal("20"), max_slippage_bps=Decimal("30"),
                                 max_quote_age_s=10, max_open_positions=3)
        # eToro paper account: exists only if the owner assigned an amount (default 0). The config
        # validator still refuses any split above the 5,000 SAR total.
        from titan.etoro.desk import held_markets, markets_from_env, open_us_sessions, risk_account
        from titan.etoro.service import EtoroService, allocation_from_env
        if etoro_allocation is None:
            etoro_allocation = allocation_from_env()
        if etoro_markets is None:
            etoro_markets = markets_from_env()
        accounts = (acct,) + ((risk_account(etoro_allocation, etoro_markets | held_markets(self.store)),) if etoro_allocation > 0 else ())
        self.config = SystemRiskConfig(accounts=accounts, fx_to_sar={"SAR": Decimal("1"), "USD": USD_SAR_PEG,
                                                                     "USDT": USDT_SAR})
        cal = SessionCalendar()
        cal.owner_windows[Market.CRYPTO_SPOT] = None   # crypto trades 24/7 (paper account)
        if Market.US_EQUITY in etoro_markets:
            open_us_sessions(cal)                      # owner switched US stocks on: regular session only
        self.state = RiskState()
        self.risk = RiskEngine(self.config, self.state, cal)
        self._exec = threading.RLock()            # one execution actor: cycle, entries, exits, flatten
        bkw = {"slippage_bps": Decimal("5"), "fee_bps": Decimal("10")}
        clock = lambda: datetime.now(timezone.utc)  # noqa: E731
        use_testnet = self.secrets_has("binance_testnet_key") and self.secrets_has("binance_testnet_secret")
        # Separate ledgers per venue: a simulator book is never reused for testnet and vice versa.
        self.ledger = ACCOUNT + ("@testnet" if use_testnet else "")
        book = self.store.one("SELECT cash, positions FROM paper_book WHERE account_id=?", (self.ledger,))
        cash = Decimal(book["cash"]) if book else PAPER_ALLOCATION_SAR / USDT_SAR
        if book and not json.loads(book["positions"]) and not self.store.one("SELECT COUNT(*) FROM orders") \
                and cash == Decimal("533.33"):
            cash = PAPER_ALLOCATION_SAR / USDT_SAR      # one-time fix: v0.2.0 rounded the untouched opening cash
        bargs = (ACCOUNT, "USDT", cash, self._quote_for_order, clock)
        if use_testnet:
            from titan.adapters.binance_testnet import BinanceTestnetBroker
            self.broker = BinanceTestnetBroker(*bargs, api_key=self._secrets.get("binance_testnet_key"),
                                               api_secret=self._secrets.get("binance_testnet_secret"), **bkw)
            self.execution_venue = "Binance Spot testnet"
        else:
            self.broker = PaperBroker(*bargs, **bkw)
            self.execution_venue = "local simulator"
        self.venue_ok = not use_testnet          # testnet must prove itself with an authenticated ping
        self.venue_error: str | None = None
        if book:
            for p in json.loads(book["positions"]):
                inst = Instrument(p["symbol"], Market.CRYPTO_SPOT, "USDT")
                self.broker.positions[inst] = Position(inst, Decimal(p["qty"]), Decimal(p["avg"]), Decimal(p["mark"]))
        self.notifier = StoreNotifier(self.store, self._telegram_sender())
        # Abyan (US equities/options) is registered behind the same gateway, paper only. It has no
        # risk-config account yet, so the engine rejects its orders (UNKNOWN_ACCOUNT) until the
        # owner assigns an allocation inside the 5,000 SAR cap. Quotes for its paper fills come from
        # the free feed (is_delayed=True, so the risk engine still refuses to open positions on them).
        from titan.adapters.abyan import AbyanBroker
        from titan.adapters.base import AdapterNotConfigured

        def _us_quote(order):
            if self.free is None or order.instrument.market != Market.US_EQUITY:
                raise AdapterNotConfigured("no US quote feed configured for Abyan paper fills")
            return self.free.quote(order.instrument.symbol)
        self.abyan_quote_source = self.free.name if self.free is not None else None
        self.abyan = AbyanBroker(ABYAN_ACCOUNT, Decimal("0"), _us_quote, clock)
        self.etoro = EtoroService(self, etoro_client, etoro_allocation, markets=etoro_markets)
        self.gateway = ExecutionGateway(self.risk, {ACCOUNT: self.broker, ABYAN_ACCOUNT: self.abyan,
                                                    self.etoro.desk.broker.account_id: self.etoro.desk.broker},
                                        self.notifier, self._audit)
        eq = self._equity_sar()
        peak = Decimal(str(self.store.get(self.k("peak_equity_sar"), float(eq))))
        day = self.store.get(self.k("day_start"), {})
        today = datetime.now(timezone.utc).date().isoformat()
        day_start = Decimal(str(day["eq"])) if day.get("date") == today else eq
        self.store.put(self.k("day_start"), {"date": today, "eq": float(day_start)})
        self.state.accounts[ACCOUNT] = AccountState(day_start, max(peak, eq), eq)
        self.etoro.desk.attach()
        ks = self.store.get("kill_switch", {"on": False})
        if ks.get("on"):
            self.state.engage_kill_switch(ks.get("reason") or "persisted")
        self._restore_resting()

        # ---- owner token (dashboard login + kill-switch release)
        self.owner_token = self._load_owner_token()

        self.handlers = build_handlers(self)
        self.workforce = Workforce(self.store, self.handlers, max_workers=max_workers)
        self.store.decision("startup", "company", "ok", {"agents_registered": n, "equity_sar": float(eq),
                                                         "live_trading": False})

    # ============================================================ helpers
    def k(self, name: str) -> str:
        """kv key scoped to the current ledger (simulator vs testnet)."""
        return name if self.ledger == ACCOUNT else f"{self.ledger}:{name}"

    def secrets_has(self, name: str) -> bool:
        try:
            return bool(self._secrets and self._secrets.has(name))
        except Exception:  # noqa: BLE001
            return False

    def _telegram_sender(self):
        if not (self.secrets_has("telegram_bot_token") and self.secrets_has("telegram_chat_id")):
            return None
        import urllib.parse
        import urllib.request
        tok, chat = self._secrets.get("telegram_bot_token"), self._secrets.get("telegram_chat_id")

        def send(text: str):
            try:
                data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
                urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage", data, timeout=10)  # noqa: S310
            except Exception as e:  # noqa: BLE001
                self.store.error("telegram", type(e).__name__)
        return send

    def _load_owner_token(self) -> str:
        if self._secrets is not None:
            try:
                if self._secrets.has("owner_token"):
                    return self._secrets.get("owner_token")
                tok = pysecrets.token_urlsafe(24)
                self._secrets.set("owner_token", tok)
                return tok
            except Exception:  # noqa: BLE001 - keyring missing: fall back to a local file
                pass
        p = self.data_dir / "owner_token.txt"
        if str(self.data_dir) == ":memory:":
            return pysecrets.token_urlsafe(24)
        if os.environ.get("TITAN_ALLOW_FILE_TOKEN") != "1":
            raise RuntimeError("Windows Credential Manager (keyring) unavailable; refusing to store the owner token "
                               "in a plain file. Set TITAN_ALLOW_FILE_TOKEN=1 only for local development.")
        if p.exists():
            return p.read_text(encoding="utf-8").strip()
        tok = pysecrets.token_urlsafe(24)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(tok)
        return tok

    def rotate_owner_token(self) -> str:
        """Issue a new owner token (local console only; old token stops working)."""
        tok = pysecrets.token_urlsafe(24)
        if self._secrets is not None:
            try:
                self._secrets.set("owner_token", tok)
                self.owner_token = tok
                self.store.decision("owner_token_rotated", "", "ok", {"store": "keyring"})
                return tok
            except Exception:  # noqa: BLE001
                pass
        if os.environ.get("TITAN_ALLOW_FILE_TOKEN") != "1":
            raise RuntimeError("keyring unavailable; cannot rotate owner token")
        p = self.data_dir / "owner_token.txt"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(tok, encoding="utf-8")
        self.owner_token = tok
        self.store.decision("owner_token_rotated", "", "ok", {"store": "file"})
        return tok

    def verify_owner(self, token: str) -> bool:
        return bool(token) and pysecrets.compare_digest(token, self.owner_token)

    def _audit(self, kind: str, payload: dict) -> None:
        self.store.decision(kind, payload.get("client_order_id", ""), str(payload.get("approved", payload.get("status", ""))),
                            payload)

    def _quote_for_order(self, order: OrderRequest):
        q = self.binance.quote(order.instrument.symbol)
        self.quotes[order.instrument.symbol] = q
        return q

    def _persist_book(self):
        pos = [{"symbol": p.instrument.symbol, "qty": str(p.quantity), "avg": str(p.avg_price), "mark": str(p.mark_price)}
               for p in self.broker.positions.values()]
        self.store.exec("INSERT INTO paper_book(account_id,cash,positions) VALUES(?,?,?) ON CONFLICT(account_id) "
                        "DO UPDATE SET cash=excluded.cash, positions=excluded.positions",
                        (self.ledger, str(self.broker.cash), json.dumps(pos)))

    def _equity_sar(self) -> Decimal:
        v = self.broker.cash + sum((p.quantity * p.mark_price for p in self.broker.positions.values()), Decimal("0"))
        return (v * USDT_SAR).quantize(Decimal("0.01"))

    # ============================================================ kill switch
    def _sync_kill(self) -> None:
        """Persist a kill switch the risk engine engaged on its own (drawdown), so a
        restart cannot come back with it off. Release stays owner-only."""
        if self.state.kill_switch and not self.store.get("kill_switch", {"on": False}).get("on"):
            self.store.put("kill_switch", {"on": True, "reason": self.state.kill_reason, "ts": iso()})
            self.store.decision("kill_switch", "company", "engaged", {"reason": self.state.kill_reason,
                                                                      "by": "risk_engine"})

    # ============================================================ resting paper orders
    @staticmethod
    def _order_to_dict(o: OrderRequest) -> dict:
        return {"cid": o.client_order_id, "symbol": o.instrument.symbol, "side": o.side.value,
                "intent": o.intent.value, "qty": str(o.quantity), "type": o.order_type.value,
                "limit": None if o.limit_price is None else str(o.limit_price),
                "stop": None if o.protective_stop is None else str(o.protective_stop),
                "strategy_id": o.strategy_id, "strategy_version": o.strategy_version,
                "created_at": iso(o.created_at) if o.created_at else None}

    def _persist_resting(self) -> None:
        resting = getattr(self.broker, "resting", None)
        if resting is not None:
            self.store.put(self.k("resting"), {cid: self._order_to_dict(o) for cid, o in resting.items()})

    def _restore_resting(self) -> None:
        """Bring unfilled paper limit orders back after a restart, counted again in
        the engine's working exposure and duplicate-id set."""
        resting = getattr(self.broker, "resting", None)
        if resting is None:
            return
        st = self.state.accounts[ACCOUNT]
        for cid, d in self.store.get(self.k("resting"), {}).items():
            o = OrderRequest(cid, ACCOUNT, Environment.PAPER, Instrument(d["symbol"], Market.CRYPTO_SPOT, "USDT"),
                             Side(d["side"]), Intent(d["intent"]), Decimal(d["qty"]), OrderType(d["type"]),
                             limit_price=None if d["limit"] is None else Decimal(d["limit"]),
                             protective_stop=None if d["stop"] is None else Decimal(d["stop"]),
                             strategy_id=d.get("strategy_id"), strategy_version=d.get("strategy_version"),
                             created_at=datetime.fromisoformat(d["created_at"]) if d.get("created_at") else None)
            resting[cid] = o
            st.working[cid] = o
            self.state.seen_client_ids.add(cid)

    def _expire_resting(self, now: datetime) -> list[dict]:
        out = []
        for cid, o in list(getattr(self.broker, "resting", {}).items()):
            age = (now - o.created_at).total_seconds() if o.created_at else RESTING_TTL_S + 1
            if age <= RESTING_TTL_S:
                continue
            ev = self.gateway.cancel(o, now)
            status = ev.status.value if ev else "unknown"
            self._record_order(o, status, True, [f"resting order expired after {int(age)}s"], o.limit_price,
                               o.strategy_id or "expiry")
            out.append({"cid": cid, "symbol": o.instrument.symbol, "status": status})
        if out:
            self._persist_resting()
        return out

    def kill_guard(self) -> bool:
        """True = do not open anything. Fail-closed: re-reads the persisted switch (another
        instance or the owner may have engaged it) and treats an unreadable store as ENGAGED."""
        try:
            ks = self.store.get("kill_switch", {"on": False})
        except Exception as e:  # noqa: BLE001 - store down: stop trading, never guess "off"
            if not self.state.kill_switch:
                self.state.engage_kill_switch(f"state store unreachable (fail-closed): {type(e).__name__}")
            return True
        if ks.get("on") and not self.state.kill_switch:
            self.state.engage_kill_switch(ks.get("reason") or "persisted")
        return self.state.kill_switch

    def engage_kill(self, reason: str) -> None:
        if self.state.kill_switch:
            return
        self.state.engage_kill_switch(reason)           # in memory first: the stop never waits for I/O
        try:
            self.store.put("kill_switch", {"on": True, "reason": reason, "ts": iso()})
            self.store.decision("kill_switch", "company", "engaged", {"reason": reason})
            self.store.notify("risk_breach", "Kill switch engaged / تم تفعيل إيقاف الطوارئ", reason, True)
        except Exception as e:  # noqa: BLE001 - stays engaged in memory; persisted on the next cycle
            self._kill_unpersisted = type(e).__name__

    def release_kill(self, token: str) -> None:
        """Owner only. Persist 'off' first: if the store write fails the switch stays engaged."""
        if not self.verify_owner(token):
            raise PermissionError("kill switch release requires owner authentication")
        self.store.put("kill_switch", {"on": False, "reason": None, "ts": iso()})
        self.state.release_kill_switch(token, self.verify_owner)
        self.store.decision("kill_switch", "company", "released", {"by": "owner"})

    def flatten_all(self, reason: str) -> list[dict]:
        with self._exec:                      # waits for an in-flight cycle, then exits everything
            return [self._close(p, reason) for p in list(self.broker.positions.values())] + self.etoro.desk.flatten(reason)

    # ============================================================ accounting
    def mark_to_market(self) -> dict:
        with self._lock:
            now = datetime.now(timezone.utc)
            marks_fresh = True
            for inst, p in list(self.broker.positions.items()):
                q = self.quotes.get(inst.symbol)
                if q and (now - q.ts).total_seconds() <= MARK_MAX_AGE_S and not q.is_delayed and q.bid > 0:
                    self.broker.positions[inst] = Position(inst, p.quantity, p.avg_price, q.bid)
                else:
                    marks_fresh = False   # keep the old mark, but do not call equity current
            eq = self._equity_sar()
            st = self.state.accounts[ACCOUNT]
            today = now.date().isoformat()
            day = self.store.get(self.k("day_start"), {})
            if day.get("date") != today:
                st.day_start_equity_sar = eq
                self.store.put(self.k("day_start"), {"date": today, "eq": float(eq)})
            st.current_equity_sar = eq
            st.peak_equity_sar = max(st.peak_equity_sar, eq)
            self.store.put(self.k("peak_equity_sar"), float(st.peak_equity_sar))
            if marks_fresh:
                st.equity_as_of = now   # else stays at the last fully-marked time -> EQUITY_STALE blocks entries
            snap = self.broker.account_snapshot(ACCOUNT)
            # Our ledger is the source of truth for the paper allocation. It is only
            # "reconciled" when the venue is healthy and no order outcome is unknown.
            st.snapshot = AccountSnapshot(ACCOUNT, Environment.PAPER, "USDT", snap.cash, snap.equity,
                                          snap.positions, now, self.execution_venue)
            st.last_reconciled_at = now
            st.reconciliation_ok = self.venue_ok and not self.unknown_orders()
            self.store.exec("INSERT INTO equity_curve(ts,account_id,equity_sar,cash_sar) VALUES(?,?,?,?)",
                            (iso(now), ACCOUNT, float(eq), float(self.broker.cash * USDT_SAR)))
            self._persist_book()
            return {"equity_sar": float(eq), "cash_sar": float(self.broker.cash * USDT_SAR),
                    "positions": self.positions()}

    def positions(self) -> list[dict]:
        out = []
        stops = self.store.get(self.k("stops"), {})
        for p in self.broker.positions.values():
            s = stops.get(p.instrument.symbol, {})
            out.append({"symbol": p.instrument.symbol, "qty": float(p.quantity), "avg": float(p.avg_price),
                        "mark": float(p.mark_price), "upnl_usdt": float(p.unrealized_pnl),
                        "upnl_sar": float(p.unrealized_pnl * USDT_SAR), "stop": s.get("stop"), "take": s.get("take"),
                        "opened": s.get("opened")})
        return out

    def risk_report(self) -> dict:
        st = self.state.accounts[ACCOUNT]
        breaches = self.risk.monitor(datetime.now(timezone.utc))
        if breaches:
            self._sync_kill()
        gross = sum((abs(p.quantity) * p.mark_price for p in self.broker.positions.values()), Decimal("0")) * USDT_SAR
        a = self.config.accounts[0]
        return {"equity_sar": float(st.current_equity_sar), "peak_sar": float(st.peak_equity_sar),
                "drawdown_pct": float((st.peak_equity_sar - st.current_equity_sar) / st.peak_equity_sar) if st.peak_equity_sar else 0,
                "day_pnl_pct": float((st.current_equity_sar - st.day_start_equity_sar) / st.day_start_equity_sar) if st.day_start_equity_sar else 0,
                "gross_exposure_sar": float(gross), "allocation_sar": float(a.allocation_sar),
                "limits": {"risk_per_trade_pct": float(a.risk_per_trade_pct), "daily_loss_limit_pct": float(a.daily_loss_limit_pct),
                           "max_drawdown_pct": float(a.max_drawdown_pct), "max_position_pct": float(a.max_position_pct),
                           "max_open_positions": a.max_open_positions, "max_spread_bps": float(a.max_spread_bps)},
                "kill_switch": self.state.kill_switch, "kill_reason": self.state.kill_reason,
                "working_orders": len(st.working), "unknown_orders": len(self.unknown_orders()),
                "reconciliation_ok": st.reconciliation_ok, "venue": self.execution_venue, "venue_ok": self.venue_ok,
                "venue_error": self.venue_error}

    # ============================================================ trading
    def unknown_orders(self) -> dict:
        return self.store.get(self.k("unknown_orders"), {})

    def _record_order(self, order: OrderRequest, status: str, approved: bool, reasons: list[str], price, strategy: str):
        self.store.exec("INSERT INTO orders(ts,client_order_id,account_id,symbol,side,intent,qty,price,status,simulated,"
                        "risk_approved,reasons,strategy) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (iso(), order.client_order_id, order.account_id, order.instrument.symbol, order.side.value,
                         order.intent.value, str(order.quantity), str(price), status, 1, int(approved),
                         ",".join(reasons), strategy))

    def _submit(self, order: OrderRequest, quote, strategy: str):
        """Persist intent -> gateway -> classify outcome as rejected / unknown / broker status."""
        pend = self.store.get(self.k("pending"), {})
        pend[order.client_order_id] = iso()
        self.store.put(self.k("pending"), pend)
        res = self.gateway.submit(order, quote, datetime.now(timezone.utc))
        self._sync_kill()
        ev = res.event
        if ev is not None:
            self._persist_resting()
        if not res.decision.approved:
            status = "rejected"
        elif ev is None:
            status = "unknown"            # broker call failed after approval: outcome not known
            u = self.unknown_orders()
            u[order.client_order_id] = {"symbol": order.instrument.symbol, "side": order.side.value,
                                        "intent": order.intent.value, "qty": str(order.quantity), "ts": iso()}
            self.store.put(self.k("unknown_orders"), u)
            self.store.notify("api_failure", f"[PAPER] Order outcome unknown {order.instrument.symbol}",
                              "new entries blocked until reconciled", True)
        else:
            status = ev.status.value
        self._record_order(order, status, res.decision.approved, res.decision.reasons,
                           ev.avg_fill_price if ev and ev.avg_fill_price else order.limit_price, strategy)
        pend = self.store.get(self.k("pending"), {})
        pend.pop(order.client_order_id, None)
        self.store.put(self.k("pending"), pend)
        return res, status

    def reconcile_unknown(self) -> list[dict]:
        """Resolve orders whose outcome is unknown. Simulator: if the broker never
        produced an event for the id, it never executed. Testnet: ask the exchange
        by client id and apply any fill to the ledger."""
        out = []
        u = self.unknown_orders()
        for cid, o in list(u.items()):
            try:
                if hasattr(self.broker, "query_order"):
                    r = self.broker.query_order(o["symbol"], cid)
                    if r is not None and Decimal(r.get("executedQty", "0")) > 0:
                        self.broker.apply_fill(o["symbol"], o["side"], Decimal(r["executedQty"]),
                                               Decimal(r["cummulativeQuoteQty"]))
                    resolved = r is None or r.get("status") in ("FILLED", "CANCELED", "EXPIRED", "REJECTED",
                                                                 "EXPIRED_IN_MATCH")
                else:
                    resolved = not any(e.client_order_id == cid for e in self.broker.events)
            except Exception as e:  # noqa: BLE001
                self.store.error("reconcile", f"{cid}: {type(e).__name__}")
                continue
            if resolved:
                self.risk.order_terminal(ACCOUNT, cid)
                u.pop(cid)
                self.store.decision("reconcile", cid, "resolved", o)
                out.append({"cid": cid, "resolved": True})
        self.store.put(self.k("unknown_orders"), u)
        return out

    def _close(self, p: Position, reason: str) -> dict:
        q = self.quotes.get(p.instrument.symbol) or self.binance.quote(p.instrument.symbol)
        limit = (q.bid * Decimal("0.999")).quantize(Decimal("0.00000001"))
        o = OrderRequest(f"x-{uuid.uuid4().hex[:12]}", ACCOUNT, Environment.PAPER, p.instrument, Side.SELL,
                         Intent.REDUCE, p.quantity, OrderType.LIMIT, limit_price=limit,
                         created_at=datetime.now(timezone.utc))
        avg = p.avg_price
        res, status = self._submit(o, q, reason)
        ev = res.event
        if ev and ev.avg_fill_price and ev.filled_qty > 0:
            filled = ev.filled_qty                      # may be partial (IOC)
            stops = self.store.get(self.k("stops"), {})
            s = stops.get(p.instrument.symbol, {})
            entry_fee_total = Decimal(str(s.get("entry_fee", 0)))
            entry_qty = Decimal(str(s.get("qty", p.quantity))) or p.quantity
            entry_fee = entry_fee_total * filled / entry_qty
            exit_fee = ev.avg_fill_price * filled * self.broker.fee_bps / Decimal("10000")
            pnl = float(((ev.avg_fill_price - avg) * filled - exit_fee - entry_fee) * USDT_SAR)
            sid = s.get("sid")
            ct = self.store.get(self.k("closed_trades"), [])
            ct.append({"pnl": pnl, "sid": sid, "symbol": p.instrument.symbol, "ts": iso()})
            self.store.put(self.k("closed_trades"), ct[-500:])
            if p.instrument in self.broker.positions:     # residual remains: keep its protection
                s["entry_fee"] = float(entry_fee_total - entry_fee)
                s["qty"] = float(entry_qty - filled)
                stops[p.instrument.symbol] = s
            else:
                stops.pop(p.instrument.symbol, None)
            self.store.put(self.k("stops"), stops)
            self.store.notify("position_closed", f"[PAPER] Closed {filled} {p.instrument.symbol}",
                              f"{reason}; net P&L {pnl:+.2f} SAR incl. fees (simulated)", True)
        self.mark_to_market()
        return {"symbol": p.instrument.symbol, "approved": res.decision.approved, "reasons": res.decision.reasons,
                "status": status}

    def _try_entry(self, sym: str, sig: dict, params: dict, sid: int) -> dict:
        q = self.quotes.get(sym)
        if q is None:
            return {"symbol": sym, "skipped": "no quote"}
        if self.unknown_orders():
            return {"symbol": sym, "skipped": "unresolved order outcomes: entries blocked"}
        last_bar = self.store.get(self.k("last_entry_bar"), {})
        if last_bar.get(sym) == sig["bar_ts"]:
            return {"symbol": sym, "skipped": "already acted on this bar"}
        bt = self.workforce.run("quant.backtest", symbol=sym, params=params)
        fc = self.forecasts.get(sym) or {}
        entry = float(q.ask)
        stop, take = sig["stop"], sig["take"]
        ok_bars, issue = self.bars_ok.get(sym, (False, "not checked"))
        proposal = {"symbol": sym, "side": "buy", "entry": entry, "stop": stop, "take": take,
                    "oos": bt.data["out_of_sample"] if bt.status == "ok" else {},
                    "ins": bt.data.get("in_sample", {}) if bt.status == "ok" else {}, "forecast": fc,
                    "quote_age_s": (datetime.now(timezone.utc) - q.ts).total_seconds(),
                    "spread_bps": float(q.spread_bps), "bars_ok": ok_bars, "bars_issue": issue,
                    "fee_bps": 10, "slip_bps": 5, "kill_switch": self.state.kill_switch,
                    "open_positions": len(self.broker.positions),
                    "max_open_positions": self.config.accounts[0].max_open_positions,
                    "proposer": "TEC", "strategy_name": f"trend_rsi#{sid}"}
        verdict = run_board(self.workforce, proposal, self.rng)
        last_bar[sym] = sig["bar_ts"]; self.store.put(self.k("last_entry_bar"), last_bar)
        self.store.decision("review_board", sym, "approved" if verdict["approved"] else "rejected",
                            {"proposal": {k: v for k, v in proposal.items() if k not in ("forecast",)}, "verdict": verdict})
        if not verdict["approved"]:
            return {"symbol": sym, "board": "rejected", "yes": verdict["yes"]}
        if self.kill_guard():                           # emergency stop wins, re-checked right before submit
            return {"symbol": sym, "skipped": "kill switch engaged"}
        a = self.config.accounts[0]
        price = q.ask
        stop_d = Decimal(str(stop))
        base = self.risk.risk_base_sar(a, self.state.accounts[ACCOUNT])   # same base the engine checks
        risk_sar = a.risk_per_trade_pct * base * Decimal("0.95")
        per_unit_risk = (price - stop_d) * USDT_SAR
        qty_risk = risk_sar / per_unit_risk if per_unit_risk > 0 else Decimal("0")
        qty_cap = a.max_position_pct * base * Decimal("0.95") / (price * Decimal("1.001") * USDT_SAR)
        qty = min(qty_risk, qty_cap).quantize(Decimal("0.00001"), rounding=ROUND_DOWN)
        if qty <= 0:
            return {"symbol": sym, "skipped": "size rounds to zero"}
        limit = (price * Decimal("1.001")).quantize(Decimal("0.00000001"))
        o = OrderRequest(f"e-{uuid.uuid4().hex[:12]}", ACCOUNT, Environment.PAPER,
                         Instrument(sym, Market.CRYPTO_SPOT, "USDT"), Side.BUY, Intent.OPEN, qty, OrderType.LIMIT,
                         limit_price=limit, protective_stop=stop_d.quantize(Decimal("0.00000001")),
                         strategy_id="trend_rsi", strategy_version=str(sid), created_at=datetime.now(timezone.utc))
        res, status = self._submit(o, q, f"trend_rsi#{sid}")
        ev = res.event
        if ev and ev.filled_qty > 0 and ev.avg_fill_price:
            stops = self.store.get(self.k("stops"), {})
            stops[sym] = {"stop": stop, "take": take, "opened": iso(), "sid": sid, "qty": float(ev.filled_qty),
                          "entry_fee": float(ev.avg_fill_price * ev.filled_qty * self.broker.fee_bps / Decimal("10000"))}
            self.store.put(self.k("stops"), stops)
        self.mark_to_market()
        return {"symbol": sym, "risk_approved": res.decision.approved, "reasons": res.decision.reasons, "status": status}

    def _venue_heartbeat(self) -> None:
        """Authenticated venue check. Simulator: local and always up. Testnet:
        signed account call; failure blocks new exposure via heartbeat staleness."""
        if not hasattr(self.broker, "ping_account"):
            self.state.accounts[ACCOUNT].last_heartbeat = datetime.now(timezone.utc)
            return
        try:
            ok = self.broker.ping_account()
            self.venue_ok, self.venue_error = bool(ok), (None if ok else "account check returned no balances")
        except Exception as e:  # noqa: BLE001
            self.venue_ok, self.venue_error = False, f"{type(e).__name__}: {str(e)[:150]}"
        if self.venue_ok:
            self.state.accounts[ACCOUNT].last_heartbeat = datetime.now(timezone.utc)
        else:
            self.store.error("venue", self.venue_error or "down")

    # ============================================================ the loop
    def cycle(self, blocking: bool = True) -> dict:
        if not self._exec.acquire(blocking=blocking):
            return {"skipped": "a cycle is already running"}
        try:
            return self._cycle()
        finally:
            self._exec.release()

    def _cycle(self) -> dict:
        t0 = time.perf_counter()
        self.cycle_no += 1
        now = datetime.now(timezone.utc)
        log: dict = {"cycle": self.cycle_no, "ts": iso(now), "actions": []}
        W = self.workforce
        # 1) surveillance: quotes in parallel; venue heartbeat; resolve unknown orders; resting orders
        scans = [W.submit("market.scan", use_cache=False, symbol=s) for s in WATCHLIST]
        log["quotes_ok"] = sum(1 for f in scans if f.result(timeout=30).status == "ok")
        self._venue_heartbeat()
        if self.unknown_orders():
            log["reconciled"] = self.reconcile_unknown()
        if hasattr(self.broker, "check_resting"):
            for order, ev in self.broker.check_resting():
                self.gateway.on_order_event(order, ev, datetime.now(timezone.utc))
                self._record_order(order, ev.status.value, True, [ev.message or "resting order update"],
                                   ev.avg_fill_price or order.limit_price, order.strategy_id or "resting")
            log["resting_expired"] = self._expire_resting(datetime.now(timezone.utc))
            self._persist_resting()
        # 2) data engineering: bars (cached for a fraction of a bar)
        W.cache_ttl_s = 60
        for f in [W.submit("data.quality", symbol=s) for s in WATCHLIST]:
            f.result(timeout=60)
        have = [s for s in WATCHLIST if s in self.bars]
        # 3) technical + forecasting + quant
        sid, params, _ = self.registry.champion()
        p = asdict(params)
        sigs = {s: W.submit("ta.signal", use_cache=False, symbol=s, params=p) for s in have}
        for s in have:
            W.submit("ta.indicators", symbol=s)
            W.submit("ai.forecast", symbol=s).result(timeout=30)
        if len(have) >= 2:
            W.submit("quant.stats", symbols=have[:2])
        W.submit("crypto.monitor", use_cache=False, symbols=have)
        # 4) portfolio + risk
        W.run("portfolio.mark", use_cache=False)
        W.run("risk.report", use_cache=False)
        # 5) exits first (simulated stops/targets checked once per cycle, not resting orders)
        stops = self.store.get(self.k("stops"), {})
        for inst, pos in list(self.broker.positions.items()):
            sym = inst.symbol
            q = self.quotes.get(sym)
            sig = sigs[sym].result(timeout=30).data if sym in sigs else {}
            s = stops.get(sym, {})
            reason = None
            if q and s.get("stop") and float(q.bid) <= s["stop"]:
                reason = "protective stop hit (polled)"
            elif q and s.get("take") and float(q.bid) >= s["take"]:
                reason = "take-profit reached (polled)"
            elif sig.get("action") == "exit":
                reason = "exit signal"
            if reason:
                log["actions"].append(self._close(pos, reason))
        # 6) entries
        for sym, fut in sigs.items():
            r = fut.result(timeout=30)
            if r.status == "ok" and r.data.get("action") == "buy" and \
                    Instrument(sym, Market.CRYPTO_SPOT, "USDT") not in self.broker.positions:
                log["actions"].append(self._try_entry(sym, r.data, p, sid))
        # 7) governance + periodic departments
        if self.cycle_no % 5 == 1:
            W.submit("security.audit", use_cache=False)
            W.submit("compliance.audit", use_cache=False)
            W.submit("exec.health", use_cache=False)
        if self.cycle_no % 60 == 1:
            def price_options_after_monitoring(monitor):
                # Cancellation callbacks run under the executor's shutdown lock.
                if not monitor.cancelled():
                    W.submit("options.price", use_cache=False, symbol="AAPL")

            W.submit("us.monitor", use_cache=False, symbols=US_WATCH).add_done_callback(
                price_options_after_monitoring)
            W.submit("saudi.monitor", use_cache=False)
            if self.free is not None:       # equities/indices on the free daily feed
                W.submit("quant.stats", use_cache=False, symbols=["SPY", "2222.SR", "BTC-USD"])
                for s in ("SPY", "2222.SR"):
                    W.submit("data.quality", use_cache=False, symbol=s)
            W.submit("macro.monitor", use_cache=False)
            W.submit("news.sentiment", use_cache=False)
            W.submit("fundamental.edgar", use_cache=False, ticker="AAPL")
            W.submit("exec.report", use_cache=False)
        if self.cycle_no % 30 == 3:      # backtesting desk re-validates the champion on fresh data
            for s in have:
                W.submit("quant.backtest", symbol=s, params=p)
        if self.cycle_no % 1440 == 4:    # research lab: once a day on fresh daily bars (research only)
            W.submit("research.run", use_cache=False, seed=self.rng.randrange(1 << 30))
        if self.cycle_no % 360 == 2:     # ~every 6 h at 60 s cycles (research only; no auto-promotion)
            seed = self.rng.randrange(1 << 30)
            W.submit("strategy.mutate", use_cache=False, params=p, seed=seed)
            W.submit("improve.evaluate", use_cache=False, seed=seed)
        log["ms"] = int((time.perf_counter() - t0) * 1000)
        self.last_cycle = log
        return log

    def run_forever(self, every_s: int = 60, stop: threading.Event | None = None):
        self.running = True
        stop = stop or threading.Event()
        threading.Thread(target=self.etoro.run_forever, args=(stop,), daemon=True, name="etoro-loop").start()
        while not stop.is_set():
            try:
                self.cycle()
            except FeedError as e:
                self.store.error("feed", str(e))
            except Exception as e:  # noqa: BLE001
                self.store.error("cycle", f"{type(e).__name__}: {e}")
            stop.wait(every_s)
        self.running = False

    # ============================================================ reports
    def trade_pnls(self) -> list[float]:
        return [t["pnl"] if isinstance(t, dict) else t for t in self.store.get(self.k("closed_trades"), [])]

    def daily_report(self) -> dict:
        s = self.store
        ct = self.trade_pnls()
        today = datetime.now(timezone.utc).date().isoformat()     # stored ts are ISO-8601 UTC strings
        return {"ts": iso(), "equity_sar": float(self.state.accounts[ACCOUNT].current_equity_sar),
                "venue": self.execution_venue, "open_positions": len(self.broker.positions), "closed_trades": len(ct),
                "realized_pnl_sar_net": round(sum(ct), 2), "wins": sum(1 for x in ct if x > 0),
                "orders_today": s.one("SELECT COUNT(*) FROM orders WHERE ts >= ?", (today,)),
                "rejections_today": s.one("SELECT COUNT(*) FROM orders WHERE ts >= ? AND risk_approved=0", (today,)),
                "errors_today": s.one("SELECT COUNT(*) FROM errors WHERE ts >= ?", (today,)),
                "agents": self.workforce.stats(), "kill_switch": self.state.kill_switch}

    def data_sources(self) -> dict:
        """Which market-data source each desk uses now (names only, never key values)."""
        return {"paid_configured": list(self.paid_data), "free_provider": self.free.name if self.free else None,
                "us_equities": self.us_source, "abyan_paper_quotes": self.abyan_quote_source,
                "saudi_equities": "sahmk" if "sahmk" in self.paid_data else (self.free.name if self.free else None),
                "crypto": "binance-public"}

    def market_desks_report(self, us: list[str] | None = None, saudi: list[str] | None = None,
                            crypto: list[str] | None = None) -> dict:
        """Run the market desks now (US desk + Abyan feed, Saudi desk, quant, data engineering)
        and return their real outputs. A desk without a source reports blocked, never invented data."""
        from titan.market.free import CRYPTO_WATCH, SAUDI_WATCH, US_WATCH
        us = us or list(US_WATCH)
        saudi = saudi or list(SAUDI_WATCH)
        crypto = crypto or list(CRYPTO_WATCH)
        W = self.workforce
        jobs = {
            "us_equities": W.submit("us.monitor", use_cache=False, symbols=us),
            "saudi_equities": W.submit("saudi.monitor", use_cache=False, symbols=saudi),
            "quant": W.submit("quant.stats", use_cache=False, symbols=[us[0], saudi[0], crypto[0]] + us[1:3]),
        }
        dq = {s: W.submit("data.quality", use_cache=False, symbol=s) for s in (us[0], saudi[0], crypto[0])}
        out = {"ts": iso(), "sources": self.data_sources(), "desks": {}}
        for k, f in jobs.items():
            r = f.result(timeout=120)
            out["desks"][k] = {"status": r.status, "summary": r.summary, "data": r.data}
        rows = {s: f.result(timeout=120) for s, f in dq.items()}
        out["desks"]["data_eng"] = {"status": "ok" if all(r.status == "ok" for r in rows.values()) else "partial",
                                    "summary": " | ".join(r.summary for r in rows.values()),
                                    "data": {s: r.data for s, r in rows.items()}}
        return out

    def departments(self) -> list[dict]:
        stats = {d["key"]: d for d in self.workforce.dept_stats()}
        out = []
        for d in DEPARTMENTS:
            out.append({"key": d.key, "num": d.num, "ar": d.ar, "en": d.en, "manager_ar": d.manager_ar,
                        "manager_en": d.manager_en, "mission_ar": d.mission_ar, "mission_en": d.mission_en,
                        "authorities": list(d.authorities), "kpis": list(d.kpis),
                        "roles": [{"key": r.key, "ar": r.ar, "en": r.en, "function": r.function,
                                   "headcount": r.headcount} for r in d.roles], **stats[d.key]})
        return out
