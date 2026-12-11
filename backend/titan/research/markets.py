"""Multi-market strategy research: Saudi equities, US ETFs, crypto spot.

Research only. Imports no broker, gateway or runtime code. Results are
recorded whether they pass or fail.

Protocol (pre-registered in this file before any run; changing it is a new
PROTOCOL_VERSION, never an edit after seeing results):
- Daily adjusted closes, aligned on common dates, no gap filling.
- Position for bar i is decided with closes up to i-1 (no look-ahead).
- Development segment = [warm, hold_lo); holdout = last 25 %, touched once.
- Walk-forward: development split into 5 consecutive folds. Parameters for
  fold k are chosen on folds < k only; fold k is then evaluated out-of-sample.
  The concatenated fold-2..5 returns are the walk-forward OOS series.
- Final parameters = best mean Sharpe over all 5 folds, then evaluated once on
  the holdout. Bonferroni over every grid point tried in the whole run.
- Costs are capital-aware: commission (with minimum ticket and VAT), plus
  slippage, charged on every weight change, for a sleeve equal to the full
  5,000 SAR planning capital (the most favourable case under the owner's caps).
"""
from __future__ import annotations

import argparse
import hashlib
import inspect
import json
import math
import os
import random
from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from typing import Callable

PROTOCOL_VERSION = "mkt-v3"
# v3: + trend_monthly and dual_momentum (low-turnover designs for a 5,000 SAR account where the USD 1
#     minimum ticket dominated v2). Earlier hypotheses and grids unchanged; the Bonferroni family grows.
# v1 (run 48312749061): equities/crypto validator rejected Saudi Eid holidays as gaps; v1 US results kept in
#     docs/research. v2: market-aware data-quality limits, broken series excluded (recorded), and a new
#     hypothesis vol_managed_band (v1 vol_managed lost everything to daily $1 minimum tickets). v1 grids unchanged.
SAR_PER_USD = 3.75
SLEEVE_SAR = 5000.0
HOLDOUT_FRAC = 0.25
N_FOLDS = 5
SEED = 7


# --------------------------------------------------------------- costs

@dataclass(frozen=True)
class CostModel:
    commission_pct: float       # per side, fraction of notional, incl. VAT where charged
    min_ticket: float           # minimum commission per order, in sleeve currency
    slippage_bps: float         # per side (half-spread + impact), fraction in bps
    sleeve: float               # sleeve notional in the same currency
    source: str

    def trade_cost(self, dw: float) -> float:
        """Cost as a fraction of sleeve equity for a weight change of |dw| in one instrument."""
        if dw <= 1e-12:
            return 0.0
        notional = dw * self.sleeve
        return max(self.min_ticket, self.commission_pct * notional) / self.sleeve + dw * self.slippage_bps / 1e4

    def scaled(self, k: float) -> "CostModel":
        return CostModel(self.commission_pct * k, self.min_ticket * k, self.slippage_bps * k, self.sleeve, self.source)


COSTS = {
    # 0.155 % brokerage (CMA-capped schedule, e.g. SAB Invest) + 15 % VAT on the commission; no minimum.
    "saudi": CostModel(0.00155 * 1.15, 0.0, 10.0, SLEEVE_SAR,
                       "https://sabinvest.com/en/sab-invest/brokerage/commissions (0.155%) + 15% VAT; 10 bps slippage"),
    # IBKR Pro Fixed: USD 0.005/share, USD 1.00 minimum per order (ETF prices make per-share cost < min for small tickets).
    "us": CostModel(0.0, 1.00, 3.0, SLEEVE_SAR / SAR_PER_USD,
                    "https://www.interactivebrokers.com/en/pricing/commissions-stocks.php (Fixed: $1 min/order); 3 bps slippage"),
    # Binance spot taker 0.10 %; 5 bps slippage on majors.
    "crypto": CostModel(0.0010, 0.0, 5.0, SLEEVE_SAR / SAR_PER_USD,
                        "https://www.binance.com/en/fee/schedule (0.10% taker); 5 bps slippage"),
}

UNIVERSES = {
    # Liquid large caps with history from 2012 (Aramco 2222 listed Dec 2019, so it is excluded from the
    # long-history universe and used only in the connectivity probe). Current constituents => survivorship bias.
    "saudi": {"symbols": ["1120.SR", "2010.SR", "7010.SR", "1180.SR", "1150.SR", "2280.SR", "1211.SR", "4190.SR"],
              "start": date(2012, 1, 1), "kind": "yahoo", "periods": 250},
    "us": {"symbols": ["SPY", "QQQ", "IWM", "EFA", "TLT", "GLD"], "start": date(2007, 1, 1), "kind": "yahoo",
           "periods": 252},
    "crypto": {"symbols": ["BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT"], "start": date(2020, 9, 1), "kind": "binance",
               "periods": 365},
}


# --------------------------------------------------------------- strategies
# Each returns target weights per symbol for bar i, using only data[*][:i] (closes up to i-1).

def _ret(c, a, b):
    return c[b] / c[a] - 1


def _sma(c, n, j):
    return sum(c[j - n + 1:j + 1]) / n if j >= n - 1 else None


def w_buy_hold(data, syms, p, i, state):
    return {s: 1 / len(syms) for s in syms}


