"""eToro paper desk: simulated crypto and US stock/ETF orders on eToro quotes. PAPER ONLY.

Every order goes through the same ExecutionGateway -> RiskEngine -> broker path as the rest of TITAN.
The account exists only when the owner assigns an amount (TITAN_ETORO_PAPER_SAR, inside the 5,000 SAR
total cap that titan.config enforces). Nothing here can reach eToro's trading routes: the client has
no write method.

Markets are switched on by the owner (TITAN_ETORO_PAPER_MARKETS, default "crypto"). US stocks and ETFs
trade only in the regular NYSE session, holidays and early closes included. Everything else (FX, indices,
commodities, other exchanges) is analysed and backtested, never paper traded.
"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal

from titan.adapters.base import AdapterStatus, AdapterUnavailable, Capabilities
from titan.adapters.paper import PaperBroker
from titan.config import USD_SAR_PEG, AccountRiskConfig
from titan.domain.models import (AccountSnapshot, Environment, Instrument, Intent, Market, OrderRequest, OrderType,
                                 Position, Quote, Side)
from titan.etoro.strategies import STOP_ATR, TAKE_ATR
from titan.etoro.universe import BY_SYMBOL
from titan.market import calendar as mcal
from titan.risk.state import AccountState
from titan.store.db import iso

ACCOUNT = "etoro-paper"
# Fee per side as quoted by eToro's demo cost endpoint on 2026-12-22 (99 and 15 bps), rounded up for crypto.
FEE_BPS = {Market.CRYPTO_SPOT: Decimal("100"), Market.US_EQUITY: Decimal("15")}
MARKETS = {"crypto": Market.CRYPTO_SPOT, "us": Market.US_EQUITY}
MIN_ORDER_USD = Decimal("10")       # eToro's minimum position
US_QUOTE_MAX_AGE = timedelta(seconds=60)
SLIP_BPS = Decimal("5")
QUOTE_CACHE_S = 3


def markets_from_env() -> frozenset[Market]:
    names = [x.strip().lower() for x in (os.environ.get("TITAN_ETORO_PAPER_MARKETS") or "crypto").split(",") if x.strip()]
    if not names or any(n not in MARKETS for n in names):
        raise ValueError("TITAN_ETORO_PAPER_MARKETS must be a comma-separated list of: " + ", ".join(MARKETS))
    return frozenset(MARKETS[n] for n in names)


def held_markets(store) -> frozenset[Market]:
    """Markets with an open paper position: exits must stay possible after a market is switched off."""
    book = store.one("SELECT positions FROM paper_book WHERE account_id=?", (ACCOUNT,))
    return frozenset(PaperDesk.instrument(p["symbol"]).market for p in (json.loads(book) if book else []))


def open_us_sessions(cal) -> None:
    """Load the project's NYSE calendar into the risk engine's session gate. Unlisted years stay closed."""
    m = Market.US_EQUITY
    cal.holidays[m], cal.verified_years[m] = set(mcal.US_HOLIDAYS), set(mcal.US_YEARS_COMPLETE)
    s = mcal.SPECS["us_equities"]
    cal.overrides.update({(m, d): (s.open, s.early_close) for d in mcal.US_EARLY_CLOSE})


def risk_account(allocation_sar: Decimal, markets: frozenset[Market] = frozenset({Market.CRYPTO_SPOT})) -> AccountRiskConfig:
    """Same or tighter limits than the existing paper-crypto account."""
    return AccountRiskConfig(ACCOUNT, "etoro-paper", markets, allocation_sar,
                             max_position_pct=Decimal("0.20"), risk_per_trade_pct=Decimal("0.005"),
                             daily_loss_limit_pct=Decimal("0.02"), max_drawdown_pct=Decimal("0.10"),
                             max_spread_bps=Decimal("50"), max_slippage_bps=Decimal("30"), max_quote_age_s=10,
                             max_open_positions=3)


class EtoroPaperBroker(PaperBroker):
    """Local simulator priced from eToro quotes. A LIVE instance cannot be constructed."""

    def __init__(self, cash_usd: Decimal, quote_fn, clock, environment: Environment = Environment.PAPER):
        if environment != Environment.PAPER:
            raise AdapterUnavailable("eToro real trading is disabled in code")
        super().__init__(ACCOUNT, "USD", cash_usd, quote_fn, clock, slippage_bps=SLIP_BPS,
                         fee_fn=lambda o, px: px * o.quantity * FEE_BPS[o.instrument.market] / Decimal("10000"))

    def capabilities(self) -> Capabilities:
        return Capabilities("etoro", frozenset(MARKETS.values()), True, True, None,
                            "https://api-portal.etoro.com", "Paper simulation on eToro quotes; no order reaches eToro.")

    def status(self) -> AdapterStatus:
        return AdapterStatus.PAPER_ONLY


class PaperDesk:
    def __init__(self, rt, client, allocation_sar: Decimal,
                 markets: frozenset[Market] = frozenset({Market.CRYPTO_SPOT})):
        self.markets = markets
        self.rt, self.client, self.allocation = rt, client, allocation_sar
        self.enabled = allocation_sar > 0
        self.ids: dict[str, int] = {}
        self._quotes: dict[str, Quote] = {}
        self.last_step: dict = {}
        book = rt.store.one("SELECT cash, positions FROM paper_book WHERE account_id=?", (ACCOUNT,))
        cash = Decimal(book["cash"]) if book else allocation_sar / USD_SAR_PEG
        self.broker = EtoroPaperBroker(cash, lambda o: self.quote(o.instrument.symbol), self._now)
        for p in json.loads(book["positions"]) if book else []:
            i = self.instrument(p["symbol"])
            self.broker.positions[i] = Position(i, Decimal(p["qty"]), Decimal(p["avg"]), Decimal(p["mark"]))

    @staticmethod
    def _now() -> datetime:
        return datetime.now(timezone.utc)

    @staticmethod
    def instrument(symbol: str) -> Instrument:
        a = BY_SYMBOL.get(symbol)
        if a is None or a.market is None:
            raise ValueError(f"{symbol} is not paper tradable")
        return Instrument(symbol, a.market, "USD")

    def session_open(self, i: Instrument) -> bool:
        return i.market != Market.US_EQUITY or mcal.status("us_equities", self._now())["open"]

    def attach(self) -> None:
        """Called once the runtime has built its risk state."""
        if not self.enabled:
            return
        eq, today = self.equity_sar(), self._now().date().isoformat()
        r = self.rt.store.get("etoro:risk", {})
        day = Decimal(str(r["day_start"])) if r.get("date") == today else eq
        self.rt.state.accounts[ACCOUNT] = AccountState(day, max(eq, Decimal(str(r.get("peak", eq)))), eq)
        for row in self.rt.store.q("SELECT client_order_id FROM orders WHERE account_id=?", (ACCOUNT,)):
            self.rt.state.seen_client_ids.add(row["client_order_id"])   # duplicates stay blocked after a restart

    # ------------------------------------------------------------ prices + book
    def quote(self, symbol: str) -> Quote:
        q = self._quotes.get(symbol)
        if q is None or (self._now() - q.ts).total_seconds() > QUOTE_CACHE_S:
            self.refresh_quotes([symbol])
            q = self._quotes[symbol]
        return q

    def refresh_quotes(self, symbols: list[str]) -> None:
        ids = {self.ids[s]: s for s in symbols if s in self.ids}
        if not ids:
            return
        for iid, r in self.client.rates(list(ids)).items():
            if iid not in ids:
                continue
            ts = datetime.fromisoformat(str(r["date"]).replace("Z", "+00:00"))
            ts = ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)
            b, a = Decimal(str(r["bid"])), Decimal(str(r["ask"]))
            # Anything not explicitly real time counts as delayed: the engine then refuses entries.
            self._quotes[ids[iid]] = Quote(self.instrument(ids[iid]), b, a, (a + b) / 2, ts, "etoro",
                                           r.get("quoteType") != "realtime")

    def equity_sar(self) -> Decimal:
        v = self.broker.cash + sum((p.quantity * p.mark_price for p in self.broker.positions.values()), Decimal("0"))
        return (v * USD_SAR_PEG).quantize(Decimal("0.01"))

    def _mark(self) -> None:
        now, st, fresh = self._now(), self.rt.state.accounts[ACCOUNT], True
        for i, p in list(self.broker.positions.items()):
            q = self._quotes.get(i.symbol)
            if q and not q.is_delayed and now - q.ts < timedelta(seconds=300):
                self.broker.positions[i] = Position(i, p.quantity, p.avg_price, q.bid)
            else:
                fresh = False
        eq, today = self.equity_sar(), now.date().isoformat()
        r = self.rt.store.get("etoro:risk", {})
        if r.get("date") != today:
            st.day_start_equity_sar = eq
        st.current_equity_sar, st.peak_equity_sar = eq, max(st.peak_equity_sar, eq)
        if fresh:
            st.equity_as_of = now
        snap = self.broker.account_snapshot(ACCOUNT)
        st.snapshot = AccountSnapshot(ACCOUNT, Environment.PAPER, "USD", snap.cash, snap.equity, snap.positions, now,
                                      "etoro-paper")
        st.last_reconciled_at, st.reconciliation_ok = now, True      # our own ledger is the only book
        self.rt.store.put("etoro:risk", {"date": today, "day_start": float(st.day_start_equity_sar),
                                         "peak": float(st.peak_equity_sar)})
        pos = [{"symbol": p.instrument.symbol, "qty": str(p.quantity), "avg": str(p.avg_price), "mark": str(p.mark_price)}
               for p in self.broker.positions.values()]
        self.rt.store.exec("INSERT INTO paper_book(account_id,cash,positions) VALUES(?,?,?) ON CONFLICT(account_id) "
                           "DO UPDATE SET cash=excluded.cash, positions=excluded.positions",
                           (ACCOUNT, str(self.broker.cash), json.dumps(pos)))

    # ------------------------------------------------------------ orders
    def _submit(self, o: OrderRequest, strategy: str) -> dict:
        res = self.rt.gateway.submit(o, self._quotes.get(o.instrument.symbol), self._now())
        self.rt._sync_kill()
        ev = res.event
        if res.decision.approved and ev is None:       # price fetch failed inside the simulator: nothing filled
            self.rt.risk.order_terminal(ACCOUNT, o.client_order_id)
        elif ev is not None and o.client_order_id in self.broker.resting:
            ev = self.rt.gateway.cancel(o, self._now()) or ev      # immediate-or-cancel
        status = "rejected" if not res.decision.approved else ev.status.value if ev else "failed"
        px = ev.avg_fill_price if ev and ev.avg_fill_price else None
        self.rt._record_order(o, status, res.decision.approved, res.decision.reasons, px or o.limit_price, strategy)
        return {"symbol": o.instrument.symbol, "side": o.side.value, "status": status, "price": px,
                "qty": ev.filled_qty if ev else Decimal("0"), "reasons": res.decision.reasons, "strategy": strategy}

    def close(self, p: Position, reason: str) -> dict:
        sym = p.instrument.symbol
        if not self.session_open(p.instrument):
            # No honest fill price exists while the exchange is closed: sell at the next open instead.
            self.rt.store.put("etoro:close_at_open", {**self.rt.store.get("etoro:close_at_open", {}), sym: reason})
            return {"symbol": sym, "side": "sell", "status": "deferred_to_open", "price": None, "qty": Decimal("0"),
                    "reasons": ["MARKET_CLOSED"], "strategy": reason}
        try:
            bid = self.quote(sym).bid
        except Exception:  # noqa: BLE001 - an exit is still attempted and its failure recorded
            bid = p.mark_price
        o = OrderRequest(f"etx-{uuid.uuid4().hex[:12]}", ACCOUNT, Environment.PAPER, p.instrument, Side.SELL,
                         Intent.REDUCE, p.quantity, OrderType.LIMIT, limit_price=bid * Decimal("0.99"),
                         created_at=self._now())
        r = self._submit(o, reason)
        if r["price"] and r["qty"] > 0:
            k = FEE_BPS[p.instrument.market] / Decimal("10000")
            pnl = float((r["price"] * (1 - k) - p.avg_price * (1 + k)) * r["qty"] * USD_SAR_PEG)
            stops = self.rt.store.get("etoro:stops", {})
            s = stops.pop(sym, {})
            self.rt.store.put("etoro:stops", stops)
            pending = self.rt.store.get("etoro:close_at_open", {})
            if pending.pop(sym, None):
                self.rt.store.put("etoro:close_at_open", pending)
            trades = self.rt.store.get("etoro:trades", [])
            trades.append({"ts": iso(), "symbol": sym, "strategy": s.get("strategy"), "pnl_sar": round(pnl, 2),
                           "reason": reason})
            self.rt.store.put("etoro:trades", trades[-500:])
        self._mark()
        return r

    def flatten(self, reason: str) -> list[dict]:
        if not self.enabled or not self.broker.positions:
            return []
        # Straight after a restart no step has run yet, and the engine refuses exits for an account it has not
        # seen. The book is local, so load it now: an emergency exit must not wait for the next tick.
        self.rt.state.accounts[ACCOUNT].last_heartbeat = self._now()
        self._mark()
        return [self.close(p, reason) for p in list(self.broker.positions.values())]

    def _open(self, sym: str, strategy: str, a: dict) -> dict | None:
        cid = f"eto-{sym}-{strategy}-{a['date']}"        # one attempt per symbol, strategy and closed bar
        if cid in self.rt.state.seen_client_ids or \
                self.rt.store.one("SELECT COUNT(*) FROM orders WHERE client_order_id=?", (cid,)):
            return None
        q = self.quote(sym)
        px, limit = q.ask, q.ask * Decimal("1.001")
        dist = Decimal(str(a["atr_pct"])) * px
        acct, st = self.rt.config.account(ACCOUNT), self.rt.state.accounts[ACCOUNT]
        base = self.rt.risk.risk_base_sar(acct, st)
        stop = px - dist * Decimal(str(STOP_ATR))
        if stop <= 0:
            return None
        qty = min(acct.risk_per_trade_pct * base * Decimal("0.95") / ((limit - stop) * USD_SAR_PEG),
                  acct.max_position_pct * base * Decimal("0.95") / (limit * USD_SAR_PEG))
        qty = qty.quantize(Decimal("0.000001"), rounding=ROUND_DOWN)
        if qty <= 0 or qty * px < MIN_ORDER_USD:
            return None
        r = self._submit(OrderRequest(cid, ACCOUNT, Environment.PAPER, self.instrument(sym), Side.BUY, Intent.OPEN, qty,
                                      OrderType.LIMIT, limit_price=limit, protective_stop=stop, strategy_id=strategy,
                                      strategy_version="1", created_at=self._now()), strategy)
        if r["price"] and r["qty"] > 0:
            stops = self.rt.store.get("etoro:stops", {})
            stops[sym] = {"stop": float(stop), "take": float(px + dist * Decimal(str(TAKE_ATR))), "strategy": strategy,
                          "opened": iso()}
            self.rt.store.put("etoro:stops", stops)
        self._mark()
        return r

    # ------------------------------------------------------------ one pass
    def step(self, analyses: dict[str, dict], tradable: list[str]) -> dict:
        """analyses: latest closed-bar analysis per symbol; `entries`, when present, lists the strategies that
        passed in that symbol's market. tradable: adopted strategies."""
        if not self.enabled:
            return {"skipped": "no allocation"}
        with self.rt._exec:
            out: dict = {"ts": iso(), "actions": []}
            self.refresh_quotes(sorted({*analyses, *(i.symbol for i in self.broker.positions)}))
            if self._quotes:
                self.rt.state.accounts[ACCOUNT].last_heartbeat = self._now()
            self._mark()
            stops, pending = self.rt.store.get("etoro:stops", {}), self.rt.store.get("etoro:close_at_open", {})
            for i, p in list(self.broker.positions.items()):
                q, s, a = self._quotes.get(i.symbol), stops.get(i.symbol, {}), analyses.get(i.symbol)
                if i.market == Market.US_EQUITY and not (self.session_open(i) and q and self._now() - q.ts < US_QUOTE_MAX_AGE):
                    continue                              # closed or halted: old prices must not trigger exits
                why = pending.get(i.symbol)
                if why:
                    pass
                elif q and s.get("stop") and float(q.bid) <= s["stop"]:
                    why = "stop-loss"
                elif q and s.get("take") and float(q.bid) >= s["take"]:
                    why = "take-profit"
                elif a and s.get("strategy") in a["signals"] and not a["signals"][s["strategy"]]:
                    why = "exit signal"
                if why:
                    out["actions"].append(self.close(p, why))
            closed = {x["symbol"] for x in out["actions"]}
            for sym, a in analyses.items():
                if self.rt.kill_guard():
                    out["blocked"] = "kill switch"
                    break
                i = self.instrument(sym)
                hit = next((k for k in tradable if a["signals"].get(k) and k in a.get("entries", tradable)), None)
                if i.market not in self.markets or not self.session_open(i):
                    continue
                if hit and sym in self.ids and sym not in closed and i not in self.broker.positions:
                    r = self._open(sym, hit, a)
                    if r:
                        out["actions"].append(r)
            self.last_step = out
            return out

    def status(self) -> dict:
        trades = self.rt.store.get("etoro:trades", [])
        stops = self.rt.store.get("etoro:stops", {})
        return {"mode": "PAPER", "real_trading": "disabled in code", "enabled": self.enabled,
                "markets": sorted(m.value for m in self.markets), "us_session": mcal.status("us_equities", self._now()),
                "close_at_open": sorted(self.rt.store.get("etoro:close_at_open", {})),
                "allocation_sar": float(self.allocation), "equity_sar": float(self.equity_sar()) if self.enabled else None,
                "positions": [{"symbol": p.instrument.symbol, "qty": float(p.quantity), "avg": float(p.avg_price),
                               "mark": float(p.mark_price), **stops.get(p.instrument.symbol, {})}
                              for p in self.broker.positions.values()],
                "closed_trades": len(trades), "realized_sar": round(sum(t["pnl_sar"] for t in trades), 2) if trades else None,
                "recent_trades": trades[-10:][::-1], "kill_switch": self.rt.state.kill_switch}
