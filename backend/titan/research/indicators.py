"""Technical indicators on pandas Series/DataFrames.

Every indicator at row t uses only rows <= t (no centering, no backfill).
Warm-up rows are NaN rather than filled, so callers cannot mistake them for
signals. Wilder smoothing (RSI, ATR) uses alpha = 1/period.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def sma(x: pd.Series, n: int) -> pd.Series:
    return x.rolling(n, min_periods=n).mean()


def ema(x: pd.Series, n: int) -> pd.Series:
    out = x.ewm(span=n, adjust=False, min_periods=n).mean()
    return out


def _wilder(x: pd.Series, n: int) -> pd.Series:
    # Seed with the simple mean of the first n values, then recursive smoothing.
    vals = x.to_numpy(dtype=float)
    out = np.full(len(vals), np.nan)
    first = np.flatnonzero(~np.isnan(vals))
    if len(first) == 0 or len(vals) - first[0] < n:
        return pd.Series(out, index=x.index)
    s = first[0]
    out[s + n - 1] = np.mean(vals[s:s + n])
    for i in range(s + n, len(vals)):
        out[i] = out[i - 1] + (vals[i] - out[i - 1]) / n
    return pd.Series(out, index=x.index)


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    d = close.diff()
    gain = _wilder(d.clip(lower=0), n)
    loss = _wilder((-d).clip(lower=0), n)
    rs = gain / loss
    out = 100 - 100 / (1 + rs)
    out[(loss == 0) & gain.notna()] = 100.0
    return out


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.DataFrame:
    line = ema(close, fast) - ema(close, slow)
    sig = line.ewm(span=signal, adjust=False, min_periods=signal).mean()
    return pd.DataFrame({"macd": line, "signal": sig, "hist": line - sig})


def true_range(df: pd.DataFrame) -> pd.Series:
    prev = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1).max(axis=1)
    tr.iloc[0] = df["high"].iloc[0] - df["low"].iloc[0]
    return tr


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    return _wilder(true_range(df), n)


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0) -> pd.DataFrame:
    mid = sma(close, n)
    sd = close.rolling(n, min_periods=n).std(ddof=0)
    up, lo = mid + k * sd, mid - k * sd
    return pd.DataFrame({"mid": mid, "upper": up, "lower": lo,
                         "bandwidth": (up - lo) / mid, "pct_b": (close - lo) / (up - lo)})


def vwap(df: pd.DataFrame, session: pd.Series | None = None) -> pd.Series:
    """Cumulative VWAP using typical price; resets when `session` label changes."""
    tp = (df["high"] + df["low"] + df["close"]) / 3
    pv, v = tp * df["volume"], df["volume"]
    if session is None:
        return pv.cumsum() / v.cumsum()
    return pv.groupby(session).cumsum() / v.groupby(session).cumsum()


def realized_vol(close: pd.Series, n: int = 20, periods_per_year: int = 252) -> pd.Series:
    r = np.log(close).diff()
    return r.rolling(n, min_periods=n).std() * np.sqrt(periods_per_year)


def zscore(x: pd.Series, n: int) -> pd.Series:
    m = x.rolling(n, min_periods=n).mean()
    s = x.rolling(n, min_periods=n).std()
    return (x - m) / s


def relative_strength(a: pd.Series, b: pd.Series, n: int) -> pd.Series:
    """n-period return of a minus n-period return of b."""
    return a.pct_change(n) - b.pct_change(n)