def w_trend(data, syms, p, i, state):
    j, out = i - 1, {}
    for s in syms:
        f, sl = _sma(data[s], p["fast"], j), _sma(data[s], p["slow"], j)
        out[s] = 1 / len(syms) if f is not None and sl is not None and f > sl else 0.0
    return out


def w_tsmom(data, syms, p, i, state):
    j = i - 1
    return {s: (1 / len(syms) if j - p["look"] >= 0 and _ret(data[s], j - p["look"], j) > 0 else 0.0) for s in syms}


def w_xsmom(data, syms, p, i, state):
    j = i - 1
    if state.get("next", -1) > i and "w" in state:
        return state["w"]
    if j - p["look"] - 1 < 0:
        return {s: 0.0 for s in syms}
    sc = {s: _ret(data[s], j - p["look"], j - 1) for s in syms}          # skip the most recent day
    top = [s for s in sorted(sc, key=sc.get, reverse=True)[:p["top"]] if sc[s] > 0]
    w = {s: (1 / p["top"] if s in top else 0.0) for s in syms}
    state["w"], state["next"] = w, i + p["hold"]
    return w


def w_volmanaged(data, syms, p, i, state):
    j, win = i - 1, p["win"]
    if j - win < 0:
        return {s: 0.0 for s in syms}
    r = [sum(data[s][k] / data[s][k - 1] - 1 for s in syms) / len(syms) for k in range(j - win + 1, j + 1)]
    m = sum(r) / win
    vol = math.sqrt(sum((x - m) ** 2 for x in r) / (win - 1)) * math.sqrt(state["periods"])
    scale = min(1.0, p["target"] / vol) if vol > 0 else 0.0
    return {s: scale / len(syms) for s in syms}


def w_volmanaged_band(data, syms, p, i, state):
    """Same target as vol_managed, but only re-sized when it drifts > band (relative) from the held scale,
    so small accounts do not pay a minimum ticket on every tiny daily adjustment."""
    w = w_volmanaged(data, syms, p, i, state)
    new = sum(w.values())
    old = state.get("scale")
    if old is None or (new == 0) != (old == 0) or (old > 0 and abs(new / old - 1) > p["band"]):
        state["scale"] = old = new
    return {s: old / len(syms) for s in syms}


def w_trend_monthly(data, syms, p, i, state):
    """Price above its slow SMA, checked only every `every` bars (Faber-style monthly timing)."""
    if state.get("next", -1) > i and "w" in state:
        return state["w"]
    j = i - 1
    w = {}
    for s in syms:
        sl = _sma(data[s], p["slow"], j)
        w[s] = 1 / len(syms) if sl is not None and data[s][j] > sl else 0.0
    state["w"], state["next"] = w, i + p["every"]
    return w


def w_dual_momentum(data, syms, p, i, state):
    """Antonacci-style: hold the single strongest asset over `look` bars if its return is positive,
    otherwise cash; re-decided every `hold` bars."""
    return w_xsmom(data, syms, {"look": p["look"], "hold": p["hold"], "top": 1}, i, state)


def w_reversal(data, syms, p, i, state):
    j = i - 1
    held = state.setdefault("held", {})
    if j - p["k"] < 0:
        return {s: 0.0 for s in syms}
    for s in syms:
        if held.get(s, 0) > 0:
            held[s] -= 1
        elif _ret(data[s], j - p["k"], j) <= -p["drop"]:
            held[s] = p["hold"]
    return {s: (1 / len(syms) if held.get(s, 0) > 0 else 0.0) for s in syms}


def w_rsi2(data, syms, p, i, state):
    """Connors-style: buy when RSI(2) < thr and close > SMA200; exit when close > SMA5."""
    j = i - 1
    pos = state.setdefault("pos", {})
    out = {}
    for s in syms:
        c = data[s]
        if j < 200:
            out[s] = 0.0
            continue
        g = [max(0.0, c[k] - c[k - 1]) for k in (j - 1, j)]
        l_ = [max(0.0, c[k - 1] - c[k]) for k in (j - 1, j)]
        rsi = 100.0 if sum(l_) == 0 else 100 - 100 / (1 + sum(g) / sum(l_))
        if pos.get(s):
            if c[j] > _sma(c, 5, j):
                pos[s] = False
        elif rsi < p["thr"] and c[j] > _sma(c, 200, j):
            pos[s] = True
        out[s] = 1 / len(syms) if pos.get(s) else 0.0
    return out


@dataclass(frozen=True)
class Hyp:
    key: str
    ar: str
    source: str
    fn: Callable
    grids: dict                      # market -> tuple of param dicts (pre-registered)


_EQ_VOL = ({"target": 0.10, "win": 20}, {"target": 0.15, "win": 20}, {"target": 0.15, "win": 60})
_CR_VOL = ({"target": 0.40, "win": 20}, {"target": 0.60, "win": 20}, {"target": 0.60, "win": 60})
_EQ_REV = ({"k": 5, "drop": 0.05, "hold": 5}, {"k": 3, "drop": 0.04, "hold": 3}, {"k": 10, "drop": 0.08, "hold": 5})
_CR_REV = ({"k": 3, "drop": 0.08, "hold": 3}, {"k": 5, "drop": 0.12, "hold": 3}, {"k": 3, "drop": 0.12, "hold": 5})

