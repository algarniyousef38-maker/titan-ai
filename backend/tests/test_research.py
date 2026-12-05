from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from titan.adapters.base import Bar
from titan.research.backtest import CostModel, run_backtest
from titan.research.indicators import atr, ema
from titan.research.strategy import Action, EmaCrossAtr, Signal

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)


def bars_from(closes, spread=D("1")):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        c = D(c)
        o = D(prev)
        out.append(Bar(T0 + timedelta(hours=i), o, max(o, c) + spread, min(o, c) - spread, c, D("1"), "test"))
        prev = c
    return out


def test_ema_and_atr_basics():
    e = ema([D(x) for x in (1, 2, 3, 4, 5)], 3)
    assert e[:2] == [None, None] and e[2] == D(2) and e[3] == D(3) and e[4] == D(4)
    a = atr(bars_from([10, 10, 10, 10, 10]), 3)
    assert a[3] == D(2) and a[:3] == [None, None, None]


def test_crossover_signals_on_closed_bars():
    s = EmaCrossAtr(fast=3, slow=6, atr_n=3)
    down = [100 - i for i in range(20)]
    up = down + [81 + 3 * i for i in range(1, 15)]
    actions = [s.signal(bars_from(up[: i + 1]), False).action for i in range(len(up))]
    first = actions.index(Action.ENTER_LONG)
    sig = s.signal(bars_from(up[: first + 1]), False)
    assert sig.stop < D(up[first]) and first > 20
    back_down = up + [up[-1] - 4 * i for i in range(1, 15)]
    acts = [s.signal(bars_from(back_down[: i + 1]), True).action for i in range(len(up), len(back_down))]
    assert Action.EXIT in acts


class Scripted:
    """Enters at bar `at` with a stop, exits at bar `out` (if given)."""
    version = "scripted"

    def __init__(self, at, stop, out=None):
        self.at, self.stop, self.out = at, D(stop), out

    def signal(self, bars, in_position):
        i = len(bars) - 1
        if i == self.at and not in_position:
            return Signal(Action.ENTER_LONG, self.stop)
        if self.out is not None and i == self.out and in_position:
            return Signal(Action.EXIT, reason="scripted")
        return Signal(Action.HOLD)


def test_fills_next_open_with_costs_and_risk_sizing():
    b = bars_from([100, 100, 110, 120, 120], spread=D("0"))
    r = run_backtest(b, Scripted(0, 90, out=3), D("1000"), risk_per_trade_pct=D("0.01"),
                     costs=CostModel(D("10"), D("0")))
    t = r.trades[0]
    assert t.entry_ts == b[1].ts and t.entry_px == D("100")          # next bar open, not signal close
    assert t.qty == D("1")                                            # 10 risk / (100 - 90)
    assert t.exit_ts == b[4].ts and t.exit_px == b[4].open == D("120")
    assert t.pnl == D("120") * D("0.999") - D("100") * D("1.001")
    assert r.final == D("1000") + t.pnl


def test_stop_gap_fills_at_open_not_stop():
    b = bars_from([100, 100, 100, 80, 80], spread=D("0"))  # bar 3 opens 100? no: open = prev close
    b[3] = Bar(b[3].ts, D("85"), D("86"), D("79"), D("80"), D("1"), "test")  # gaps below stop 90
    r = run_backtest(b, Scripted(0, 90), D("1000"), costs=CostModel(D("0"), D("0")))
    assert r.trades[0].exit_reason == "stop" and r.trades[0].exit_px == D("85")
    assert r.max_drawdown > 0


def test_no_lookahead_last_bar_signal_not_filled():
    b = bars_from([100, 101, 102], spread=D("0"))
    r = run_backtest(b, Scripted(2, 90), D("1000"))
    assert r.trades == [] and r.final == D("1000")


def test_strategy_runs_end_to_end_on_trend():
    import math
    closes = [100 + 20 * math.sin(i / 15) + i * 0.2 for i in range(600)]
    r = run_backtest(bars_from([D(str(round(c, 2))) for c in closes]), EmaCrossAtr(fast=5, slow=20, atr_n=10))
    assert len(r.trades) > 3 and "ema_cross_atr" in r.summary()


def test_bad_params():
    with pytest.raises(ValueError):
        EmaCrossAtr(fast=50, slow=20)
