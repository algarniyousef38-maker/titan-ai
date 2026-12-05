"""Saudi market adapters.

Data: SAHMK (https://sahmk.sa/developers/docs, base https://api.sahmk.sa/api/v1,
X-API-Key auth). It is a market-data provider only; it has no order routing.
Plan tiers gate depth, intraday history and streaming; responses can carry
`is_delayed`. Licensing terms for redistributing the data must be confirmed
with SAHMK before any data is shown outside the owner's own screen.

Execution: no documented, authorized retail trading API from a Saudi
broker has been verified for the owner's account. SaudiBrokerAdapter is
therefore UNAVAILABLE. One documented alternative to evaluate: IBKR
advertises Saudi Exchange access for foreign retail clients through
the normal IBKR account (trading permission "Stocks > Saudi Arabia");
if granted on the owner's account, Saudi equities could route through
the IBKR adapter. Eligibility for Saudi residents is not confirmed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable

from titan.adapters.base import (
    AdapterNotConfigured,
    AdapterStatus,
    AdapterUnavailable,
    Bar,
    BrokerAdapter,
    Capabilities,
    MarketDataAdapter,
    OrderEvent,
)
from titan.domain.models import AccountSnapshot, Environment, Instrument, Market, OrderRequest, Quote
from titan.net.http import HttpClient
from titan.security.secrets import SecretStore


@dataclass(frozen=True)
class LastPrice:
    """SAHMK's quote endpoint returns a last price, not bid/ask, so it cannot
    feed the risk engine's execution checks. It is research data only."""
    symbol: str
    price: Decimal
    change_percent: Decimal | None
    volume: Decimal | None
    received_at: datetime
    source: str = "sahmk"


class SahmkDataAdapter(MarketDataAdapter):
    BASE_URL = "https://api.sahmk.sa/api/v1"
    SECRET_NAME = "sahmk_api_key"

    def __init__(self, secrets: SecretStore, http: HttpClient | None = None,
                 clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)):
        self._secrets = secrets
        self._http = http
        self._clock = clock

    def _headers(self) -> dict:
        return {"X-API-Key": self._secrets.get(self.SECRET_NAME)}

    def last_price(self, symbol: str) -> LastPrice:
        """GET /quote/{symbol}/ (Free plan). Field names per the official SDK docs."""
        if self.status() != AdapterStatus.READY or self._http is None:
            raise AdapterNotConfigured("SAHMK API key not set in the credential store")
        r = self._http.get_json(self.BASE_URL, f"/quote/{symbol}/", headers=self._headers())
        if "price" not in r:
            raise ValueError("unexpected SAHMK quote schema: 'price' missing")
        dec = lambda k: None if r.get(k) is None else Decimal(str(r[k]))
        return LastPrice(str(r.get("symbol", symbol)), Decimal(str(r["price"])), dec("change_percent"),
                         dec("volume"), self._clock())

    def capabilities(self) -> Capabilities:
        return Capabilities(
            name="sahmk",
            markets=frozenset({Market.SAUDI_EQUITY}),
            market_data=True,
            execution=False,
            realtime=None,
            official_docs="https://sahmk.sa/developers/docs",
            notes="Entitlement-dependent: realtime, depth and intraday history vary by plan.",
        )

    def status(self) -> AdapterStatus:
        return AdapterStatus.READY if self._secrets.has(self.SECRET_NAME) else AdapterStatus.NOT_CONFIGURED

    def get_quote(self, instrument: Instrument) -> Quote:
        # Bid/ask needs the entitlement-gated depth endpoint; not assumed.
        raise AdapterNotConfigured("SAHMK bid/ask requires a depth entitlement; use last_price() for research")

    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]:
        # The public docs do not publish the historical response field names. The parser
        # is written once a real response is captured by scripts/smoke_test_connectors.py.
        raise AdapterNotConfigured("SAHMK historical parser pending a captured sample response")


class SaudiBrokerAdapter(BrokerAdapter):
    """Generic interface for a future authorized Saudi broker API. Disabled."""

    environment = Environment.PAPER

    def capabilities(self) -> Capabilities:
        return Capabilities(
            name="saudi_broker",
            markets=frozenset({Market.SAUDI_EQUITY}),
            market_data=False,
            execution=False,
            realtime=None,
            official_docs="",
            notes="No verified authorized broker API for this account. Website automation is prohibited.",
        )

    def status(self) -> AdapterStatus:
        return AdapterStatus.UNAVAILABLE

    def _no(self):
        raise AdapterUnavailable("Saudi execution is disabled: no authorized broker API is configured")

    def heartbeat(self) -> datetime:
        self._no()

    def account_snapshot(self, account_id: str) -> AccountSnapshot:
        self._no()

    def place_order(self, order: OrderRequest) -> OrderEvent:
        self._no()

    def cancel_order(self, client_order_id: str) -> OrderEvent:
        self._no()
