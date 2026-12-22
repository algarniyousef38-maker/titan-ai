"""Five fixed-parameter daily strategies, one cost-aware backtester, one market analysis.

Honesty rules:
- parameters are textbook values fixed in advance; nothing is optimised on the data;
- a decision uses closed bars only and fills at the NEXT open; stop wins when a bar touches both;
- costs (fee + spread + slippage) are paid on both sides, financing on every calendar day held;
- the last 30% of history is out-of-sample: approval uses it, pooled over all assets, and must also
  survive doubled costs. Several strategies are compared, so one pass is weak evidence, not proof.
Long-only, no leverage (the risk engine refuses short and leveraged orders).
"""
from __future__ import annotations

import math
from statistics import median

from titan.research.quant import atr, macd, rsi, sma

OOS_SPLIT = 0.7
WARMUP = 200
STOP_ATR, TAKE_ATR = 3.0, 9.0
MIN_TRADES, MIN_PF, MAX_DD = 60, 1.2, 0.35


def _state(n, enter, leave):
    out, on = [False] * n, False
    for i in range(n):
        on = (not leave(i)) if on else enter(i)
        out[i] = on
    return out


def sma_trend(o, h, l, c, v):
    f, s = sma(c, 50), sma(c, 200)
    return [a is not None and b is not None and a > b for a, b in zip(f, s)]


def momentum(o, h, l, c, v, n=126):
    return [i >= n and c[i] > c[i - n] for i in range(len(c))]


def breakout(o, h, l, c, v, up=55, down=20):
    """Close above 55-day resistance; leave below 20-day support."""
    return _state(len(c), lambda i: i >= up and c[i] > max(h[i - up:i]), lambda i: c[i] < min(l[i - down:i]))


def mean_reversion(o, h, l, c, v):
    r, s = rsi(c, 2), sma(c, 200)
    return _state(len(c), lambda i: s[i] is not None and r[i] is not None and c[i] > s[i] and r[i] < 10,
                  lambda i: r[i] > 70)


def macd_filter(o, h, l, c, v):
    m, sig = macd(c)
    s = sma(c, 200)
    return [None not in (m[i], sig[i], s[i]) and m[i] > sig[i] and c[i] > s[i] for i in range(len(c))]


STRATEGIES = {
    "sma_trend": ("اتجاه المتوسطات 50/200", sma_trend), "momentum": ("زخم 6 أشهر", momentum),
    "breakout": ("اختراق المقاومة 55/20", breakout), "mean_reversion": ("ارتداد RSI-2 مع الاتجاه", mean_reversion),
    "macd": ("ماكد مع مرشح الاتجاه", macd_filter),
}


def columns(bars) -> tuple:
    return tuple([float(getattr(b, k)) for b in bars] for k in ("open", "high", "low", "close", "volume"))


def simulate(want: list[bool], ts: list, cols: tuple, start: int, end: int, cost_bps: float, carry_bps: float,
             use_stops: bool = True) -> dict:
    """Metrics over bars [start, end). No position is carried in from before `start`."""
    o, h, l, c, _ = cols
    a = atr(h, l, c, 14)
    k = cost_bps / 1e4
    eq, pos, trades, curve, held, armed = 1.0, None, [], [], 0, True
    start = max(start, 1)

    def leave(px, j):
        nonlocal eq, pos
        days = max((ts[j] - ts[pos["j"]]).days, 0)
        g = px * (1 - k) / (pos["px"] * (1 + k)) * (1 - carry_bps / 1e4) ** days - 1
        eq *= 1 + g
        trades.append(g)
        pos = None

    for j in range(start, end):
        sig = want[j - 1]
        if not sig:
            armed = True
        if pos and not sig:
            leave(o[j], j)
        if pos is None and sig and armed and a[j - 1]:
            pos = {"px": o[j], "j": j, "stop": o[j] - STOP_ATR * a[j - 1], "take": o[j] + TAKE_ATR * a[j - 1]}
            armed = False                         # after a stop/target, wait for a fresh signal
        if pos and use_stops:
            if l[j] <= pos["stop"]:
                leave(min(o[j], pos["stop"]), j)
            elif h[j] >= pos["take"]:
                leave(max(o[j], pos["take"]) if pos["j"] != j else pos["take"], j)
        if pos and j == end - 1:
            leave(c[j], j)
        held += pos is not None
        if pos:
            days = max((ts[j] - ts[pos["j"]]).days, 0)
            curve.append(eq * c[j] * (1 - k) / (pos["px"] * (1 + k)) * (1 - carry_bps / 1e4) ** days)
        else:
            curve.append(eq)
    full = [1.0, *curve]
    rets = [full[i] / full[i - 1] - 1 for i in range(1, len(full))]
    peak = mdd = 0.0
    for e in full:
        peak = max(peak, e)
        mdd = max(mdd, 1 - e / peak)
    n = len(rets)
    mu = sum(rets) / n if n else 0.0
    sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / n) if n else 0.0
    years = max((ts[end - 1] - ts[start]).days / 365.25, 1e-9)
    win, loss = sum(x for x in trades if x > 0), -sum(x for x in trades if x < 0)
    return {"return": eq - 1, "max_drawdown": mdd, "sharpe": mu / sd * math.sqrt(n / years) if sd else 0.0,
            "trades": len(trades), "win_rate": sum(x > 0 for x in trades) / len(trades) if trades else None,
            "profit_factor": win / loss if loss else None, "exposure": held / n if n else 0.0, "years": years,
            "gross_win": win, "gross_loss": loss}


def _public(m: dict) -> dict:
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in m.items() if not k.startswith("gross_")}


