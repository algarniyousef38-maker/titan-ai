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
from titan.store.db import Store, iso

ACCOUNT = "paper-crypto"
# Paper allocation inside the approved 5,000 SAR planning cap. The real split
# across markets is still the owner's decision (ADR-001).
PAPER_ALLOCATION_SAR = Decimal("2000")
# USDT is treated as USD at the SAMA peg for PAPER valuation only (declared assumption).
USDT_SAR = USD_SAR_PEG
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
                 secret_store=None, seed: int | None = None):
        self.data_dir = Path(data_dir)
        self.store = Store(self.data_dir / "titan.db") if str(data_dir) != ":memory:" else Store(":memory:")
        self.bind_host = bind_host
        self.interval = interval
        self.interval_s = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600}[interval]
        self.bars_per_year = int(365 * 24 * 3600 / self.interval_s)
        self.binance = binance or BinancePublic()
        self._secrets = secret_store
        if stooq is None and self.secrets_has("alpha_vantage_key"):
            from titan.market.feeds import AlphaVantageDaily
            stooq = AlphaVantageDaily(secret_store.get("alpha_vantage_key"))
        self.stooq = stooq or StooqDaily()
        self.sec_ua = os.environ.get("TITAN_SEC_UA")
        self.edgar = EdgarFacts(self.sec_ua)
        self._secrets = secret_store
        self.rng = random.Random(seed)
        self.quotes, self.bars, self.bars_ok, self.forecasts, self.us_bars = {}, {}, {}, {}, {}
        self.cycle_no = 0
        self.last_cycle: dict = {}
        self.running = False
        self._lock = threading.RLock()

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
        self.config = SystemRiskConfig(accounts=(acct,), fx_to_sar={"SAR": Decimal("1"), "USD": USD_SAR_PEG,
                                                                     "USDT": USDT_SAR})
        cal = SessionCalendar()
        cal.owner_windows[Market.CRYPTO_SPOT] = None   # crypto trades 24/7 (paper account)
        self.state = RiskState()
        self.risk = RiskEngine(self.config, self.state, cal)
        book = self.store.one("SELECT cash, positions FROM paper_book WHERE account_id=?", (ACCOUNT,))
        cash = Decimal(book["cash"]) if book else PAPER_ALLOCATION_SAR / USDT_SAR
        bargs = (ACCOUNT, "USDT", cash, self._quote_for_order, lambda: datetime.now(timezone.utc))
        bkw = {"slippage_bps": Decimal("5"), "fee_bps": Decimal("10")}
        self.execution_venue = "local simulator"
        if self.secrets_has("binance_testnet_key") and self.secrets_has("binance_testnet_secret"):
            from titan.adapters.binance_testnet import BinanceTestnetBroker
            self.broker = BinanceTestnetBroker(*bargs, api_key=self._secrets.get("binance_testnet_key"),
                                               api_secret=self._secrets.get("binance_testnet_secret"), **bkw)
            try:
                self.broker.ping_account()
                self.execution_venue = "Binance Spot testnet"
            except Exception as e:  # noqa: BLE001 - fail back to the local simulator, loudly
                self.store.error("binance_testnet", f"{type(e).__name__}: {str(e)[:200]}")
                self.broker = PaperBroker(*bargs, **bkw)
        else:
            self.broker = PaperBroker(*bargs, **bkw)
        if book:
            for p in json.loads(book["positions"]):
                inst = Instrument(p["symbol"], Market.CRYPTO_SPOT, "USDT")
                self.broker.positions[inst] = Position(inst, Decimal(p["qty"]), Decimal(p["avg"]), Decimal(p["mark"]))
        self.notifier = StoreNotifier(self.store, self._telegram_sender())
        self.gateway = ExecutionGateway(self.risk, {ACCOUNT: self.broker}, self.notifier, self._audit)
        eq = self._equity_sar()
        peak = Decimal(str(self.store.get("peak_equity_sar", float(eq))))
        day = self.store.get("day_start", {})
        today = datetime.now(timezone.utc).date().isoformat()
        day_start = Decimal(str(day["eq"])) if day.get("date") == today else eq
        self.store.put("day_start", {"date": today, "eq": float(day_start)})
        self.state.accounts[ACCOUNT] = AccountState(day_start, max(peak, eq), eq)
        ks = self.store.get("kill_switch", {"on": False})
        if ks.get("on"):
            self.state.engage_kill_switch(ks.get("reason") or "persisted")

        # ---- owner token (dashboard login + kill-switch release)
        self.owner_token = self._load_owner_token()

        self.handlers = build_handlers(self)
        self.workforce = Workforce(self.store, self.handlers, max_workers=max_workers)
        self.store.decision("startup", "company", "ok", {"agents_registered": n, "equity_sar": float(eq),
                                                         "live_trading": False})

    # ============================================================ helpers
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
        if p.exists():
            return p.read_text().strip()
        tok = pysecrets.token_urlsafe(24)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(tok)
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
                        (ACCOUNT, str(self.broker.cash), json.dumps(pos)))

    def _equity_sar(self) -> Decimal:
        v = self.broker.cash + sum((p.quantity * p.mark_price for p in self.broker.positions.values()), Decimal("0"))
        return (v * USDT_SAR).quantize(Decimal("0.01"))

    # ============================================================ kill switch
    def engage_kill(self, reason: str) -> None:
        if not self.state.kill_switch:
            self.state.engage_kill_switch(reason)
            self.store.put("kill_switch", {"on": True, "reason": reason, "ts": iso()})
            self.store.decision("kill_switch", "company", "engaged", {"reason": reason})
            self.store.notify("risk_breach", "Kill switch engaged / تم تفعيل إيقاف الطوارئ", reason, True)

    def release_kill(self, token: str) -> None:
        self.state.release_kill_switch(token, self.verify_owner)
        self.store.put("kill_switch", {"on": False, "reason": None, "ts": iso()})
        self.store.decision("kill_switch", "company", "released", {"by": "owner"})

    def flatten_all(self, reason: str) -> list[dict]:
        out = []
        for p in list(self.broker.positions.values()):
            out.append(self._close(p, reason))
        return out

    # ============================================================ accounting
    def mark_to_market(self) -> dict:
        with self._lock:
            for inst, p in list(self.broker.positions.items()):
                q = self.quotes.get(inst.symbol)
                if q:
                    self.broker.positions[inst] = Position(inst, p.quantity, p.avg_price, q.bid)
            now = datetime.now(timezone.utc)
            eq = self._equity_sar()
            st = self.state.accounts[ACCOUNT]
            today = now.date().isoformat()
            day = self.store.get("day_start", {})
            if day.get("date") != today:
                st.day_start_equity_sar = eq
                self.store.put("day_start", {"date": today, "eq": float(eq)})
            st.current_equity_sar = eq
            st.peak_equity_sar = max(st.peak_equity_sar, eq)
            self.store.put("peak_equity_sar", float(st.peak_equity_sar))
            st.equity_as_of = now
            snap = self.broker.account_snapshot(ACCOUNT)
            # paper book is its own source of truth -> reconciled by construction
            st.snapshot = AccountSnapshot(ACCOUNT, Environment.PAPER, "USDT", snap.cash, snap.equity,
                                          snap.positions, now, "paper")
            st.last_reconciled_at, st.reconciliation_ok = now, True
            self.store.exec("INSERT INTO equity_curve(ts,account_id,equity_sar,cash_sar) VALUES(?,?,?,?)",
                            (iso(now), ACCOUNT, float(eq), float(self.broker.cash * USDT_SAR)))
            self._persist_book()
            return {"equity_sar": float(eq), "cash_sar": float(self.broker.cash * USDT_SAR),
                    "positions": self.positions()}

    def positions(self) -> list[dict]:
        out = []
        stops = self.store.get("stops", {})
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
            self.store.put("kill_switch", {"on": True, "reason": self.state.kill_reason, "ts": iso()})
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
                "working_orders": len(st.working)}

    # ============================================================ trading
    def _record_order(self, order: OrderRequest, res, strategy: str):
        ev = res.event
        self.store.exec("INSERT INTO orders(ts,client_order_id,account_id,symbol,side,intent,qty,price,status,simulated,"
                        "risk_approved,reasons,strategy) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (iso(), order.client_order_id, order.account_id, order.instrument.symbol, order.side.value,
                         order.intent.value, str(order.quantity),
                         str(ev.avg_fill_price) if ev and ev.avg_fill_price else str(order.limit_price),
                         ev.status.value if ev else "rejected", 1, int(res.decision.approved),
                         ",".join(res.decision.reasons), strategy))

    def _close(self, p: Position, reason: str) -> dict:
        q = self.quotes.get(p.instrument.symbol) or self.binance.quote(p.instrument.symbol)
        limit = (q.bid * Decimal("0.999")).quantize(Decimal("0.00000001"))
        o = OrderRequest(f"x-{uuid.uuid4().hex[:12]}", ACCOUNT, Environment.PAPER, p.instrument, Side.SELL,
                         Intent.REDUCE, p.quantity, OrderType.LIMIT, limit_price=limit,
                         created_at=datetime.now(timezone.utc))
        avg = p.avg_price
        self.state.accounts[ACCOUNT].last_heartbeat = datetime.now(timezone.utc)
        res = self.gateway.submit(o, q, datetime.now(timezone.utc))
        self._record_order(o, res, reason)
        if res.event and res.event.avg_fill_price:
            fee = res.event.avg_fill_price * p.quantity * self.broker.fee_bps / Decimal("10000")
            pnl = float(((res.event.avg_fill_price - avg) * p.quantity - fee) * USDT_SAR)
            ct = self.store.get("closed_trades", [])
            ct.append(pnl)
            self.store.put("closed_trades", ct[-500:])
            stops = self.store.get("stops", {}); stops.pop(p.instrument.symbol, None); self.store.put("stops", stops)
            self.store.notify("position_closed", f"[PAPER] Closed {p.instrument.symbol}",
                              f"{reason}; P&L {pnl:+.2f} SAR (simulated)", True)
        self.mark_to_market()
        return {"symbol": p.instrument.symbol, "approved": res.decision.approved, "reasons": res.decision.reasons}

    def _try_entry(self, sym: str, sig: dict, params: dict, sid: int) -> dict:
        st = self.state.accounts[ACCOUNT]
        q = self.quotes.get(sym)
        if q is None:
            return {"symbol": sym, "skipped": "no quote"}
        last_bar = self.store.get("last_entry_bar", {})
        if last_bar.get(sym) == sig["bar_ts"]:
            return {"symbol": sym, "skipped": "already acted on this bar"}
        bt = self.workforce.run("quant.backtest", symbol=sym, params=params)
        fc = self.forecasts.get(sym) or {}
        entry = float(q.ask)
        stop, take = sig["stop"], sig["take"]
        ok_bars, issue = self.bars_ok.get(sym, (False, "not checked"))
        proposal = {"symbol": sym, "side": "buy", "entry": entry, "stop": stop, "take": take,
                    "oos": bt.data["out_of_sample"] if bt.status == "ok" else {}, "forecast": fc,
                    "quote_age_s": (datetime.now(timezone.utc) - q.ts).total_seconds(),
                    "spread_bps": float(q.spread_bps), "bars_ok": ok_bars, "bars_issue": issue,
                    "fee_bps": 10, "slip_bps": 5, "kill_switch": self.state.kill_switch,
                    "open_positions": len(self.broker.positions),
                    "max_open_positions": self.config.accounts[0].max_open_positions,
                    "proposer": "TEC", "strategy_name": f"trend_rsi#{sid}"}
        verdict = run_board(self.workforce, proposal, self.rng)
        last_bar[sym] = sig["bar_ts"]; self.store.put("last_entry_bar", last_bar)
        self.store.decision("review_board", sym, "approved" if verdict["approved"] else "rejected",
                            {"proposal": {k: v for k, v in proposal.items() if k not in ("forecast",)}, "verdict": verdict})
        if not verdict["approved"]:
            return {"symbol": sym, "board": "rejected", "yes": verdict["yes"]}
        a = self.config.accounts[0]
        price = q.ask
        stop_d = Decimal(str(stop))
        risk_sar = a.risk_per_trade_pct * a.allocation_sar * Decimal("0.95")
        per_unit_risk = (price - stop_d) * USDT_SAR
        qty_risk = risk_sar / per_unit_risk if per_unit_risk > 0 else Decimal("0")
        qty_cap = a.max_position_pct * a.allocation_sar * Decimal("0.95") / (price * Decimal("1.001") * USDT_SAR)
        qty = min(qty_risk, qty_cap).quantize(Decimal("0.00001"), rounding=ROUND_DOWN)
        if qty <= 0:
            return {"symbol": sym, "skipped": "size rounds to zero"}
        limit = (price * Decimal("1.001")).quantize(Decimal("0.00000001"))
        o = OrderRequest(f"e-{uuid.uuid4().hex[:12]}", ACCOUNT, Environment.PAPER,
                         Instrument(sym, Market.CRYPTO_SPOT, "USDT"), Side.BUY, Intent.OPEN, qty, OrderType.LIMIT,
                         limit_price=limit, protective_stop=stop_d.quantize(Decimal("0.00000001")),
                         strategy_id="trend_rsi", strategy_version=str(sid), created_at=datetime.now(timezone.utc))
        res = self.gateway.submit(o, q, datetime.now(timezone.utc))
        self._record_order(o, res, f"trend_rsi#{sid}")
        if res.event and res.event.status.value == "filled":
            stops = self.store.get("stops", {})
            stops[sym] = {"stop": stop, "take": take, "opened": iso()}
            self.store.put("stops", stops)
        self.mark_to_market()
        return {"symbol": sym, "risk_approved": res.decision.approved, "reasons": res.decision.reasons,
                "status": res.event.status.value if res.event else None}

    # ============================================================ the loop
    def cycle(self) -> dict:
        t0 = time.perf_counter()
        self.cycle_no += 1
        now = datetime.now(timezone.utc)
        log: dict = {"cycle": self.cycle_no, "ts": iso(now), "actions": []}
        W = self.workforce
        # 1) surveillance: quotes in parallel
        scans = [W.submit("market.scan", use_cache=False, symbol=s) for s in WATCHLIST]
        ok_quotes = sum(1 for f in scans if f.result(timeout=30).status == "ok")
        if ok_quotes:
            self.state.accounts[ACCOUNT].last_heartbeat = datetime.now(timezone.utc)
        log["quotes_ok"] = ok_quotes
        # 2) data engineering: bars (cached for a fraction of a bar)
        W.cache_ttl_s = 60
        dq = [W.submit("data.quality", symbol=s) for s in WATCHLIST]
        for f in dq:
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
        # 5) exits first (stops / targets / exit signals)
        stops = self.store.get("stops", {})
        for inst, pos in list(self.broker.positions.items()):
            sym = inst.symbol
            q = self.quotes.get(sym)
            sig = sigs[sym].result(timeout=30).data if sym in sigs else {}
            s = stops.get(sym, {})
            reason = None
            if q and s.get("stop") and float(q.bid) <= s["stop"]:
                reason = "protective stop hit"
            elif q and s.get("take") and float(q.bid) >= s["take"]:
                reason = "take-profit reached"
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
            W.submit("us.monitor", use_cache=False, symbols=US_WATCH).add_done_callback(
                lambda _f: W.submit("options.price", use_cache=False, symbol="AAPL"))
            W.submit("saudi.monitor", use_cache=False)
            W.submit("macro.monitor", use_cache=False)
            W.submit("news.sentiment", use_cache=False)
            W.submit("fundamental.edgar", use_cache=False, ticker="AAPL")
            W.submit("exec.report", use_cache=False)
        if self.cycle_no % 30 == 3:      # backtesting desk re-validates the champion on fresh data
            for s in have:
                W.submit("quant.backtest", symbol=s, params=p)
        if self.cycle_no % 360 == 2:     # ~every 6 h at 60 s cycles
            seed = self.rng.randrange(1 << 30)
            W.submit("strategy.mutate", use_cache=False, params=p, seed=seed)
            W.submit("improve.evaluate", use_cache=False, seed=seed)
        log["ms"] = int((time.perf_counter() - t0) * 1000)
        self.last_cycle = log
        return log

    def run_forever(self, every_s: int = 60, stop: threading.Event | None = None):
        self.running = True
        stop = stop or threading.Event()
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
    def daily_report(self) -> dict:
        s = self.store
        ct = s.get("closed_trades", [])
        return {"ts": iso(), "equity_sar": float(self.state.accounts[ACCOUNT].current_equity_sar),
                "open_positions": len(self.broker.positions), "closed_trades": len(ct),
                "realized_pnl_sar": sum(ct), "wins": sum(1 for x in ct if x > 0),
                "orders_today": s.one("SELECT COUNT(*) FROM orders WHERE ts >= date('now')"),
                "rejections_today": s.one("SELECT COUNT(*) FROM orders WHERE ts >= date('now') AND risk_approved=0"),
                "errors_today": s.one("SELECT COUNT(*) FROM errors WHERE ts >= date('now')"),
                "agents": self.workforce.stats(), "kill_switch": self.state.kill_switch}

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
