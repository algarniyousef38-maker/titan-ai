"""Synthetic paths with known outcomes for the backtester."""
import pytest

from titan.research.quant import TrendParams, backtest, walk_forward

P = TrendParams(fast=2, slow=3, rsi_len=2, rsi_max=101, atr_len=2, stop_atr=1.0, take_atr=2.0)


def series(closes, hl=0.5):
    o = [closes[0]] + closes[:-1]
    h = [max(a, b) + hl for a, b in zip(o, closes)]
    l = [min(a, b) - hl for a, b in zip(o, closes)]
    return o, h, l, closes


def test_entry_bar_stop_is_checked_and_stop_wins_ambiguity():
    c = [10, 10, 10, 9, 9, 12, 12, 12, 12, 12]
    o, h, l, c = series([float(x) for x in c])
    # the bar after the cross touches far below and far above: ambiguous -> stop assumed
    j = 6
    l[j], h[j] = 1.0, 100.0
    r = backtest(P, o, h, l, c, fee_bps=0, slip_bps=0, risk_frac=1.0)
    assert r.trades >= 1 and r.total_return < 0


def test_open_position_closed_at_end_and_metrics_finite():
    c = [10, 10, 10, 9, 9, 12, 12.5, 13, 13.5, 14]
    o, h, l, c = series([float(x) for x in c], hl=0.01)
    r = backtest(P, o, h, l, c, fee_bps=0, slip_bps=0, risk_frac=1.0)
    assert r.trades >= 1
    for v in r.as_dict().values():
        assert v == v and v not in (float("inf"), float("-inf"))


def test_oos_has_no_fills_before_split():
    c = [10, 10, 10, 9, 9, 12, 12, 12, 12, 12] * 4
    o, h, l, c = series([float(x) for x in c])
    k = 20
    r = backtest(P, o, h, l, c, start=k)
    assert r.bars == len(c) - k
    wf = walk_forward(P, o, h, l, c, split=0.5)
    assert wf["out_of_sample"]["bars"] == len(c) - wf["split_index"]


def test_short_series_safe():
    r = backtest(TrendParams(), [1.0] * 10, [1.0] * 10, [1.0] * 10, [1.0] * 10)
    assert r.trades == 0 and r.sharpe == 0.0
