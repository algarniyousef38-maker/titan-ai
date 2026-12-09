"""Binance Spot TESTNET execution for the paper account.

- Host is hard-wired to https://testnet.binance.vision (test funds only).
  There is no parameter to point it at the production exchange.
- Orders are LIMIT IOC with our client_order_id, so a resting order never
  lingers and duplicates are rejected by the exchange as well.
- The local book (cash/positions within the 2,000 SAR paper allocation) is
  updated from the exchange's reported fills, so testnet's large free
  balances never inflate our numbers.
- Keys come from Windows Credential Manager (binance_testnet_key/secret);
  they are never logged.
Docs: https://developers.binance.com/docs/binance-spot-api-docs/testnet
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

from titan.adapters.base import OrderEvent, OrderStatus
from titan.adapters.paper import PaperBroker
from titan.domain.models import Environment, OrderRequest, OrderType, Position, Side

TESTNET = "https://testnet.binance.vision"


def sign(secret: str, query: str) -> str:
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


class BinanceTestnetBroker(PaperBroker):
    def __init__(self, *a, api_key: str, api_secret: str, http=None, **kw):
        super().__init__(*a, **kw)
        self._k, self._s = api_key, api_secret
        self._http = http or self._urlopen
        self.filters: dict[str, dict] = {}

    def __repr__(self):
        return "BinanceTestnetBroker(<redacted>)"

    @staticmethod
    def _urlopen(method: str, url: str, headers: dict) -> dict:
        req = urllib.request.Request(url, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310 (fixed testnet host)
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            raise RuntimeError(f"testnet HTTP {e.code}: {body}") from None

    def _signed(self, method: str, path: str, params: dict) -> dict:
        params = {**params, "timestamp": int(time.time() * 1000), "recvWindow": 5000}
        q = urllib.parse.urlencode(params)
        url = f"{TESTNET}{path}?{q}&signature={sign(self._s, q)}"
        return self._http(method, url, {"X-MBX-APIKEY": self._k})

    def ping_account(self) -> bool:
        d = self._signed("GET", "/api/v3/account", {"omitZeroBalances": "true"})
        return "balances" in d

    def _step(self, symbol: str) -> tuple[Decimal, Decimal]:
        if symbol not in self.filters:
            d = self._http("GET", f"{TESTNET}/api/v3/exchangeInfo?symbol={symbol}", {})
            f = {x["filterType"]: x for x in d["symbols"][0]["filters"]}
            self.filters[symbol] = {"step": Decimal(f["LOT_SIZE"]["stepSize"]), "tick": Decimal(f["PRICE_FILTER"]["tickSize"])}
        return self.filters[symbol]["step"], self.filters[symbol]["tick"]

    def query_order(self, symbol: str, client_order_id: str) -> dict | None:
        """Exchange view of an order by our client id; None if it never arrived."""
        try:
            return self._signed("GET", "/api/v3/order", {"symbol": symbol, "origClientOrderId": client_order_id[:36]})
        except RuntimeError as e:
            if "-2013" in str(e):        # Binance: "Order does not exist."
                return None
            raise

    def apply_fill(self, symbol: str, side: str, filled: Decimal, quote_qty: Decimal) -> tuple[Decimal, Decimal]:
        """Apply an exchange-reported fill to the local paper ledger."""
        from titan.domain.models import Instrument, Market
        avg = quote_qty / filled
        fee = avg * filled * self.fee_bps / Decimal("10000")       # modelled fee (testnet reports 0)
        signed = filled if side == "buy" else -filled
        self.cash -= signed * avg + fee
        inst = Instrument(symbol, Market.CRYPTO_SPOT, "USDT")
        old = self.positions.get(inst)
        new_q = signed if old is None else old.quantity + signed
        if new_q == 0:
            self.positions.pop(inst, None)
        else:
            if old is None:
                a = avg
            elif (old.quantity > 0) == (signed > 0):
                a = (old.avg_price * old.quantity + avg * signed) / new_q
            else:
                a = old.avg_price
            self.positions[inst] = Position(inst, new_q, a, avg)
        return avg, fee

    def place_order(self, order: OrderRequest) -> OrderEvent:
        if order.environment != Environment.PAPER:
            raise ValueError("testnet broker accepts paper orders only")
        if order.order_type != OrderType.LIMIT or order.limit_price is None:
            raise ValueError("testnet broker sends LIMIT IOC orders only")
        sym = order.instrument.symbol
        step, tick = self._step(sym)
        qty = (order.quantity // step) * step
        px = (order.limit_price // tick) * tick
        r = self._signed("POST", "/api/v3/order", {
            "symbol": sym, "side": order.side.value.upper(), "type": "LIMIT", "timeInForce": "IOC",
            "quantity": format(qty.normalize(), "f"), "price": format(px.normalize(), "f"),
            "newClientOrderId": order.client_order_id[:36], "newOrderRespType": "FULL"})
        filled = Decimal(r.get("executedQty", "0"))
        if filled <= 0:
            ev = OrderEvent(order.client_order_id, str(r.get("orderId")), OrderStatus.CANCELLED, Decimal("0"), None,
                            self._clock(), Environment.PAPER, True, "testnet IOC not filled", {"status": r.get("status")})
            self.events.append(ev)
            return ev
        avg, fee = self.apply_fill(sym, order.side.value, filled, Decimal(r["cummulativeQuoteQty"]))
        # IOC: any unfilled remainder is cancelled by the exchange, so the order is terminal.
        st = OrderStatus.FILLED
        ev = OrderEvent(order.client_order_id, str(r["orderId"]), st, filled, avg, self._clock(), Environment.PAPER,
                        True, f"binance testnet fill {filled}/{qty}" + (" (IOC remainder expired)" if filled < qty else "") + f", modelled fee {fee:.4f}", {"status": r.get("status")})
        self.events.append(ev)
        return ev
