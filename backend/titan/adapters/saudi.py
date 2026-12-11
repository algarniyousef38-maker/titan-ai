"""Saudi market adapters.

Data: SAHMK (https://sahmk.sa/developers/docs, base https://api.sahmk.sa/api/v1,
X-API-Key auth). It is a market-data provider only; it has no order routing.
Plan tiers gate depth, intraday history and streaming; responses can carry
`is_delayed`. Licensing terms for redistributing the data must be confirmed
with SAHMK before any data is shown outside the owner's own screen.

Execution: no documented, authorized retail trading API from a Saudi
broker has been verified for the owner's account. SaudiBrokerAdapter is
therefore UNAVAILABLE. Candidate for a future adapter: Derayah OpenAPI / FIX (needs a contract
and verification). Paper trading for Tadawul uses titan.unified.execution.SaudiPaperSimulator. One documented alternative to evaluate: IBKR
advertises Saudi Exchange access for foreign retail clients through
the normal IBKR account (trading permission "Stocks > Saudi Arabia");
if granted on the owner's account, Saudi equities could route through
the IBKR adapter. Eligibility for Saudi residents is not confirmed.
"""
from __future__ import annotations

from datetime import datetime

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
from titan.security.secrets import SecretStore


class SahmkDataAdapter(MarketDataAdapter):
    BASE_URL = "https://api.sahmk.sa/api/v1"
    SECRET_NAME = "sahmk_api_key"

    def __init__(self, secrets: SecretStore):
        self._secrets = secrets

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
        if self.status() != AdapterStatus.READY:
            raise AdapterNotConfigured("SAHMK API key not set in the credential store")
        raise NotImplementedError("Phase 4: implement against the official SAHMK SDK after the key is configured")

    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]:
        if self.status() != AdapterStatus.READY:
            raise AdapterNotConfigured("SAHMK API key not set in the credential store")
        raise NotImplementedError("Phase 4")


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
