"""Indicator tests on small hand-checkable synthetic series (test inputs, not market data)."""
import numpy as np
import pandas as pd
import pytest

from titan.research import indicators as ind


def bars(closes, rng=1.0, vol=100.0):
    c = pd.Series(closes, dtype=float)
    return pd.DataFrame({"open": c, "high": c + rng / 2, "low": c - rng / 2, "close": c, "volume": vol})


def test_sma_values():
    s = ind.sma(pd.Series([1, 2, 3, 4, 5], dtype=float), 3)
    assert s.isna().tolist()[:2] == [True, True]
    assert s.iloc[2:].tolist() == [2.0, 3.0, 4.0]


def test_ema_matches_recursive_formula():
    x = pd.Series([1, 2, 3, 4, 5, 6], dtype=float)
    e = ind.ema(x, 3)
    a = 2 / (3 + 1)
    ref = [1.0]
    for v in x.iloc[1:]:
        ref.append(ref[-1] + a * (v - ref[-1]))
    assert np.allclose(e.iloc[2:], ref[2:])
    assert e.iloc[:2].isna().all()


def test_rsi_extremes_and_midpoint():
    up = ind.rsi(pd.Series(range(1, 40), dtype=float), 14)
    assert up.iloc[:14].isna().all() and (up.dropna() == 100).all()
    down = ind.rsi(pd.Series(range(40, 1, -1), dtype=float), 14)
    assert (down.dropna() == 0).all()
    alt = ind.rsi(pd.Series([10, 11] * 30, dtype=float), 14)
    assert 45 < alt.iloc[-1] < 55


def test_rsi_wilder_hand_computed():
    # diffs: +1,+1,-1,+1 ; n=2 -> seed gain=(1+1)/2=1, loss=0; then gain=1+(0-1)/2=0.5, loss=0+(1-0)/2=0.5 -> RSI 50
    r = ind.rsi(pd.Series([1, 2, 3, 2, 3], dtype=float), 2)
    assert r.iloc[2] == 100.0
    assert r.iloc[3] == pytest.approx(50.0)
    # next: gain=0.5+(1-0.5)/2=0.75, loss=0.5+(0-0.5)/2=0.25 -> RS=3 -> 75
    assert r.iloc[4] == pytest.approx(75.0)


def test_atr_constant_range():
    df = bars([100.0] * 30, rng=2.0)
    a = ind.atr(df, 14)
    assert a.iloc[:13].isna().all()
    assert np.allclose(a.dropna(), 2.0)


def test_bollinger_flat_series():
    b = ind.bollinger(pd.Series([5.0] * 25), 20)
    assert np.allclose(b["upper"].dropna(), 5.0) and np.allclose(b["lower"].dropna(), 5.0)


def test_vwap_session_reset():
    df = pd.DataFrame({"high": [11, 21, 11], "low": [9, 19, 9], "close": [10, 20, 10], "volume": [1, 3, 2]}, dtype=float)
    v = ind.vwap(df, pd.Series(["a", "a", "b"]))
    assert v.tolist() == pytest.approx([10.0, (10 + 60) / 4, 10.0])


def test_macd_columns_and_warmup():
    m = ind.macd(pd.Series(np.linspace(1, 50, 60)))
    assert list(m.columns) == ["macd", "signal", "hist"]
    assert m["macd"].iloc[:25].isna().all()


@pytest.mark.parametrize("fn", [
    lambda s, df: ind.sma(s, 5), lambda s, df: ind.ema(s, 5), lambda s, df: ind.rsi(s, 5),
    lambda s, df: ind.atr(df, 5), lambda s, df: ind.bollinger(s, 5)["upper"], lambda s, df: ind.macd(s, 3, 6, 3)["hist"],
    lambda s, df: ind.zscore(s, 5), lambda s, df: ind.realized_vol(s, 5),
])
def test_no_look_ahead(fn):
    rng = np.random.default_rng(0)
    closes = 100 + rng.standard_normal(60).cumsum()
    df = bars(closes)
    full = fn(df["close"], df)
    cut = 40
    part = fn(df["close"].iloc[:cut], df.iloc[:cut])
    # Values up to the cut must not change when future rows are added.
    assert np.allclose(full.iloc[:cut].to_numpy(), part.to_numpy(), equal_nan=True)