HYPOTHESES = (
    Hyp("trend_sma", "اتباع الاتجاه (تقاطع متوسطات)", "https://doi.org/10.3905/jpm.2007.674792 (Faber 2007)", w_trend,
        {m: ({"fast": 50, "slow": 200}, {"fast": 20, "slow": 100}, {"fast": 10, "slow": 50}) for m in UNIVERSES}),
    Hyp("tsmom", "الزخم الزمني", "https://doi.org/10.1016/j.jfineco.2011.11.003 (Moskowitz, Ooi & Pedersen 2012)", w_tsmom,
        {m: ({"look": 63}, {"look": 126}, {"look": 252}) for m in UNIVERSES}),
    Hyp("xs_momentum", "الزخم المقطعي", "https://doi.org/10.1111/j.1540-6261.1993.tb04702.x (Jegadeesh & Titman 1993)",
        w_xsmom, {"saudi": ({"look": 126, "hold": 21, "top": 2}, {"look": 252, "hold": 21, "top": 2},
                            {"look": 63, "hold": 21, "top": 2}),
                  "us": ({"look": 126, "hold": 21, "top": 2}, {"look": 252, "hold": 21, "top": 2},
                         {"look": 63, "hold": 21, "top": 2}),
                  "crypto": ({"look": 30, "hold": 7, "top": 1}, {"look": 60, "hold": 7, "top": 1},
                             {"look": 14, "hold": 7, "top": 1})}),
    Hyp("vol_managed", "تعرض مُدار بالتقلب", "https://doi.org/10.1111/jofi.12513 (Moreira & Muir 2017)", w_volmanaged,
        {"saudi": _EQ_VOL, "us": _EQ_VOL, "crypto": _CR_VOL}),
    Hyp("vol_managed_band", "تعرض مُدار بالتقلب مع نطاق عدم تداول", "https://doi.org/10.1111/jofi.12513 + no-trade band",
        w_volmanaged_band, {m: tuple({**g, "band": 0.25} for g in grid)
                            for m, grid in (("saudi", _EQ_VOL), ("us", _EQ_VOL), ("crypto", _CR_VOL))}),
    Hyp("trend_monthly", "اتجاه شهري منخفض التداول", "https://doi.org/10.3905/jpm.2007.674792 (Faber 2007, monthly)",
        w_trend_monthly, {"saudi": ({"slow": 200, "every": 21}, {"slow": 100, "every": 21}, {"slow": 150, "every": 10}),
                          "us": ({"slow": 200, "every": 21}, {"slow": 100, "every": 21}, {"slow": 150, "every": 10}),
                          "crypto": ({"slow": 50, "every": 7}, {"slow": 100, "every": 7}, {"slow": 150, "every": 14})}),
    Hyp("dual_momentum", "الزخم المزدوج", "Antonacci (2014), Dual Momentum Investing; https://doi.org/10.2139/ssrn.2042750",
        w_dual_momentum, {"saudi": ({"look": 252, "hold": 21}, {"look": 126, "hold": 21}, {"look": 189, "hold": 21}),
                          "us": ({"look": 252, "hold": 21}, {"look": 126, "hold": 21}, {"look": 189, "hold": 21}),
                          "crypto": ({"look": 90, "hold": 7}, {"look": 60, "hold": 14}, {"look": 120, "hold": 7})}),
    Hyp("st_reversal", "ارتداد قصير المدى", "https://doi.org/10.1111/j.1540-6261.1990.tb05110.x (Jegadeesh 1990)",
        w_reversal, {"saudi": _EQ_REV, "us": _EQ_REV, "crypto": _CR_REV}),
    Hyp("rsi2_mr", "ارتداد RSI(2) فوق متوسط 200", "Connors & Alvarez (2008), Short Term Trading Strategies That Work",
        w_rsi2, {m: ({"thr": 5}, {"thr": 10}, {"thr": 20}) for m in UNIVERSES}),
)
HYP = {h.key: h for h in HYPOTHESES}


# --------------------------------------------------------------- simulation

def simulate(data: dict, fn: Callable, p: dict, lo: int, hi: int, cost: CostModel, periods: int,
             delay: int = 0) -> tuple[list[float], float, float]:
    """Daily returns for bars [lo, hi). Strategy state is warmed from bar 1 so the
    first evaluated bar sees the same state a live run would have had."""
    syms = sorted(data)
    state = {"periods": periods}
    w_prev = {s: 0.0 for s in syms}
    queue: list[dict] = []
    rets, turn, expo = [], 0.0, 0.0
    for i in range(1, hi):
        target = fn(data, syms, p, i, state)
        if delay:
            queue.append(target)
            target = queue.pop(0) if len(queue) > delay else {s: 0.0 for s in syms}
        if i < lo:                 # sleeve is flat before the window opens (state still warms up)
            continue
        tc = sum(cost.trade_cost(abs(target[s] - w_prev[s])) for s in syms)
        turn += sum(abs(target[s] - w_prev[s]) for s in syms)
        gross = sum(target[s] * (data[s][i] / data[s][i - 1] - 1) for s in syms)
        rets.append(gross - tc)
        expo += sum(target.values())
        w_prev = target
    return rets, turn, expo / max(1, len(rets))


