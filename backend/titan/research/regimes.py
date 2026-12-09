"""Market regime labels and pair cointegration (stdlib only, like the rest of
titan.research on main).

`rule_regime` is causal: the label at bar t uses bars <= t only.
`engle_granger` runs OLS y = a + b x, then an ADF test (no constant, `lags`
lagged differences) on the residuals, compared with MacKinnon (2010)
critical values for a two-variable cointegrating regression with constant.
It reports which levels the statistic passes, not an invented p-value.
In-sample evidence only: re-test out of sample before use.

A Markov-switching volatility model was in draft PR #4 but needs statsmodels;
it is left out until the project decides to take that dependency.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from statistics import median

from titan.research.quant import atr, ema

# MacKinnon (2010), Table 2, N=2 variables, constant, asymptotic + finite-sample terms
_MACKINNON_N2_C = {"1%": (-3.89644, -10.9519, -22.527), "5%": (-3.33613, -6.1101, -6.823),
                   "10%": (-3.04445, -4.2412, -2.720)}


def rule_regime(h: list[float], l: list[float], c: list[float], *, trend_n: int = 50, slope_n: int = 10,
                atr_n: int = 14, vol_lookback: int = 252, trend_thresh: float = 0.5,
                high_vol_ratio: float = 1.5) -> list[str | None]:
    """'high_vol' when ATR/close is >= high_vol_ratio x its trailing median
    (a percentile rank alone would label a fixed share of any sample high-vol);
    otherwise 'trend_up'/'trend_down' when the EMA moved more than trend_thresh
    ATRs over slope_n bars; otherwise 'range'. None during warm-up."""
    e, a = ema(c, trend_n), atr(h, l, c, atr_n)
    natr = [None if a[i] is None else a[i] / c[i] for i in range(len(c))]
    out: list[str | None] = []
    for i in range(len(c)):
        if i < slope_n or e[i] is None or e[i - slope_n] is None or a[i] is None or a[i] == 0:
            out.append(None)
            continue
        hist = [v for v in natr[max(0, i - vol_lookback + 1):i + 1] if v is not None]
        if len(hist) >= min(vol_lookback, 60) and natr[i] >= high_vol_ratio * median(hist):
            out.append("high_vol")
            continue
        slope = (e[i] - e[i - slope_n]) / a[i]
        out.append("trend_up" if slope > trend_thresh else "trend_down" if slope < -trend_thresh else "range")
    return out


def _ols(X: list[list[float]], y: list[float]) -> tuple[list[float], list[float]]:
    """Coefficients and their standard errors by normal equations (small k)."""
    k, n = len(X[0]), len(y)
    xtx = [[sum(r[i] * r[j] for r in X) for j in range(k)] for i in range(k)]
    xty = [sum(r[i] * yv for r, yv in zip(X, y)) for i in range(k)]
    inv = _invert(xtx)
    beta = [sum(inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    resid = [yv - sum(b * xv for b, xv in zip(beta, r)) for r, yv in zip(X, y)]
    s2 = sum(e * e for e in resid) / (n - k)
    return beta, [math.sqrt(s2 * inv[i][i]) for i in range(k)]


def _invert(m: list[list[float]]) -> list[list[float]]:
    n = len(m)
    a = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-14:
            raise ValueError("singular matrix")
        a[col], a[piv] = a[piv], a[col]
        p = a[col][col]
        a[col] = [v / p for v in a[col]]
        for r in range(n):
            if r != col:
                f = a[r][col]
                a[r] = [rv - f * cv for rv, cv in zip(a[r], a[col])]
    return [row[n:] for row in a]


def adf_stat(e: list[float], lags: int = 1) -> float:
    """t-statistic of gamma in  de_t = gamma e_{t-1} + sum_i d_i de_{t-i}  (no constant)."""
    d = [e[t] - e[t - 1] for t in range(1, len(e))]
    X, y = [], []
    for t in range(lags, len(d)):
        X.append([e[t]] + [d[t - i] for i in range(1, lags + 1)])  # e[t] is e_{t-1} for d[t]
        y.append(d[t])
    beta, se = _ols(X, y)
    return beta[0] / se[0]


@dataclass(frozen=True)
class CointegrationResult:
    adf_stat: float
    critical_values: dict
    passes: dict              # {"1%": bool, "5%": bool, "10%": bool}
    hedge_ratio: float
    intercept: float
    half_life: float | None   # bars, from AR(1) on the residual spread
    n: int


def engle_granger(y: list[float], x: list[float], lags: int = 1) -> CointegrationResult:
    if len(y) != len(x) or len(y) < 50:
        raise ValueError("need equal-length series with at least 50 points")
    n = len(y)
    (a, b), _ = _ols([[1.0, xv] for xv in x], y)
    spread = [yv - a - b * xv for xv, yv in zip(x, y)]
    stat = adf_stat(spread, lags)
    crit = {k: c0 + c1 / n + c2 / n ** 2 for k, (c0, c1, c2) in _MACKINNON_N2_C.items()}
    m = sum(spread) / n
    (k,), _ = _ols([[s - m] for s in spread[:-1]], [spread[t + 1] - spread[t] for t in range(n - 1)])
    hl = -math.log(2) / k if k < 0 else None
    return CointegrationResult(stat, crit, {lv: stat < cv for lv, cv in crit.items()}, b, a, hl, n)
