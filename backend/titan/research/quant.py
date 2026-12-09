"""Indicators, the trend strategy, a cost-aware backtester and simple
statistical forecasts. Deterministic, no network, no LLM.

Backtest honesty rules:
- signals use closed bars only; entries fill at the NEXT bar's open
- fills pay slippage + fee on both sides
- stops are checked against the bar low (gap-through fills at the open)
- the out-of-sample segment is never used to choose parameters
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

# ---------------------------------------------------------------- indicators


def sma(x: list[float], n: int) -> list[float | None]:
    out, s = [], 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out


def ema(x: list[float], n: int) -> list[float | None]:
    k, out, e = 2 / (n + 1), [], None
    for i, v in enumerate(x):
        e = v if e is None else v * k + e * (1 - k)
        out.append(e if i >= n - 1 else None)
    return out


def rsi(x: list[float], n: int = 14) -> list[float | None]:
    out: list[float | None] = [None] * len(x)
    if len(x) <= n:
        return out
    gains = [max(x[i] - x[i - 1], 0) for i in range(1, len(x))]
    losses = [max(x[i - 1] - x[i], 0) for i in range(1, len(x))]
    ag, al = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(x)):
        if i > n:
            ag = (ag * (n - 1) + gains[i - 1]) / n
            al = (al * (n - 1) + losses[i - 1]) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def atr(h: list[float], l: list[float], c: list[float], n: int = 14) -> list[float | None]:
    tr = [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]
    out: list[float | None] = [None] * len(c)
    if len(c) < n:
        return out
    a = sum(tr[:n]) / n
    out[n - 1] = a
    for i in range(n, len(c)):
        a = (a * (n - 1) + tr[i]) / n
        out[i] = a
    return out


def macd(x: list[float], f=12, s=26, sig=9):
    ef, es = ema(x, f), ema(x, s)
    line = [(a - b) if a is not None and b is not None else None for a, b in zip(ef, es)]
    valid = [v for v in line if v is not None]
    sigl = ema(valid, sig) if valid else []
    pad = [None] * (len(line) - len(sigl))
    return line, pad + sigl


def indicators(o, h, l, c) -> dict:
    r, a = rsi(c), atr(h, l, c)
    m, ms = macd(c)
    s20, s50 = sma(c, 20), sma(c, 50)
    return {"close": c[-1], "sma20": s20[-1], "sma50": s50[-1], "rsi14": r[-1], "atr14": a[-1],
            "macd": m[-1], "macd_signal": ms[-1],
            "ret_24": (c[-1] / c[-25] - 1) if len(c) > 25 else None}


# ------------------------------------------------------------------ strategy

@dataclass(frozen=True)
class TrendParams:
    fast: int = 20
    slow: int = 50
    rsi_len: int = 14
    rsi_max: float = 70.0          # don't buy overbought
    atr_len: int = 14
    stop_atr: float = 2.0
    take_atr: float = 4.0

    def valid(self) -> bool:
        return 2 <= self.fast < self.slow <= 300 and 2 <= self.rsi_len <= 50 and 50 <= self.rsi_max <= 90 \
            and 0.5 <= self.stop_atr <= 6 and self.stop_atr < self.take_atr <= 15 and 2 <= self.atr_len <= 50


def signal(params: TrendParams, h, l, c) -> dict:
    """Signal on the last CLOSED bar. Long-only (shorting is disabled by risk)."""
    f, s = sma(c, params.fast), sma(c, params.slow)
    r, a = rsi(c, params.rsi_len), atr(h, l, c, params.atr_len)
    i = len(c) - 1
    if i < 1 or None in (f[i], s[i], f[i - 1], s[i - 1], r[i], a[i]):
        return {"action": "none", "reason": "insufficient history"}
    cross_up = f[i - 1] <= s[i - 1] and f[i] > s[i]
    trend_up = f[i] > s[i]
    out = {"fast": f[i], "slow": s[i], "rsi": r[i], "atr": a[i], "close": c[i],
           "stop": c[i] - params.stop_atr * a[i], "take": c[i] + params.take_atr * a[i]}
    if cross_up and r[i] < params.rsi_max:
        out.update(action="buy", reason="fast SMA crossed above slow, RSI not overbought")
    elif not trend_up:
        out.update(action="exit", reason="fast SMA below slow")
    else:
        out.update(action="hold", reason="trend up, no fresh cross" if trend_up else "")
    return out


# ------------------------------------------------------------------ backtest

@dataclass
class BTResult:
    trades: int
    win_rate: float
    total_return: float
    max_drawdown: float
    sharpe: float
    profit_factor: float
    exposure: float
    bars: int
    fee_bps: float
    slippage_bps: float

    def as_dict(self):
        return asdict(self)


def backtest(params: TrendParams, o, h, l, c, fee_bps=10.0, slip_bps=5.0, risk_frac=0.005,
             bars_per_year=24 * 365, start: int = 0) -> BTResult:
    """Long-only, decisions on bar close, fills at the next bar's open.

    Conservative conventions (documented, tested):
    - entry fills at the open of the bar after the signal; that same bar is
      then checked for stop/target
    - gap through the stop exits at the open; a trend-exit signal exits at
      the next open, before any intrabar check
    - if one bar touches both stop and target, the STOP is assumed first
    - equity is marked to market every bar; an open position at the end is
      closed at the last close with costs
    - `start`: only fills at bar index >= start count, and metrics cover
      bars >= start (strict out-of-sample boundary)
    """
    n = len(c)
    pf_cap = 99.0
    if n - start < max(params.slow, params.atr_len) + 5 or start >= n:
        return BTResult(0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, max(0, n - start), fee_bps, slip_bps)
    f, s = sma(c, params.fast), sma(c, params.slow)
    r, a = rsi(c, params.rsi_len), atr(h, l, c, params.atr_len)
    cost = (fee_bps + slip_bps) / 1e4
    realized = 1.0
    pos = None          # dict(entry, stop, take, frac)
    exit_next = False
    pnl_trades: list[float] = []
    eq_series: list[float] = []
    in_mkt = 0

    def close(px):
        nonlocal realized, pos
        g = px * (1 - cost) / (pos["entry"] * (1 + cost)) - 1
        realized *= 1 + pos["frac"] * g
        pnl_trades.append(pos["frac"] * g)
        pos = None

    def intrabar(j):
        if l[j] <= pos["stop"]:
            close(min(pos["stop"], o[j]) if o[j] <= pos["stop"] else pos["stop"])
        elif h[j] >= pos["take"]:
            close(pos["take"])

    for j in range(1, n):
        i = j - 1                                     # decision bar (closed)
        if pos is not None:
            if o[j] <= pos["stop"]:
                close(o[j])                           # gap through stop
            elif exit_next:
                close(o[j])
            else:
                intrabar(j)
        exit_next = False
        if pos is None and j >= max(start, 1) and None not in (f[i], s[i], r[i], a[i]) and i >= 1 \
                and f[i - 1] is not None and s[i - 1] is not None and a[i] > 0:
            if f[i - 1] <= s[i - 1] and f[i] > s[i] and r[i] < params.rsi_max:
                entry = o[j]
                stop, take = entry - params.stop_atr * a[i], entry + params.take_atr * a[i]
                if stop > 0:
                    frac = min(1.0, risk_frac / max((entry - stop) / entry, 1e-9))
                    pos = {"entry": entry, "stop": stop, "take": take, "frac": frac}
                    intrabar(j)                       # entry bar can already hit stop/target
        if pos is not None:
            if f[j] is not None and s[j] is not None and f[j] < s[j]:
                exit_next = True
            if j == n - 1:
                close(c[j])                           # end of data: flatten at last close
        mtm = realized if pos is None else realized * (1 + pos["frac"] * (c[j] * (1 - cost) / (pos["entry"] * (1 + cost)) - 1))
        if j >= start:
            eq_series.append(mtm)
            in_mkt += pos is not None
    rets = [eq_series[k] / eq_series[k - 1] - 1 for k in range(1, len(eq_series))]
    peak, mdd = eq_series[0], 0.0
    for e in eq_series:
        peak = max(peak, e)
        mdd = max(mdd, 1 - e / peak)
    wins = [p for p in pnl_trades if p > 0]
    losses = [-p for p in pnl_trades if p < 0]
    mu = sum(rets) / len(rets) if rets else 0.0
    sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / len(rets)) if rets else 0.0
    base = eq_series[0] if eq_series else 1.0
    pf = (sum(wins) / sum(losses)) if losses else (pf_cap if wins else 0.0)
    return BTResult(len(pnl_trades), len(wins) / len(pnl_trades) if pnl_trades else 0.0,
                    (eq_series[-1] / base - 1) if eq_series else 0.0, mdd,
                    (mu / sd * math.sqrt(bars_per_year)) if sd > 0 else 0.0, min(pf, pf_cap),
                    in_mkt / max(1, len(eq_series)), len(eq_series), fee_bps, slip_bps)


def walk_forward(params: TrendParams, o, h, l, c, split=0.7, **kw) -> dict:
    """In-sample = bars [0, k); out-of-sample = fills and metrics from bar k on.
    Indicators for the OOS run see only past bars (they are causal)."""
    k = int(len(c) * split)
    ins = backtest(params, o[:k], h[:k], l[:k], c[:k], **kw)
    oos = backtest(params, o, h, l, c, start=k, **kw)
    return {"in_sample": ins.as_dict(), "out_of_sample": oos.as_dict(), "split_index": k}


# ------------------------------------------------------------------ forecast

def forecast(c: list[float], horizon: int = 24) -> dict:
    """EWMA volatility (RiskMetrics λ=0.94) + drift from a 100-bar linear fit.
    Reports its own one-step back-test error so nobody mistakes it for magic."""
    if len(c) < 120:
        return {"status": "insufficient history"}
    lr = [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
    var = lr[0] ** 2
    for x in lr[1:]:
        var = 0.94 * var + 0.06 * x * x
    vol = math.sqrt(var)
    y = [math.log(v) for v in c[-100:]]
    n = len(y)
    xm, ym = (n - 1) / 2, sum(y) / n
    slope = sum((i - xm) * (y[i] - ym) for i in range(n)) / sum((i - xm) ** 2 for i in range(n))
    # naive check: did the sign of the 100-bar slope predict the next 24 bars, historically?
    hits = tot = 0
    for j in range(150, len(c) - horizon, horizon):
        seg = [math.log(v) for v in c[j - 100:j]]
        sm = sum(seg) / 100
        sl = sum((i - 49.5) * (seg[i] - sm) for i in range(100))
        hits += (sl > 0) == (c[j + horizon] > c[j])
        tot += 1
    return {"vol_per_bar": vol, "vol_horizon": vol * math.sqrt(horizon), "drift_per_bar": slope,
            "expected_move_pct": slope * horizon * 100, "direction_hit_rate": (hits / tot) if tot else None,
            "samples": tot, "horizon_bars": horizon}


def stats(c: list[float]) -> dict:
    lr = [math.log(c[i] / c[i - 1]) for i in range(1, len(c))]
    mu = sum(lr) / len(lr)
    sd = math.sqrt(sum((x - mu) ** 2 for x in lr) / len(lr))
    srt = sorted(lr)
    var95 = -srt[int(0.05 * len(srt))]
    return {"bars": len(c), "mean_logret": mu, "stdev": sd, "var95_1bar": var95,
            "min": min(c), "max": max(c), "last": c[-1]}


def correlation(a: list[float], b: list[float]) -> float | None:
    n = min(len(a), len(b))
    if n < 30:
        return None
    ra = [math.log(a[-n:][i] / a[-n:][i - 1]) for i in range(1, n)]
    rb = [math.log(b[-n:][i] / b[-n:][i - 1]) for i in range(1, n)]
    ma, mb = sum(ra) / len(ra), sum(rb) / len(rb)
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = math.sqrt(sum((x - ma) ** 2 for x in ra))
    vb = math.sqrt(sum((y - mb) ** 2 for y in rb))
    return cov / (va * vb) if va and vb else None


# ------------------------------------------------------------------ options

def _ncdf(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def black_scholes(spot, strike, years, vol, rate=0.045, right="call") -> dict:
    if years <= 0 or vol <= 0:
        raise ValueError("years and vol must be positive")
    d1 = (math.log(spot / strike) + (rate + vol * vol / 2) * years) / (vol * math.sqrt(years))
    d2 = d1 - vol * math.sqrt(years)
    if right == "call":
        px = spot * _ncdf(d1) - strike * math.exp(-rate * years) * _ncdf(d2)
        delta = _ncdf(d1)
    else:
        px = strike * math.exp(-rate * years) * _ncdf(-d2) - spot * _ncdf(-d1)
        delta = _ncdf(d1) - 1
    return {"price": px, "delta": delta, "d1": d1, "d2": d2}
