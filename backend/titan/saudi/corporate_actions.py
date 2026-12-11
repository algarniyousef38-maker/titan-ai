"""Price adjustment for Saudi corporate actions.

Bars are stored raw (db/schema.sql); adjusted series are derived here.
Factor convention: every bar strictly before an action's ex-date is
multiplied by the action's price factor; volumes are divided by the share
factor so traded value is preserved.

- Bonus shares ("أسهم منحة") / split / capital reduction: ratio = shares after
  / shares before. Price factor = 1 / ratio.
- Rights issue ("حقوق أولوية"): r new shares per old share at subscription
  price S. Theoretical ex-rights price TERP = (P + r*S) / (1 + r), where P is
  the last cum-rights close. Price factor = TERP / P. Volume is not rescaled.
- Cash dividend (optional, for total-return series): factor = (P - D) / P.

Only actions with ex_date <= asof and announced_at <= asof are applied, so
an adjusted series as of a past date matches what was knowable then.
"""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

import pandas as pd

from titan.saudi.models import ActionType, CorporateAction

SHARE_ACTIONS = (ActionType.SPLIT, ActionType.STOCK_DIVIDEND, ActionType.REVERSE_SPLIT)


def _cum_close(close: pd.Series, ex: pd.Timestamp) -> float | None:
    prior = close[close.index < ex]
    return None if prior.empty else float(prior.iloc[-1])


def action_factors(close: pd.Series, actions: Iterable[CorporateAction], asof: datetime,
                   include_dividends: bool = False) -> list[tuple[pd.Timestamp, float, float, str]]:
    """(ex_ts, price_factor, volume_factor, label) for each applicable action."""
    if asof.tzinfo is None:
        raise ValueError("asof must be timezone-aware")
    tz = close.index.tz
    out = []
    for a in sorted(actions, key=lambda a: a.ex_date):
        if a.announced_at > asof or a.ex_date > asof.date():
            continue
        ex = pd.Timestamp(a.ex_date)
        ex = ex.tz_localize(tz) if tz is not None else ex
        if a.type in SHARE_ACTIONS:
            if not a.ratio or a.ratio <= 0:
                raise ValueError(f"{a.type.value} on {a.ex_date} needs a positive ratio")
            out.append((ex, 1.0 / a.ratio, a.ratio, a.type.value))
        elif a.type == ActionType.RIGHTS_ISSUE:
            if not a.ratio or a.subscription_price is None:
                raise ValueError(f"rights issue on {a.ex_date} needs ratio and subscription_price")
            p = _cum_close(close, ex)
            if p is None:
                continue
            terp = (p + a.ratio * a.subscription_price) / (1 + a.ratio)
            out.append((ex, terp / p, 1.0, "rights_issue"))
        elif a.type == ActionType.CASH_DIVIDEND and include_dividends:
            p = _cum_close(close, ex)
            if p is None or not a.amount:
                continue
            if a.amount >= p:
                raise ValueError(f"dividend {a.amount} >= cum price {p} on {a.ex_date}")
            out.append((ex, (p - a.amount) / p, 1.0, "cash_dividend"))
    return out


def adjust_bars(bars: pd.DataFrame, actions: Iterable[CorporateAction], asof: datetime,
                include_dividends: bool = False) -> pd.DataFrame:
    """Back-adjust OHLCV bars (DatetimeIndex, columns open/high/low/close[/volume]).
    Adds a `adj_factor` column (cumulative price factor per bar)."""
    df = bars.copy()
    pf = pd.Series(1.0, index=df.index)
    vf = pd.Series(1.0, index=df.index)
    for ex, p, v, _ in action_factors(df["close"], actions, asof, include_dividends):
        mask = df.index < ex
        pf[mask] *= p
        vf[mask] *= v
    for c in ("open", "high", "low", "close"):
        if c in df:
            df[c] = df[c] * pf
    if "volume" in df:
        df["volume"] = df["volume"] * vf
    df["adj_factor"] = pf
    return df


def adjust_share_count(shares: float, at: datetime, actions: Iterable[CorporateAction], asof: datetime) -> float:
    """Express a historical share count in today's (asof) share terms, so
    bonus issues do not look like dilution in per-share comparisons."""
    f = 1.0
    for a in actions:
        if a.type in SHARE_ACTIONS and a.ratio and a.announced_at <= asof and at.date() < a.ex_date <= asof.date():
            f *= a.ratio
    return shares * f
