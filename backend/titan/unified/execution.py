"""ExecutionRouter: paper-only order routing for SA: and US: symbols.

Order path: market-specific validation (tick size, lot, session) -> ExecutionGateway (owns the
unchanged RiskEngine: kill switch, caps in SAR via the 3.75 peg, quote freshness, duplicates)
-> broker. There is no live path: PAPER_TRADING defaults to True, and setting it False does not
enable anything, it only makes the router refuse every order (live needs the owner on his PC and
a reviewed code change).
"""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from typing import Callable

from titan.adapters.base import (AdapterNotConfigured, AdapterStatus, BrokerAdapter,
                                 Capabilities, OrderEvent, OrderStatus)
from titan.adapters.paper import PaperBroker
# Real Tadawul broker interface (Derayah OpenAPI / FIX when verified): kept in one place.
from titan.adapters.saudi import SaudiBrokerAdapter  # noqa: F401
from titan.domain.models import (AccountSnapshot, Environment, Market, OrderRequest, OrderType, Position, Quote,
                                 Side)
from titan.unified.sessions import MarketSessionManager
from titan.unified.symbols import parse


def paper_trading_enabled() -> bool:
    return os.environ.get("TITAN_PAPER_TRADING", "true").strip().lower() not in ("0", "false", "no")


# ------------------------------------------------------------------ Tadawul rules

# Saudi Exchange tick sizes, Main Market + Nomu, effective 2025-06-29
# (https://www.argaam.com/en/article/articledetail/id/1823880).
TADAWUL_TICKS = ((Decimal("25"), Decimal("0.01")), (Decimal("50"), Decimal("0.02")), (Decimal("100"), Decimal("0.05")),
                 (Decimal("250"), Decimal("0.10")), (Decimal("500"), Decimal("0.20")), (None, Decimal("0.50")))
SAUDI_COMMISSION = Decimal("0.00155")     # 0.155 % of value (CMA-capped broker schedule)
SAUDI_VAT = Decimal("0.15")               # VAT on the commission
SAUDI_DAILY_LIMIT = Decimal("0.10")       # +/-10 % static price limit vs previous close


def tadawul_tick(price: Decimal) -> Decimal:
    for upper, tick in TADAWUL_TICKS:
        if upper is None or price < upper:
            return tick
    return TADAWUL_TICKS[-1][1]


def on_tick(price: Decimal) -> bool:
    t = tadawul_tick(price)
    return (price / t) == (price / t).to_integral_value()


def round_to_tick(price: Decimal, side: Side) -> Decimal:
    """Buys round down, sells round up, so rounding never makes a limit more aggressive."""
    t = tadawul_tick(price)
    n = (price / t).to_integral_value(rounding=ROUND_DOWN)
    p = n * t
    if side == Side.SELL and p < price:
        p += t
    return p


class SaudiPaperSimulator(PaperBroker):
    """Tadawul paper simulator: SAR cash, whole shares, tick-size grid, 0.155 % + VAT commission,
    fills at the far side of a real quote plus slippage. Every event is simulated=True."""

    def __init__(self, account_id: str, cash: Decimal, quote_fn, clock, slippage_bps: Decimal = Decimal("10")):
        fee_bps = SAUDI_COMMISSION * (1 + SAUDI_VAT) * Decimal("10000")
        super().__init__(account_id, "SAR", cash, quote_fn, clock, slippage_bps=slippage_bps, fee_bps=fee_bps)

    def validate(self, order: OrderRequest, prev_close: Decimal | None = None) -> list[str]:
        errs = []
        if order.instrument.market != Market.SAUDI_EQUITY or order.instrument.currency != "SAR":
            errs.append("NOT_A_SAUDI_INSTRUMENT")
        q = order.quantity
        if q <= 0 or q != q.to_integral_value():
            errs.append("TADAWUL_WHOLE_SHARES_ONLY")
        if order.order_type == OrderType.LIMIT:
            if order.limit_price is None or order.limit_price <= 0:
                errs.append("LIMIT_PRICE_REQUIRED")
            elif not on_tick(order.limit_price):
                errs.append(f"OFF_TICK (tick {tadawul_tick(order.limit_price)} SAR)")
            elif prev_close is not None and abs(order.limit_price / prev_close - 1) > SAUDI_DAILY_LIMIT:
                errs.append("OUTSIDE_DAILY_PRICE_LIMIT")
        return errs

    def _marketable_price(self, order):
        px = super()._marketable_price(order)
        return None if px is None else round_to_tick(px, Side.SELL if order.side == Side.BUY else Side.BUY)


# ------------------------------------------------------------------ Alpaca paper (US)

