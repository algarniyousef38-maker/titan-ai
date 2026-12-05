"""Strategy runner: turns strategy signals into orders, paper (testnet) only.

Each `tick()`:
1. Reads the latest closed bars and the quote from the broker.
2. In a position: sells if the bid is at or below the protective stop, or if
   the strategy says EXIT on a newly closed bar.
3. Flat: on a newly closed bar with ENTER_LONG, sizes the order from the
   automation allocation (risk per trade and max position), and submits it
   through the ExecutionGateway, so the risk engine decides.

The runner tracks only its own position and P&L in a JSON state file, because
the testnet pre-loads balances that are not the system's. Equity for the risk
engine's daily-loss and drawdown limits is the allocation plus the runner's
realized and unrealized P&L, so the limits apply to the capital the owner
assigned to automation.
"""
from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from typing import Callable

from titan.adapters.base import OrderStatus
from titan.adapters.binance import BinanceAdapter
from titan.adapters.notify import MemoryNotifier, Notifier
from titan.config import AccountRiskConfig, SystemRiskConfig
from titan.domain.models import (
    AccountSnapshot, Environment, Instrument, Intent, Market, OrderRequest, OrderType, Position, Side,
)
from titan.execution.gateway import ExecutionGateway
from titan.research.strategy import Action
from titan.risk.engine import RiskEngine
from titan.risk.state import AccountState, RiskState
from titan.scheduling.sessions import SessionCalendar

STEP = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1), "4h": timedelta(hours=4), "1d": timedelta(days=1)}