def buy_hold(data: dict, lo: int, hi: int, cost: CostModel) -> list[float]:
    """Equal-weight at lo, weights drift (no rebalancing), entry cost once."""
    syms = sorted(data)
    vals = {s: 1 / len(syms) for s in syms}
    out, prev = [], 1.0
    for i in range(max(lo, 1), hi):
        for s in syms:
            vals[s] *= data[s][i] / data[s][i - 1]
        tot = sum(vals.values())
        r = tot / prev - 1
        if i == max(lo, 1):
            r -= sum(cost.trade_cost(1 / len(syms)) for _ in syms)
        out.append(r)
        prev = tot
    return out


def metrics(r: list[float], periods: int) -> dict:
    n = len(r)
    if n < 2:
        return {"n": n, "total": 0.0, "cagr": 0.0, "sharpe": 0.0, "max_dd": 0.0, "t_stat": 0.0, "ann_vol": 0.0}
    eq = peak = 1.0
    mdd = 0.0
    for x in r:
        eq *= 1 + x
        peak = max(peak, eq)
        mdd = max(mdd, 1 - eq / peak)
    mu = sum(r) / n
    sd = math.sqrt(sum((x - mu) ** 2 for x in r) / (n - 1))
    return {"n": n, "total": eq - 1, "cagr": (eq ** (periods / n) - 1) if eq > 0 else -1.0,
            "sharpe": mu / sd * math.sqrt(periods) if sd > 0 else 0.0, "max_dd": mdd,
            "t_stat": mu / sd * math.sqrt(n) if sd > 0 else 0.0, "ann_vol": sd * math.sqrt(periods)}


def block_bootstrap_ci(r: list[float], periods: int, seed: int = SEED, n_boot: int = 1000, block: int = 10):
    if len(r) < block * 3:
        return [None, None]
    rng, n, out = random.Random(seed), len(r), []
    for _ in range(n_boot):
        s: list[float] = []
        while len(s) < n:
            k = rng.randrange(0, n - block + 1)
            s.extend(r[k:k + block])
        out.append(sum(s[:n]) / n * periods)
    out.sort()
    return [out[int(0.025 * n_boot)], out[int(0.975 * n_boot)]]


def z_for_p(p: float) -> float:
    lo, hi = 0.0, 10.0
    for _ in range(60):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if math.erfc(mid / math.sqrt(2)) > p else (lo, mid)
    return hi


# --------------------------------------------------------------- experiment

