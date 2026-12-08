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
  hash TEXT PRIMARY KEY, created TEXT, source TEXT, symbols TEXT, interval TEXT, start TEXT, end TEXT,
  bars INTEGER, gaps INTEGER, provenance TEXT, payload TEXT);
CREATE TABLE IF NOT EXISTS lab_experiment (
  id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, hypothesis TEXT, dataset_hash TEXT, code_hash TEXT,
  seed INTEGER, grid TEXT, chosen TEXT, folds TEXT, holdout TEXT, baselines TEXT, stress TEXT,
  trials INTEGER, verdict TEXT, notes TEXT);
CREATE TRIGGER IF NOT EXISTS lab_exp_no_u BEFORE UPDATE ON lab_experiment BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS lab_exp_no_d BEFORE DELETE ON lab_experiment BEGIN SELECT RAISE(ABORT,'append-only'); END;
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
                                                                         "xs_momentum", "pairs_btc_eth"]},
    {"key": "crypto_futures", "ar": "العقود الآجلة للعملات", "en": "Crypto USD-M futures",
     "data": "public data exists (Binance fapi) — not wired yet", "entitlement": "public market data",
     "execution": "not permitted: leverage needs an explicit owner configuration (cap 3x)",
     "costs": "not modelled (funding not yet included)", "hypotheses": []},
    {"key": "us_equities", "ar": "الأسهم الأمريكية", "en": "US equities",
     "data": "unavailable: Stooq now bot-checks; Alpha Vantage needs a free key", "entitlement": "none yet",
     "execution": "IBKR paper not connected (needs IB Gateway login)", "costs": "not modelled", "hypotheses": []},
    {"key": "us_options", "ar": "الأوبشن الأمريكي", "en": "US options",
     "data": "unavailable: no options chain/IV source", "entitlement": "none",
     "execution": "IBKR only; 100 SAR premium cap, long + limit", "costs": "~0.65 USD/contract (to verify)",
     "hypotheses": []},
    {"key": "saudi_equities", "ar": "الأسهم السعودية", "en": "Saudi equities",
     "data": "unavailable: needs licensed provider (e.g. SAHMK)", "entitlement": "none",
     "execution": "disabled: no verified authorized broker API", "costs": "not modelled", "hypotheses": []},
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
                     "bh_sharpe": ((e.get("baselines") or {}).get("buy_hold") or {}).get("sharpe")})
    key = lambda r: (r["verdict"] == "supported", r["ci_low"] if r["ci_low"] is not None else -1e9,
                     r["sharpe"] if r["sharpe"] is not None else -1e9)
    return sorted(rows, key=key, reverse=True)


# --------------------------------------------------------------- metrics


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
            i = rng.randrange(0, n - block)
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


GENERATORS: dict[str, Callable] = {
    "ts_trend": lambda d, p, lo, hi, c: ts_trend(d, p, lo, hi, c),
    "ts_trend_volregime": lambda d, p, lo, hi, c: ts_trend(d, p, lo, hi, c, volfilter=True),
    "xs_momentum": xs_momentum,
    "pairs_btc_eth": pairs,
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
    payload = {"t": [t.isoformat() for t in stamps], "c": closes}
    h = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:16]
    return {"hash": h, "source": source, "interval": interval, "symbols": sorted(closes), "bars": len(stamps),
            "start": payload["t"][0] if stamps else None, "end": payload["t"][-1] if stamps else None, "gaps": gaps,
            "provenance": {"fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                           "closed_bars_only": True, "survivorship": "current listed majors only (biased)"},
            "closes": closes}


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
                   n_folds: int = 4, holdout_frac: float = 0.2, prior_trials: int = 0) -> ExperimentResult:
    h = HYP[hkey]
    if "crypto_daily" not in h.needs:
        return ExperimentResult(hkey, "unavailable", None, notes=h.falsify)
    data = ds["closes"]
    n = ds["bars"]
    cost = (fee_bps + slip_bps) / 1e4
    hold_lo = int(n * (1 - holdout_frac))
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
    # multiple-testing: Bonferroni-adjusted t threshold for all trials so far (two-sided 5%)
    z_needed = _z_for_p(0.05 / max(1, trials))
    hold["t_needed_after_trials"] = z_needed
    bh = metrics(buy_hold(data, hold_lo, n, cost))
    base = {"cash": metrics([0.0] * max(2, n - hold_lo)), "buy_hold": bh}
    stress = {
        "fees_x2": metrics(gen(data, chosen, hold_lo, n, cost * 2)[0])["sharpe"],
        "fees_x3": metrics(gen(data, chosen, hold_lo, n, cost * 3)[0])["sharpe"],
        "delay_1_bar": metrics(_delayed(gen, data, chosen, hold_lo, n, cost))["sharpe"],
        "missing_5pct_bars": metrics(_missing(gen, data, chosen, hold_lo, n, cost, seed))["sharpe"],
    }
    ci_lo = hold["ci95_ann_mean"][0]
    supported = (hold["sharpe"] > 0 and hold["sharpe"] > bh["sharpe"] and ci_lo == ci_lo and ci_lo > 0
                 and abs(hold["t_stat"]) >= z_needed and stress["fees_x2"] > 0)
    verdict = "supported" if supported else "not_supported"
    notes = "research only; not tradable under current permissions" if not h.tradable_now else ""
    return ExperimentResult(hkey, verdict, chosen, fold_rows, hold, base, stress, trials, notes)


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
    store.exec("INSERT OR IGNORE INTO lab_dataset(hash,created,source,symbols,interval,start,end,bars,gaps,provenance,payload) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
               (ds["hash"], datetime.now(timezone.utc).isoformat(timespec="seconds"), ds["source"], json.dumps(ds["symbols"]),
                ds["interval"], ds["start"], ds["end"], ds["bars"], ds["gaps"], json.dumps(ds["provenance"]),
                json.dumps(ds["closes"])))


def record(store, ds: dict, res: ExperimentResult, seed: int) -> int:
    def clean(x):
        return json.loads(json.dumps(x, default=str).replace("NaN", "null"))
    cur = store.exec("INSERT INTO lab_experiment(created,hypothesis,dataset_hash,code_hash,seed,grid,chosen,folds,holdout,"
                     "baselines,stress,trials,verdict,notes) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (datetime.now(timezone.utc).isoformat(timespec="seconds"), res.hypothesis, ds.get("hash"), code_hash(),
                      seed, json.dumps(list(HYP[res.hypothesis].grid)), json.dumps(res.chosen),
                      json.dumps(clean(res.folds)), json.dumps(clean(res.holdout)), json.dumps(clean(res.baselines)),
                      json.dumps(clean(res.stress)), res.trials, res.verdict, res.notes))
    return cur.lastrowid


def prior_trials(store, hkey: str) -> int:
    return store.one("SELECT COALESCE(SUM(json_array_length(grid)),0) FROM lab_experiment WHERE hypothesis=?", (hkey,)) or 0
