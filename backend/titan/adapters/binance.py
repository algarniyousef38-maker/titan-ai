"""Binance adapter (Spot and USD-M Futures).

Official docs: https://developers.binance.com/docs/binance-spot-api-docs
               https://developers.binance.com/docs/derivatives/usds-margined-futures
API key restrictions endpoint: GET /sapi/v1/account/apiRestrictions
(reports enableWithdrawals, ipRestrict, enableFutures, ...).

Safety rule enforced here: the adapter refuses to start if the key has
withdrawals enabled or is not IP-restricted.
"""
from __future__ import annotations

from datetime import datetime

from titan.adapters.base import AdapterNotConfigured, AdapterStatus, Bar, BrokerAdapter, Capabilities, MarketDataAdapter, OrderEvent
from titan.domain.models import AccountSnapshot, Environment, Instrument, Market, OrderRequest, Quote


class UnsafeApiKey(RuntimeError):
    pass


def assert_key_restrictions_safe(restrictions: dict) -> None:
    """Validate the JSON returned by /sapi/v1/account/apiRestrictions."""
    if restrictions.get("enableWithdrawals", True):
        raise UnsafeApiKey("API key has withdrawals enabled: disable withdrawals before connecting")
    if not restrictions.get("ipRestrict", False):
        raise UnsafeApiKey("API key is not IP-restricted: restrict it to this machine's IP")
    if restrictions.get("enableInternalTransfer", False) or restrictions.get("permitsUniversalTransfer", False):
        raise UnsafeApiKey("API key permits transfers: disable transfer permissions")


class BinanceAdapter(BrokerAdapter, MarketDataAdapter):
    def __init__(self, environment: Environment):
        self.environment = environment
        self._verified = False

    def verify_key(self, restrictions: dict, allowed_markets: set[Market]) -> None:
        """Must be called with the live response of GET /sapi/v1/account/apiRestrictions
        before any other call. Phase 4 wires the HTTP call; re-run on every heartbeat.
        Fails closed: any problem leaves the adapter unverified."""
        self._verified = False
        assert_key_restrictions_safe(restrictions)
        if not restrictions.get("enableReading", False):
            raise UnsafeApiKey("API key cannot read account data")
        if restrictions.get("enableFutures", False) and Market.CRYPTO_USDM_FUTURES not in allowed_markets:
            raise UnsafeApiKey("API key has futures enabled but futures are not configured for automation")
        if restrictions.get("enableMargin", False):
            raise UnsafeApiKey("API key has margin enabled; margin is not configured")
        self._verified = True

    def capabilities(self) -> Capabilities:
        return Capabilities(
            name="binance",
            markets=frozenset({Market.CRYPTO_SPOT, Market.CRYPTO_USDM_FUTURES}),
            market_data=True,
            execution=True,
            realtime=True,
            official_docs="https://developers.binance.com/",
            notes="Paper environment = Binance Spot/Futures testnet. Availability depends on the owner's jurisdiction.",
        )

    def status(self) -> AdapterStatus:
        return AdapterStatus.READY if self._verified else AdapterStatus.NOT_CONFIGURED

    def _require(self):
        if not self._verified:
            raise AdapterNotConfigured("Binance key not configured or restrictions not verified")

    def heartbeat(self) -> datetime:
        self._require(); raise NotImplementedError

    def account_snapshot(self, account_id: str) -> AccountSnapshot:
        self._require(); raise NotImplementedError

    def place_order(self, order: OrderRequest) -> OrderEvent:
        self._require(); raise NotImplementedError

    def cancel_order(self, client_order_id: str) -> OrderEvent:
        self._require(); raise NotImplementedError

    def get_quote(self, instrument: Instrument) -> Quote:
        self._require(); raise NotImplementedError

    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]:
        self._require(); raise NotImplementedError