def run_one(market: str, hkey: str, data: dict, dates: list[str], total_trials: int) -> dict:
    h, cost, periods = HYP[hkey], COSTS[market], UNIVERSES[market]["periods"]
    grid = h.grids[market]
    n = len(dates)
    warm = 260 if market != "crypto" else 120
    hold_lo = int(n * (1 - HOLDOUT_FRAC))
    if hold_lo - warm < N_FOLDS * 60:
        return {"market": market, "hypothesis": hkey, "verdict": "insufficient_data", "bars": n}
    edges = [warm + k * (hold_lo - warm) // N_FOLDS for k in range(N_FOLDS + 1)]
    fold_sh = {gi: [] for gi in range(len(grid))}
    fold_ret = {gi: [] for gi in range(len(grid))}
    for gi, p in enumerate(grid):
        for k in range(N_FOLDS):
            r, _, _ = simulate(data, h.fn, p, edges[k], edges[k + 1], cost, periods)
            fold_ret[gi].append(r)
            fold_sh[gi].append(metrics(r, periods)["sharpe"])
    # walk-forward OOS: params for fold k chosen on folds < k only
    wf, wf_choice = [], []
    for k in range(1, N_FOLDS):
        best = max(range(len(grid)), key=lambda g: sum(fold_sh[g][:k]) / k)
        wf.extend(fold_ret[best][k])
        wf_choice.append(grid[best])
    scores = {gi: sum(v) / len(v) for gi, v in fold_sh.items()}
    best = max(scores, key=scores.get)
    chosen = grid[best]
    r, turn, expo = simulate(data, h.fn, chosen, hold_lo, n, cost, periods)
    hold = metrics(r, periods)
    bh = buy_hold(data, hold_lo, n, cost)
    k = min(len(r), len(bh))
    excess = [a - b for a, b in zip(r[-k:], bh[-k:])]
    hold.update(turnover_per_year=turn / max(1, len(r)) * periods, avg_exposure=expo,
                ci95_ann_mean=block_bootstrap_ci(r, periods),
                excess_vs_bh_ci95_ann=block_bootstrap_ci(excess, periods),
                gross_sharpe=metrics(simulate(data, h.fn, chosen, hold_lo, n, cost.scaled(0), periods)[0], periods)["sharpe"])
    wf_m = metrics(wf, periods)
    bh_m = metrics(bh, periods)
    stress = {"costs_x2": metrics(simulate(data, h.fn, chosen, hold_lo, n, cost.scaled(2), periods)[0], periods)["sharpe"],
              "costs_x3": metrics(simulate(data, h.fn, chosen, hold_lo, n, cost.scaled(3), periods)[0], periods)["sharpe"],
              "delay_1_bar": metrics(simulate(data, h.fn, chosen, hold_lo, n, cost, periods, delay=1)[0], periods)["sharpe"]}
    t_needed = z_for_p(0.05 / max(1, total_trials))
    ci, ex = hold["ci95_ann_mean"], hold["excess_vs_bh_ci95_ann"]
    checks = {
        "holdout_sharpe_pos": hold["sharpe"] > 0,
        "beats_buy_hold_sharpe": hold["sharpe"] > bh_m["sharpe"],
        "mean_ci_above_0": ci[0] is not None and ci[0] > 0,
        "excess_ci_above_0": ex[0] is not None and ex[0] > 0,
        "t_above_bonferroni": hold["t_stat"] >= t_needed,
        "walk_forward_oos_pos": wf_m["sharpe"] > 0,
        "survives_costs_x2": stress["costs_x2"] > 0,
    }
    verdict = "supported" if all(checks.values()) else "not_supported"
    return {"market": market, "hypothesis": hkey, "title_ar": h.ar, "source": h.source, "verdict": verdict,
            "checks": checks, "chosen": chosen, "grid": list(grid), "fold_sharpes": {json.dumps(grid[g]): v for g, v in fold_sh.items()},
            "walk_forward": {"choices": wf_choice, **wf_m}, "holdout": hold, "buy_hold_holdout": bh_m,
            "stress": stress, "t_needed": t_needed, "trials_in_run": total_trials,
            "segments": {"warm_until": dates[warm], "dev": [dates[warm], dates[hold_lo - 1]],
                         "holdout": [dates[hold_lo], dates[-1]], "fold_edges": [dates[e] for e in edges[:-1]]}}


# Data-quality limits per market. Tadawul closes ~9-10 calendar days for each Eid, so a
# gap there is a holiday, not missing data; crypto trades every day.
QUALITY = {"saudi": {"max_gap_days": 16, "max_jump": 0.40}, "us": {"max_gap_days": 6, "max_jump": 0.40},
           "crypto": {"max_gap_days": 2, "max_jump": 1.00}}


def validate(dates: list[str], closes: dict, max_gap_days: int = 7, max_jump: float = 0.5) -> tuple[list[str], set]:
    """Problems found (with dates) and the symbols whose series look broken. Nothing is patched:
    a broken symbol is excluded from the universe and the exclusion is recorded."""
    issues, bad = [], set()
    ds = [date.fromisoformat(d) for d in dates]
    gaps = [(a.isoformat(), (b - a).days) for a, b in zip(ds, ds[1:]) if (b - a).days > max_gap_days]
    if gaps:
        issues.append(f"{len(gaps)} gaps > {max_gap_days} days: {gaps[:5]}")
    for s, c in closes.items():
        jumps = [(dates[k + 1], round(b / a - 1, 3)) for k, (a, b) in enumerate(zip(c, c[1:])) if abs(b / a - 1) > max_jump]
        if jumps:
            issues.append(f"{s}: {len(jumps)} daily moves > {max_jump:.0%} {jumps[:3]} (unadjusted corporate action or bad tick)")
            bad.add(s)
    return issues, bad


def code_hash() -> str:
    import titan.research.markets as me
    return hashlib.sha256(inspect.getsource(me).encode()).hexdigest()[:16]


def dataset_hash(dates, closes) -> str:
    return hashlib.sha256(json.dumps({"t": dates, "c": closes}, sort_keys=True).encode()).hexdigest()[:16]


def options_feasibility(dates: list[str], closes: list[float], symbol: str, budget_usd: float,
                        iv_over_rv: float = 1.15, spread_frac: float = 0.10, fee: float = 0.65) -> dict:
    """Model-based (NOT real option quotes): what can a 100 SAR long-call budget buy?
    Every 21 bars: price 30-day calls with Black-Scholes at trailing 20d realized vol x iv_over_rv,
    pick the nearest-to-money strike (1 % grid) whose ask (mid x (1+spread/2)) + fee fits the budget,
    hold to expiry, settle on the actual close. Records all months incl. those with nothing affordable."""
    from titan.research.options import bsm_price
    rows, i = [], 21
    while i + 21 < len(closes):
        S = closes[i]
        r_ = [math.log(closes[k] / closes[k - 1]) for k in range(i - 19, i + 1)]
        m = sum(r_) / 20
        vol = math.sqrt(sum((x - m) ** 2 for x in r_) / 19) * math.sqrt(252) * iv_over_rv
        pick = None
        for pct in range(0, 31):
            K = round(S * (1 + pct / 100), 2)
            mid = bsm_price("call", S, K, 30 / 365, 0.04, vol) * 100
            ask = mid * (1 + spread_frac / 2)
            if ask + fee <= budget_usd and ask >= 5.0:          # ignore sub-$0.05 quotes (untradeable)
                pick = (pct, K, ask)
                break
        if pick:
            payoff = max(0.0, closes[i + 21] - pick[1]) * 100
            rows.append({"date": dates[i], "otm_pct": pick[0], "cost": pick[2] + fee, "payoff": payoff - fee * (payoff > 0)})
        else:
            rows.append({"date": dates[i], "otm_pct": None, "cost": 0.0, "payoff": 0.0})
        i += 21
    traded = [x for x in rows if x["otm_pct"] is not None]
    spent = sum(x["cost"] for x in traded)
    got = sum(x["payoff"] for x in traded)
    return {"symbol": symbol, "budget_usd": round(budget_usd, 2), "months": len(rows), "affordable_months": len(traded),
            "median_otm_pct": sorted(x["otm_pct"] for x in traded)[len(traded) // 2] if traded else None,
            "win_rate": sum(1 for x in traded if x["payoff"] > x["cost"]) / len(traded) if traded else None,
            "total_spent_usd": round(spent, 2), "total_payoff_usd": round(got, 2),
            "return_on_premium": (got / spent - 1) if spent else None,
            "assumptions": f"BSM, IV = {iv_over_rv} x 20d realized vol, r=4%, spread {spread_frac:.0%}, "
                           f"${fee}/contract, 30-day calls, held to expiry. Simulated prices, not real quotes."}


# --------------------------------------------------------------- forward paper tracking
# Pre-registered from run 3 (mkt-v3, GitHub run 48360494186): configurations whose walk-forward OOS
# Sharpe > 0, whose holdout beat buy-and-hold and that survived 2x costs, but that did NOT reach
# statistical significance. They are tracked forward on new, unseen data only: each daily run stores the
# target weights decided from the last close; P&L comes from later closes. No orders, no broker.
FORWARD_CANDIDATES = (
    ("saudi", "dual_momentum", {"look": 189, "hold": 21}),
    ("us", "trend_monthly", {"slow": 150, "every": 10}),
    ("crypto", "trend_monthly", {"slow": 50, "every": 7}),
)


def forward_targets(market: str, dates: list[str], closes: dict) -> list[dict]:
    """Target weights for the next bar, decided with closes up to the last one (state warmed from bar 1)."""
    out = []
    syms = sorted(closes)
    n = len(dates)
    for m, hkey, p in FORWARD_CANDIDATES:
        if m != market:
            continue
        fn, state = HYP[hkey].fn, {"periods": UNIVERSES[market]["periods"]}
        w = {}
        for i in range(1, n + 1):
            w = fn(closes, syms, p, i, state)
        out.append({"market": market, "hypothesis": hkey, "params": p, "asof": dates[-1], "weights": w,
                    "closes": {s: closes[s][-1] for s in syms}})
    return out


def forward_performance(rows: list[dict]) -> list[dict]:
    """Paper P&L of the stored decisions: weights decided at snapshot k earn the move to snapshot k+1,
    minus the same capital-aware costs; compared with holding the equal-weight basket."""
    by: dict[tuple, list] = {}
    for r in rows:
        by.setdefault((r["market"], r["hypothesis"], json.dumps(r["params"], sort_keys=True)), []).append(r)
    res = []
    for (m, h, p), snaps in by.items():
        snaps.sort(key=lambda r: r["asof"])
        cost = COSTS[m]
        eq = bh = 1.0
        prev_w = {}
        for a, b in zip(snaps, snaps[1:]):
            syms = [s for s in a["weights"] if s in b["closes"] and s in a["closes"]]
            if not syms:
                continue
            # every weight change is charged, including exits from symbols no longer in the decision
            tc = sum(cost.trade_cost(abs(a["weights"].get(s, 0.0) - prev_w.get(s, 0.0)))
                     for s in set(prev_w) | set(a["weights"]))
            r = sum(a["weights"][s] * (b["closes"][s] / a["closes"][s] - 1) for s in syms) - tc
            eq *= 1 + r
            bh *= 1 + sum(b["closes"][s] / a["closes"][s] - 1 for s in syms) / len(syms)
            prev_w = a["weights"]
        res.append({"market": m, "hypothesis": h, "params": json.loads(p), "since": snaps[0]["asof"],
                    "last": snaps[-1]["asof"], "snapshots": len(snaps),
                    "paper_return": eq - 1 if len(snaps) > 1 else None,
                    "basket_return": bh - 1 if len(snaps) > 1 else None, "current_weights": snaps[-1]["weights"]})
    return res


# --------------------------------------------------------------- go-live readiness (facts only)
# Gates a configuration must pass before the owner is even asked about live trading. Code cannot
# enable live: these are evidence checks. Changing them is a new version, never after seeing results.
READINESS_VERSION = "golive-v1"
READINESS = {"min_forward_days": 60, "min_forward_snapshots": 40, "max_forward_dd_note": "within account caps"}


def readiness(latest: dict | None, forward: list[dict]) -> list[dict]:
    exps = {(e["market"], e["hypothesis"]): e for e in (latest or {}).get("experiments", [])}
    out = []
    for m, h, p in FORWARD_CANDIDATES:
        e = exps.get((m, h)) or {}
        f = next((x for x in forward if x["market"] == m and x["hypothesis"] == h and x["params"] == p), None)
        days = (date.fromisoformat(f["last"]) - date.fromisoformat(f["since"])).days if f else 0
        checks = {
            "backtest_supported": e.get("verdict") == "supported",
            "forward_days": days >= READINESS["min_forward_days"],
            "forward_snapshots": bool(f) and f["snapshots"] >= READINESS["min_forward_snapshots"],
            "forward_positive": bool(f) and (f["paper_return"] or 0) > 0,
            "licensed_data_feed": m == "crypto",          # Yahoo is unofficial; Saudi/US need a licensed feed
            "broker_paper_connected": False,              # set from the broker probe once IBKR/Binance testnet is up
            "owner_approval": False,                      # only the owner, on his PC; never set by code
        }
        out.append({"market": m, "hypothesis": h, "params": p, "forward_days": days,
                    "forward_return": f["paper_return"] if f else None, "checks": checks,
                    "ready": all(checks.values()), "version": READINESS_VERSION})
    return out


# --------------------------------------------------------------- persistence (append-only)

MKT_SCHEMA = """
CREATE TABLE IF NOT EXISTS mkt_run (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, protocol TEXT, code_hash TEXT, experiments INTEGER,
  supported INTEGER, report TEXT);
CREATE TRIGGER IF NOT EXISTS mkt_run_no_u BEFORE UPDATE ON mkt_run BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS mkt_run_no_d BEFORE DELETE ON mkt_run BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TABLE IF NOT EXISTS mkt_forward (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, market TEXT, hypothesis TEXT, params TEXT, asof TEXT,
  weights TEXT, closes TEXT, UNIQUE(market, hypothesis, params, asof));
CREATE TRIGGER IF NOT EXISTS mkt_fwd_no_u BEFORE UPDATE ON mkt_forward BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS mkt_fwd_no_d BEFORE DELETE ON mkt_forward BEGIN SELECT RAISE(ABORT,'append-only'); END;
"""


def ensure_schema(store) -> None:
    store.executescript(MKT_SCHEMA)     # portable: SQLite or PostgreSQL (titan.store.pg translates)


def record_run(store, rep: dict) -> int:
    """Every run is kept, whatever its verdicts."""
    ensure_schema(store)
    sup = sum(1 for e in rep["experiments"] if e["verdict"] == "supported")
    cur = store.exec("INSERT INTO mkt_run(created,protocol,code_hash,experiments,supported,report) VALUES(?,?,?,?,?,?)",
                     (rep["run_at"], rep["protocol"], rep["code_hash"], len(rep["experiments"]), sup,
                      json.dumps(rep, default=str).replace("NaN", "null")))
    for f in rep.get("forward", []):
        store.exec("INSERT OR IGNORE INTO mkt_forward(created,market,hypothesis,params,asof,weights,closes) "
                   "VALUES(?,?,?,?,?,?,?)", (rep["run_at"], f["market"], f["hypothesis"],
                                             json.dumps(f["params"], sort_keys=True), f["asof"],
                                             json.dumps(f["weights"]), json.dumps(f["closes"])))
    return cur.lastrowid


def forward_rows(store) -> list[dict]:
    ensure_schema(store)
    return [{**r, "params": json.loads(r["params"]), "weights": json.loads(r["weights"]),
             "closes": json.loads(r["closes"])}
            for r in store.q("SELECT market, hypothesis, params, asof, weights, closes FROM mkt_forward ORDER BY asof")]


def latest_runs(store, limit: int = 10) -> list[dict]:
    ensure_schema(store)
    return store.q("SELECT id, created, protocol, code_hash, experiments, supported FROM mkt_run "
                   "ORDER BY id DESC LIMIT ?", (limit,))


def latest_report(store) -> dict | None:
    ensure_schema(store)
    row = store.one("SELECT report FROM mkt_run ORDER BY id DESC LIMIT 1")
    return json.loads(row) if row else None


# --------------------------------------------------------------- driver

def load_market(market: str):
    from titan.market import history as H
    u = UNIVERSES[market]
    got, errors = [], {}
    for s in u["symbols"]:
        try:
            got.append(H.yahoo_daily(s, u["start"]) if u["kind"] == "yahoo" else H.binance_daily(s, u["start"]))
        except H.HistoryError as e:
            errors[s] = str(e)[:300]
    return got, errors


def run_all(loader=load_market, markets=("saudi", "us", "crypto")) -> dict:
    total_trials = sum(len(h.grids[m]) for m in markets for h in HYPOTHESES)
    report = {"protocol": PROTOCOL_VERSION, "code_hash": code_hash(), "seed": SEED,
              "run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "trials_in_run": total_trials,
              "costs": {m: asdict(COSTS[m]) for m in markets}, "markets": {}, "experiments": []}
    for m in markets:
        series, errors = loader(m)
        from titan.market.history import align
        info = {"requested": UNIVERSES[m]["symbols"], "errors": errors, "series": [s.as_dict() for s in series]}
        report["markets"][m] = info
        if errors or not series:
            for h in HYPOTHESES:
                report["experiments"].append({"market": m, "hypothesis": h.key, "verdict": "data_unavailable",
                                              "notes": f"missing: {sorted(errors)}"})
            continue
        al = align(series)
        q = QUALITY[m]
        # Point-in-time data cleaning (review on PR #35): the exclusion decision may only use data from
        # BEFORE the holdout. A broken series found there is dropped once, recorded, and the whole
        # cleaning pass is declared. Any problem found inside the holdout quarantines the market: the
        # holdout must never decide which symbols are in the universe.
        hold_lo = int(len(al["dates"]) * (1 - HOLDOUT_FRAC))
        pre = {s: c[:hold_lo] for s, c in al["closes"].items()}
        pre_issues, pre_bad = validate(al["dates"][:hold_lo], pre, **q)
        all_issues, all_bad = validate(al["dates"], al["closes"], **q)
        info["first_pass_issues"] = all_issues
        info["cleaning_pass"] = {"uses_data_until": al["dates"][hold_lo - 1], "issues": pre_issues,
                                 "excluded": sorted(pre_bad)}
        issues = []
        if pre_bad and len(pre_bad) < len(series) // 2:
            info["excluded"] = sorted(pre_bad)
            series = [s for s in series if s.symbol not in pre_bad]
            al = align(series)
        elif pre_bad:
            issues.append(f"pre-holdout: too many broken series {sorted(pre_bad)}")
        late = sorted(all_bad - pre_bad)
        if late:
            info["quarantined"] = late
            issues.append(f"holdout-period quality failure in {late}; market quarantined (no holdout-based exclusion)")
        gap_issues = [x for x in validate(al["dates"], {}, **q)[0]]
        issues += gap_issues
        info.update(aligned_bars=len(al["dates"]), first=al["dates"][0], last=al["dates"][-1],
                    universe=sorted(al["closes"]), dataset_hash=dataset_hash(al["dates"], al["closes"]), issues=issues)
        if issues:
            for h in HYPOTHESES:
                report["experiments"].append({"market": m, "hypothesis": h.key, "verdict": "invalid_data",
                                              "notes": "; ".join(issues)[:300]})
            continue
        report.setdefault("forward", []).extend(forward_targets(m, al["dates"], al["closes"]))
        bh_full = metrics(buy_hold(al["closes"], 1, len(al["dates"]), COSTS[m]), UNIVERSES[m]["periods"])
        info["buy_hold_full_period"] = bh_full
        for h in HYPOTHESES:
            report["experiments"].append(run_one(m, h.key, al["closes"], al["dates"], total_trials))
        if m == "us":
            budget = 100 / SAR_PER_USD
            report["options_research"] = [
                options_feasibility(al["dates"], al["raw"][s], s, budget) for s in ("SPY", "QQQ", "IWM")
                if s in al["raw"]]
    return report


def to_markdown(rep: dict) -> str:
    L = [f"# Market research run {rep['run_at']}", "",
         f"Protocol `{rep['protocol']}`, code `{rep['code_hash']}`, seed {rep['seed']}, "
         f"{rep['trials_in_run']} grid points in the Bonferroni family. Research only; PAPER only.", "",
         "## Data", "", "| Market | Universe | Bars | Range | Dataset hash | Excluded (broken data) | Remaining problems |",
         "|---|---|---|---|---|---|---|"]
    for m, i in rep["markets"].items():
        probs = "; ".join(i.get("issues", [])) or ("missing: " + ", ".join(i["errors"]) if i.get("errors") else "none")
        L.append(f"| {m} | {', '.join(i.get('universe', []))} | {i.get('aligned_bars', 0)} | {i.get('first', '-')} .. "
                 f"{i.get('last', '-')} | `{i.get('dataset_hash', '-')}` | {', '.join(i.get('excluded', [])) or 'none'} | {probs} |")
    fp = [f"- {m}: {x}" for m, i in rep["markets"].items() for x in i.get("first_pass_issues", [])]
    if fp:
        L += ["", "First-pass data findings:", ""] + fp
    L += ["", "## Experiments (holdout = last 25 %, net of costs)", "",
          "| Market | Hypothesis | Verdict | Chosen | WF-OOS Sharpe | Holdout Sharpe | B&H Sharpe | Holdout CAGR | Max DD | Costs x2 | Gross Sharpe | Failed checks |",
          "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for e in rep["experiments"]:
        if "holdout" not in e:
            L.append(f"| {e['market']} | {e['hypothesis']} | {e['verdict']} | - | - | - | - | - | - | - | - | - |")
            continue
        h = e["holdout"]
        L.append(f"| {e['market']} | {e['hypothesis']} | **{e['verdict']}** | `{json.dumps(e['chosen'])}` | "
                 f"{e['walk_forward']['sharpe']:.2f} | {h['sharpe']:.2f} | {e['buy_hold_holdout']['sharpe']:.2f} | "
                 f"{h['cagr']:.1%} | {h['max_dd']:.1%} | {e['stress']['costs_x2']:.2f} | {h['gross_sharpe']:.2f} | "
                 f"{', '.join(k for k, v in e['checks'].items() if not v) or '-'} |")
    if rep.get("options_research"):
        L += ["", "## US options, 100 SAR long-call budget (model-based, not real quotes)", "",
              "| Underlying | Months | Affordable | Median OTM | Win rate | Spent $ | Payoff $ | Return on premium |",
              "|---|---|---|---|---|---|---|---|"]
        for o in rep["options_research"]:
            rp = f"{o['return_on_premium']:.0%}" if o["return_on_premium"] is not None else "-"
            wr = f"{o['win_rate']:.0%}" if o["win_rate"] is not None else "-"
            L.append(f"| {o['symbol']} | {o['months']} | {o['affordable_months']} | {o['median_otm_pct']}% | {wr} | "
                     f"{o['total_spent_usd']} | {o['total_payoff_usd']} | {rp} |")
        L += ["", rep["options_research"][0]["assumptions"]]
    L += ["", "## Costs used", ""] + [f"- **{m}**: {c['source']}; sleeve {c['sleeve']:.0f}" for m, c in rep["costs"].items()]
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="research-out")
    ap.add_argument("--markets", default="saudi,us,crypto")
    a = ap.parse_args(argv)
    os.makedirs(a.out, exist_ok=True)
    rep = run_all(markets=tuple(a.markets.split(",")))
    with open(os.path.join(a.out, "report.json"), "w", encoding="utf-8") as f:
        json.dump(rep, f, indent=1, default=str)
    md = to_markdown(rep)
    with open(os.path.join(a.out, "report.md"), "w", encoding="utf-8") as f:
        f.write(md)
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
