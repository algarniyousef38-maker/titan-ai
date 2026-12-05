"""Core domain types shared by adapters, risk engine and execution.

All money values are Decimal. Every order carries the account it targets,
the environment (paper/live), and a client_order_id used for duplicate
protection.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum


class Environment(str, Enum):
    PAPER = "paper"
    LIVE = "live"


class Market(str, Enum):
    SAUDI_EQUITY = "saudi_equity"
    US_EQUITY = "us_equity"
    US_OPTIONS = "us_options"
    CRYPTO_SPOT = "crypto_spot"
    CRYPTO_USDM_FUTURES = "crypto_usdm_futures"
    FX = "fx"


class Side(str, Enum):
    BUY = "buy"
    SELL = "sell"


class OrderType(str, Enum):
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OptionRight(str, Enum):
    CALL = "call"
    PUT = "put"


class Intent(str, Enum):
    """Whether the order opens/increases or reduces/closes exposure."""
    OPEN = "open"
    REDUCE = "reduce"


@dataclass(frozen=True)
class Instrument:
    symbol: str
    market: Market
    currency: str                     # quote currency: SAR, USD, USDT ...
    multiplier: Decimal = Decimal("1")  # 100 for standard US equity options
    option_right: OptionRight | None = None
    strike: Decimal | None = None
    expiry: str | None = None         # ISO date


@dataclass(frozen=True)
class Quote:
    instrument: Instrument
    bid: Decimal
    ask: Decimal
    last: Decimal | None
    ts: datetime                      # exchange/provider timestamp (tz-aware)
    source: str                       # provider name, e.g. "ibkr", "binance", "sahmk"
    is_delayed: bool

    @property
    def mid(self) -> Decimal:
        return (self.bid + self.ask) / 2

    @property
    def spread_bps(self) -> Decimal:
        m = self.mid
        if m <= 0:
            return Decimal("Infinity")
        return (self.ask - self.bid) / m * Decimal("10000")


@dataclass(frozen=True)
class OrderRequest:
    client_order_id: str
    account_id: str
    environment: Environment
    instrument: Instrument
    side: Side
    intent: Intent
    quantity: Decimal
    order_type: OrderType
    limit_price: Decimal | None = None
    stop_price: Decimal | None = None
    protective_stop: Decimal | None = None   # required for OPEN orders
    leverage: Decimal = Decimal("1")
    strategy_id: str | None = None
    strategy_version: str | None = None
    created_at: datetime | None = None


@dataclass(frozen=True)
class Position:
    instrument: Instrument
    quantity: Decimal          # signed: + long, - short
    avg_price: Decimal
    mark_price: Decimal

    @property
    def unrealized_pnl(self) -> Decimal:
        return (self.mark_price - self.avg_price) * self.quantity * self.instrument.multiplier


@dataclass(frozen=True)
class AccountSnapshot:
    """Broker-reported state used for reconciliation and limits."""
    account_id: str
    environment: Environment
    currency: str
    cash: Decimal
    equity: Decimal
    positions: tuple[Position, ...]
    as_of: datetime
    source: str


@dataclass
class RiskDecision:
    approved: bool
    reasons: list[str] = field(default_factory=list)
    checks_passed: list[str] = field(default_factory=list)

    def reject(self, code: str) -> None:
        self.approved = False
        self.reasons.append(code)
