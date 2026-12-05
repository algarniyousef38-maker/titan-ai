"""Cash-dividend analytics for Saudi equities.

Tadawul entitlement (T+2 settlement): a holder is entitled when registered
at the end of the second trading day after the due/eligibility date, so the
due date is the last day to buy with the entitlement and the ex-date is the
next trading day. Source: Saudi Exchange / Edaa dividend-eligibility rules
as typically worded in issuer announcements ("...المالكين للأسهم بنهاية تداول يوم
الاستحقاق والمقيدين في سجل مساهمي الشركة لدى مركز إيداع الأوراق المالية في
نهاية ثاني يوم تداول يلي تاريخ الاستحقاق"). Verify against the announcement
for each event: issuers state the dates explicitly.

Ex-dates derived from a due date use SessionCalendar holidays. If the
holiday list for that year is not verified, the result is flagged
`ex_date_estimated` (weekends only).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime, timedelta
from typing import Iterable

from titan.domain.models import Market
from titan.saudi.models import Dividend
from titan.scheduling.sessions import SAUDI, SessionCalendar


def next_trading_day(d: date, calendar: SessionCalendar | None = None) -> tuple[date, bool]:
    """Next Saudi trading day after `d`. Returns (day, verified)."""
    hol = calendar.holidays.get(Market.SAUDI_EQUITY, set()) if calendar else set()
    nd = d + timedelta(days=1)
    while nd.weekday() not in SAUDI.weekdays or nd in hol:
        nd += timedelta(days=1)
    verified = bool(calendar) and all(
        y in calendar.verified_years.get(Market.SAUDI_EQUITY, set()) for y in {d.year, nd.year})
    return nd, verified


def with_ex_date(div: Dividend, calendar: SessionCalendar | None = None) -> Dividend:
    if div.ex_date is not None or div.due_date is None:
        return div
    ex, ok = next_trading_day(div.due_date, calendar)
    return replace(div, ex_date=ex, ex_date_estimated=not ok)


def _public(divs: Iterable[Dividend], asof: datetime, calendar: SessionCalendar | None) -> list[Dividend]:
    if asof.tzinfo is None:
        raise ValueError("asof must be timezone-aware")
    out = [with_ex_date(d, calendar) for d in divs if d.announced_at <= asof]
    return [d for d in out if d.ex_date is not None]


def trailing_dps(divs: Iterable[Dividend], asof: datetime, days: int = 365,
                 calendar: SessionCalendar | None = None) -> float:
    """Sum of cash dividends per share with ex-date in (asof - days, asof]."""
    today = asof.date()
    lo = today - timedelta(days=days)
    return sum(d.amount_per_share for d in _public(divs, asof, calendar) if lo < d.ex_date <= today)


def upcoming(divs: Iterable[Dividend], asof: datetime, calendar: SessionCalendar | None = None) -> list[Dividend]:
    """Announced (public at asof) dividends whose ex-date is still ahead."""
    return sorted((d for d in _public(divs, asof, calendar) if d.ex_date > asof.date()), key=lambda d: d.ex_date)


@dataclass
class DividendProfile:
    symbol: str
    asof: str
    dps_ttm: float
    yield_ttm: float | None
    payout_ratio: float | None
    years_paid: int
    consecutive_years: int
    dps_cagr_3y: float | None
    cuts_last_5y: int
    payments_per_year: float | None
    upcoming: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def profile(symbol: str, divs: Iterable[Dividend], asof: datetime, price: float | None = None,
            eps_ttm: float | None = None, calendar: SessionCalendar | None = None) -> DividendProfile:
    divs = [d for d in divs if d.symbol == symbol]
    pub = [d for d in _public(divs, asof, calendar) if d.ex_date <= asof.date()]
    by_year: dict[int, float] = defaultdict(float)
    count_by_year: dict[int, int] = defaultdict(int)
    for d in pub:
        by_year[d.ex_date.year] += d.amount_per_share
        count_by_year[d.ex_date.year] += 1
    dps = trailing_dps(divs, asof, calendar=calendar)
    last_full = asof.year - 1
    consec, y = 0, last_full
    while by_year.get(y, 0) > 0:
        consec += 1
        y -= 1
    cagr = None
    if by_year.get(last_full, 0) > 0 and by_year.get(last_full - 3, 0) > 0:
        cagr = (by_year[last_full] / by_year[last_full - 3]) ** (1 / 3) - 1
    window = range(last_full - 4, last_full + 1)
    cuts = sum(1 for yy in window if by_year.get(yy - 1, 0) > 0 and by_year.get(yy, 0) < by_year[yy - 1])
    full_years = [yy for yy in count_by_year if yy <= last_full]
    ppy = sum(count_by_year[yy] for yy in full_years) / len(full_years) if full_years else None
    prof = DividendProfile(
        symbol, asof.isoformat(), dps,
        dps / price if price else None,
        dps / eps_ttm if eps_ttm and eps_ttm > 0 else None,
        sum(1 for v in by_year.values() if v > 0), consec, cagr, cuts, ppy,
        [{"amount": d.amount_per_share, "ex_date": d.ex_date.isoformat(),
          "pay_date": d.pay_date.isoformat() if d.pay_date else None, "estimated": d.ex_date_estimated}
         for d in upcoming(divs, asof, calendar)])
    if prof.payout_ratio is not None and prof.payout_ratio > 1:
        prof.notes.append("payout above 100% of TTM earnings: dividend not covered by profit")
    if any(d.ex_date_estimated for d in pub):
        prof.notes.append("some ex-dates derived without a verified holiday list")
    return prof
