from datetime import date, datetime, timezone

from titan.market import calendar as C


def test_us_regular_holiday_and_early_close():
    # 2026-12-08 is a Tuesday: 09:30-16:00 New York = 14:30-21:00 UTC
    o, c = C.session("us_equities", date(2026, 12, 8))
    assert (o.hour, o.minute, c.hour) == (14, 30, 21)
    assert C.session("us_equities", date(2026, 12, 25)) is None          # Christmas
    o, c = C.session("us_equities", date(2026, 11, 27))                  # day after Thanksgiving
    assert c.hour == 18                                                  # 13:00 New York
    assert C.is_open("us_equities", datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc))
    assert not C.is_open("us_equities", datetime(2026, 12, 8, 21, 0, tzinfo=timezone.utc))
    assert C.settlement_date("us_equities", date(2026, 12, 24)) == date(2026, 12, 28)   # T+1 skips holiday+weekend


def test_saudi_week_and_unknown_holidays_fail_closed():
    o, c = C.session("saudi_equities", date(2026, 12, 6))               # Sunday is a trading day
    assert (o.hour, c.hour) == (7, 12)                                   # 10:00-15:00 Riyadh (UTC+3)
    assert C.session("saudi_equities", date(2026, 12, 11)) is None      # Friday
    st = C.status("saudi_equities", datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc))
    assert st["calendar_complete"] is True and st["open"] is True        # 2026 announced holidays loaded
    st = C.status("saudi_equities", datetime(2027, 1, 3, 8, 0, tzinfo=timezone.utc))
    assert st["calendar_complete"] is False and st["open"] is False      # 2027 not announced: not tradable
    assert C.session("saudi_equities", date(2026, 3, 18)) is None        # Eid al-Fitr closure
    assert C.session("saudi_equities", date(2026, 3, 24)) is not None    # resumed
    assert C.settlement_date("saudi_equities", date(2026, 12, 10)) == date(2026, 12, 14)  # Thu -> T+2 = Mon


def test_crypto_always_open():
    assert C.is_open("crypto_spot", datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc))
    assert C.status("crypto_spot")["open"]
