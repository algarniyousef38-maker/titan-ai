"""Model tests on seeded synthetic series generated inside the test (not market data)."""
import numpy as np
import pandas as pd
import pytest

from titan.research.regimes import engle_granger, markov_vol_regimes, rule_regime
from titan.research.volatility import fit_garch11


def simulate_garch(n, omega, alpha, beta, seed=7):
    rng = np.random.default_rng(seed)
    v = omega / (1 - alpha - beta)
    r = np.empty(n)
    e_prev = 0.0
    for t in range(n):
        v = omega + alpha * e_prev ** 2 + beta * v
        e_prev = np.sqrt(v) * rng.standard_normal()
        r[t] = e_prev
    return r


def test_garch_recovers_parameters():
    r = simulate_garch(4000, 2e-6, 0.08, 0.90)
    f = fit_garch11(r)
    assert f.alpha == pytest.approx(0.08, abs=0.04)
    assert f.beta == pytest.approx(0.90, abs=0.05)
    assert f.persistence < 1
    fc = f.forecast_var(500)
    assert fc[-1] == pytest.approx(f.long_run_var, rel=0.05)


def test_garch_needs_enough_data():
    with pytest.raises(ValueError):
        fit_garch11(np.zeros(50))


def ohlc_from_close(c, seed=5):
    c = pd.Series(c, dtype=float)
    w = np.random.default_rng(seed).uniform(0.003, 0.008, len(c))  # varying bar ranges
    return pd.DataFrame({"open": c.shift(1).fillna(c.iloc[0]), "high": c * (1 + w), "low": c * (1 - w), "close": c})


def test_rule_regime_trend_and_causality():
    up = ohlc_from_close(np.linspace(100, 200, 300))
    lab = rule_regime(up, vol_lookback=100)
    assert lab["regime"].iloc[-1] == "trend_up"
    part = rule_regime(up.iloc[:200], vol_lookback=100)
    assert lab["regime"].iloc[:200].equals(part["regime"])
    # a volatility shock is flagged
    shock = up.copy()
    shock.loc[280:, "high"] *= 1.04; shock.loc[280:, "low"] *= 0.96
    assert rule_regime(shock, vol_lookback=100)["regime"].iloc[-1] == "high_vol"


def test_markov_identifies_high_vol_blocks():
    rng = np.random.default_rng(3)
    blocks = [rng.normal(0, 0.005, 200), rng.normal(0, 0.03, 200), rng.normal(0, 0.005, 200)]
    r = pd.Series(np.concatenate(blocks))
    m = markov_vol_regimes(r)
    assert m.sigmas[1] > 3 * m.sigmas[0]
    assert m.filtered_high_vol_prob.iloc[250:400].mean() > 0.8
    assert m.filtered_high_vol_prob.iloc[450:600].mean() < 0.2


def test_engle_granger():
    rng = np.random.default_rng(11)
    x = pd.Series(rng.normal(0, 1, 1000).cumsum() + 100)
    y = 2 * x + 5 + pd.Series(rng.normal(0, 1, 1000))
    res = engle_granger(y, x)
    assert res.pvalue < 0.01 and res.hedge_ratio == pytest.approx(2.0, abs=0.05)
    assert res.half_life is not None and res.half_life < 5
    z = pd.Series(rng.normal(0, 1, 1000).cumsum())
    assert engle_granger(z, x).pvalue > 0.05
