"""Adapter contracts. Every external system sits behind one of these.

Deliberately absent from BrokerAdapter: withdraw, transfer, set_margin_mode
outside configured limits. There is no code path that moves funds.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum

from titan.domain.models import AccountSnapshot, Environment, Instrument, Market, OrderRequest, Quote


class AdapterStatus(str, Enum):
    NOT_CONFIGURED = "not_configured"   # code exists, no credentials/entitlements yet
    UNAVAILABLE = "unavailable"         # no authorized API exists for this account
    PAPER_ONLY = "paper_only"
    READY = "ready"


class AdapterNotConfigured(RuntimeError):
    pass


class AdapterUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class Capabilities:
    name: str
    markets: frozenset[Market]
    market_data: bool
    execution: bool
    realtime: bool | None               # None = unknown until entitlement verified
    official_docs: str
    notes: str = ""


@dataclass(frozen=True)
class Bar:
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    source: str


class MarketDataAdapter(ABC):
    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def status(self) -> AdapterStatus: ...

    @abstractmethod
    def get_quote(self, instrument: Instrument) -> Quote: ...

    @abstractmethod
    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]: ...


class OrderStatus(str, Enum):
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"


@dataclass(frozen=True)
class OrderEvent:
    client_order_id: str
    broker_order_id: str | None
    status: OrderStatus
    filled_qty: Decimal
    avg_fill_price: Decimal | None
    ts: datetime
    environment: Environment
    simulated: bool                       # True for paper fills; never shown as real
    message: str = ""
    raw: dict = field(default_factory=dict)


class BrokerAdapter(ABC):
    environment: Environment

    @abstractmethod
    def capabilities(self) -> Capabilities: ...

    @abstractmethod
    def status(self) -> AdapterStatus: ...

    @abstractmethod
    def heartbeat(self) -> datetime:
        """Return the broker-confirmed time of a successful round trip."""

    @abstractmethod
    def account_snapshot(self, account_id: str) -> AccountSnapshot: ...

    @abstractmethod
    def place_order(self, order: OrderRequest) -> OrderEvent:
        """Called only by ExecutionGateway after risk approval."""

    @abstractmethod
    def cancel_order(self, client_order_id: str) -> OrderEvent: ...
