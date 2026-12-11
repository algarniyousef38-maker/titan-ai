"""Market calendars: sessions, holidays, settlement, currency per market.

Facts and sources:
- US (NYSE/NASDAQ): 09:30-16:00 America/New_York, Mon-Fri; holidays and 13:00 early closes from
  NYSE Group's 2026-2028 calendar (ir.theice.com press release, 2025). Settlement T+1 (SEC rule, since 2024-05-28).
- Saudi Exchange (Tadawul/Nomu): continuous session 10:00-15:00 Asia/Riyadh, Sunday-Thursday; settlement T+2.
  Eid holidays follow the Hijri calendar and are announced by Saudi Exchange each year, so they are NOT
  hard-coded: add them to SAUDI_HOLIDAYS from the official announcement (saudiexchange.sa holiday calendar).
  Until a year is filled in, `calendar_complete()` reports False for it.
- Crypto spot: 24/7, UTC.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

US_HOLIDAYS = {
    # 2026
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3), date(2026, 5, 25),
    date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7), date(2026, 11, 26), date(2026, 12, 25),
    # 2027
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26), date(2027, 5, 31),
    date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6), date(2027, 11, 25), date(2027, 12, 24),
}
US_EARLY_CLOSE = {date(2026, 11, 27), date(2026, 12, 24), date(2027, 11, 26)}
US_YEARS_COMPLETE = {2026, 2027}

# Fill from official Saudi Exchange announcements only (Eid al-Fitr, Eid al-Adha, Founding Day, National Day).
SAUDI_HOLIDAYS: set[date] = {
    # 2026 (trading days closed), from Saudi Exchange announcements:
    date(2026, 2, 22),                                   # Founding Day (Sun); announced 2026-02-09
    date(2026, 3, 17), date(2026, 3, 18), date(2026, 3, 19), date(2026, 3, 22), date(2026, 3, 23),
    # ^ Eid al-Fitr: last trading day Mon 16 Mar, resume Tue 24 Mar (saudiexchange.sa notice 2026-02-09)
    date(2026, 5, 24), date(2026, 5, 25), date(2026, 5, 26), date(2026, 5, 27), date(2026, 5, 28),
    # ^ Eid al-Adha: last trading day Thu 21 May, resume Sun 31 May (Mubasher, Tadawul announcement)
    date(2026, 9, 23),                                   # National Day (saudiexchange.sa notice 2026-09-02)
}
SAUDI_YEARS_COMPLETE: set[int] = {2026}                 # 2027 stays incomplete until announced (fail closed)


@dataclass(frozen=True)
class MarketSpec:
    key: str
    tz: str
    open: time | None
    close: time | None
    weekdays: frozenset            # Monday=0 ... Sunday=6
    currency: str
    settlement_days: int           # business days
    early_close: time | None = None


SPECS = {
    "us_equities": MarketSpec("us_equities", "America/New_York", time(9, 30), time(16, 0), frozenset(range(0, 5)),
                              "USD", 1, time(13, 0)),
    "saudi_equities": MarketSpec("saudi_equities", "Asia/Riyadh", time(10, 0), time(15, 0),
                                 frozenset({6, 0, 1, 2, 3}), "SAR", 2),
    "crypto_spot": MarketSpec("crypto_spot", "UTC", None, None, frozenset(range(7)), "USDT", 0),
}


def _holidays(key: str) -> set[date]:
    return US_HOLIDAYS if key == "us_equities" else SAUDI_HOLIDAYS if key == "saudi_equities" else set()


def calendar_complete(key: str, year: int) -> bool:
    if key == "crypto_spot":
        return True
    return year in (US_YEARS_COMPLETE if key == "us_equities" else SAUDI_YEARS_COMPLETE)


def is_trading_day(key: str, d: date) -> bool:
    s = SPECS[key]
    return d.weekday() in s.weekdays and d not in _holidays(key)


def session(key: str, d: date) -> tuple[datetime, datetime] | None:
    """(open, close) in UTC for local date d, or None if closed."""
    s = SPECS[key]
    if s.open is None:
        start = datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        return start, start + timedelta(days=1)
    if not is_trading_day(key, d):
        return None
    tz = ZoneInfo(s.tz)
    close_t = s.early_close if (key == "us_equities" and d in US_EARLY_CLOSE) else s.close
    o = datetime.combine(d, s.open, tz).astimezone(timezone.utc)
    c = datetime.combine(d, close_t, tz).astimezone(timezone.utc)
    return o, c


def is_open(key: str, now: datetime | None = None) -> bool:
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    s = SPECS[key]
    if s.open is None:
        return True
    local = now.astimezone(ZoneInfo(s.tz)).date()
    ses = session(key, local)
    return bool(ses) and ses[0] <= now < ses[1]


def status(key: str, now: datetime | None = None) -> dict:
    """Open/closed plus whether the holiday table covers this year (unknown => treat as not tradable)."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    s = SPECS[key]
    local = now.astimezone(ZoneInfo(s.tz)).date()
    complete = calendar_complete(key, local.year)
    return {"market": key, "open": is_open(key, now) and complete, "calendar_complete": complete,
            "local_date": local.isoformat(), "currency": s.currency, "settlement": f"T+{s.settlement_days}"}


def settlement_date(key: str, trade_date: date) -> date:
    s = SPECS[key]
    d, n = trade_date, 0
    while n < s.settlement_days:
        d += timedelta(days=1)
        if is_trading_day(key, d):
            n += 1
    return d
