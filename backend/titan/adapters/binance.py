"""Binance adapter (Spot). USD-M futures is not wired yet.

Official docs: https://developers.binance.com/docs/binance-spot-api-docs
               https://developers.binance.com/docs/binance-spot-api-docs/testnet/general-info
API key restrictions endpoint (live only): GET /sapi/v1/account/apiRestrictions
(reports enableWithdrawals, ipRestrict, enableFutures, ...).

Environments
- PAPER -> Spot Test Network, https://testnet.binance.vision (play money).
  Only /api endpoints exist there, so /sapi apiRestrictions cannot be checked;
  testnet funds cannot be withdrawn, so the check is not needed. The key is
  verified by a signed GET /api/v3/account instead.
- LIVE  -> https://api.binance.com. Requires a passing apiRestrictions check
  (no withdrawals, IP-restricted, no transfers). The risk engine blocks live
  orders anyway until the owner enables live trading.

Base URLs are fixed per environment and cannot be configured, so a paper
account can never send orders to the live exchange.

Safety rule enforced here: the adapter refuses to start if the key has
withdrawals enabled or is not IP-restricted (live).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable, Protocol

from titan.adapters.base import (
    AdapterNotConfigured, AdapterStatus, Bar, BrokerAdapter, Capabilities, MarketDataAdapter, OrderEvent, OrderStatus,
)
from titan.domain.models import (
    AccountSnapshot, Environment, Instrument, Market, OrderRequest, OrderType, Position, Quote,
)

BASE_URLS = {
    Environment.PAPER: "https://testnet.binance.vision",
    Environment.LIVE: "https://api.binance.com",
}
RECV_WINDOW_MS = 5000
# Binance accepts newClientOrderId matching this pattern.
CLIENT_ID_RE = re.compile(r"^[.A-Z:/a-z0-9_-]{1,36}$")
INTERVALS = {"1s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"}

_STATUS = {
    "NEW": OrderStatus.SUBMITTED,
    "PENDING_NEW": OrderStatus.SUBMITTED,
    "PARTIALLY_FILLED": OrderStatus.PARTIALLY_FILLED,
    "FILLED": OrderStatus.FILLED,
    "CANCELED": OrderStatus.CANCELLED,
    "PENDING_CANCEL": OrderStatus.SUBMITTED,   # not terminal yet
    "REJECTED": OrderStatus.REJECTED,
    "EXPIRED": OrderStatus.CANCELLED,
    "EXPIRED_IN_MATCH": OrderStatus.CANCELLED,
}


class UnsafeApiKey(RuntimeError):
    pass


class BinanceApiError(RuntimeError):
    """A definite answer from Binance (HTTP 4xx with an error code)."""

    def __init__(self, http_status: int, code: int | None, msg: str):
        super().__init__(f"HTTP {http_status} code {code}: {msg}")
        self.http_status, self.code, self.msg = http_status, code, msg


class BinanceUnknownOutcome(RuntimeError):
    """HTTP 5xx, timeout or network error: Binance docs say the request may or
    may not have executed. Callers must treat the order as working until the
    reconciler resolves it."""


class Transport(Protocol):
    def __call__(self, method: str, url: str, headers: dict[str, str]) -> tuple[int, object]: ...


def urllib_transport(method: str, url: str, headers: dict[str, str], timeout: float = 10.0) -> tuple[int, object]:
    """Default transport: standard library only, no extra dependency."""
    req = urllib.request.Request(url, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        body = e.read()
        try:
            return e.code, json.loads(body or b"null")
        except ValueError:
            return e.code, {"msg": body[:200].decode("utf-8", "replace")}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise BinanceUnknownOutcome(type(e).__name__) from None


def sign(payload: str, secret: str) -> str:
    """HMAC-SHA256 hex signature over the exact query string sent."""
    return hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()


def assert_key_restrictions_safe(restrictions: dict) -> None:
    """Validate the JSON returned by /sapi/v1/account/apiRestrictions."""
    if restrictions.get("enableWithdrawals", True):
        raise UnsafeApiKey("API key has withdrawals enabled: disable withdrawals before connecting")
    if not restrictions.get("ipRestrict", False):
        raise UnsafeApiKey("API key is not IP-restricted: restrict it to this machine's IP")
    if restrictions.get("enableInternalTransfer", False) or restrictions.get("permitsUniversalTransfer", False):
        raise UnsafeApiKey("API key permits transfers: disable transfer permissions")


def _fmt(x: Decimal) -> str:
    s = format(x.normalize(), "f")
    return s


def _ms_to_dt(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


@dataclass(frozen=True)
class SymbolFilters:
    tick_size: Decimal
    min_price: Decimal
    step_size: Decimal
    min_qty: Decimal
    min_notional: Decimal

    def problems(self, qty: Decimal, price: Decimal | None) -> list[str]:
        out = []
        if qty < self.min_qty:
            out.append(f"quantity {qty} below minQty {self.min_qty}")
        if self.step_size > 0 and (qty - self.min_qty) % self.step_size != 0:
            out.append(f"quantity {qty} not a multiple of stepSize {self.step_size}")
        if price is not None:
            if price < self.min_price:
                out.append(f"price {price} below minPrice {self.min_price}")
            if self.tick_size > 0 and (price - self.min_price) % self.tick_size != 0:
                out.append(f"price {price} not a multiple of tickSize {self.tick_size}")
            if qty * price < self.min_notional:
                out.append(f"notional {qty * price} below minNotional {self.min_notional}")
        return out


class BinanceAdapter(BrokerAdapter, MarketDataAdapter):
    def __init__(self, environment: Environment, api_key: str | None = None, api_secret: str | None = None,
                 transport: Transport | None = None, clock: Callable[[], datetime] | None = None,
                 quote_asset: str = "USDT"):
        self.environment = environment
        self.base_url = BASE_URLS[environment]
        self._key = api_key
        self._secret = api_secret
        self._send = transport or urllib_transport
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self.quote_asset = quote_asset
        self._verified = False
        self._symbol_of: dict[str, str] = {}          # client_order_id -> symbol, for cancel
        self._filters: dict[str, SymbolFilters] = {}
        self._time_offset_ms = 0                      # server - local, from heartbeat

    def __repr__(self) -> str:
        return f"BinanceAdapter({self.environment.value}, key=<redacted>)"

    # ------------------------------------------------------------- key checks
    def verify_key(self, restrictions: dict, allowed_markets: set[Market]) -> None:
        """Live: must be called with the response of GET /sapi/v1/account/apiRestrictions
        before any other call; re-run on every heartbeat. Fails closed: any problem
        leaves the adapter unverified."""
        self._verified = False
        assert_key_restrictions_safe(restrictions)
        if not restrictions.get("enableReading", False):
            raise UnsafeApiKey("API key cannot read account data")
        if restrictions.get("enableFutures", False) and Market.CRYPTO_USDM_FUTURES not in allowed_markets:
            raise UnsafeApiKey("API key has futures enabled but futures are not configured for automation")
        if restrictions.get("enableMargin", False):
            raise UnsafeApiKey("API key has margin enabled; margin is not configured")
        self._verified = True

    def connect(self, allowed_markets: set[Market]) -> None:
        """Verify the key against the exchange. Paper: a signed account read on the
        testnet must succeed. Live: apiRestrictions must pass verify_key."""
        self._verified = False
        if not (self._key and self._secret):
            raise AdapterNotConfigured("Binance API key/secret not set")
        if self.environment == Environment.LIVE:
            self.verify_key(self._request("GET", "/sapi/v1/account/apiRestrictions", {}, signed=True),
                            allowed_markets)
            return
        acct = self._request("GET", "/api/v3/account", {"omitZeroBalances": "true"}, signed=True)
        if not isinstance(acct, dict) or "balances" not in acct:
            raise UnsafeApiKey("testnet account read returned no balances")
        self._verified = True

    def capabilities(self) -> Capabilities:
        return Capabilities(
            name="binance",
            markets=frozenset({Market.CRYPTO_SPOT}),
            market_data=True,
            execution=True,
            realtime=True,
            official_docs="https://developers.binance.com/docs/binance-spot-api-docs",
            notes="Paper = Spot Test Network. USD-M futures not wired yet. "
                  "Availability depends on the owner's jurisdiction.",
        )

    def status(self) -> AdapterStatus:
        return AdapterStatus.READY if self._verified else AdapterStatus.NOT_CONFIGURED

    def _require(self):
        if not self._verified:
            raise AdapterNotConfigured("Binance key not configured or restrictions not verified")

    # ------------------------------------------------------------------ http
    def _request(self, method: str, path: str, params: dict[str, str], signed: bool = False) -> object:
        params = dict(params)
        headers = {}
        if signed:
            if not (self._key and self._secret):
                raise AdapterNotConfigured("Binance API key/secret not set")
            params["recvWindow"] = str(RECV_WINDOW_MS)
            params["timestamp"] = str(int(self._clock().timestamp() * 1000) + self._time_offset_ms)
            headers["X-MBX-APIKEY"] = self._key
        qs = urllib.parse.urlencode(params)
        if signed:
            qs = f"{qs}&signature={sign(qs, self._secret)}"
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        status, body = self._send(method, url, headers)
        if status >= 500 or status in (408, 429, 418):
            # 5xx: execution status unknown (Binance docs). 429/418: rate limited.
            raise BinanceUnknownOutcome(f"HTTP {status}")
        if status >= 400:
            code = body.get("code") if isinstance(body, dict) else None
            msg = body.get("msg", "") if isinstance(body, dict) else ""
            raise BinanceApiError(status, code, self._redact(str(msg)))
        return body

    def _redact(self, text: str) -> str:
        for s in (self._key, self._secret):
            if s:
                text = text.replace(s, "***")
        return text

    # ----------------------------------------------------------- market data
    @staticmethod
    def _symbol(instrument: Instrument) -> str:
        if instrument.market != Market.CRYPTO_SPOT:
            raise ValueError(f"Binance adapter supports crypto spot only, got {instrument.market.value}")
        return instrument.symbol.upper()

    def heartbeat(self) -> datetime:
        """Server time round trip; also refreshes the clock offset used for signing."""
        t0 = self._clock()
        body = self._request("GET", "/api/v3/time", {})
        server = int(body["serverTime"])  # type: ignore[index]
        self._time_offset_ms = server - int(t0.timestamp() * 1000)
        return _ms_to_dt(server)

    def get_quote(self, instrument: Instrument) -> Quote:
        sym = self._symbol(instrument)
        body = self._request("GET", "/api/v3/ticker/bookTicker", {"symbol": sym})
        # bookTicker carries no timestamp; stamp it with the local receive time.
        return Quote(instrument, Decimal(body["bidPrice"]), Decimal(body["askPrice"]), None,  # type: ignore[index]
                     self._clock(), f"binance-{self.environment.value}", False)

    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]:
        if interval not in INTERVALS:
            raise ValueError(f"unsupported interval {interval}")
        sym = self._symbol(instrument)
        rows = self._request("GET", "/api/v3/klines", {
            "symbol": sym, "interval": interval, "limit": "1000",
            "startTime": str(int(start.timestamp() * 1000)), "endTime": str(int(end.timestamp() * 1000)),
        })
        src = f"binance-{self.environment.value}"
        return [Bar(_ms_to_dt(r[0]), Decimal(r[1]), Decimal(r[2]), Decimal(r[3]), Decimal(r[4]), Decimal(r[5]), src)
                for r in rows]  # type: ignore[union-attr]

    def symbol_filters(self, symbol: str) -> SymbolFilters:
        if symbol not in self._filters:
            body = self._request("GET", "/api/v3/exchangeInfo", {"symbol": symbol})
            info = body["symbols"][0]  # type: ignore[index]
            f = {x["filterType"]: x for x in info["filters"]}
            notional = f.get("NOTIONAL") or f.get("MIN_NOTIONAL") or {}
            self._filters[symbol] = SymbolFilters(
                Decimal(f["PRICE_FILTER"]["tickSize"]), Decimal(f["PRICE_FILTER"]["minPrice"]),
                Decimal(f["LOT_SIZE"]["stepSize"]), Decimal(f["LOT_SIZE"]["minQty"]),
                Decimal(notional.get("minNotional", "0")))
        return self._filters[symbol]

    # --------------------------------------------------------------- account
    def account_snapshot(self, account_id: str, track: set[str] | None = None) -> AccountSnapshot:
        """Cash = free+locked quote asset. Other non-zero assets become positions
        marked at the best bid (one bookTicker call for all of them). Binance spot
        has no per-position cost basis, so avg_price is the mark until the journal
        supplies fills.

        `track` limits positions to these symbols (e.g. {"BTCUSDT"}). Use it when
        the account also holds balances the system does not manage, such as the
        balances the testnet pre-loads into every account."""
        self._require()
        body = self._request("GET", "/api/v3/account", {"omitZeroBalances": "true"}, signed=True)
        cash = Decimal("0")
        held: dict[str, Decimal] = {}
        for b in body["balances"]:  # type: ignore[index]
            qty = Decimal(b["free"]) + Decimal(b["locked"])
            if qty == 0:
                continue
            if b["asset"] == self.quote_asset:
                cash = qty
                continue
            sym = f"{b['asset']}{self.quote_asset}"
            if track is None or sym in track:
                held[sym] = qty
        marks: dict[str, Decimal] = {}
        if held:
            rows = self._request("GET", "/api/v3/ticker/bookTicker", {})  # all symbols, one call
            marks = {r["symbol"]: Decimal(r["bidPrice"]) for r in rows if r["symbol"] in held}  # type: ignore[union-attr]
        positions = tuple(Position(Instrument(sym, Market.CRYPTO_SPOT, self.quote_asset), qty, marks[sym], marks[sym])
                          for sym, qty in sorted(held.items()) if sym in marks)  # no market vs quote: not counted
        equity = cash + sum((p.quantity * p.mark_price for p in positions), Decimal("0"))
        return AccountSnapshot(account_id, self.environment, self.quote_asset, cash, equity, positions,
                               self._clock(), f"binance-{self.environment.value}")

    # ---------------------------------------------------------------- orders
    def _event(self, client_order_id: str, body: dict, message: str = "") -> OrderEvent:
        executed = Decimal(body.get("executedQty", "0"))
        quote_qty = Decimal(body.get("cummulativeQuoteQty", "0"))
        avg = (quote_qty / executed) if executed > 0 else None
        ts_ms = body.get("transactTime") or body.get("updateTime") or body.get("workingTime")
        ts = _ms_to_dt(int(ts_ms)) if ts_ms else self._clock()
        return OrderEvent(client_order_id, str(body.get("orderId")) if body.get("orderId") is not None else None,
                          _STATUS.get(body.get("status", ""), OrderStatus.SUBMITTED), executed, avg, ts,
                          self.environment, self.environment == Environment.PAPER, message or body.get("status", ""),
                          {**{k: v for k, v in body.items() if k != "fills"},
                           "commission": [(f.get("commission"), f.get("commissionAsset")) for f in body.get("fills", [])]})

    def _rejected(self, order: OrderRequest, msg: str) -> OrderEvent:
        return OrderEvent(order.client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None, self._clock(),
                          self.environment, self.environment == Environment.PAPER, msg)

    def place_order(self, order: OrderRequest) -> OrderEvent:
        """Called only by ExecutionGateway after risk approval.
        Local validation problems and Binance 4xx answers return REJECTED (definite).
        5xx/timeouts raise BinanceUnknownOutcome (the gateway keeps the order working)."""
        self._require()
        if order.environment != self.environment:
            raise ValueError("order environment does not match adapter environment")
        sym = self._symbol(order.instrument)
        if not CLIENT_ID_RE.match(order.client_order_id):
            return self._rejected(order, "client_order_id not accepted by Binance (1-36 chars, [.A-Za-z0-9:/_-])")
        if order.leverage != 1:
            return self._rejected(order, "spot orders cannot use leverage")
        params = {"symbol": sym, "side": order.side.value.upper(), "quantity": _fmt(order.quantity),
                  "newClientOrderId": order.client_order_id, "newOrderRespType": "FULL"}
        if order.order_type == OrderType.LIMIT:
            if order.limit_price is None:
                return self._rejected(order, "limit order without limit_price")
            params.update(type="LIMIT", timeInForce="GTC", price=_fmt(order.limit_price))
        elif order.order_type == OrderType.MARKET:
            params["type"] = "MARKET"
        else:
            return self._rejected(order, f"order type {order.order_type.value} not wired for Binance spot yet")
        problems = self.symbol_filters(sym).problems(order.quantity, order.limit_price)
        if problems:
            return self._rejected(order, "; ".join(problems))
        self._symbol_of[order.client_order_id] = sym
        try:
            body = self._request("POST", "/api/v3/order", params, signed=True)
        except BinanceApiError as e:
            return self._rejected(order, f"binance rejected: {e.code} {e.msg}")
        return self._event(order.client_order_id, body)  # type: ignore[arg-type]

    def cancel_order(self, client_order_id: str) -> OrderEvent:
        self._require()
        sym = self._symbol_of.get(client_order_id)
        if sym is None:
            return OrderEvent(client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None, self._clock(),
                              self.environment, self.environment == Environment.PAPER,
                              "cancel rejected: unknown client_order_id")
        try:
            body = self._request("DELETE", "/api/v3/order", {"symbol": sym, "origClientOrderId": client_order_id},
                                 signed=True)
        except BinanceApiError as e:
            return OrderEvent(client_order_id, None, OrderStatus.REJECTED, Decimal("0"), None, self._clock(),
                              self.environment, self.environment == Environment.PAPER,
                              f"cancel rejected: {e.code} {e.msg}")
        return self._event(client_order_id, body)  # type: ignore[arg-type]

    def open_orders(self, instrument: Instrument) -> list[dict]:
        """Open orders on one symbol (read-only). Returned as Binance sends them."""
        self._require()
        return self._request("GET", "/api/v3/openOrders", {"symbol": self._symbol(instrument)},
                             signed=True)  # type: ignore[return-value]

    def my_trades(self, instrument: Instrument, limit: int = 20) -> list[dict]:
        """The account's most recent fills on one symbol, as Binance reports them."""
        self._require()
        return self._request("GET", "/api/v3/myTrades", {"symbol": self._symbol(instrument), "limit": str(limit)},
                             signed=True)  # type: ignore[return-value]

    def query_order(self, client_order_id: str) -> OrderEvent:
        """For the reconciler: current state of an order we placed."""
        self._require()
        sym = self._symbol_of.get(client_order_id)
        if sym is None:
            raise KeyError(client_order_id)
        body = self._request("GET", "/api/v3/order", {"symbol": sym, "origClientOrderId": client_order_id},
                             signed=True)
        return self._event(client_order_id, body)  # type: ignore[arg-type]