def evaluate_asset(bars, costs: tuple[float, float]) -> dict:
    ts, cols = [b.ts for b in bars], columns(bars)
    n = len(bars)
    if n < WARMUP * 2:
        raise ValueError(f"only {n} daily bars; need {WARMUP * 2}")
    k = max(int(n * OOS_SPLIT), WARMUP)
    out = {}
    for key, (_, fn) in STRATEGIES.items():
        want = fn(*cols)
        out[key] = {"in_sample": simulate(want, ts, cols, WARMUP, k, *costs),
                    "oos": simulate(want, ts, cols, k, n, *costs),
                    "oos_2x_cost": simulate(want, ts, cols, k, n, costs[0] * 2, costs[1] * 2)}
    hold = simulate([True] * n, ts, cols, k, n, *costs, use_stops=False)
    return {"bars": n, "start": ts[0].date().isoformat(), "oos_start": ts[k].date().isoformat(),
            "end": ts[-1].date().isoformat(), "strategies": out, "buy_hold": hold}


def _fails(ins: dict, oos: dict, stress: dict) -> list[str]:
    fails = []
    if oos["trades"] < MIN_TRADES:
        fails.append(f"صفقات خارج العينة {oos['trades']} أقل من {MIN_TRADES}")
    for name, p, need in (("داخل العينة", ins, MIN_PF), ("خارج العينة", oos, MIN_PF), ("بتكلفة مضاعفة", stress, 1.0)):
        if p["profit_factor"] is None or p["profit_factor"] < need:
            fails.append(f"معامل الربح {name} أقل من {need}")
    if oos["profitable_assets"] * 2 <= oos["assets"]:
        fails.append("رابحة في نصف الأصول أو أقل")
    if oos["median_drawdown"] > MAX_DD:
        fails.append("التراجع الوسيط أكبر من الحد")
    return fails


def scoreboard(assets: dict[str, dict], gates: dict[str, set[str]] | None = None) -> list[dict]:
    """Pool every asset per strategy; approve for PAPER only when all criteria hold.

    `gates`: tradable market -> the symbols that judge it. A strategy may trade a market only if it also
    passes every criterion on that market alone, so one market's profits never vouch for another."""
    rows = []
    if not assets:
        return rows
    for key, (ar, _) in STRATEGIES.items():
        def pool(seg, only=None):
            ms = [a["strategies"][key][seg] for s, a in assets.items() if only is None or s in only]
            w, ls = sum(m["gross_win"] for m in ms), sum(m["gross_loss"] for m in ms)
            return {"trades": sum(m["trades"] for m in ms), "profit_factor": w / ls if ls else None,
                    "median_return": median(m["return"] for m in ms), "median_sharpe": median(m["sharpe"] for m in ms),
                    "median_drawdown": median(m["max_drawdown"] for m in ms),
                    "profitable_assets": sum(m["return"] > 0 for m in ms), "assets": len(ms)}
        ins, oos, stress = pool("in_sample"), pool("oos"), pool("oos_2x_cost")
        beat = sum(a["strategies"][key]["oos"]["sharpe"] > a["buy_hold"]["sharpe"] for a in assets.values())
        fails, markets = _fails(ins, oos, stress), {}
        for m, symbols in (gates or {}).items():
            # A market is judged on its whole basket: with missing data there is no verdict.
            if not symbols or not symbols <= set(assets):
                markets[m] = {"approved": False, "fails": ["بيانات السوق غير مكتملة"], "oos": None}
                continue
            p = [pool(seg, symbols) for seg in ("in_sample", "oos", "oos_2x_cost")]
            f = _fails(*p)
            markets[m] = {"approved": not f and not fails, "fails": f, "in_sample": _public(p[0]), "oos": _public(p[1]),
                          "oos_2x_cost": _public(p[2])}
        ok = not fails and (gates is None or any(x["approved"] for x in markets.values()))
        rows.append({"key": key, "ar": ar, "in_sample": _public(ins), "oos": _public(oos), "oos_2x_cost": _public(stress),
                     "beats_buy_hold": beat, "markets": markets, "approved_for_paper": ok, "fails": fails})
    return sorted(rows, key=lambda r: (r["approved_for_paper"], r["oos"]["profit_factor"] or 0), reverse=True)


def traded_value(bars, cls: str) -> int | None:
    """Average daily traded value over 20 bars, in the quote currency. None where the source's volume
    is not a share count or a known money amount (indices, FX, futures contracts, eToro's own units)."""
    if bars[-1].source == "etoro" or cls not in ("stock", "etf", "crypto") or not all(b.volume for b in bars[-20:]):
        return None
    # Yahoo reports crypto volume as money already; shares have to be multiplied by price.
    return round(sum(float(b.volume) * (1 if cls == "crypto" else float(b.close)) for b in bars[-20:]) / 20)


def analyse(bars, cls: str = "stock") -> dict:
    """Trend, momentum, support/resistance and liquidity on closed bars."""
    o, h, l, c, v = cols = columns(bars)
    if len(c) < WARMUP + 1:
        raise ValueError("insufficient history")
    s50, s200, r, a = sma(c, 50)[-1], sma(c, 200)[-1], rsi(c)[-1], atr(h, l, c)[-1]
    trend = "up" if c[-1] > s50 > s200 else "down" if c[-1] < s50 < s200 else "mixed"
    return {"date": bars[-1].ts.date().isoformat(), "close": c[-1], "trend": trend, "rsi14": round(r, 1),
            "mom_6m": round(c[-1] / c[-127] - 1, 4), "chg_1d": round(c[-1] / c[-2] - 1, 4),
            "support_20d": min(l[-20:]), "resistance_55d": max(h[-55:]), "atr_pct": round(a / c[-1], 4),
            "avg_value_20d": traded_value(bars, cls),
            "signals": {k: bool(fn(*cols)[-1]) for k, (_, fn) in STRATEGIES.items()}, "source": bars[-1].source}
