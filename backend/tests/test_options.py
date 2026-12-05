"""Options maths checked against textbook values and identities."""
import math

import numpy as np
import pytest

from titan.research import options as op


def test_bsm_reference_values():
    # Widely published values for S=K=100, T=1, r=5%, vol=20%, q=0
    assert op.bsm_price("call", 100, 100, 1, 0.05, 0.2) == pytest.approx(10.4506, abs=1e-4)
    assert op.bsm_price("put", 100, 100, 1, 0.05, 0.2) == pytest.approx(5.5735, abs=1e-4)


def test_hull_example():
    # Hull, Options Futures and Other Derivatives: S=49, K=50, r=5%, vol=20%, T=20 weeks
    g = op.bsm_greeks("call", 49, 50, 0.3846, 0.05, 0.2)
    assert g.price == pytest.approx(2.40, abs=0.01)
    assert g.delta == pytest.approx(0.522, abs=0.001)


@pytest.mark.parametrize("q", [0.0, 0.03])
def test_put_call_parity(q):
    S, K, T, r, v = 120, 110, 0.7, 0.04, 0.35
    c, p = op.bsm_price("call", S, K, T, r, v, q), op.bsm_price("put", S, K, T, r, v, q)
    assert c - p == pytest.approx(S * math.exp(-q * T) - K * math.exp(-r * T), abs=1e-10)


@pytest.mark.parametrize("right", ["call", "put"])
def test_greeks_match_finite_differences(right):
    S, K, T, r, v, q = 100, 95, 0.5, 0.03, 0.25, 0.01
    g = op.bsm_greeks(right, S, K, T, r, v, q)
    f = lambda **kw: op.bsm_price(right, kw.get("S", S), K, kw.get("T", T), kw.get("r", r), kw.get("v", v), q)
    h = 1e-4
    assert g.delta == pytest.approx((f(S=S + h) - f(S=S - h)) / (2 * h), rel=1e-5)
    assert g.gamma == pytest.approx((f(S=S + h) - 2 * f() + f(S=S - h)) / h ** 2, rel=1e-3)
    assert g.vega_per_pt == pytest.approx((f(v=v + h) - f(v=v - h)) / (2 * h) / 100, rel=1e-5)
    assert g.rho_per_pt == pytest.approx((f(r=r + h) - f(r=r - h)) / (2 * h) / 100, rel=1e-5)
    assert g.theta_per_day == pytest.approx(-(f(T=T + h) - f(T=T - h)) / (2 * h) / 365, rel=1e-4)


def test_implied_vol_roundtrip_and_bounds():
    px = op.bsm_price("put", 100, 105, 0.25, 0.02, 0.31)
    assert op.implied_vol("put", px, 100, 105, 0.25, 0.02) == pytest.approx(0.31, abs=1e-7)
    # below intrinsic -> no IV rather than a made-up one
    assert op.implied_vol("call", 0.5, 110, 100, 0.25, 0.0) is None
    assert op.implied_vol("call", 1.0, 100, 100, 0.0, 0.0) is None


def test_binomial_american():
    S, K, T, r, v = 100, 100, 1, 0.05, 0.2
    eu_c = op.bsm_price("call", S, K, T, r, v)
    assert op.binomial_american("call", S, K, T, r, v, steps=1000) == pytest.approx(eu_c, abs=0.01)
    am_p = op.binomial_american("put", S, K, T, r, v, steps=1000)
    assert am_p > op.bsm_price("put", S, K, T, r, v)          # early-exercise premium
    assert am_p == pytest.approx(6.09, abs=0.02)             # standard CRR reference value


def test_iv_rank_and_percentile():
    h = np.array([0.2, 0.3, 0.4, 0.5, 0.6])
    assert op.iv_rank(0.4, h) == pytest.approx(50.0)
    assert op.iv_percentile(0.4, h) == pytest.approx(40.0)
    assert op.iv_rank(0.4, np.array([0.3, 0.3])) is None


def test_assess_long_option_costs_and_ev_consistency():
    S, K, T, v = 100, 110, 30 / 365, 0.3
    fair = op.bsm_price("call", S, K, T, 0.0, v)
    a = op.assess_long_option("call", fair - 0.01, fair + 0.01, S, K, T, vol=v, drift=0.0)
    assert a.max_loss == pytest.approx((fair + 0.01) * 100 + 2.0)
    assert a.breakeven_at_expiry == pytest.approx(K + fair + 0.01)
    # zero drift, r=0, vol = pricing vol: EV is just minus half-spread and fees
    assert a.expected_value == pytest.approx(-0.01 * 100 - 2.0, abs=1e-6)
    assert 0 < a.prob_profit_at_expiry < 0.5


def test_options_bucket_reality_check():
    """Documents the 100 SAR bucket: ~26.67 USD buys at most ~0.24/share after fees on one contract."""
    usd = 100 / 3.75
    max_premium = (usd - 2.0) / 100
    assert max_premium == pytest.approx(0.2467, abs=1e-4)
