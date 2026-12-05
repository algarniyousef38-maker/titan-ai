"""Market regime detection and pair relationships.

`rule_regime` is transparent and causal: every label at t uses data <= t.
`markov_vol_regimes` fits a 2-state Markov-switching variance model; use its
FILTERED probabilities for anything tradable. Smoothed probabilities use
future data and are for after-the-fact research only.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from titan.research.indicators import atr, ema


def rule_regime(df: pd.DataFrame, trend_n: int = 50, slope_n: int = 10, atr_n: int = 14,
                vol_lookback: int = 252, trend_thresh: float = 0.5, high_vol_ratio: float = 1.5) -> pd.DataFrame:
    """Labels each bar: 'high_vol' if normalized ATR is at least `high_vol_ratio`
    times its trailing median (a relative-only rank would label a fixed share of
    every sample as high-vol), else 'trend_up' / 'trend_down' if the EMA slope over
    `slope_n` bars exceeds `trend_thresh` ATRs, else 'range'."""
    e = ema(df["close"], trend_n)
    a = atr(df, atr_n)
    slope_atr = (e - e.shift(slope_n)) / a
    natr = a / df["close"]
    mp = min(vol_lookback, 60)
    vol_rank = natr.rolling(vol_lookback, min_periods=mp).rank(pct=True)
    vol_ratio = natr / natr.rolling(vol_lookback, min_periods=mp).median()
    label = pd.Series("range", index=df.index, dtype=object)
    label[slope_atr > trend_thresh] = "trend_up"
    label[slope_atr < -trend_thresh] = "trend_down"
    label[vol_ratio >= high_vol_ratio] = "high_vol"
    label[slope_atr.isna()] = None
    return pd.DataFrame({"regime": label, "slope_atr": slope_atr, "natr_rank": vol_rank, "natr_ratio": vol_ratio})


@dataclass
class MarkovVolResult:
    filtered_high_vol_prob: pd.Series
    smoothed_high_vol_prob: pd.Series   # uses future data: research only
    sigmas: tuple[float, float]         # (low, high)
    expected_durations: tuple[float, float]


def markov_vol_regimes(returns: pd.Series) -> MarkovVolResult:
    from statsmodels.tsa.regime_switching.markov_regression import MarkovRegression
    r = returns.dropna()
    res = MarkovRegression(r, k_regimes=2, trend="c", switching_variance=True).fit(disp=False)
    sig = np.sqrt([res.params[f"sigma2[{i}]"] for i in range(2)])
    hi = int(np.argmax(sig))
    lo = 1 - hi
    dur = res.expected_durations
    return MarkovVolResult(res.filtered_marginal_probabilities[hi], res.smoothed_marginal_probabilities[hi],
                           (float(sig[lo]), float(sig[hi])), (float(dur[lo]), float(dur[hi])))


@dataclass(frozen=True)
class CointegrationResult:
    pvalue: float
    hedge_ratio: float
    intercept: float
    half_life: float | None
    n: int


def engle_granger(y: pd.Series, x: pd.Series) -> CointegrationResult:
    """Engle-Granger test of y ~ a + b x. A low p-value is evidence of
    cointegration in THIS sample only; re-test out of sample before use."""
    from statsmodels.tsa.stattools import coint
    df = pd.concat([y, x], axis=1).dropna()
    yy, xx = df.iloc[:, 0].to_numpy(float), df.iloc[:, 1].to_numpy(float)
    _, p, _ = coint(yy, xx)
    b, a = np.polyfit(xx, yy, 1)
    spread = yy - (a + b * xx)
    ds = np.diff(spread)
    lag = spread[:-1] - spread[:-1].mean()
    k = np.polyfit(lag, ds, 1)[0]
    hl = float(-np.log(2) / k) if k < 0 else None
    return CointegrationResult(float(p), float(b), float(a), hl, len(df))
