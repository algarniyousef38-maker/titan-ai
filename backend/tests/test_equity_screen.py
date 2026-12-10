from datetime import datetime, timedelta, timezone

from titan.research.equity_screen import EquityObservation, screen_equities


NOW = datetime(2026, 12, 10, tzinfo=timezone.utc)


def test_eligible_is_still_never_executable():
    obs = EquityObservation("NVDA", 100, NOW, "HALAL", NOW - timedelta(days=1))
    assert screen_equities([obs], now=NOW) == [
        {"symbol": "NVDA", "research_eligible": True, "reasons": [], "execution_allowed": False}
    ]


def test_missing_price_timestamp_fails_closed():
    obs = EquityObservation("AAPL", 200, None, "HALAL", NOW)
    result = screen_equities([obs], now=NOW)[0]
    assert not result["research_eligible"]
    assert "price_timestamp_missing" in result["reasons"]


def test_noncompliant_and_stale_screen_fail_closed():
    obs = EquityObservation("AMZN", 200, NOW, "NOT HALAL", NOW - timedelta(days=200))
    result = screen_equities([obs], now=NOW)[0]
    assert not result["research_eligible"]
    assert "shariah_not_confirmed" in result["reasons"]
    assert "shariah_screen_stale_or_future" in result["reasons"]