def _down(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(ROUND_DOWN) * step


@dataclass
class RunnerConfig:
    account_id: str = "binance-testnet-bot"
    instrument: Instrument = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    interval: str = "1h"
    allocation_sar: Decimal = Decimal("1000")
    risk_per_trade_pct: Decimal = Decimal("0.01")
    max_position_pct: Decimal = Decimal("0.20")
    usdt_sar: Decimal = Decimal("3.75")   # testnet assumption (USD peg)


class StrategyRunner:
    def __init__(self, broker: BinanceAdapter, strategy, state_path: Path, cfg: RunnerConfig = RunnerConfig(),
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 notifier: Notifier | None = None, log: Callable[[str], None] = print):
        if broker.environment != Environment.PAPER:
            raise ValueError("the strategy runner is paper (testnet) only")
        self.bn, self.strategy, self.path, self.cfg, self.clock, self.log = broker, strategy, state_path, cfg, clock, log
        self.notifier = notifier or MemoryNotifier()
        self.state = self._load()
        self.risk_cfg = SystemRiskConfig(accounts=(AccountRiskConfig(
            cfg.account_id, "binance", frozenset({Market.CRYPTO_SPOT}), cfg.allocation_sar,
            max_position_pct=cfg.max_position_pct, risk_per_trade_pct=cfg.risk_per_trade_pct,
            max_spread_bps=Decimal("200"), max_slippage_bps=Decimal("100")),),
            fx_to_sar={"SAR": Decimal("1"), "USD": cfg.usdt_sar, "USDT": cfg.usdt_sar})
        self.calendar = SessionCalendar()
        self.calendar.owner_windows[Market.CRYPTO_SPOT] = None  # crypto trades 24/7
        self.risk_state = RiskState()  # duplicate window etc. within this process
        if self.state.get("kill_switch"):  # survives restarts; only the owner clears it
            self.risk_state.engage_kill_switch(self.state["kill_switch"])

    # ---------------------------------------------------------------- state
    def _load(self) -> dict:
        if self.path.exists():
            return json.loads(self.path.read_text(encoding="utf-8"))
        return {"qty": "0", "entry_px": None, "stop": None, "entry_ts": None, "realized_usdt": "0",
                "last_bar_ts": None, "day": None, "day_start_sar": None, "peak_sar": None, "trades": []}

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    @property
    def qty(self) -> Decimal:
        return Decimal(self.state["qty"])

    def equity_sar(self, mark: Decimal) -> Decimal:
        upnl = self.qty * (mark - Decimal(self.state["entry_px"])) if self.qty > 0 else Decimal(0)
        return self.cfg.allocation_sar + (Decimal(self.state["realized_usdt"]) + upnl) * self.cfg.usdt_sar

    # ----------------------------------------------------------------- risk
    def _engine(self, now: datetime, mark: Decimal) -> RiskEngine:
        eq = self.equity_sar(mark)
        day = now.date().isoformat()
        if self.state["day"] != day:
            self.state["day"], self.state["day_start_sar"] = day, str(eq)
        peak = max(Decimal(self.state["peak_sar"] or eq), eq)
        self.state["peak_sar"] = str(peak)
        inst = self.cfg.instrument
        pos = (Position(inst, self.qty, Decimal(self.state["entry_px"]), mark),) if self.qty > 0 else ()
        snap = AccountSnapshot(self.cfg.account_id, Environment.PAPER, "SAR", eq, eq, pos, now, "runner")
        prev = self.risk_state.accounts.get(self.cfg.account_id)
        self.risk_state.accounts[self.cfg.account_id] = AccountState(
            Decimal(self.state["day_start_sar"]), peak, eq, snap, now, now, True, now,
            working=prev.working if prev else {})
        return RiskEngine(self.risk_cfg, self.risk_state, self.calendar)

    def flatten(self, reason: str = "manual flatten") -> str:
        """Sell the runner's own position now (if any)."""
        if self.qty <= 0:
            return "flat already"
        return self.tick(force_exit=reason)

    # ------------------------------------------------------------------ tick
    def tick(self, force_exit: str | None = None) -> str:
        now = self.clock()
        inst, step = self.cfg.instrument, STEP[self.cfg.interval]
        self.bn.heartbeat()
        bars = self.bn.get_bars(inst, self.cfg.interval, now - step * (self.strategy.warmup + 300), now)
        bars = [b for b in bars if b.ts + step <= now]  # closed bars only
        q = self.bn.get_quote(inst)
        engine = self._engine(now, q.bid)
        gw = ExecutionGateway(engine, {self.cfg.account_id: self.bn}, self.notifier, lambda k, p: None)
        new_bar = bool(bars) and bars[-1].ts.isoformat() != self.state["last_bar_ts"]
        if new_bar:
            self.state["last_bar_ts"] = bars[-1].ts.isoformat()
        f = self.bn.symbol_filters(inst.symbol)
        result = "hold"

        if self.qty > 0:
            stop = Decimal(self.state["stop"])
            reason = force_exit
            if reason:
                pass
            elif q.bid <= stop:
                reason = f"stop {stop} hit (bid {q.bid})"
            elif new_bar:
                sig = self.strategy.signal(bars, True)
                if sig.action == Action.EXIT:
                    reason = sig.reason
            if reason:
                sell_qty = _down(self.qty, f.step_size)
                o = OrderRequest("tb-" + uuid.uuid4().hex[:20], self.cfg.account_id, Environment.PAPER, inst, Side.SELL,
                                 Intent.REDUCE, sell_qty, OrderType.MARKET, strategy_id=self.strategy.name,
                                 strategy_version=self.strategy.version)
                r = gw.submit(o, q, now)
                if r.event and r.event.status == OrderStatus.FILLED:
                    px = r.event.avg_fill_price
                    pnl = (px - Decimal(self.state["entry_px"])) * r.event.filled_qty
                    self.state["realized_usdt"] = str(Decimal(self.state["realized_usdt"]) + pnl)
                    self.state["trades"].append({"entry_ts": self.state["entry_ts"], "entry_px": self.state["entry_px"],
                                                 "exit_ts": now.isoformat(), "exit_px": str(px),
                                                 "qty": str(r.event.filled_qty), "pnl_usdt_before_fees": str(pnl),
                                                 "reason": reason})
                    self.state.update(qty="0", entry_px=None, stop=None, entry_ts=None)
                    result = f"SOLD {r.event.filled_qty} @ {px} ({reason}), pnl {pnl:+.4f} USDT before fees"
                else:
                    result = f"SELL failed: {r.decision.reasons or (r.event.message if r.event else 'no event')}"
        elif new_bar:
            sig = self.strategy.signal(bars, False)
            if sig.action == Action.ENTER_LONG:
                px = q.ask
                alloc_usdt = self.cfg.allocation_sar / self.cfg.usdt_sar
                risk_usdt = alloc_usdt * self.cfg.risk_per_trade_pct
                qty = min(risk_usdt / (px - sig.stop), alloc_usdt * self.cfg.max_position_pct / px)
                qty = _down(qty * Decimal("0.98"), f.step_size)  # margin under the caps for price moves
                stop = _down(sig.stop, f.tick_size)
                if qty * px < f.min_notional or qty < f.min_qty:
                    result = f"entry signal skipped: size {qty} below exchange minimum"
                else:
                    o = OrderRequest("tb-" + uuid.uuid4().hex[:20], self.cfg.account_id, Environment.PAPER, inst,
                                     Side.BUY, Intent.OPEN, qty, OrderType.MARKET, protective_stop=stop,
                                     strategy_id=self.strategy.name, strategy_version=self.strategy.version)
                    r = gw.submit(o, q, now)
                    if r.event and r.event.status == OrderStatus.FILLED:
                        self.state.update(qty=str(r.event.filled_qty), entry_px=str(r.event.avg_fill_price),
                                          stop=str(stop), entry_ts=now.isoformat())
                        result = f"BOUGHT {r.event.filled_qty} @ {r.event.avg_fill_price}, stop {stop} ({sig.reason})"
                    else:
                        result = f"BUY not done: {r.decision.reasons or (r.event.message if r.event else 'no event')}"
        if engine.state.kill_switch:
            self.state["kill_switch"] = engine.state.kill_reason
            result += f" | KILL SWITCH: {engine.state.kill_reason} (new entries blocked; exits still allowed)"
        self._save()
        pos = f"in position {self.qty} @ {self.state['entry_px']} stop {self.state['stop']}" if self.qty > 0 else "flat"
        line = (f"{now:%Y-%m-%d %H:%M:%S}Z bid {q.bid} | {pos} | equity {self.equity_sar(q.bid):.2f} SAR | "
                f"{'new bar' if new_bar else 'same bar'} | {result}")
        self.log(line)
        return result
