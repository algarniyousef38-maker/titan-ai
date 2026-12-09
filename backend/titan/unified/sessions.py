"""Market session manager: Tadawul and US phases, both shown in Asia/Riyadh time.

Days, regular hours and holidays come from titan.market.calendar (single source). Phase
boundaries (sources checked 2026-12-09):
- Tadawul equities (saudiexchange.sa trading hours notice, 2026-02-09): opening auction 09:30-10:00,
  continuous 10:00-15:00, closing auction 15:00-15:10, trade-at-last 15:10-15:20. Sun-Thu.
- US (NYSE/Nasdaq): pre-market 04:00-09:30, regular 09:30-16:00, after-hours 16:00-20:00 America/New_York,
  converted to Riyadh time per date, so US daylight saving is handled automatically.
Only the continuous/regular phase allows new positions (the RiskEngine enforces this too).
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from titan.market import calendar as cal

AST = ZoneInfo("Asia/Riyadh")
PHASES = {
    "SA": ("saudi_equities", (("pre_open", time(9, 30), time(10, 0)), ("open", time(10, 0), time(15, 0)),
                              ("closing_auction", time(15, 0), time(15, 10)),
                              ("trade_at_last", time(15, 10), time(15, 20)))),
    "US": ("us_equities", (("pre_market", time(4, 0), time(9, 30)), ("open", time(9, 30), time(16, 0)),
                           ("after_hours", time(16, 0), time(20, 0)))),
}


class MarketSessionManager:
    def _windows(self, prefix: str, d: date) -> list[tuple[str, datetime, datetime]]:
        key, phases = PHASES[prefix]
        if not cal.is_trading_day(key, d):
            return []
        tz = ZoneInfo(cal.SPECS[key].tz)
        out = []
        early = key == "us_equities" and d in cal.US_EARLY_CLOSE
        for name, a, b in phases:
            if early and name == "open":
                b = cal.SPECS[key].early_close
            if early and name == "after_hours":
                a, b = cal.SPECS[key].early_close, time(17, 0)
            out.append((name, datetime.combine(d, a, tz), datetime.combine(d, b, tz)))
        return out

    def status(self, prefix: str, now: datetime | None = None) -> dict:
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        key = PHASES[prefix][0]
        local = now.astimezone(ZoneInfo(cal.SPECS[key].tz)).date()
        complete = cal.calendar_complete(key, local.year)
        phase = "closed"
        for name, a, b in self._windows(prefix, local):
            if a <= now < b:
                phase = name
        nxt = self.next_open(prefix, now)
        today = [(n, a.astimezone(AST).strftime("%H:%M"), b.astimezone(AST).strftime("%H:%M"))
                 for n, a, b in self._windows(prefix, local)]
        return {"market": prefix, "phase": phase, "tradable": phase == "open" and complete,
                "holiday_calendar_complete": complete, "local_date": local.isoformat(),
                "now_riyadh": now.astimezone(AST).strftime("%Y-%m-%d %H:%M"),
                "today_riyadh": today, "next_open_riyadh": nxt.astimezone(AST).strftime("%Y-%m-%d %H:%M") if nxt else None,
                "currency": cal.SPECS[key].currency}

    def next_open(self, prefix: str, now: datetime) -> datetime | None:
        key = PHASES[prefix][0]
        d = now.astimezone(ZoneInfo(cal.SPECS[key].tz)).date()
        for k in range(0, 15):
            for name, a, _ in self._windows(prefix, d + timedelta(days=k)):
                if name == "open" and a > now:
                    return a
        return None

    def all(self, now: datetime | None = None) -> dict:
        return {p: self.status(p, now) for p in PHASES}
