from datetime import date, datetime, time, timezone

import pytest

from conftest import make_calendar
from titan.domain.models import Market

U = timezone.utc


def test_us_session_handles_dst():
    cal = make_calendar()
    # Summer (EDT, UTC-4): 09:30 NY = 13:30 UTC
    assert cal.is_open_for_new_positions(Market.US_EQUITY, datetime(2026, 7, 7, 13, 30, tzinfo=U))
    assert not cal.is_open_for_new_positions(Market.US_EQUITY, datetime(2026, 7, 7, 13, 29, tzinfo=U))
    # Winter (EST, UTC-5): 09:30 NY = 14:30 UTC
    assert not cal.is_open_for_new_positions(Market.US_EQUITY, datetime(2026, 12, 8, 14, 29, tzinfo=U))
    assert cal.is_open_for_new_positions(Market.US_EQUITY, datetime(2026, 12, 8, 14, 30, tzinfo=U))
    assert not cal.is_open_for_new_positions(Market.US_EQUITY, datetime(2026, 12, 8, 21, 0, tzinfo=U))


def test_saudi_session_sunday_to_thursday():
    cal = make_calendar()
    # Riyadh is UTC+3 with no DST. Sunday 2026-12-06 10:00 Riyadh = 07:00 UTC
    assert cal.is_open_for_new_positions(Market.SAUDI_EQUITY, datetime(2026, 12, 6, 7, 0, tzinfo=U))
    # 15:00 Riyadh: continuous phase over, no new positions
    assert not cal.is_open_for_new_positions(Market.SAUDI_EQUITY, datetime(2026, 12, 6, 12, 0, tzinfo=U))
    # Friday closed
    assert not cal.is_open_for_new_positions(Market.SAUDI_EQUITY, datetime(2026, 12, 11, 8, 0, tzinfo=U))


def test_holiday_and_override():
    cal = make_calendar()
    cal.holidays[Market.SAUDI_EQUITY] = {date(2026, 12, 6)}
    assert not cal.is_open_for_new_positions(Market.SAUDI_EQUITY, datetime(2026, 12, 6, 8, 0, tzinfo=U))
    cal.overrides[(Market.SAUDI_EQUITY, date(2026, 12, 7))] = (time(10, 0), time(14, 0))
    assert not cal.is_open_for_new_positions(Market.SAUDI_EQUITY, datetime(2026, 12, 7, 11, 30, tzinfo=U))


def test_crypto_and_fx_fail_closed_until_configured():
    cal = make_calendar()
    now = datetime(2026, 12, 8, 12, 0, tzinfo=U)
    assert not cal.is_open_for_new_positions(Market.CRYPTO_SPOT, now)
    assert not cal.is_open_for_new_positions(Market.FX, now)
    cal.owner_windows[Market.CRYPTO_SPOT] = None
    assert cal.is_open_for_new_positions(Market.CRYPTO_SPOT, now)
    cal.owner_windows[Market.FX] = None
    assert not cal.is_open_for_new_positions(Market.FX, now)


def test_naive_datetime_rejected():
    with pytest.raises(ValueError):
        make_calendar().is_open_for_new_positions(Market.US_EQUITY, datetime(2026, 12, 8, 15, 0))
