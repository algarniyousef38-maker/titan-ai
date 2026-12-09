"""GARCH tests on seeded synthetic series generated inside the test (not market data). From PR #4."""
import math
import random

import pytest

from titan.research.volatility import fit_garch11


def simulate_garch(n, omega, alpha, beta, seed=7):
    rng = random.Random(seed)
    v = omega / (1 - alpha - beta)
    out, e_prev = [], 0.0
    for _ in range(n):
        v = omega + alpha * e_prev ** 2 + beta * v
        e_prev = math.sqrt(v) * rng.gauss(0, 1)
        out.append(e_prev)
    return out


def test_garch_recovers_parameters():
    f = fit_garch11(simulate_garch(4000, 2e-6, 0.08, 0.90))
    assert f.alpha == pytest.approx(0.08, abs=0.04)
    assert f.beta == pytest.approx(0.90, abs=0.05)
    assert f.persistence < 1
    assert f.forecast_var(500)[-1] == pytest.approx(f.long_run_var, rel=0.05)


def test_garch_needs_enough_data():
    with pytest.raises(ValueError):
        fit_garch11([0.0] * 50)