class AlpacaPaperBroker(BrokerAdapter):
    """Alpaca *paper* trading only. The host is fixed to paper-api.alpaca.markets and cannot be
    changed by config; live keys used here fail at Alpaca. Keys: alpaca_key_id / alpaca_secret_key."""
    environment = Environment.PAPER
    HOST = "https://paper-api.alpaca.markets"

    def __init__(self, secrets=None, http=None):
        self._s = secrets
        self._http = http or self._urllib

    def _keys(self):
        try:
            k, s = self._s.get("alpaca_key_id"), self._s.get("alpaca_secret_key")
        except Exception:  # noqa: BLE001
            k = s = None
        if not (k and s):
            raise AdapterNotConfigured("Alpaca paper keys not set (free paper account)")
        return {"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s}

    def _urllib(self, method, path, headers, body=None):
        req = urllib.request.Request(self.HOST + path, method=method, headers={**headers, "Content-Type": "application/json"},
                                     data=json.dumps(body).encode() if body is not None else None)
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 (fixed paper host)
            return json.loads(r.read() or b"{}")

    def capabilities(self):
        return Capabilities("alpaca-paper", frozenset({Market.US_EQUITY}), False, True, None,
                            "https://docs.alpaca.markets/docs/paper-trading", "paper only")

    def status(self):
        try:
            self._keys()
            return AdapterStatus.PAPER_ONLY
        except AdapterNotConfigured:
            return AdapterStatus.NOT_CONFIGURED

    def heartbeat(self):
        d = self._http("GET", "/v2/clock", self._keys())
        return datetime.fromisoformat(d["timestamp"].replace("Z", "+00:00")) if "timestamp" in d else datetime.now(timezone.utc)

    def account_snapshot(self, account_id):
        h = self._keys()
        a = self._http("GET", "/v2/account", h)
        pos = tuple(Position(parse(p["symbol"]).instrument(), Decimal(p["qty"]), Decimal(p["avg_entry_price"]),
                             Decimal(p["current_price"])) for p in self._http("GET", "/v2/positions", h))
        return AccountSnapshot(account_id, Environment.PAPER, "USD", Decimal(a["cash"]), Decimal(a["equity"]), pos,
                               datetime.now(timezone.utc), "alpaca-paper")

    def place_order(self, order):
        if order.environment != Environment.PAPER:
            raise ValueError("Alpaca adapter is paper-only")
        sym = parse(order.instrument.symbol)
        body = {"symbol": sym.ticker.replace("-", "."), "qty": str(order.quantity), "side": order.side.value,
                "type": "limit" if order.order_type == OrderType.LIMIT else "market", "time_in_force": "day",
                "client_order_id": order.client_order_id}
        if order.order_type == OrderType.LIMIT:
            body["limit_price"] = str(order.limit_price)
        try:
            d = self._http("POST", "/v2/orders", self._keys(), body)
        except urllib.error.HTTPError as e:
            return OrderEvent(order.client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None,
                              datetime.now(timezone.utc), Environment.PAPER, True, f"alpaca paper HTTP {e.code}")
        filled = Decimal(d.get("filled_qty") or "0")
        st = OrderStatus.FILLED if d.get("status") == "filled" else OrderStatus.SUBMITTED
        return OrderEvent(order.client_order_id, d.get("id"), st, filled,
                          Decimal(d["filled_avg_price"]) if d.get("filled_avg_price") else None,
                          datetime.now(timezone.utc), Environment.PAPER, True, "alpaca paper", {"status": d.get("status")})

    def cancel_order(self, client_order_id):
        h = self._keys()
        o = self._http("GET", f"/v2/orders:by_client_order_id?client_order_id={client_order_id}", h)
        self._http("DELETE", f"/v2/orders/{o['id']}", h)
        return OrderEvent(client_order_id, o.get("id"), OrderStatus.CANCELLED, Decimal("0"), None,
                          datetime.now(timezone.utc), Environment.PAPER, True)


# ------------------------------------------------------------------ router

class ExecutionRouter:
    def __init__(self, gateway, accounts: dict[str, str], validators: dict[str, Callable] | None = None,
                 sessions: MarketSessionManager | None = None, paper_flag: Callable[[], bool] = paper_trading_enabled):
        """gateway: ExecutionGateway (risk inside). accounts: {"SA": account_id, "US": account_id}."""
        self.gateway, self.accounts = gateway, accounts
        self.validators = validators or {}
        self.sessions = sessions or MarketSessionManager()
        self._paper = paper_flag

    def submit(self, order: OrderRequest, quote: Quote | None, now: datetime, prev_close: Decimal | None = None) -> dict:
        reasons = []
        if not self._paper():
            reasons.append("PAPER_TRADING_FLAG_OFF: router refuses all orders (live is not enabled in code)")
        if order.environment != Environment.PAPER:
            reasons.append("LIVE_ROUTING_NOT_AVAILABLE")
        try:
            sym = parse(order.instrument.symbol)
        except ValueError as e:
            return {"routed": False, "reasons": [f"BAD_SYMBOL: {e}"]}
        if order.instrument.symbol != sym.canonical:
            reasons.append(f"NON_CANONICAL_SYMBOL (use {sym.canonical})")
        acct = self.accounts.get(sym.prefix)
        if acct is None or order.account_id != acct:
            reasons.append(f"WRONG_ACCOUNT_FOR_{sym.prefix} (expected {acct})")
        v = self.validators.get(sym.prefix)
        if v:
            reasons += v(order, prev_close)
        ses = self.sessions.status(sym.prefix, now)
        if order.intent.value == "open" and not ses["tradable"]:
            reasons.append(f"SESSION_{ses['phase'].upper()}")
        if reasons:
            return {"routed": False, "reasons": reasons, "session": ses}
        res = self.gateway.submit(order, quote, now)
        return {"routed": res.decision.approved, "reasons": list(res.decision.reasons), "session": ses,
                "event": None if res.event is None else {"status": res.event.status.value, "simulated": res.event.simulated,
                                                         "price": None if res.event.avg_fill_price is None
                                                         else str(res.event.avg_fill_price), "msg": res.event.message}}
