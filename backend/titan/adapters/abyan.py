"""Abyan Trading (أبيان تداول) — Abyan Capital, CMA licence 24290-02.

What exists (checked 2026-12-10):
  * Abyan offers Saudi investors US equities, ETFs and single-leg US options,
    execution-only. Its brokerage backend is Alpaca's Broker API (B2B; not a
    retail API we can call): https://alpaca.markets/blog/abyan-capital-launches-shariah-compliant-self-directed-access-to-us-markets-with-alpaca/
  * The only programmatic channel Abyan offers its clients is an MCP connector
    for AI assistants: OAuth login on Abyan's own page, read access to the
    account, and order *drafts* that the client must confirm in the Abyan app
    before anything reaches the market. There is no documented public REST/FIX
    API for an unattended server.

Therefore this adapter is PAPER ONLY. It simulates fills locally (far side of
the quote + slippage, never mid) with Abyan's published commission schedule,
and it is reached only through ExecutionGateway like every other broker.
A LIVE instance cannot be constructed.

TODO(owner): if Abyan publishes an authorised client API, implement live
routing in a separate class behind the same contract, store credentials via
SecretStore ("abyan_*"), and enable it only after the owner approves live
trading on his PC. No withdrawal / transfer method may ever be added.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Callable

from titan.adapters.base import AdapterStatus, AdapterUnavailable, BrokerAdapter, Capabilities, OrderEvent, OrderStatus
from titan.adapters.paper import PaperBroker
from titan.domain.models import AccountSnapshot, Environment, Market, OrderRequest, OrderType, Quote, Side

MARKETS = frozenset({Market.US_EQUITY, Market.US_OPTIONS})

# Published first-month rates (50% discount), USD. Abyan's standard rate after the
# first month is not confirmed in writing; STANDARD_MULTIPLIER=2 is a conservative
# assumption (paper P&L is under-, not over-stated). VAT is not modelled.
EQ_PER_SHARE, EQ_MIN, EQ_CAP_PCT = Decimal("0.0075"), Decimal("0.945"), Decimal("0.05")
OPT_LOW_PREMIUM = Decimal("0.10")
OPT_LOW = (Decimal("0.245"), Decimal("0.495"))     # per contract, minimum per order
OPT_HIGH = (Decimal("0.495"), Decimal("0.995"))
STANDARD_MULTIPLIER = Decimal("2")


def commission_usd(order: OrderRequest, price: Decimal, multiplier: Decimal = STANDARD_MULTIPLIER) -> Decimal:
    q = order.quantity
    if order.instrument.market == Market.US_OPTIONS:
        per, mn = OPT_LOW if price <= OPT_LOW_PREMIUM else OPT_HIGH
        fee = max(per * q, mn)
    else:
        value = price * q * order.instrument.multiplier
        fee = min(max(EQ_PER_SHARE * q, EQ_MIN), EQ_CAP_PCT * value)
    return (fee * multiplier).quantize(Decimal("0.0001"), ROUND_HALF_UP)


class AbyanBroker(BrokerAdapter):
    """Abyan account simulated locally. environment is always PAPER."""

    environment = Environment.PAPER

    def __init__(self, account_id: str, cash_usd: Decimal, quote_fn: Callable[[OrderRequest], Quote],
                 clock: Callable[[], datetime], environment: Environment = Environment.PAPER,
                 slippage_bps: Decimal = Decimal("5")):
        if environment != Environment.PAPER:
            raise AdapterUnavailable("Abyan live execution is not available: no authorised public API; "
                                     "live trading also needs the owner's explicit approval")
        self.account_id = account_id
        self._sim = PaperBroker(account_id, "USD", cash_usd, quote_fn, clock, slippage_bps=slippage_bps,
                                fee_fn=commission_usd)
        self._clock = clock

    def capabilities(self) -> Capabilities:
        return Capabilities(
            name="abyan",
            markets=MARKETS,
            market_data=False,
            execution=True,
            realtime=None,
            official_docs="https://alpaca.markets/blog/abyan-capital-launches-shariah-compliant-self-directed-access-to-us-markets-with-alpaca/",
            notes="Paper simulation only. Abyan's client channel is an MCP connector with in-app order confirmation; "
                  "no public server API. US options: single-leg, long, limit only (risk engine + adapter).",
        )

    def status(self) -> AdapterStatus:
        return AdapterStatus.PAPER_ONLY

    def heartbeat(self) -> datetime:
        return self._clock()

    def account_snapshot(self, account_id: str) -> AccountSnapshot:
        return replace(self._sim.account_snapshot(account_id), source="abyan-paper")

    def _reject(self, order: OrderRequest, why: str) -> OrderEvent:
        return OrderEvent(order.client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None, self._clock(),
                          Environment.PAPER, True, f"rejected: {why}")

    def place_order(self, order: OrderRequest) -> OrderEvent:
        """Called only by ExecutionGateway after risk approval. Defence in depth below
        repeats Abyan's own product limits; the risk engine remains the authority."""
        if order.environment != Environment.PAPER:
            return self._reject(order, "Abyan adapter is paper only")
        if order.instrument.market not in MARKETS:
            return self._reject(order, f"Abyan does not offer {order.instrument.market.value}")
        if order.leverage != 1:
            return self._reject(order, "no leverage on Abyan")
        if order.instrument.market == Market.US_OPTIONS:
            if order.order_type != OrderType.LIMIT:
                return self._reject(order, "options are limit-only")
            if order.side == Side.SELL and self._sim.positions.get(order.instrument) is None:
                return self._reject(order, "options are long-only (no writing)")
        return self._sim.place_order(order)

    def check_resting(self):
        return self._sim.check_resting()

    def cancel_order(self, client_order_id: str) -> OrderEvent:
        return self._sim.cancel_order(client_order_id)
