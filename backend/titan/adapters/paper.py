"""Paper broker: a local simulator. Every event it produces is marked
simulated=True and environment=PAPER. Fills use the supplied quote's
far side (ask for buys, bid for sells) plus a configurable slippage, never
mid, so results are not flattered."""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Callable

from titan.adapters.base import AdapterStatus, BrokerAdapter, Capabilities, OrderEvent, OrderStatus
from titan.domain.models import (
    AccountSnapshot,
    Environment,
    Market,
    OrderRequest,
    OrderType,
    Position,
    Quote,
    Side,
)


class PaperBroker(BrokerAdapter):
    environment = Environment.PAPER

    def __init__(self, account_id: str, currency: str, cash: Decimal, quote_fn: Callable[[OrderRequest], Quote],
                 clock: Callable[[], datetime], slippage_bps: Decimal = Decimal("5"),
                 fee_bps: Decimal = Decimal("10"),
                 fee_fn: Callable[[OrderRequest, Decimal], Decimal] | None = None):
        self.account_id = account_id
        self.currency = currency
        self.cash = cash
        self.positions: dict = {}
        self._quote = quote_fn
        self._clock = clock
        self.slippage_bps = slippage_bps
        self.fee_bps = fee_bps
        self._fee_fn = fee_fn          # broker-specific commission model (e.g. per share / per contract)
        self.events: list[OrderEvent] = []
        self.resting: dict[str, OrderRequest] = {}  # unfilled limit orders by client id

    def capabilities(self) -> Capabilities:
        return Capabilities("paper", frozenset(Market), False, True, None, "", "Local simulator")

    def status(self) -> AdapterStatus:
        return AdapterStatus.PAPER_ONLY

    def heartbeat(self) -> datetime:
        return self._clock()

    def account_snapshot(self, account_id: str) -> AccountSnapshot:
        pos = tuple(self.positions.values())
        equity = self.cash + sum((p.quantity * p.mark_price * p.instrument.multiplier for p in pos), Decimal("0"))
        return AccountSnapshot(account_id, Environment.PAPER, self.currency, self.cash, equity, pos,
                               self._clock(), "paper")

    def place_order(self, order: OrderRequest) -> OrderEvent:
        if order.environment != Environment.PAPER:
            raise ValueError("paper broker accepts paper orders only")
        px = self._marketable_price(order)
        if px is None:
            ev = OrderEvent(order.client_order_id, None, OrderStatus.SUBMITTED, Decimal("0"), None,
                            self._clock(), Environment.PAPER, True, "resting (not marketable)")
            self.resting[order.client_order_id] = order
            self.events.append(ev)
            return ev
        return self._fill(order, px)

    def check_resting(self) -> list[tuple[OrderRequest, OrderEvent]]:
        """Re-price resting limit orders against fresh quotes and fill the ones
        that have become marketable. Run on each quote update or timer tick and
        pass every result to ExecutionGateway.on_order_event."""
        out = []
        for cid, order in list(self.resting.items()):
            px = self._marketable_price(order)
            if px is not None:
                del self.resting[cid]
                out.append((order, self._fill(order, px)))
        return out

    def _marketable_price(self, order: OrderRequest) -> Decimal | None:
        """Fill price (far side plus slippage), or None if a limit order would not fill."""
        q = self._quote(order)
        slip = self.slippage_bps / Decimal("10000")
        px = q.ask * (1 + slip) if order.side == Side.BUY else q.bid * (1 - slip)
        if order.order_type == OrderType.LIMIT and order.limit_price is not None:
            if (order.side == Side.BUY and px > order.limit_price) or (order.side == Side.SELL and px < order.limit_price):
                return None
        return px

    def _fill(self, order: OrderRequest, px: Decimal) -> OrderEvent:
        mult = order.instrument.multiplier
        signed = order.quantity if order.side == Side.BUY else -order.quantity
        fee = self._fee_fn(order, px) if self._fee_fn else px * order.quantity * mult * self.fee_bps / Decimal("10000")
        if order.side == Side.BUY and px * order.quantity * mult + fee > self.cash:
            # A cash account cannot spend money it does not have: no implicit margin.
            ev = OrderEvent(order.client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None, self._clock(),
                            Environment.PAPER, True, "rejected: insufficient paper cash")
            self.events.append(ev)
            return ev
        self.cash -= signed * px * mult + fee
        key = order.instrument
        old = self.positions.get(key)
        if old is None:
            new_q, avg = signed, px
        else:
            new_q = old.quantity + signed
            if new_q == 0:
                avg = px
            elif (old.quantity > 0) == (signed > 0):
                avg = (old.avg_price * old.quantity + px * signed) / new_q
            elif (old.quantity > 0) != (new_q > 0):
                avg = px          # position flipped: the remainder was opened at this fill
            else:
                avg = old.avg_price  # partial reduce keeps the entry price
        if new_q == 0:
            self.positions.pop(key, None)
        else:
            self.positions[key] = Position(key, new_q, avg, px)
        ev = OrderEvent(order.client_order_id, f"paper-{len(self.events)+1}", OrderStatus.FILLED, order.quantity,
                        px, self._clock(), Environment.PAPER, True, f"simulated fill, fee {fee:.4f}")
        self.events.append(ev)
        return ev

    def cancel_order(self, client_order_id: str) -> OrderEvent:
        if self.resting.pop(client_order_id, None) is None:
            ev = OrderEvent(client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None, self._clock(),
                            Environment.PAPER, True, "cancel rejected: no resting order with this id")
        else:
            ev = OrderEvent(client_order_id, None, OrderStatus.CANCELLED, Decimal("0"), None, self._clock(),
                            Environment.PAPER, True)
        self.events.append(ev)
        return ev
