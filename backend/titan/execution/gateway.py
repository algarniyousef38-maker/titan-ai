"""The only path from a trading decision to a broker.

ExecutionGateway owns the RiskEngine. Agents call `submit`; there is no
method that sends an order without risk evaluation, and no override flag.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Callable

from titan.adapters.base import BrokerAdapter, OrderEvent, OrderStatus
from titan.adapters.notify import EventKind, Notification, Notifier
from titan.domain.models import Environment, OrderRequest, Quote, RiskDecision
from titan.risk.engine import RiskEngine


@dataclass
class SubmitResult:
    decision: RiskDecision
    event: OrderEvent | None


class ExecutionGateway:
    def __init__(self, engine: RiskEngine, brokers: dict[str, BrokerAdapter], notifier: Notifier,
                 audit: Callable[[str, dict], None]):
        self._engine = engine
        self._brokers = brokers
        self._notify = notifier
        self._audit = audit

    def submit(self, order: OrderRequest, quote: Quote | None, now: datetime) -> SubmitResult:
        decision = self._engine.evaluate(order, quote, now)
        sim = order.environment == Environment.PAPER
        broker = self._brokers.get(order.account_id)
        if decision.approved and (broker is None or broker.environment != order.environment):
            # The engine records approved orders as working; release this one,
            # since it can never reach a broker and would otherwise stay counted
            # in exposure forever.
            self._engine.order_terminal(order.account_id, order.client_order_id)
            decision.reject("NO_BROKER_FOR_ACCOUNT_ENVIRONMENT")
        self._audit("risk_decision", {"client_order_id": order.client_order_id, "approved": decision.approved,
                                      "reasons": decision.reasons, "checks": decision.checks_passed})
        if not decision.approved:
            self._notify.send(Notification(EventKind.ORDER_REJECTED, f"Risk rejected {order.instrument.symbol}",
                                           ", ".join(decision.reasons), now, sim))
            return SubmitResult(decision, None)
        assert broker is not None
        try:
            ev = broker.place_order(order)
        except Exception as e:  # broker/API failure: outcome unknown, keep it as working
            # (still counted in exposure) until the reconciler resolves it.
            self._audit("api_failure", {"client_order_id": order.client_order_id, "error": type(e).__name__})
            self._notify.send(Notification(EventKind.API_FAILURE, "Order submission failed", type(e).__name__, now, sim))
            return SubmitResult(decision, None)
        self.on_order_event(order, ev, now)
        return SubmitResult(decision, ev)

    def on_order_event(self, order: OrderRequest, ev: OrderEvent, now: datetime) -> None:
        """Record a broker event for an approved order: on submit, and later for
        fills or cancels of resting orders. Terminal events release the order
        from the engine's working set."""
        if ev.status in (OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.REJECTED):
            self._engine.order_terminal(order.account_id, order.client_order_id)
        self._audit("order_event", {"client_order_id": ev.client_order_id, "status": ev.status.value,
                                    "simulated": ev.simulated})
        kind = {OrderStatus.FILLED: EventKind.ORDER_FILLED, OrderStatus.PARTIALLY_FILLED: EventKind.ORDER_PARTIAL,
                OrderStatus.REJECTED: EventKind.ORDER_REJECTED}.get(ev.status, EventKind.ORDER_SUBMITTED)
        self._notify.send(Notification(kind, f"{ev.status.value}: {order.side.value} {order.quantity} {order.instrument.symbol}",
                                       ev.message, now, ev.simulated))
