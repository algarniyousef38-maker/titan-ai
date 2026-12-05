"""IBKR adapter (TWS API / IB Gateway).

Official docs: https://www.interactivebrokers.com/campus/ibkr-api-page/twsapi-doc/
Default socket ports: TWS live 7496 / paper 7497, IB Gateway live 4001 / paper 4002.
Connects to localhost only. Paper and live use different ports and
different adapter instances; a paper instance refuses live ports.
"""
from __future__ import annotations

from datetime import datetime

from titan.adapters.base import AdapterNotConfigured, AdapterStatus, Bar, BrokerAdapter, Capabilities, MarketDataAdapter, OrderEvent
from titan.domain.models import AccountSnapshot, Environment, Instrument, Market, OrderRequest, Quote

PAPER_PORTS = {7497, 4002}
LIVE_PORTS = {7496, 4001}


class IBKRAdapter(BrokerAdapter, MarketDataAdapter):
    def __init__(self, environment: Environment, port: int, host: str = "127.0.0.1", client_id: int = 17):
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("IBKR adapter connects to a local TWS/Gateway only")
        if environment == Environment.PAPER and port not in PAPER_PORTS:
            raise ValueError("paper adapter must use a paper port (7497 or 4002)")
        if environment == Environment.LIVE and port not in LIVE_PORTS:
            raise ValueError("live adapter must use a live port (7496 or 4001)")
        self.environment = environment
        self.host, self.port, self.client_id = host, port, client_id
        self._connected = False

    def capabilities(self) -> Capabilities:
        return Capabilities(
            name="ibkr",
            markets=frozenset({Market.US_EQUITY, Market.US_OPTIONS}),
            market_data=True,
            execution=True,
            realtime=None,
            official_docs="https://www.interactivebrokers.com/campus/ibkr-api-page/twsapi-doc/",
            notes="Real-time data needs market-data subscriptions on the account. Saudi access is a separate trading permission.",
        )

    def status(self) -> AdapterStatus:
        return AdapterStatus.READY if self._connected else AdapterStatus.NOT_CONFIGURED

    def _require(self):
        if not self._connected:
            raise AdapterNotConfigured("IB Gateway/TWS not connected. Phase 4 implements the socket client.")

    def heartbeat(self) -> datetime:
        self._require(); raise NotImplementedError

    def account_snapshot(self, account_id: str) -> AccountSnapshot:
        self._require(); raise NotImplementedError

    def place_order(self, order: OrderRequest) -> OrderEvent:
        self._require()
        if order.environment != self.environment:
            raise ValueError("order environment does not match adapter environment")
        raise NotImplementedError

    def cancel_order(self, client_order_id: str) -> OrderEvent:
        self._require(); raise NotImplementedError

    def get_quote(self, instrument: Instrument) -> Quote:
        self._require(); raise NotImplementedError

    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]:
        self._require(); raise NotImplementedError
