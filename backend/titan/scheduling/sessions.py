"""Timezone-aware trading-session rules.

Session times come from official exchange pages and must be re-verified
periodically. Holidays are NOT hard-coded: they are loaded from a dated
holiday file the owner (or a verified data adapter) maintains. If the
holiday file for the current year is missing, `is_open_for_new_positions`
returns False for that market (fail closed).

Sources (checked 2026-12-05):
- Saudi Exchange trading cycle and times:
  https://www.saudiexchange.sa/wps/portal/saudiexchange/rules-guidance/capital-market-overview/trading-cycle-and-times
  Trading days Sunday-Thursday. Continuous trading starts 10:00 Asia/Riyadh.
  New positions are only allowed in the continuous phase (10:00-15:00);
  the closing auction / trade-at-last phases are excluded by default.
  Ramadan hours differ and must be supplied as overrides.
- NYSE/Nasdaq regular session 09:30-16:00 America/New_York, Mon-Fri.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from titan.domain.models import Market


@dataclass(frozen=True)
class SessionRule:
    tz: str
    weekdays: frozenset[int]           # Monday=0 ... Sunday=6
    open: time
    close: time                        # new positions allowed while open <= t < close


SAUDI = SessionRule("Asia/Riyadh", frozenset({6, 0, 1, 2, 3}), time(10, 0), time(15, 0))
US = SessionRule("America/New_York", frozenset({0, 1, 2, 3, 4}), time(9, 30), time(16, 0))


@dataclass
class SessionCalendar:
    rules: dict[Market, SessionRule] = field(default_factory=lambda: {
        Market.SAUDI_EQUITY: SAUDI,
        Market.US_EQUITY: US,
        Market.US_OPTIONS: US,
    })
    # market -> set of local dates closed; market -> years for which the list is verified
    holidays: dict[Market, set[date]] = field(default_factory=dict)
    verified_years: dict[Market, set[int]] = field(default_factory=dict)
    # owner-defined windows for 24/7 markets: market -> (tz, weekdays, open, close) or None for always
    owner_windows: dict[Market, SessionRule | None] = field(default_factory=dict)
    # special-day overrides (e.g. Ramadan, early closes): (market, local date) -> (open, close)
    overrides: dict[tuple[Market, date], tuple[time, time]] = field(default_factory=dict)

    def is_open_for_new_positions(self, market: Market, now: datetime) -> bool:
        if now.tzinfo is None:
            raise ValueError("now must be timezone-aware")
        if market in (Market.CRYPTO_SPOT, Market.CRYPTO_USDM_FUTURES, Market.FX):
            if market not in self.owner_windows:
                return False  # fail closed until the owner configures a window
            rule = self.owner_windows[market]
            if rule is None:
                return market != Market.FX  # FX always needs explicit verified sessions
            return self._in_rule(rule, now, market, check_holidays=False)
        rule = self.rules.get(market)
        if rule is None:
            return False
        return self._in_rule(rule, now, market, check_holidays=True)

    def _in_rule(self, rule: SessionRule, now: datetime, market: Market, check_holidays: bool) -> bool:
        local = now.astimezone(ZoneInfo(rule.tz))
        d = local.date()
        if check_holidays:
            if d.year not in self.verified_years.get(market, set()):
                return False
            if d in self.holidays.get(market, set()):
                return False
        if local.weekday() not in rule.weekdays:
            return False
        o, c = self.overrides.get((market, d), (rule.open, rule.close))
        return o <= local.time() < c
