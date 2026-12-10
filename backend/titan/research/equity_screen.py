"""Research-only US equity screening. No broker, order or execution imports.

Inputs are observations, not recommendations. Missing/stale prices and uncertain
Shariah status fail closed. Never infer a trade from a ranking.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from math import isfinite


@dataclass(frozen=True)
class EquityObservation:
    symbol: str
    price: float
    observed_at: datetime | None
    shariah_status: str
    shariah_updated_at: datetime | None = None


def screen_equities(observations: list[EquityObservation], *, now: datetime | None = None,
                    max_price_age_seconds: int = 900, max_screen_age_days: int = 120) -> list[dict]:
    """Return audit-friendly research eligibility, never buy/sell signals.

    Timestamps must be timezone-aware. Price age is based on the provider's
    observation timestamp, not local receipt time.
    """
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    if max_price_age_seconds <= 0 or max_screen_age_days <= 0:
        raise ValueError("age thresholds must be positive")
    results = []
    for o in observations:
        reasons = []
        if not o.symbol or not o.symbol.isascii() or not o.symbol.replace(".", "").isalnum():
            reasons.append("invalid_symbol")
        if not isfinite(o.price) or o.price <= 0:
            reasons.append("invalid_price")
        if o.observed_at is None or o.observed_at.tzinfo is None or o.observed_at.utcoffset() is None:
            reasons.append("price_timestamp_missing")
        else:
            age = (now - o.observed_at).total_seconds()
            if age < 0 or age > max_price_age_seconds:
                reasons.append("price_stale_or_future")
        if o.shariah_status.upper().strip() != "HALAL":
            reasons.append("shariah_not_confirmed")
        if (o.shariah_updated_at is None or o.shariah_updated_at.tzinfo is None
                or o.shariah_updated_at.utcoffset() is None):
            reasons.append("shariah_timestamp_missing")
        else:
            age = (now - o.shariah_updated_at).total_seconds()
            if age < 0 or age > max_screen_age_days * 86400:
                reasons.append("shariah_screen_stale_or_future")
        results.append({"symbol": o.symbol, "research_eligible": not reasons,
                        "reasons": reasons, "execution_allowed": False})
    return results
