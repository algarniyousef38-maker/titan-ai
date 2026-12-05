"""Event-free vectorised backtester with explicit cost model.

Bias controls:
- Signals are computed from data up to the close of bar t and executed at
  the OPEN of bar t+1 (no same-bar fills).
- Fills pay half-spread + slippage on top of the open, plus fee bps and a
  fixed per-order cost converted to return terms.
- No position sizing above 1x gross unless leverage is explicitly given.
- Results always report the cost model and a buy-and-hold benchmark.
Every backtest is research output, not evidence of a validated strategy.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Callable, Iterator

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class CostModel:
    fee_bps: float = 10.0            # per side, on traded notional
    half_spread_bps: float = 5.0
    slippage_bps: float = 5.0
    fixed_cost_per_order: float = 0.0  # in account currency
    monthly_fixed_cost: float = 0.0    # data subscriptions etc.

    @property
    def variable_bps(self) -> float:
        return self.fee_bps + self.half_spread_bps + self.slippage_bps


@dataclass
class BacktestResult:
    equity: pd.Series
    positions: pd.Series
    trades: pd.DataFrame
    metrics: dict
    benchmark_metrics: dict
    cost_model: dict
    notes: list[str] = field(default_factory=list)


def _metrics(equity: pd.Series, periods_per_year: int) -> dict:
    rets = equity.pct_change().dropna()
    n = len(rets)
    if n == 0 or equity.iloc[0] <= 0:
        return {"periods": n}
    total = float(equity.iloc[-1] / equity.iloc[0] - 1)
    years = n / periods_per_year
    cagr = float((equity.iloc[-1] / equity.iloc[0]) ** (1 / years) - 1) if years > 0 and equity.iloc[-1] > 0 else float("nan")
    sd = float(rets.std(ddof=1)) if n > 1 else float("nan")
    sharpe = float(rets.mean() / sd * np.sqrt(periods_per_year)) if sd and sd > 0 else float("nan")
    t_stat = float(rets.mean() / (sd / np.sqrt(n))) if sd and sd > 0 else float("nan")
    peak = equity.cummax()
    dd = float((equity / peak - 1).min())
    return {"periods": n, "total_return": total, "cagr": cagr, "ann_vol": sd * np.sqrt(periods_per_year) if sd == sd else float("nan"),
            "sharpe": sharpe, "mean_return_t_stat": t_stat, "max_drawdown": dd}


def run_backtest(bars: pd.DataFrame, signal_fn: Callable[[pd.DataFrame], pd.Series], *,
                 initial_capital: float, costs: CostModel = CostModel(), periods_per_year: int = 252,
                 max_gross: float = 1.0, allow_short: bool = False) -> BacktestResult:
    """bars: DataFrame indexed by timestamp with open/high/low/close/volume.
    signal_fn: returns target exposure in [-max_gross, max_gross] per bar, using
    only information available at that bar's close."""
    for col in ("open", "high", "low", "close"):
        if col not in bars:
            raise ValueError(f"bars missing '{col}'")
    if not bars.index.is_monotonic_increasing or bars.index.has_duplicates:
        raise ValueError("bars index must be strictly increasing")
    target = signal_fn(bars).reindex(bars.index).astype(float).fillna(0.0)
    lo = -max_gross if allow_short else 0.0
    target = target.clip(lo, max_gross)
    # Execute at next bar's open.
    pos = target.shift(1).fillna(0.0)
    op, cl = bars["open"].astype(float), bars["close"].astype(float)
    prev_cl = cl.shift(1)
    # Return of holding `pos` from previous close to this close, split at the open
    # where the position changes: overnight part uses previous position.
    prev_pos = pos.shift(1).fillna(0.0)
    gap_ret = (op / prev_cl - 1).fillna(0.0)
    intraday_ret = cl / op - 1
    turnover = (pos - prev_pos).abs()
    cost_ret = turnover * costs.variable_bps / 1e4
    equity = [initial_capital]
    n_orders = (turnover > 1e-12).astype(int)
    for i in range(1, len(bars)):
        # close(t-1) -> open(t) on the old position; trade and pay costs at the open;
        # open(t) -> close(t) on the new position.
        at_open = equity[-1] * (1 + prev_pos.iloc[i] * gap_ret.iloc[i])
        at_open = at_open * (1 - cost_ret.iloc[i]) - n_orders.iloc[i] * costs.fixed_cost_per_order
        e = at_open * (1 + pos.iloc[i] * intraday_ret.iloc[i])
        equity.append(e)
    eq = pd.Series(equity, index=bars.index)
    if costs.monthly_fixed_cost:
        months = eq.index.to_period("M") if isinstance(eq.index, pd.DatetimeIndex) else None
        if months is not None:
            first_of_month = ~months.duplicated()
            charge = pd.Series(np.where(first_of_month, costs.monthly_fixed_cost, 0.0), index=eq.index).cumsum()
            eq = eq - charge
    changes = turnover[turnover > 1e-12]
    trades = pd.DataFrame({"ts": changes.index, "from": prev_pos[changes.index].values,
                           "to": pos[changes.index].values, "exec_open": op[changes.index].values})
    bh = initial_capital * cl / cl.iloc[0]
    notes = ["signals at close t, fills at open t+1", f"variable cost {costs.variable_bps} bps per unit turnover"]
    m = _metrics(eq, periods_per_year)
    m.update({"orders": int(n_orders.sum()), "turnover": float(turnover.sum()),
              "exposure": float((pos.abs() > 0).mean()),
              "costs_paid_est": float((cost_ret * eq.shift(1).fillna(initial_capital)).sum()
                                      + n_orders.sum() * costs.fixed_cost_per_order)})
    return BacktestResult(eq, pos, trades, m, _metrics(bh, periods_per_year), asdict(costs), notes)


@dataclass(frozen=True)
class Split:
    train: slice
    test: slice


def walk_forward_splits(n: int, train: int, test: int, *, embargo: int = 0, expanding: bool = False) -> Iterator[Split]:
    """Yields index slices. `embargo` bars are skipped between train and test
    to stop leakage through overlapping labels/indicator windows."""
    if min(n, train, test) <= 0 or embargo < 0:
        raise ValueError("invalid split sizes")
    start = 0
    while True:
        tr_end = start + train
        te_start = tr_end + embargo
        te_end = te_start + test
        if te_end > n:
            return
        yield Split(slice(0 if expanding else start, tr_end), slice(te_start, te_end))
        start += test
