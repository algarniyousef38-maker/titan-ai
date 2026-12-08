from datetime import datetime, timezone
from decimal import Decimal as D
from urllib.parse import parse_qs, urlparse

import pytest

from titan.adapters.binance_testnet import TESTNET, BinanceTestnetBroker, sign
from titan.domain.models import Environment, Instrument, Intent, Market, OrderRequest, OrderType, Side


def test_signature_matches_binance_doc_example():
    secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    q = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    assert sign(secret, q) == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"


def _broker(calls):
    def http(method, url, headers):
        calls.append((method, url, headers))
        assert url.startswith(TESTNET)
        if "exchangeInfo" in url:
            return {"symbols": [{"filters": [{"filterType": "LOT_SIZE", "stepSize": "0.00001"},
                                             {"filterType": "PRICE_FILTER", "tickSize": "0.01"}]}]}
        return {"orderId": 7, "status": "FILLED", "executedQty": "0.00100", "cummulativeQuoteQty": "100.0"}
    return BinanceTestnetBroker("a", "USDT", D("500"), None, lambda: datetime.now(timezone.utc),
                                api_key="K", api_secret="S", http=http)


def test_order_is_signed_ioc_on_testnet_and_updates_local_book():
    calls = []
    b = _broker(calls)
    inst = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    o = OrderRequest("e-1", "a", Environment.PAPER, inst, Side.BUY, Intent.OPEN, D("0.001009"), OrderType.LIMIT,
                     limit_price=D("100123.456"), protective_stop=D("99000"))
    ev = b.place_order(o)
    m, url, h = calls[-1]
    qs = parse_qs(urlparse(url).query)
    assert m == "POST" and h == {"X-MBX-APIKEY": "K"}
    assert qs["timeInForce"] == ["IOC"] and qs["quantity"] == ["0.001"] and qs["price"] == ["100123.45"]
    assert "signature" in qs and ev.simulated and ev.filled_qty == D("0.001") and ev.avg_fill_price == D("100000")
    assert b.positions[inst].quantity == D("0.001")
    assert b.cash == D("500") - D("100") - D("0.1")
    assert "K" not in repr(b) and "S" not in repr(b).replace("Sec", "")


def test_live_orders_refused():
    b = _broker([])
    inst = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    o = OrderRequest("e-2", "a", Environment.LIVE, inst, Side.BUY, Intent.OPEN, D("1"), OrderType.LIMIT, limit_price=D("1"))
    with pytest.raises(ValueError):
        b.place_order(o)
