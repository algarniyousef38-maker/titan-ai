import numpy as np
import pandas as pd
import pytest

from titan.research.backtest import CostModel, run_backtest, walk_forward_splits

ZERO = CostModel(0, 0, 0)


def frame(opens, closes):
    idx = pd.date_range("2025-01-01", periods=len(opens), freq="D")
    return pd.DataFrame({"open": opens, "high": np.maximum(opens, closes), "low": np.minimum(opens, closes),
                         "close": closes, "volume": 1.0}, index=idx)


def test_always_long_zero_cost_equals_hold_from_next_open():
    df = frame([10, 11, 12, 13, 14.0], [10.5, 11.5, 12.5, 13.5, 15.0])
    r = run_backtest(df, lambda b: pd.Series(1.0, index=b.index), initial_capital=1000, costs=ZERO)
    # enters at open of bar 1 (11), exits marked at last close (15)
    assert r.equity.iloc[-1] == pytest.approx(1000 * 15 / 11)
    assert r.metrics["orders"] == 1


def test_signal_executes_next_bar_not_same_bar():
    df = frame([10, 10, 20, 20.0], [10, 10, 20, 20.0])
    # Signal turns on at bar 2's close, after the jump. A same-bar fill would capture it; we must not.
    sig = lambda b: pd.Series([0, 0, 1, 1.0], index=b.index)
    r = run_backtest(df, sig, initial_capital=100, costs=ZERO)
    assert r.equity.iloc[-1] == pytest.approx(100)


def test_costs_reduce_equity_by_expected_bps():
    df = frame([10.0] * 5, [10.0] * 5)
    sig = lambda b: pd.Series([1, 0, 1, 0, 0.0], index=b.index)
    c = CostModel(fee_bps=10, half_spread_bps=5, slippage_bps=5)
    r = run_backtest(df, sig, initial_capital=1000, costs=c)
    # 4 position changes x 20 bps each on flat prices
    assert r.equity.iloc[-1] == pytest.approx(1000 * (1 - 0.002) ** 4)
    assert r.metrics["orders"] == 4


def test_fixed_costs_and_monthly_charge():
    df = frame([10.0] * 40, [10.0] * 40)
    r = run_backtest(df, lambda b: pd.Series(1.0, index=b.index), initial_capital=1000,
                     costs=CostModel(0, 0, 0, fixed_cost_per_order=1.0, monthly_fixed_cost=5.0))
    # one order (1.0) + two calendar months touched (Jan, Feb) x 5
    assert r.equity.iloc[-1] == pytest.approx(1000 - 1 - 10)


def test_short_disabled_by_default_and_gross_capped():
    df = frame([10.0, 10, 10], [10.0, 10, 10])
    r = run_backtest(df, lambda b: pd.Series([-1, 3, 3.0], index=b.index), initial_capital=100, costs=ZERO)
    assert r.positions.min() >= 0 and r.positions.max() <= 1


def test_rejects_unsorted_index():
    df = frame([1.0, 2], [1.0, 2]).iloc[::-1]
    with pytest.raises(ValueError):
        run_backtest(df, lambda b: pd.Series(0.0, index=b.index), initial_capital=1)


def test_benchmark_and_cost_model_reported():
    df = frame([10, 11.0, 12], [10, 11, 12.0])
    r = run_backtest(df, lambda b: pd.Series(0.0, index=b.index), initial_capital=100)
    assert r.benchmark_metrics["total_return"] == pytest.approx(0.2)
    assert r.cost_model["fee_bps"] == 10.0


def test_walk_forward_splits_with_embargo():
    s = list(walk_forward_splits(20, train=8, test=4, embargo=2))
    assert [(x.train.start, x.train.stop, x.test.start, x.test.stop) for x in s] == [(0, 8, 10, 14), (4, 12, 14, 18)]
    for x in s:
        assert x.train.stop + 2 == x.test.start
    e = list(walk_forward_splits(20, 8, 4, expanding=True))
    assert all(x.train.start == 0 for x in e)
