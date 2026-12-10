"""Research laboratory (issue #11): hypothesis catalog, point-in-time
dataset snapshots, an append-only experiment ledger, chronological
validation with an untouched holdout, baselines, multiple-testing
accounting, bootstrap uncertainty and a stress lab.

Research only. Nothing here can reach the execution gateway: the module
imports no broker, gateway or runtime code (enforced by a test).
Inspired by publicly documented methods (sources per hypothesis); it does
not claim to replicate any firm's proprietary strategies or returns.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import random
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Callable

LAB_SCHEMA = """
CREATE TABLE IF NOT EXISTS lab_dataset (
  hash TEXT PRIMARY KEY, created TEXT, source TEXT, symbols TEXT, interval TEXT, start TEXT, "end" TEXT,
  bars INTEGER, gaps INTEGER, provenance TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS lab_experiment (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, hypothesis TEXT, dataset_hash TEXT, code_hash TEXT,
  seed INTEGER, grid TEXT, chosen TEXT, folds TEXT, holdout TEXT, baselines TEXT, stress TEXT,
  trials INTEGER, verdict TEXT, notes TEXT, batch TEXT);
CREATE TRIGGER IF NOT EXISTS lab_exp_no_u BEFORE UPDATE ON lab_experiment BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS lab_exp_no_d BEFORE DELETE ON lab_experiment BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TABLE IF NOT EXISTS lab_holdout_access (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, symbols TEXT, interval TEXT, seen_start TEXT, seen_end TEXT,
  hypothesis TEXT, batch TEXT, mode TEXT, experiment_id INTEGER, dataset_hash TEXT);
CREATE TRIGGER IF NOT EXISTS lab_ho_no_u BEFORE UPDATE ON lab_holdout_access BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS lab_ho_no_d BEFORE DELETE ON lab_holdout_access BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TABLE IF NOT EXISTS lab_batch (
  batch TEXT PRIMARY KEY, created TEXT, dataset_hash TEXT, hypotheses TEXT, catalog_version TEXT);
CREATE TRIGGER IF NOT EXISTS lab_batch_no_u BEFORE UPDATE ON lab_batch BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS lab_batch_no_d BEFORE DELETE ON lab_batch BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TABLE IF NOT EXISTS lab_batch_done (batch TEXT PRIMARY KEY, completed TEXT);
"""

# --------------------------------------------------------------- catalog


@dataclass(frozen=True)
class Hypothesis:
    key: str
    title_ar: str
    title_en: str
    source: str
    assumptions: str
    data: str                     # what it needs
    falsify: str                  # what would reject it
    needs: tuple[str, ...]        # data keys: "crypto_daily" or unavailable ones
    tradable_now: bool            # within current permissions (long-only spot)
    grid: tuple[dict, ...] = ()


CATALOG: tuple[Hypothesis, ...] = (
    Hypothesis("ts_trend", "اتباع الاتجاه الزمني", "Time-series trend",
               "https://www.aqr.com/Insights/Research/Journal-Article/A-Century-of-Evidence-on-Trend-Following-Investing",
               "Past returns over weeks-months persist; long when fast MA > slow MA, else cash.",
               "Daily closes, point-in-time.", "Holdout net Sharpe <= 0, or not above buy-and-hold, or bootstrap CI includes 0.",
               ("crypto_daily",), True,
               ({"fast": 10, "slow": 50}, {"fast": 20, "slow": 100}, {"fast": 5, "slow": 30})),
    Hypothesis("ts_trend_volregime", "اتجاه مع مرشح تقلب", "Trend with volatility-regime filter",
               "https://www.man.com/ahl",
               "Trend works better outside high-volatility regimes; trade only when 20d vol < trailing median.",
               "Daily closes.", "Filtered holdout Sharpe not above unfiltered trend.",
               ("crypto_daily",), True,
               ({"fast": 10, "slow": 50, "vol": 20}, {"fast": 20, "slow": 100, "vol": 20})),
    Hypothesis("xs_momentum", "الزخم المقطعي", "Cross-sectional momentum",
               "https://www.aqr.com/Insights/Research/Journal-Article/Value-and-Momentum-Everywhere",
               "Assets with stronger past returns keep outperforming; hold the top asset weekly if its lookback return > 0.",
               "Daily closes for >= 4 assets (small universe = low power).",
               "Holdout Sharpe <= 0 or below equal-weight buy-and-hold.",
               ("crypto_daily",), True,
               ({"look": 30, "hold": 7}, {"look": 60, "hold": 7}, {"look": 14, "hold": 7})),
    Hypothesis("pairs_btc_eth", "علاقة إحصائية BTC/ETH", "BTC/ETH spread mean reversion",
               "https://www.twosigma.com/businesses/investment-management/",
               "Log-spread z-score mean-reverts; long-short. Research only: shorting is not permitted.",
               "Daily closes BTCUSDT, ETHUSDT.", "Holdout Sharpe <= 0 or spread not stationary-like (half-life > window).",
               ("crypto_daily",), False,
               ({"win": 60, "z": 2.0}, {"win": 30, "z": 1.5})),
    Hypothesis("vol_managed", "تعرض مُدار بالتقلب", "Volatility-managed exposure",
               "https://doi.org/10.1111/jofi.12513",
               "Moreira & Muir (2017, JF): scaling exposure by inverse recent variance raises Sharpe. Long-only BTC, "
               "weight = min(1, target vol / trailing realized vol), decided at the previous close; no leverage.",
               "Daily closes BTCUSDT.", "Holdout Sharpe not above buy-and-hold BTC, or paired excess CI includes 0.",
               ("crypto_daily",), True,
               ({"target": 0.4, "win": 20}, {"target": 0.6, "win": 20}, {"target": 0.4, "win": 30})),
    Hypothesis("st_reversal", "ارتداد قصير المدى", "Short-horizon reversal",
               "https://doi.org/10.1111/j.1540-6261.1990.tb05110.x",
               "Jegadeesh (1990, JF) short-term reversal in equities; crypto evidence leans the other way "
               "(Liu, Tsyvinski & Zhu 2022, JF, doi 10.1111/jofi.13119). Long assets after a sharp k-day drop, "
               "hold h days, equal weight.",
               "Daily closes for the 4 majors.", "Holdout Sharpe <= 0 or not above equal-weight buy-and-hold.",
               ("crypto_daily",), True,
               ({"k": 3, "drop": 0.08, "hold": 3}, {"k": 5, "drop": 0.12, "hold": 3}, {"k": 3, "drop": 0.12, "hold": 5})),
    Hypothesis("value_factor", "عامل القيمة", "Value factor",
               "https://www.aqr.com/Insights/Research/Journal-Article/Value-and-Momentum-Everywhere",
               "Cheap assets (book/price) outperform.", "Point-in-time fundamentals with filing dates, delisted names.",
               "Unavailable until a licensed point-in-time fundamentals dataset exists.",
               ("pit_fundamentals",), False),
    Hypothesis("ml_vs_baseline", "تعلم آلي مقابل خط أساس بسيط", "ML vs simple baseline",
               "https://www.ted.com/talks/jim_simons_the_mathematician_who_cracked_wall_street",
               "A model must beat simple trend and buy-and-hold net of costs on untouched data.",
               "Feature store with leakage controls; more history than currently held.",
               "Deferred: minimal-dependency policy and insufficient history.", ("feature_store",), False),
)

HYP = {h.key: h for h in CATALOG}

# --------------------------------------------------------------- market evidence matrix
# Facts only. "available" means data the system can actually fetch today without
# paid services or owner credentials. Fees are the modelled assumptions, not quotes.
MARKETS: tuple[dict, ...] = (
    {"key": "crypto_spot", "ar": "العملات الرقمية (فوري)", "en": "Crypto spot",
     "data": "available: Binance public klines/book ticker (no key)", "entitlement": "public market data",
     "execution": "paper simulator; Binance Spot testnet when owner adds testnet keys",
     "costs": "modelled 10 bps fee + 5 bps slippage per side", "hypotheses": ["ts_trend", "ts_trend_volregime",
                                                                         "xs_momentum", "pairs_btc_eth",
                                                                         "vol_managed", "st_reversal"]},
    {"key": "crypto_futures", "ar": "العقود الآجلة للعملات", "en": "Crypto USD-M futures",
     "data": "public data exists (Binance fapi) — not wired yet", "entitlement": "public market data",
     "execution": "not permitted: leverage needs an explicit owner configuration (cap 3x)",
     "costs": "not modelled (funding not yet included)", "hypotheses": []},
    {"key": "us_equities", "ar": "الأسهم الأمريكية", "en": "US equities",
     "data": "research only: Yahoo chart v8 daily adjusted closes (unofficial, delayed); see docs/research",
     "entitlement": "none (free, personal-use terms)",
     "execution": "IBKR paper not connected (needs IB Gateway login)",
     "costs": "modelled in research/markets.py: IBKR Fixed USD 1 min/order + 3 bps", "hypotheses": []},
    {"key": "us_options", "ar": "الأوبشن الأمريكي", "en": "US options",
     "data": "unavailable: no options chain/IV source", "entitlement": "none",
     "execution": "IBKR only; 100 SAR premium cap, long + limit", "costs": "~0.65 USD/contract (to verify)",
     "hypotheses": []},
    {"key": "saudi_equities", "ar": "الأسهم السعودية", "en": "Saudi equities",
     "data": "research only: Yahoo chart v8 daily (unofficial, delayed); live use needs a licensed provider (e.g. SAHMK)",
     "entitlement": "none (free, personal-use terms)",
     "execution": "disabled: no verified authorized broker API",
     "costs": "modelled in research/markets.py: 0.155% + 15% VAT + 10 bps", "hypotheses": []},
    {"key": "fx", "ar": "العملات الأجنبية", "en": "FX",
     "data": "unavailable: no provider selected", "entitlement": "none",
     "execution": "no broker selected", "costs": "not modelled", "hypotheses": []},
)


def rank_candidates(latest: dict) -> list[dict]:
    """Rank by reproducible net-of-cost evidence and uncertainty: the lower bound
    of the bootstrap CI first, then holdout Sharpe. Unsupported ones are listed
    but flagged; nothing here is routed to execution."""
    rows = []
    for k, e in latest.items():
        ho = e.get("holdout") or {}
        ci = ho.get("ci95_ann_mean") or [None, None]
        rows.append({"hypothesis": k, "verdict": e.get("verdict"), "ci_low": ci[0], "sharpe": ho.get("sharpe"),
                     "t": ho.get("t_stat"), "t_needed": ho.get("t_needed_after_trials"), "n": ho.get("n"),
                     "bh_sharpe": ((e.get("baselines") or {}).get("buy_hold") or {}).get("sharpe"),
                     "ex_low": (ho.get("excess_vs_bh_ci95_ann") or [None])[0], "mode": ho.get("mode", "legacy"),
                     "sortino": (ho.get("scorecard") or {}).get("sortino"),
                     "paper_eligible": bool(ho.get("paper_stage_eligible"))})
    key = lambda r: (r["verdict"] == "supported", r["ci_low"] if r["ci_low"] is not None else -1e9,
                     r["sharpe"] if r["sharpe"] is not None else -1e9)
    return sorted(rows, key=key, reverse=True)


# --------------------------------------------------------------- metrics


# Pre-registered acceptance criteria for promoting a research result to the PAPER stage.
# Versioned; changing them is a new version, never an edit after seeing results.
ACCEPTANCE = {
    "version": "paper-v1",
    "verdict": "supported",                 # holdout gate incl. paired excess CI and Bonferroni
    "min_fold_positive_frac": 0.75,         # validation folds with Sharpe > 0 (chosen params)
    "min_grid_median_score": 0.0,           # parameter sensitivity: neighbours must not be negative
    "min_regime_sharpe": -0.25,             # worst of low/high-volatility halves of the holdout
    "max_holdout_dd": 0.25,
    "min_holdout_trades_proxy_turnover": 2.0,
}


def scorecard(r: list[float], hold: dict, fold_rows: list[dict], chosen: dict, scores: dict, grid: tuple,
              vol_proxy: list[float], periods: int = 365) -> dict:
    """Unified evaluation independent of market: risk-adjusted returns, stability across folds,
    parameter sensitivity and regime split. Inputs are holdout returns + validation results."""
    n = len(r)
    mu = sum(r) / n if n else 0.0
    down = [x for x in r if x < 0]
    dsd = math.sqrt(sum(x * x for x in down) / n) if n else 0.0
    sd = math.sqrt(sum((x - mu) ** 2 for x in r) / (n - 1)) if n > 1 else 0.0
    mine = [f["sharpe"] for f in fold_rows if f["params"] == chosen]
    fs = sorted(scores.values())
    # regime split: holdout bars with trailing volatility below/above its median
    pairs = [(v, x) for v, x in zip(vol_proxy[-n:], r) if v is not None]
    med = sorted(v for v, _ in pairs)[len(pairs) // 2] if pairs else None
    lo_r = [x for v, x in pairs if med is not None and v <= med]
    hi_r = [x for v, x in pairs if med is not None and v > med]
    card = {
        "sharpe": hold.get("sharpe"), "sortino": mu / dsd * math.sqrt(periods) if dsd > 0 else 0.0,
        "ann_vol": sd * math.sqrt(periods), "max_dd": hold.get("max_dd"), "turnover": hold.get("turnover"),
        "fold_positive_frac": sum(1 for x in mine if x > 0) / len(mine) if mine else 0.0,
        "fold_sharpe_sd": (math.sqrt(sum((x - sum(mine) / len(mine)) ** 2 for x in mine) / (len(mine) - 1))
                           if len(mine) > 1 else 0.0),
        "grid_median_score": fs[len(fs) // 2] if fs else 0.0, "grid_size": len(grid),
        "regime_low_vol_sharpe": metrics(lo_r)["sharpe"], "regime_high_vol_sharpe": metrics(hi_r)["sharpe"],
    }
    checks = {
        "fold_stability": card["fold_positive_frac"] >= ACCEPTANCE["min_fold_positive_frac"],
        "param_sensitivity": card["grid_median_score"] > ACCEPTANCE["min_grid_median_score"],
        "regimes": min(card["regime_low_vol_sharpe"], card["regime_high_vol_sharpe"]) >= ACCEPTANCE["min_regime_sharpe"],
        "drawdown": (card["max_dd"] or 1) <= ACCEPTANCE["max_holdout_dd"],
        "activity": (card["turnover"] or 0) >= ACCEPTANCE["min_holdout_trades_proxy_turnover"],
    }
    card["checks"], card["acceptance_version"] = checks, ACCEPTANCE["version"]
    return card


def metrics(rets: list[float], periods: int = 365, turnover: float = 0.0, exposure: float = 0.0) -> dict:
    n = len(rets)
    if n < 2:
        return {"n": n, "total": 0.0, "sharpe": 0.0, "max_dd": 0.0, "turnover": turnover, "exposure": exposure, "t_stat": 0.0}
    eq, peak, mdd = 1.0, 1.0, 0.0
    for r in rets:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = max(mdd, 1 - eq / peak)
    mu = sum(rets) / n
    sd = math.sqrt(sum((x - mu) ** 2 for x in rets) / (n - 1))
    sharpe = mu / sd * math.sqrt(periods) if sd > 0 else 0.0
    return {"n": n, "total": eq - 1, "cagr": eq ** (periods / n) - 1 if eq > 0 else -1.0, "sharpe": sharpe,
            "max_dd": mdd, "turnover": turnover, "exposure": exposure, "t_stat": mu / sd * math.sqrt(n) if sd > 0 else 0.0}


def bootstrap_ci(rets: list[float], seed: int, n_boot: int = 500, block: int = 10, periods: int = 365) -> tuple[float, float]:
    """Stationary-ish block bootstrap of the annualized mean return (95%)."""
    if len(rets) < block * 3:
        return (float("nan"), float("nan"))
    rng = random.Random(seed)
    n = len(rets)
    out = []
    for _ in range(n_boot):
        s = []
        while len(s) < n:
            i = rng.randrange(0, n - block + 1)
            s.extend(rets[i:i + block])
        out.append(sum(s[:n]) / n * periods)
    out.sort()
    return (out[int(0.025 * n_boot)], out[int(0.975 * n_boot)])


# --------------------------------------------------------------- strategies (research-only return generators)

def _sma(x, n, i):
    return sum(x[i - n + 1:i + 1]) / n if i >= n - 1 else None


def _vol(c, n, i):
    if i < n:
        return None
    r = [math.log(c[k] / c[k - 1]) for k in range(i - n + 1, i + 1)]
    m = sum(r) / n
    return math.sqrt(sum((x - m) ** 2 for x in r) / (n - 1))


def ts_trend(data: dict, p: dict, lo: int, hi: int, cost: float, sym: str = "BTCUSDT", volfilter: bool = False):
    """Position decided at close i-1, earns return of bar i. Costs on position changes."""
    c = data[sym]
    rets, pos, turn, expo = [], 0.0, 0.0, 0
    vols: list[float] = []
    for i in range(max(lo, 1), hi):
        j = i - 1
        f, s = _sma(c, p["fast"], j), _sma(c, p["slow"], j)
        want = 1.0 if (f is not None and s is not None and f > s) else 0.0
        if volfilter:
            v = _vol(c, p["vol"], j)
            if v is not None:
                vols.append(v)
            med = sorted(vols)[len(vols) // 2] if len(vols) >= 60 else None
            if v is None or med is None or v > med:
                want = 0.0
        tc = abs(want - pos) * cost
        turn += abs(want - pos)
        pos = want
        expo += pos > 0
        rets.append(pos * (c[i] / c[i - 1] - 1) - tc)
    return rets, turn, expo / max(1, len(rets))


def xs_momentum(data: dict, p: dict, lo: int, hi: int, cost: float):
    syms = sorted(data)
    rets, held, turn, expo = [], None, 0.0, 0
    for i in range(max(lo, p["look"] + 1), hi):
        j = i - 1
        if (i - lo) % p["hold"] == 0 or held is None:
            scores = {s: data[s][j] / data[s][j - p["look"]] - 1 for s in syms}
            best = max(scores, key=scores.get)
            new = best if scores[best] > 0 else None
            if new != held:
                turn += (1 if held else 0) + (1 if new else 0)
                tc = cost * ((1 if held else 0) + (1 if new else 0))
            else:
                tc = 0.0
            held = new
        else:
            tc = 0.0
        expo += held is not None
        rets.append((data[held][i] / data[held][i - 1] - 1 if held else 0.0) - tc)
    return rets, turn, expo / max(1, len(rets))


def pairs(data: dict, p: dict, lo: int, hi: int, cost: float):
    a, b = data["BTCUSDT"], data["ETHUSDT"]
    la, lb = [math.log(x) for x in a], [math.log(x) for x in b]
    w = p["win"]
    rets, pos, turn, expo = [], 0.0, 0.0, 0
    for i in range(max(lo, w + 1), hi):
        j = i - 1
        xa, xb = la[j - w + 1:j + 1], lb[j - w + 1:j + 1]
        ma, mb = sum(xa) / w, sum(xb) / w
        beta = sum((u - ma) * (v - mb) for u, v in zip(xa, xb)) / max(1e-12, sum((v - mb) ** 2 for v in xb))
        spread = [u - beta * v for u, v in zip(xa, xb)]
        m = sum(spread) / w
        sd = math.sqrt(sum((x - m) ** 2 for x in spread) / (w - 1)) or 1e-12
        z = (spread[-1] - m) / sd
        want = -1.0 if z > p["z"] else 1.0 if z < -p["z"] else (0.0 if abs(z) < 0.5 else pos)
        tc = abs(want - pos) * cost * 2
        turn += abs(want - pos)
        pos = want
        expo += pos != 0
        ra, rb = a[i] / a[i - 1] - 1, b[i] / b[i - 1] - 1
        rets.append(pos * (ra - beta * rb) / (1 + abs(beta)) - tc)
    return rets, turn, expo / max(1, len(rets))


def vol_managed(data: dict, p: dict, lo: int, hi: int, cost: float, sym: str = "BTCUSDT"):
    c = data[sym]
    w_ = p["win"]
    rets, pos, turn, expo = [], 0.0, 0.0, 0.0
    for i in range(max(lo, w_ + 2), hi):
        r = [c[j] / c[j - 1] - 1 for j in range(i - w_, i)]          # returns known at close i-1
        m = sum(r) / w_
        vol = math.sqrt(sum((x - m) ** 2 for x in r) / (w_ - 1)) * math.sqrt(365)
        want = min(1.0, p["target"] / vol) if vol > 0 else 0.0
        tc = abs(want - pos) * cost
        turn += abs(want - pos)
        pos = want
        expo += pos
        rets.append(pos * (c[i] / c[i - 1] - 1) - tc)
    return rets, turn, expo / max(1, len(rets))


def st_reversal(data: dict, p: dict, lo: int, hi: int, cost: float):
    syms = sorted(data)
    k, hold = p["k"], p["hold"]
    held: dict[str, int] = {}
    rets, turn, expo = [], 0.0, 0
    w_prev = {s: 0.0 for s in syms}
    for i in range(max(lo, k + 2), hi):
        j = i - 1
        for s in syms:
            if held.get(s, 0) > 0:
                held[s] -= 1
            elif data[s][j] / data[s][j - k] - 1 <= -p["drop"]:
                held[s] = hold
        active = [s for s in syms if held.get(s, 0) > 0]
        w = {s: (1.0 / len(syms) if s in active else 0.0) for s in syms}
        tc = sum(abs(w[s] - w_prev[s]) for s in syms) * cost
        turn += sum(abs(w[s] - w_prev[s]) for s in syms)
        w_prev = w
        expo += bool(active)
        rets.append(sum(w[s] * (data[s][i] / data[s][i - 1] - 1) for s in syms) - tc)
    return rets, turn, expo / max(1, len(rets))


GENERATORS: dict[str, Callable] = {
    "ts_trend": lambda d, p, lo, hi, c: ts_trend(d, p, lo, hi, c),
    "ts_trend_volregime": lambda d, p, lo, hi, c: ts_trend(d, p, lo, hi, c, volfilter=True),
    "xs_momentum": xs_momentum,
    "pairs_btc_eth": pairs,
    "vol_managed": lambda d, p, lo, hi, c: vol_managed(d, p, lo, hi, c),
    "st_reversal": st_reversal,
}


def buy_hold(data: dict, lo: int, hi: int, cost: float, syms=None):
    syms = syms or sorted(data)
    out = []
    for i in range(max(lo, 1), hi):
        r = sum(data[s][i] / data[s][i - 1] - 1 for s in syms) / len(syms)
        out.append(r - (cost if i == max(lo, 1) else 0.0))
    return out


# --------------------------------------------------------------- datasets

def dataset_from_bars(bars_by_symbol: dict, interval: str, source: str) -> dict:
    """Align closes on common timestamps; record provenance and hash. No filling of gaps."""
    stamps = None
    for bars in bars_by_symbol.values():
        ts = {b.ts for b in bars}
        stamps = ts if stamps is None else stamps & ts
    stamps = sorted(stamps or [])
    maps = {s: {b.ts: b.close for b in bars} for s, bars in bars_by_symbol.items()}
    closes = {s: [float(m[t]) for t in stamps] for s, m in maps.items()}
    step = (stamps[1] - stamps[0]).total_seconds() if len(stamps) > 1 else 0
    gaps = sum(1 for x, y in zip(stamps, stamps[1:]) if (y - x).total_seconds() != step)
    payload = {"t": [t.astimezone(timezone.utc).isoformat() for t in stamps], "c": closes}
    h = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    return {"hash": h, "source": source, "interval": interval, "symbols": sorted(closes), "bars": len(stamps),
            "t": payload["t"],
            "start": payload["t"][0] if stamps else None, "end": payload["t"][-1] if stamps else None, "gaps": gaps,
            "provenance": {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "closed_bars_only": True, "survivorship": "current listed majors only (biased)"},
            "closes": closes}


def validate_dataset(ds: dict, max_gap_frac: float = 0.01, max_abs_ret: float = 0.6, max_flat_run: int = 5) -> list[str]:
    """Checks run BEFORE any holdout access. Returns problems; empty list = usable."""
    issues = []
    n = ds.get("bars", 0)
    if n and ds.get("gaps", 0) > max_gap_frac * n:
        issues.append(f"{ds['gaps']} timestamp gaps (> {max_gap_frac:.0%} of bars)")
    for sym, c in ds.get("closes", {}).items():
        if any(not (x > 0) or x != x for x in c):
            issues.append(f"{sym}: non-positive or NaN close")
            continue
        big = sum(1 for a, b in zip(c, c[1:]) if abs(b / a - 1) > max_abs_ret)
        if big:
            issues.append(f"{sym}: {big} bar-to-bar moves > {max_abs_ret:.0%} (bad tick or split?)")
        run = longest = 1
        for a, b in zip(c, c[1:]):
            run = run + 1 if a == b else 1
            longest = max(longest, run)
        if longest > max_flat_run:
            issues.append(f"{sym}: {longest} identical closes in a row (stale feed?)")
    return issues


def code_hash() -> str:
    import titan.research.lab as me
    return hashlib.sha256(inspect.getsource(me).encode()).hexdigest()[:16]


# --------------------------------------------------------------- experiment

@dataclass
class ExperimentResult:
    hypothesis: str
    verdict: str
    chosen: dict | None
    folds: list = field(default_factory=list)
    holdout: dict = field(default_factory=dict)
    baselines: dict = field(default_factory=dict)
    stress: dict = field(default_factory=dict)
    trials: int = 0
    notes: str = ""


def run_experiment(hkey: str, ds: dict, seed: int = 7, fee_bps: float = 10, slip_bps: float = 5,
                   n_folds: int = 4, holdout_frac: float = 0.2, prior_trials: int = 0,
                   hold_lo: int | None = None, mode: str = "confirmatory") -> ExperimentResult:
    """mode="confirmatory" may issue a `supported` verdict; any other mode (holdout already
    seen by this hypothesis family) is exploratory and can never be `supported`.
    Use run_and_record() so the holdout-access ledger decides the mode."""
    h = HYP[hkey]
    if "crypto_daily" not in h.needs:
        return ExperimentResult(hkey, "unavailable", None, notes=h.falsify)
    data = ds["closes"]
    n = ds["bars"]
    cost = (fee_bps + slip_bps) / 1e4
    hold_lo = int(n * (1 - holdout_frac)) if hold_lo is None else hold_lo
    warm = 120
    if hold_lo - warm < n_folds * 30:
        return ExperimentResult(hkey, "insufficient_data", None, notes=f"{n} bars")
    gen = GENERATORS[hkey]
    # rolling-origin folds inside the development segment [warm, hold_lo)
    edges = [warm + k * (hold_lo - warm) // (n_folds + 1) for k in range(n_folds + 2)]
    fold_rows, scores = [], {}
    for gi, p in enumerate(h.grid):
        vs = []
        for k in range(1, n_folds + 1):
            lo, hi = edges[k], edges[k + 1]                     # validation window (train = everything before)
            r, t, e = gen(data, p, lo, hi, cost)
            m = metrics(r, turnover=t, exposure=e)
            vs.append(m["sharpe"])
            fold_rows.append({"params": p, "fold": k, "lo": lo, "hi": hi, **{x: m[x] for x in ("sharpe", "total", "max_dd", "n")}})
        scores[gi] = sum(vs) / len(vs)
    trials = prior_trials + len(h.grid)
    best = max(scores, key=scores.get)
    chosen = h.grid[best]
    # untouched holdout: evaluated once, with the configuration chosen on validation only
    r, t, e = gen(data, chosen, hold_lo, n, cost)
    hold = metrics(r, turnover=t, exposure=e)
    hold["ci95_ann_mean"] = bootstrap_ci(r, seed)
    bh_r = buy_hold(data, hold_lo, n, cost)
    k = min(len(r), len(bh_r))
    excess = [a - b for a, b in zip(r[len(r) - k:], bh_r[len(bh_r) - k:])]
    hold["excess_vs_bh_ci95_ann"] = bootstrap_ci(excess, seed)       # paired, same bars, block bootstrap
    hold["excess_vs_bh_ann_mean"] = sum(excess) / k * 365 if k else 0.0
    # exposure-matched benchmark: B&H scaled to the strategy's average exposure on the holdout,
    # separating timing skill from simply holding less (relevant for vol_managed / filters)
    ex_m = [a - e * b for a, b in zip(r[len(r) - k:], bh_r[len(bh_r) - k:])]
    hold["excess_vs_matched_ci95_ann"] = bootstrap_ci(ex_m, seed)
    hold["matched_exposure"] = e
    hold["mode"] = mode
    hold["holdout_bars"] = [hold_lo, n]
    hold["disclosure"] = ("daily returns are serially dependent: 10-bar block bootstrap; trial family = all lab "
                          "hypotheses on this symbol set/interval")
    # multiple-testing: Bonferroni-adjusted t threshold for all trials so far (two-sided 5%)
    z_needed = _z_for_p(0.05 / max(1, trials))
    hold["t_needed_after_trials"] = z_needed
    bh = metrics(bh_r)
    base = {"cash": metrics([0.0] * max(2, n - hold_lo)), "buy_hold": bh}
    stress = {
        "fees_x2": metrics(gen(data, chosen, hold_lo, n, cost * 2)[0])["sharpe"],
        "fees_x3": metrics(gen(data, chosen, hold_lo, n, cost * 3)[0])["sharpe"],
        "delay_1_bar": metrics(_delayed(gen, data, chosen, hold_lo, n, cost))["sharpe"],
        "missing_5pct_bars": metrics(_missing(gen, data, chosen, hold_lo, n, cost, seed))["sharpe"],
    }
    ci_lo = hold["ci95_ann_mean"][0]
    ex_lo = hold["excess_vs_bh_ci95_ann"][0]
    passes = (hold["sharpe"] > 0 and hold["sharpe"] > bh["sharpe"] and ci_lo == ci_lo and ci_lo > 0
              and ex_lo == ex_lo and ex_lo > 0 and hold["t_stat"] >= z_needed and stress["fees_x2"] > 0)
    hold["criteria_met"] = passes
    if mode != "confirmatory":
        verdict = "exploratory"       # holdout already seen by this family: never a fresh `supported`
    else:
        verdict = "supported" if passes else "not_supported"
    notes = "research only; not tradable under current permissions" if not h.tradable_now else ""
    vol_proxy = _vol_proxy(data, n)
    card = scorecard(r, hold, fold_rows, chosen, scores, h.grid, vol_proxy[hold_lo:])
    hold["scorecard"] = card
    hold["paper_stage_eligible"] = (verdict == ACCEPTANCE["verdict"] and all(card["checks"].values())
                                    and h.tradable_now)
    return ExperimentResult(hkey, verdict, chosen, fold_rows, hold, base, stress, trials, notes)


def _vol_proxy(data: dict, n: int, win: int = 20) -> list:
    """Equal-weight trailing 20-bar volatility known at the previous close (no look-ahead)."""
    syms = sorted(data)
    out = [None] * n
    rets = [sum(data[s][i] / data[s][i - 1] - 1 for s in syms) / len(syms) if i else 0.0 for i in range(n)]
    for i in range(win + 1, n):
        w = rets[i - win:i]
        m = sum(w) / win
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / (win - 1))
    return out


def _z_for_p(p: float) -> float:
    lo, hi = 0.0, 10.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if math.erfc(mid / math.sqrt(2)) > p:
            lo = mid
        else:
            hi = mid
    return hi


def _delayed(gen, data, p, lo, hi, cost):
    shifted = {s: [v[0]] + v[:-1] for s, v in data.items()}   # signals one bar later than prices
    r_sig, _, _ = gen(shifted, p, lo, hi, cost)
    return r_sig


def _missing(gen, data, p, lo, hi, cost, seed):
    rng = random.Random(seed)
    keep = [i for i in range(len(next(iter(data.values())))) if i < lo or rng.random() > 0.05]
    d2 = {s: [v[i] for i in keep] for s, v in data.items()}
    lo2 = sum(1 for i in keep if i < lo)
    return gen(d2, p, lo2, len(keep), cost)[0]


# --------------------------------------------------------------- persistence

def save_dataset(store, ds: dict) -> None:
    store.exec("INSERT OR IGNORE INTO lab_dataset(hash,created,source,symbols,interval,start,\"end\",bars,gaps,provenance,payload) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (ds["hash"], datetime.now(timezone.utc).isoformat(timespec="seconds"), ds["source"], json.dumps(ds["symbols"]),
                ds["interval"], ds["start"], ds["end"], ds["bars"], ds["gaps"], json.dumps(ds["provenance"]),
                json.dumps(ds["closes"])))


def record(store, ds: dict, res: ExperimentResult, seed: int, batch: str | None = None) -> int:
    def clean(x):
        return json.loads(json.dumps(x, default=str).replace("NaN", "null"))
    cur = store.exec("INSERT INTO lab_experiment(created,hypothesis,dataset_hash,code_hash,seed,grid,chosen,folds,holdout,"
                     "baselines,stress,trials,verdict,notes,batch) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (datetime.now(timezone.utc).isoformat(timespec="seconds"), res.hypothesis, ds.get("hash"), code_hash(),
                      seed, json.dumps(list(HYP[res.hypothesis].grid)), json.dumps(res.chosen),
                      json.dumps(clean(res.folds)), json.dumps(clean(res.holdout)), json.dumps(clean(res.baselines)),
                      json.dumps(clean(res.stress)), res.trials, res.verdict, res.notes, batch))
    return cur.lastrowid


def prior_trials(store, hkey: str | None = None) -> int:
    """Trials so far; hkey=None counts the whole lab family (used for Bonferroni)."""
    if hkey is None:
        return store.one("SELECT COALESCE(SUM(json_array_length(grid)),0) FROM lab_experiment "
                         "WHERE verdict NOT IN ('unavailable','insufficient_data','invalid_data')") or 0
    return store.one("SELECT COALESCE(SUM(json_array_length(grid)),0) FROM lab_experiment WHERE hypothesis=?", (hkey,)) or 0


# --------------------------------------------------------------- holdout-access ledger
#
# Rules (review #11 / PR #12):
# - Exposure is global: any period any experiment has evaluated (any symbols, any interval) is embargoed.
# - A batch is an immutable manifest (dataset + hypotheses + catalog version) written BEFORE any holdout
#   access. Only hypotheses in that manifest share its holdout; each at most once.
# - Plan + reservation happen in one BEGIN IMMEDIATE transaction, before evaluation, so concurrent
#   processes cannot both get a confirmatory holdout and a crash cannot erase exposure.

CATALOG_VERSION = "v2"   # v2: + vol_managed, st_reversal


def ensure_schema(store) -> None:
    store.executescript(LAB_SCHEMA)
    cols = store.columns("lab_experiment")
    if "batch" not in cols:                       # databases created before batch manifests
        store.exec("ALTER TABLE lab_experiment ADD COLUMN batch TEXT")


def _family(ds: dict) -> tuple[str, str]:
    return json.dumps(sorted(ds["symbols"])), ds["interval"]


def _ts(x: str) -> datetime:
    d = datetime.fromisoformat(x)
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)).astimezone(timezone.utc)


def backfill_legacy_access(store) -> int:
    """Experiments recorded before the ledger existed: conservatively mark each dataset's
    whole range as seen, so those periods can never give a fresh confirmatory verdict."""
    n = 0
    for row in store.q("SELECT DISTINCT e.dataset_hash h, d.symbols, d.interval, d.start, d.\"end\" FROM lab_experiment e "
                       "JOIN lab_dataset d ON d.hash=e.dataset_hash WHERE e.verdict IN ('supported','not_supported') "
                       "AND NOT EXISTS (SELECT 1 FROM lab_holdout_access a WHERE a.dataset_hash=e.dataset_hash)"):
        store.exec("INSERT INTO lab_holdout_access(created,symbols,interval,seen_start,seen_end,hypothesis,batch,mode,"
                   "experiment_id,dataset_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (_now(), json.dumps(sorted(json.loads(row["symbols"]))), row["interval"], row["start"], row["end"],
                    "*", "legacy:" + row["h"], "legacy", None, row["h"]))
        n += 1
    return n


def open_batch(store, ds: dict, hypotheses: list[str], batch: str) -> dict:
    """Write the immutable manifest before any holdout access. Re-opening an existing batch id
    returns its stored manifest (used to resume an interrupted batch)."""
    with store.immediate():
        row = store.one("SELECT batch, dataset_hash, hypotheses, catalog_version FROM lab_batch WHERE batch=?", (batch,))
        if row:
            return {**row, "hypotheses": json.loads(row["hypotheses"])}
        store.exec("INSERT INTO lab_batch(batch,created,dataset_hash,hypotheses,catalog_version) VALUES(?,?,?,?,?)",
                   (batch, _now(), ds["hash"], json.dumps(sorted(hypotheses)), CATALOG_VERSION))
    return {"batch": batch, "dataset_hash": ds["hash"], "hypotheses": sorted(hypotheses),
            "catalog_version": CATALOG_VERSION}


def close_batch(store, batch: str) -> None:
    store.exec("INSERT OR IGNORE INTO lab_batch_done(batch,completed) VALUES(?,?)", (batch, _now()))


def batch_state(store, ds: dict) -> dict:
    """Latest batch for this dataset/catalog: completed, incomplete (resume) or none."""
    row = store.one("SELECT batch, hypotheses FROM lab_batch WHERE dataset_hash=? AND catalog_version=? "
                    "ORDER BY created DESC, rowid DESC LIMIT 1", (ds["hash"], CATALOG_VERSION))
    if not row:
        return {"state": "none"}
    done = store.one("SELECT COUNT(*) FROM lab_batch_done WHERE batch=?", (row["batch"],))
    reserved = {r["hypothesis"] for r in store.q("SELECT hypothesis FROM lab_holdout_access WHERE batch=?", (row["batch"],))}
    recorded = {r["hypothesis"] for r in store.q("SELECT hypothesis FROM lab_experiment WHERE batch=?", (row["batch"],))}
    return {"state": "completed" if done else "incomplete", "batch": row["batch"],
            "hypotheses": json.loads(row["hypotheses"]), "reserved": reserved, "recorded": recorded}


def holdout_plan(store, ds: dict, batch: str, hkey: str | None = None, holdout_frac: float = 0.2,
                 min_fresh: int = 60, warm: int = 120, n_folds: int = 4) -> dict:
    """Where the holdout starts and whether it may be confirmatory (read-only)."""
    n = ds["bars"]
    std = int(n * (1 - holdout_frac))
    man = store.one("SELECT dataset_hash, hypotheses FROM lab_batch WHERE batch=?", (batch,))
    in_manifest = bool(man) and man["dataset_hash"] == ds["hash"] and (hkey is None or hkey in json.loads(man["hypotheses"]))
    if hkey is not None and store.one("SELECT COUNT(*) FROM lab_holdout_access WHERE batch=? AND hypothesis=?", (batch, hkey)):
        return {"hold_lo": std, "mode": "exploratory", "seen_until": None,
                "reason": "hypothesis already evaluated (or interrupted) in this batch"}
    if hkey is not None and not in_manifest:
        exempt = None      # unplanned hypothesis / dataset: no batch exemption at all
    else:
        exempt = batch
    rows = (store.q("SELECT seen_end FROM lab_holdout_access") if exempt is None else
            store.q("SELECT seen_end FROM lab_holdout_access WHERE batch<>?", (exempt,)))
    seen_dt = max((_ts(r["seen_end"]) for r in rows if r["seen_end"]), default=None)
    seen = seen_dt.isoformat() if seen_dt else None
    if hkey is not None and not in_manifest and not seen:
        return {"hold_lo": std, "mode": "exploratory", "seen_until": None, "reason": "hypothesis not in batch manifest"}
    if not seen:
        return {"hold_lo": std, "mode": "confirmatory", "seen_until": None, "reason": "first look at this period"}
    ts = ds.get("t")
    if ts:
        idx = next((i for i, t in enumerate(ts) if _ts(t) > seen_dt), n)
        if n - idx >= min_fresh and idx - warm >= n_folds * 30 and (hkey is None or in_manifest):
            return {"hold_lo": idx, "mode": "confirmatory", "seen_until": seen,
                    "reason": f"fresh unseen period after {seen} ({n - idx} bars)"}
    return {"hold_lo": std, "mode": "exploratory", "seen_until": seen,
            "reason": f"holdout overlaps periods already evaluated (seen until {seen})"}


def batch_family_trials(store) -> int:
    """Bonferroni family for one batch: all earlier trials plus every grid point the
    frozen catalog will try in this batch (order-independent)."""
    return prior_trials(store) + sum(len(h.grid) for h in CATALOG if "crypto_daily" in h.needs)


def run_and_record(store, ds: dict, hkey: str, seed: int, batch: str,
                   family_trials: int | None = None) -> ExperimentResult:
    """The only supported entry point for persisted research. Callers open the batch
    manifest first (open_batch); a hypothesis outside it is exploratory."""
    backfill_legacy_access(store)
    problems = validate_dataset(ds)
    if problems:                          # rejected before touching the holdout: no exposure recorded
        res = ExperimentResult(hkey, "invalid_data", None, notes="; ".join(problems)[:500])
        record(store, ds, res, seed, batch)
        return res
    with store.immediate():
        plan = holdout_plan(store, ds, batch, hkey)
        if hkey in GENERATORS:          # reserve exposure before evaluating
            ts = ds.get("t") or []
            start = ts[plan["hold_lo"]] if plan["hold_lo"] < len(ts) else ds["start"]
            syms, iv = _family(ds)
            store.exec("INSERT INTO lab_holdout_access(created,symbols,interval,seen_start,seen_end,hypothesis,batch,mode,"
                       "experiment_id,dataset_hash) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (_now(), syms, iv, start, ds["end"], hkey, batch, plan["mode"], None, ds["hash"]))
    base = (family_trials - len(HYP[hkey].grid)) if family_trials is not None else prior_trials(store)
    res = run_experiment(hkey, ds, seed=seed, prior_trials=max(0, base), hold_lo=plan["hold_lo"], mode=plan["mode"])
    res.notes = (res.notes + "; " if res.notes else "") + plan["reason"]
    record(store, ds, res, seed, batch)
    return res


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
