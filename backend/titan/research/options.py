"""Options pricing and analytics (ported from draft PR #4 to the stdlib; tests kept).

- Black-Scholes-Merton (European, continuous dividend yield q) with Greeks.
- Cox-Ross-Rubinstein binomial tree for American exercise (US equity options
  are American; BSM is a European approximation that ignores early exercise).
- Implied volatility by bracketed root-finding; returns None when the price
  violates no-arbitrage bounds instead of inventing a number.

Units: time in years, rates and vol as decimals (0.05 = 5%).
Greek conventions: theta per calendar day, vega per 1 vol point (0.01),
rho per 1 rate point (0.01).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal



class _Norm:
    """Standard normal via math.erf (stdlib only; ported from PR #4 which used scipy)."""
    @staticmethod
    def cdf(x: float) -> float:
        return 0.5 * math.erfc(-x / math.sqrt(2))

    @staticmethod
    def pdf(x: float) -> float:
        return math.exp(-0.5 * x * x) / math.sqrt(2 * math.pi)


norm = _Norm()


def _bisect(f, lo: float, hi: float, xtol: float = 1e-10, maxiter: int = 200) -> float:
    flo = f(lo)
    for _ in range(maxiter):
        mid = (lo + hi) / 2
        fm = f(mid)
        if (fm > 0) == (flo > 0):
            lo, flo = mid, fm
        else:
            hi = mid
        if hi - lo < xtol:
            break
    return (lo + hi) / 2

Right = Literal["call", "put"]


@dataclass(frozen=True)
class Greeks:
    price: float
    delta: float
    gamma: float
    theta_per_day: float
    vega_per_pt: float
    rho_per_pt: float


def _d1d2(S: float, K: float, T: float, r: float, q: float, vol: float) -> tuple[float, float]:
    sq = vol * math.sqrt(T)
    d1 = (math.log(S / K) + (r - q + 0.5 * vol * vol) * T) / sq
    return d1, d1 - sq


def _validate(S, K, T, vol):
    if S <= 0 or K <= 0:
        raise ValueError("S and K must be positive")
    if T < 0 or vol < 0:
        raise ValueError("T and vol must be non-negative")


def bsm_price(right: Right, S: float, K: float, T: float, r: float, vol: float, q: float = 0.0) -> float:
    _validate(S, K, T, vol)
    if T == 0 or vol == 0:
        fwd = S * math.exp((r - q) * T)
        intrinsic = max(fwd - K, 0.0) if right == "call" else max(K - fwd, 0.0)
        return intrinsic * math.exp(-r * T)
    d1, d2 = _d1d2(S, K, T, r, q, vol)
    if right == "call":
        return S * math.exp(-q * T) * norm.cdf(d1) - K * math.exp(-r * T) * norm.cdf(d2)
    return K * math.exp(-r * T) * norm.cdf(-d2) - S * math.exp(-q * T) * norm.cdf(-d1)


def bsm_greeks(right: Right, S: float, K: float, T: float, r: float, vol: float, q: float = 0.0) -> Greeks:
    _validate(S, K, T, vol)
    if T <= 0 or vol <= 0:
        raise ValueError("Greeks need T > 0 and vol > 0")
    d1, d2 = _d1d2(S, K, T, r, q, vol)
    eq, er, pdf, sT = math.exp(-q * T), math.exp(-r * T), norm.pdf(d1), math.sqrt(T)
    gamma = eq * pdf / (S * vol * sT)
    vega = S * eq * pdf * sT
    if right == "call":
        delta = eq * norm.cdf(d1)
        theta = -S * eq * pdf * vol / (2 * sT) - r * K * er * norm.cdf(d2) + q * S * eq * norm.cdf(d1)
        rho = K * T * er * norm.cdf(d2)
    else:
        delta = -eq * norm.cdf(-d1)
        theta = -S * eq * pdf * vol / (2 * sT) + r * K * er * norm.cdf(-d2) - q * S * eq * norm.cdf(-d1)
        rho = -K * T * er * norm.cdf(-d2)
    return Greeks(bsm_price(right, S, K, T, r, vol, q), delta, gamma, theta / 365.0, vega / 100.0, rho / 100.0)


def binomial_american(right: Right, S: float, K: float, T: float, r: float, vol: float, q: float = 0.0,
                      steps: int = 500) -> float:
    _validate(S, K, T, vol)
    if T == 0 or vol == 0:
        return max(S - K, 0.0) if right == "call" else max(K - S, 0.0)
    dt = T / steps
    u = math.exp(vol * math.sqrt(dt))
    d = 1 / u
    p = (math.exp((r - q) * dt) - d) / (u - d)
    if not 0 < p < 1:
        raise ValueError("binomial probability out of range; increase steps")
    disc = math.exp(-r * dt)
    sign = 1.0 if right == "call" else -1.0
    prices = [S * u ** (steps - j) * d ** j for j in range(steps + 1)]
    vals = [max(sign * (x - K), 0.0) for x in prices]
    pd, qd = disc * p, disc * (1 - p)
    for _ in range(steps - 1, -1, -1):
        prices = [x / u for x in prices[:-1]]
        vals = [max(pd * vals[j] + qd * vals[j + 1], sign * (prices[j] - K)) for j in range(len(prices))]
    return float(vals[0])


def implied_vol(right: Right, price: float, S: float, K: float, T: float, r: float, q: float = 0.0,
                lo: float = 1e-4, hi: float = 5.0) -> float | None:
    """European IV. None if the price is outside no-arbitrage bounds or T<=0."""
    if T <= 0 or price <= 0:
        return None
    df_q, df_r = math.exp(-q * T), math.exp(-r * T)
    lower = max(S * df_q - K * df_r, 0.0) if right == "call" else max(K * df_r - S * df_q, 0.0)
    upper = S * df_q if right == "call" else K * df_r
    if not (lower < price < upper):
        return None
    f = lambda v: bsm_price(right, S, K, T, r, v, q) - price
    if f(lo) > 0 or f(hi) < 0:
        return None
    return _bisect(f, lo, hi)


# ---------------------------------------------------------------- analytics
def iv_rank(current_iv: float, history) -> float | None:
    h = [float(x) for x in history if x == x]
    if len(h) < 2 or max(h) == min(h):
        return None
    return (current_iv - min(h)) / (max(h) - min(h)) * 100


def iv_percentile(current_iv: float, history) -> float | None:
    h = [float(x) for x in history if x == x]
    if not h:
        return None
    return sum(1 for x in h if x < current_iv) / len(h) * 100


@dataclass(frozen=True)
class LongOptionAssessment:
    right: Right
    premium_per_share: float
    multiplier: int
    contracts: int
    fees_total: float           # open + close commissions, account currency
    max_loss: float             # premium * multiplier * contracts + fees
    breakeven_at_expiry: float
    prob_profit_at_expiry: float
    expected_value: float       # under the supplied drift and vol, minus premium and fees
    spread_pct_of_mid: float
    assumptions: dict


def assess_long_option(right: Right, bid: float, ask: float, S: float, K: float, T: float, *, vol: float,
                       drift: float = 0.0, r: float = 0.0, multiplier: int = 100, contracts: int = 1,
                       fee_per_contract: float = 0.65, min_fee_per_order: float = 1.0) -> LongOptionAssessment:
    """Buyer's view at expiry, assuming a lognormal terminal price with the given
    real-world `drift` and `vol`. Pays the ask. These are model outputs, not forecasts:
    the result is only as good as the vol/drift inputs, and fee defaults must be
    checked against the broker's current schedule."""
    if not (0 < bid <= ask):
        raise ValueError("need 0 < bid <= ask")
    prem = ask
    fee_one_side = max(fee_per_contract * contracts, min_fee_per_order)
    fees = 2 * fee_one_side
    cost = prem * multiplier * contracts
    be = K + prem if right == "call" else K - prem
    # P(S_T beyond breakeven) under lognormal with drift
    m = math.log(S) + (drift - 0.5 * vol * vol) * T
    s = vol * math.sqrt(T)
    if be <= 0:
        pop = 1.0 if right == "put" else 0.0
    else:
        z = (math.log(be) - m) / s
        pop = 1 - norm.cdf(z) if right == "call" else norm.cdf(z)
    # E[payoff] under the same distribution (Black formula with forward S*e^{drift T}, undiscounted)
    fwd = S * math.exp(drift * T)
    d1 = (math.log(fwd / K) + 0.5 * vol * vol * T) / s
    d2 = d1 - s
    payoff = fwd * norm.cdf(d1) - K * norm.cdf(d2) if right == "call" else K * norm.cdf(-d2) - fwd * norm.cdf(-d1)
    ev = (payoff * math.exp(-r * T) - prem) * multiplier * contracts - fees
    mid = (bid + ask) / 2
    return LongOptionAssessment(right, prem, multiplier, contracts, fees, cost + fees, be, float(pop), float(ev),
                                float((ask - bid) / mid * 100), {"vol": vol, "drift": drift, "r": r, "T": T,
                                                                 "fill": "ask", "fees_round_trip": fees})
