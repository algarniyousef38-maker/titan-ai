"""Regime and cointegration tests on seeded synthetic series generated in the test (not market data)."""
import random

import pytest

from titan.research.regimes import adf_stat, engle_granger, rule_regime


def bars_from_close(c, seed=5):
    rng = random.Random(seed)
    w = [rng.uniform(0.003, 0.008) for _ in c]
    return [v * (1 + k) for v, k in zip(c, w)], [v * (1 - k) for v, k in zip(c, w)], list(c)


def test_rule_regime_trend_causality_and_vol_shock():
    c = [100 + i * (100 / 299) for i in range(300)]
    h, l, cl = bars_from_close(c)
    lab = rule_regime(h, l, cl, vol_lookback=100)
    assert lab[-1] == "trend_up" and lab[0] is None
    part = rule_regime(h[:200], l[:200], cl[:200], vol_lookback=100)
    assert lab[:200] == part
    h2 = [v * (1.04 if i >= 280 else 1) for i, v in enumerate(h)]
    l2 = [v * (0.96 if i >= 280 else 1) for i, v in enumerate(l)]
    assert rule_regime(h2, l2, cl, vol_lookback=100)[-1] == "high_vol"


def test_adf_separates_stationary_from_random_walk():
    rng = random.Random(1)
    ar, rw = [0.0], [0.0]
    for _ in range(1000):
        ar.append(0.5 * ar[-1] + rng.gauss(0, 1))
        rw.append(rw[-1] + rng.gauss(0, 1))
    assert adf_stat(ar) < -10
    assert adf_stat(rw) > -2.5


def test_engle_granger():
    rng = random.Random(11)
    x = [100.0]
    for _ in range(999):
        x.append(x[-1] + rng.gauss(0, 1))
    y = [2 * v + 5 + rng.gauss(0, 1) for v in x]
    res = engle_granger(y, x)
    assert res.passes["1%"] and res.hedge_ratio == pytest.approx(2.0, abs=0.05)
    assert res.half_life is not None and res.half_life < 5
    assert res.critical_values["5%"] == pytest.approx(-3.336, abs=0.01)
    z = [0.0]
    for _ in range(999):
        z.append(z[-1] + rng.gauss(0, 1))
    assert not engle_granger(z, x).passes["5%"]
