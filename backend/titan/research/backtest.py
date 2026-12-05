"""Bar-by-bar backtester for long-only spot strategies.

Honest by construction:
- Signals use closed bars only; entries/exits fill at the NEXT bar's open.
- Buys pay open * (1 + slippage), sells receive price * (1 - slippage); a fee
  is charged on both sides.
- Stops trigger intrabar when low <= stop and fill at min(open, stop) minus
  slippage (a gap below the stop fills at the open, not at the stop).
- Size = min(risk budget / (entry - stop), max position value / entry).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Sequence

from titan.adapters.base import Bar
from titan.research.strategy import Action

BPS = Decimal("10000")


@dataclass(frozen=True)
class CostModel:
    fee_bps: Decimal = Decimal("10")        # Binance spot standard taker 0.1%
    slippage_bps: Decimal = Decimal("5")


@dataclass(frozen=True)
class Trade:
    entry_ts: datetime
    entry_px: Decimal
    exit_ts: datetime
    exit_px: Decimal
    qty: Decimal
    pnl: Decimal                 # after fees
    exit_reason: str


@dataclass
class BacktestResult:
    strategy: str
    start: datetime
    end: datetime
    initial: Decimal
    final: Decimal
    trades: list[Trade] = field(default_factory=list)
    equity: list[tuple[datetime, Decimal]] = field(default_factory=list)
    buy_hold_return: Decimal = Decimal(0)
    costs: CostModel = field(default_factory=CostModel)

    @property
    def total_return(self) -> Decimal:
        return self.final / self.initial - 1

    @property
    def max_drawdown(self) -> Decimal:
        peak, mdd = Decimal(0), Decimal(0)
        for _, e in self.equity:
            peak = max(peak, e)
            if peak > 0:
                mdd = max(mdd, (peak - e) / peak)
        return mdd

    @property
    def win_rate(self) -> Decimal:
        return Decimal(sum(1 for t in self.trades if t.pnl > 0)) / len(self.trades) if self.trades else Decimal(0)

    @property
    def profit_factor(self) -> Decimal | None:
        gains = sum((t.pnl for t in self.trades if t.pnl > 0), Decimal(0))
        losses = -sum((t.pnl for t in self.trades if t.pnl < 0), Decimal(0))
        return gains / losses if losses > 0 else None

    def summary(self) -> str:
        pf = self.profit_factor
        return (f"{self.strategy} {self.start:%Y-%m-%d}..{self.end:%Y-%m-%d}: "
                f"return {self.total_return:+.2%} (buy&hold {self.buy_hold_return:+.2%}), "
                f"max drawdown {self.max_drawdown:.2%}, trades {len(self.trades)}, "
                f"win rate {self.win_rate:.0%}, profit factor {'n/a' if pf is None else f'{pf:.2f}'}, "
                f"costs fee {self.costs.fee_bps} bps + slippage {self.costs.slippage_bps} bps per side")


def run_backtest(bars: Sequence[Bar], strategy, initial_cash: Decimal = Decimal("1000"),
                 risk_per_trade_pct: Decimal = Decimal("0.01"), max_position_pct: Decimal = Decimal("1"),
                 costs: CostModel = CostModel()) -> BacktestResult:
    if len(bars) < 2:
        raise ValueError("need at least 2 bars")
    fee, slip = costs.fee_bps / BPS, costs.slippage_bps / BPS
    cash, qty, stop = initial_cash, Decimal(0), None
    entry_ts = entry_px = None
    entry_cost = Decimal(0)
    pending = None  # ("enter", stop) or ("exit", reason), filled at next bar open
    res = BacktestResult(strategy.version, bars[0].ts, bars[-1].ts, initial_cash, initial_cash, costs=costs)

    def close_position(ts, px, reason):
        nonlocal cash, qty, stop, entry_ts, entry_px, entry_cost
        proceeds = qty * px
        cash += proceeds - proceeds * fee
        res.trades.append(Trade(entry_ts, entry_px, ts, px, qty, proceeds * (1 - fee) - entry_cost, reason))
        qty, stop, entry_ts, entry_px, entry_cost = Decimal(0), None, None, None, Decimal(0)

    for i, b in enumerate(bars):
        # 1) fill orders decided on the previous close, at this bar's open
        if pending is not None:
            kind, arg = pending
            pending = None
            if kind == "enter" and qty == 0:
                px = b.open * (1 + slip)
                st = arg
                if st < px:
                    risk_cash = cash * risk_per_trade_pct
                    q = min(risk_cash / (px - st), cash * max_position_pct / (px * (1 + fee)))
                    if q > 0:
                        cost = q * px
                        cash -= cost + cost * fee
                        qty, stop, entry_ts, entry_px, entry_cost = q, st, b.ts, px, cost * (1 + fee)
            elif kind == "exit" and qty > 0:
                close_position(b.ts, b.open * (1 - slip), arg)
        # 2) protective stop, intrabar
        if qty > 0 and stop is not None and b.low <= stop:
            close_position(b.ts, min(b.open, stop) * (1 - slip), "stop")
        # 3) decide on this bar's close
        sig = strategy.signal(bars[: i + 1], qty > 0)
        if i < len(bars) - 1:
            if sig.action == Action.ENTER_LONG and qty == 0:
                pending = ("enter", sig.stop)
            elif sig.action == Action.EXIT and qty > 0:
                pending = ("exit", sig.reason or "signal")
        res.equity.append((b.ts, cash + qty * b.close))
    if qty > 0:
        close_position(bars[-1].ts, bars[-1].close * (1 - slip), "end of data")
        res.equity[-1] = (bars[-1].ts, cash)
    res.final = cash
    res.buy_hold_return = bars[-1].close / bars[0].open - 1
    return res
