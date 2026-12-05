"""Sector analysis across Tadawul listings.

Inputs are wide DataFrames of daily closes (index = date, columns = symbols)
and a list of Company records giving each symbol's sector and share count.
Sector indices here are TITAN's own reconstructions, not the official
Saudi Exchange sector indices (which use free-float caps and caps on weights);
use them for relative comparisons, not as quotes of the official indices.

At row t every output uses closes up to t only. Cap weights for day t's
return use caps at t-1.
"""
from __future__ import annotations

from typing import Iterable, Sequence

import numpy as np
import pandas as pd

from titan.saudi.models import Company


def _sector_map(companies: Iterable[Company]) -> dict[str, str]:
    return {c.symbol: (c.sector or "Unclassified") for c in companies}


def sector_returns(closes: pd.DataFrame, companies: Iterable[Company], weighting: str = "cap") -> pd.DataFrame:
    """Daily sector returns. weighting='cap' uses prior-day price x shares
    outstanding; 'equal' averages member returns."""
    companies = list(companies)
    smap = _sector_map(companies)
    shares = pd.Series({c.symbol: c.shares_outstanding for c in companies}, dtype=float)
    cols = [c for c in closes.columns if c in smap]
    rets = closes[cols].pct_change(fill_method=None)
    out = {}
    for sector in sorted(set(smap[c] for c in cols)):
        members = [c for c in cols if smap[c] == sector]
        r = rets[members]
        if weighting == "equal":
            out[sector] = r.mean(axis=1, skipna=True)
            continue
        if weighting != "cap":
            raise ValueError("weighting must be 'cap' or 'equal'")
        if shares.reindex(members).isna().any():
            raise ValueError(f"shares_outstanding missing for some members of {sector}")
        caps = closes[members].shift(1) * shares.reindex(members)
        w = caps.where(r.notna())
        out[sector] = (r * w).sum(axis=1, min_count=1) / w.sum(axis=1, min_count=1)
    df = pd.DataFrame(out)
    df.iloc[0] = np.nan
    return df


def sector_index(returns: pd.DataFrame, base: float = 1000.0) -> pd.DataFrame:
    return base * (1 + returns.fillna(0)).cumprod()


def breadth(closes: pd.DataFrame, companies: Iterable[Company], ma: int = 50) -> pd.DataFrame:
    """Share of each sector's members closing above their own `ma`-day average."""
    smap = _sector_map(companies)
    cols = [c for c in closes.columns if c in smap]
    sma = closes[cols].rolling(ma, min_periods=ma).mean()
    above = (closes[cols] > sma).where(sma.notna())
    out = {}
    for sector in sorted(set(smap[c] for c in cols)):
        m = [c for c in cols if smap[c] == sector]
        out[sector] = above[m].mean(axis=1, skipna=True)
    return pd.DataFrame(out)


def relative_strength(sector_idx: pd.DataFrame, benchmark: pd.Series,
                      lookbacks: Sequence[int] = (20, 60, 120)) -> pd.DataFrame:
    """Latest excess return of each sector index over the benchmark (e.g. TASI)
    for each lookback, in return units (0.05 = 5 percentage points)."""
    bench = benchmark.reindex(sector_idx.index).ffill()
    rows = {}
    for s in sector_idx.columns:
        row = {}
        for n in lookbacks:
            if len(sector_idx) <= n:
                row[f"rs_{n}d"] = np.nan
                continue
            sr = sector_idx[s].iloc[-1] / sector_idx[s].iloc[-1 - n] - 1
            br = bench.iloc[-1] / bench.iloc[-1 - n] - 1
            row[f"rs_{n}d"] = sr - br
        rows[s] = row
    return pd.DataFrame.from_dict(rows, orient="index")


def valuation_by_sector(snapshots: Iterable[dict], companies: Iterable[Company]) -> pd.DataFrame:
    """Median P/E (positive only), P/B, dividend yield, ROE and net margin per sector.
    `snapshots` are dicts with a 'symbol' key (e.g. FundamentalSnapshot.to_dict()
    merged with {'dividend_yield': ...})."""
    smap = _sector_map(companies)
    df = pd.DataFrame(list(snapshots))
    if df.empty:
        return df
    df["sector"] = df["symbol"].map(smap).fillna("Unclassified")
    if "pe" in df:
        df.loc[~(df["pe"] > 0), "pe"] = np.nan
    metrics = [m for m in ("pe", "pb", "dividend_yield", "roe", "net_margin") if m in df]
    g = df.groupby("sector")
    out = g[metrics].median()
    out["members"] = g.size()
    return out


def sector_report(closes: pd.DataFrame, companies: Sequence[Company], benchmark: pd.Series,
                  snapshots: Iterable[dict] = (), ma: int = 50) -> pd.DataFrame:
    """One row per sector: returns over 1M/3M, relative strength vs benchmark,
    breadth, and valuation medians. Sorted by 60-day relative strength."""
    rets = sector_returns(closes, companies)
    idx = sector_index(rets)
    rs = relative_strength(idx, benchmark)
    br = breadth(closes, companies, ma).iloc[-1].rename(f"pct_above_{ma}d")
    rep = rs.join(br)
    for n, name in ((21, "ret_1m"), (63, "ret_3m")):
        rep[name] = idx.iloc[-1] / idx.iloc[-1 - n] - 1 if len(idx) > n else np.nan
    val = valuation_by_sector(snapshots, companies)
    if not val.empty:
        rep = rep.join(val)
    sort_col = "rs_60d" if "rs_60d" in rep else rep.columns[0]
    return rep.sort_values(sort_col, ascending=False)
