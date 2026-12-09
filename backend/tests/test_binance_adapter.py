"""Binance spot adapter against a fake transport using response shapes from the
official docs (https://developers.binance.com/docs/binance-spot-api-docs)."""
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal as D

import pytest

from titan.adapters.base import AdapterNotConfigured, OrderStatus
from titan.adapters.binance import BinanceAdapter, BinanceUnknownOutcome, sign
from titan.domain.models import Environment, Instrument, Intent, Market, OrderRequest, OrderType, Side

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
BTC = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
KEY, SECRET = "testkey123", "testsecret456"

EXCHANGE_INFO = {"symbols": [{"symbol": "BTCUSDT", "filters": [
    {"filterType": "PRICE_FILTER", "minPrice": "0.01000000", "maxPrice": "1000000.00000000", "tickSize": "0.01000000"},
    {"filterType": "LOT_SIZE", "minQty": "0.00001000", "maxQty": "9000.00000000", "stepSize": "0.00001000"},
    {"filterType": "NOTIONAL", "minNotional": "5.00000000", "applyMinToMarket": True},
]}]}


class Fake:
    def __init__(self):
        self.calls = []
        self.routes = {}

    def on(self, method, path, status, body=None):
        self.routes[(method, path)] = status if callable(status) else (status, body)

    def __call__(self, method, url, headers):
        u = urllib.parse.urlsplit(url)
        self.calls.append((method, u.scheme + "://" + u.netloc, u.path, dict(urllib.parse.parse_qsl(u.query)), headers, u.query))
        r = self.routes[(method, u.path)]
        return r(dict(urllib.parse.parse_qsl(u.query))) if callable(r) else r


def adapter(env=Environment.PAPER):
    f = Fake()
    f.on("GET", "/api/v3/account", 200, {"balances": [
        {"asset": "USDT", "free": "1000.00000000", "locked": "0.00000000"},
        {"asset": "BTC", "free": "0.01000000", "locked": "0.00000000"}]})
    one = {"symbol": "BTCUSDT", "bidPrice": "90000.00", "bidQty": "1", "askPrice": "90000.10", "askQty": "1"}
    f.on("GET", "/api/v3/ticker/bookTicker", lambda q: (200, one if "symbol" in q else
                                                         [one, {**one, "symbol": "ETHBTC", "bidPrice": "0.03"}]))
    f.on("GET", "/api/v3/exchangeInfo", 200, EXCHANGE_INFO)
    a = BinanceAdapter(env, KEY, SECRET, transport=f, clock=lambda: NOW)
    return a, f


def order(**kw):
    base = dict(client_order_id="t-1", account_id="bn", environment=Environment.PAPER, instrument=BTC, side=Side.BUY,
                intent=Intent.OPEN, quantity=D("0.001"), order_type=OrderType.LIMIT, limit_price=D("80000.00"),
                protective_stop=D("75000"))
    base.update(kw)
    return OrderRequest(**base)


def test_signature_matches_binance_docs_example():
    payload = "symbol=LTCBTC&side=BUY&type=LIMIT&timeInForce=GTC&quantity=1&price=0.1&recvWindow=5000&timestamp=1499827319559"
    secret = "NhqPtmdSJYdKjVHjA7PZj4Mge3R5YNiP1e3UZjInClVN65XAbvqqM6A7H5fATj0j"
    assert sign(payload, secret) == "c8db56825ae71d6d79447849e617115f4a920fa2acdcab2b053c4b2838bd6b71"


def test_paper_uses_testnet_and_cannot_be_redirected():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    assert a.status().value == "ready"
    assert all(c[1] == "https://testnet.binance.vision" for c in f.calls)
    assert BinanceAdapter(Environment.LIVE).base_url == "https://api.binance.com"
    assert KEY not in repr(a) and SECRET not in repr(a)


def test_signed_request_shape():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    method, _, path, q, headers, raw = f.calls[-1]
    assert headers["X-MBX-APIKEY"] == KEY
    assert q["timestamp"] == str(int(NOW.timestamp() * 1000)) and q["recvWindow"] == "5000"
    unsigned, sig = raw.rsplit("&signature=", 1)
    assert sig == sign(unsigned, SECRET)
    assert SECRET not in raw


def test_no_calls_before_connect_and_no_key():
    a, _ = adapter()
    with pytest.raises(AdapterNotConfigured):
        a.place_order(order())
    with pytest.raises(AdapterNotConfigured):
        BinanceAdapter(Environment.PAPER).connect({Market.CRYPTO_SPOT})


def test_live_connect_requires_api_restrictions():
    a, f = adapter(Environment.LIVE)
    f.on("GET", "/sapi/v1/account/apiRestrictions", 200, {"enableWithdrawals": True, "ipRestrict": True,
                                                         "enableReading": True})
    from titan.adapters.binance import UnsafeApiKey
    with pytest.raises(UnsafeApiKey):
        a.connect({Market.CRYPTO_SPOT})
    assert a.status().value == "not_configured"


def test_quote_bars_snapshot_heartbeat():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    q = a.get_quote(BTC)
    assert (q.bid, q.ask, q.ts, q.is_delayed, q.source) == (D("90000.00"), D("90000.10"), NOW, False, "binance-paper")
    f.on("GET", "/api/v3/klines", 200, [[1764936000000, "1", "2", "0.5", "1.5", "10", 1764936059999, "15", 3, "5", "7", "0"]])
    bars = a.get_bars(BTC, "1m", NOW, NOW)
    assert bars[0].close == D("1.5") and bars[0].ts.year == 2025
    snap = a.account_snapshot("bn")
    assert snap.cash == D("1000") and snap.positions[0].quantity == D("0.01")
    assert snap.equity == D("1000") + D("0.01") * D("90000.00")
    assert a.account_snapshot("bn", track={"ETHUSDT"}).positions == ()
    f.on("GET", "/api/v3/time", 200, {"serverTime": int(NOW.timestamp() * 1000) + 1500})
    a.heartbeat()
    a.get_quote(BTC); a.account_snapshot("bn")
    assert f.calls[-2][3]["timestamp"] == str(int(NOW.timestamp() * 1000) + 1500)  # signed with server offset


def test_place_limit_order_params_and_event():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    f.on("POST", "/api/v3/order", 200, {"symbol": "BTCUSDT", "orderId": 28, "clientOrderId": "t-1",
                                        "transactTime": 1507725176595, "price": "80000.00", "origQty": "0.001",
                                        "executedQty": "0.00000000", "cummulativeQuoteQty": "0.00000000",
                                        "status": "NEW", "timeInForce": "GTC", "type": "LIMIT", "side": "BUY",
                                        "fills": []})
    ev = a.place_order(order())
    _, _, path, q, _, _ = f.calls[-1]
    assert path == "/api/v3/order"
    assert {k: q[k] for k in ("symbol", "side", "type", "timeInForce", "quantity", "price", "newClientOrderId")} == {
        "symbol": "BTCUSDT", "side": "BUY", "type": "LIMIT", "timeInForce": "GTC", "quantity": "0.001",
        "price": "80000", "newClientOrderId": "t-1"}
    assert ev.status == OrderStatus.SUBMITTED and ev.broker_order_id == "28" and ev.simulated


def test_market_fill_average_price():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    f.on("POST", "/api/v3/order", 200, {"orderId": 29, "status": "FILLED", "executedQty": "0.002",
                                        "cummulativeQuoteQty": "180.0002", "transactTime": 1507725176595})
    ev = a.place_order(order(client_order_id="t-2", order_type=OrderType.MARKET, limit_price=None, quantity=D("0.002")))
    assert ev.status == OrderStatus.FILLED and ev.avg_fill_price == D("90000.1")
    assert "price" not in f.calls[-1][3]


def test_exchange_filters_reject_locally():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    n = len(f.calls)
    ev = a.place_order(order(quantity=D("0.0000001")))
    assert ev.status == OrderStatus.REJECTED and "minQty" in ev.message
    ev = a.place_order(order(limit_price=D("80000.001")))
    assert ev.status == OrderStatus.REJECTED and "tickSize" in ev.message
    ev = a.place_order(order(quantity=D("0.00005")))  # 4 USDT notional
    assert ev.status == OrderStatus.REJECTED and "minNotional" in ev.message
    assert not any(c[2] == "/api/v3/order" for c in f.calls[n:])


def test_binance_4xx_is_definite_rejection_5xx_is_unknown():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    f.on("POST", "/api/v3/order", 400, {"code": -2010, "msg": "Account has insufficient balance for requested action."})
    ev = a.place_order(order())
    assert ev.status == OrderStatus.REJECTED and "-2010" in ev.message
    f.on("POST", "/api/v3/order", 503, {"code": -1001, "msg": "Internal error"})
    with pytest.raises(BinanceUnknownOutcome):
        a.place_order(order(client_order_id="t-3"))


def test_bad_client_id_and_non_spot_rejected():
    a, _ = adapter()
    a.connect({Market.CRYPTO_SPOT})
    assert a.place_order(order(client_order_id="x" * 37)).status == OrderStatus.REJECTED
    with pytest.raises(ValueError):
        a.place_order(order(instrument=Instrument("BTCUSDT", Market.CRYPTO_USDM_FUTURES, "USDT")))


def test_cancel_and_query():
    a, f = adapter()
    a.connect({Market.CRYPTO_SPOT})
    f.on("POST", "/api/v3/order", 200, {"orderId": 4, "status": "NEW", "executedQty": "0", "cummulativeQuoteQty": "0"})
    a.place_order(order(client_order_id="c-1"))
    f.on("DELETE", "/api/v3/order", 200, {"symbol": "BTCUSDT", "origClientOrderId": "c-1", "orderId": 4,
                                          "status": "CANCELED", "executedQty": "0.00000000",
                                          "cummulativeQuoteQty": "0.00000000", "transactTime": 1684804350068})
    ev = a.cancel_order("c-1")
    assert ev.status == OrderStatus.CANCELLED and f.calls[-1][3]["origClientOrderId"] == "c-1"
    assert a.cancel_order("unknown").status == OrderStatus.REJECTED
    f.on("GET", "/api/v3/order", 200, {"orderId": 4, "status": "EXPIRED", "executedQty": "0", "cummulativeQuoteQty": "0"})
    assert a.query_order("c-1").status == OrderStatus.CANCELLED


def test_testnet_check_script_flow_against_fake_exchange():
    import importlib.util, pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "binance_testnet_check.py"
    spec = importlib.util.spec_from_file_location("btc_check", p)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    a, f = adapter()
    f.on("GET", "/api/v3/time", 200, {"serverTime": int(NOW.timestamp() * 1000)})
    placed = []

    def post(q):
        placed.append(q)
        if q["type"] == "LIMIT":
            return 200, {"orderId": 1, "status": "NEW", "executedQty": "0", "cummulativeQuoteQty": "0"}
        px = D("90000.10") if q["side"] == "BUY" else D("90000.00")
        return 200, {"orderId": 2, "status": "FILLED", "executedQty": q["quantity"],
                     "cummulativeQuoteQty": str(D(q["quantity"]) * px)}
    f.on("POST", "/api/v3/order", post)
    f.on("DELETE", "/api/v3/order", 200, {"orderId": 1, "status": "CANCELED", "executedQty": "0",
                                          "cummulativeQuoteQty": "0"})
    f.on("GET", "/api/v3/klines", 200, [[1764936000000, "1", "2", "0.5", "1.5", "10", 1764936059999, "15", 3, "5", "7", "0"]])
    f.on("GET", "/api/v3/openOrders", lambda q: (200, [{"clientOrderId": c} for c in
                                                     [p["newClientOrderId"] for p in placed if p["type"] == "LIMIT"]]))
    lines = []
    assert mod.run(a, stage="fill", out=lines.append, now=lambda: NOW), lines
    assert [(q["side"], q["type"]) for q in placed] == [("BUY", "LIMIT"), ("BUY", "MARKET"), ("SELL", "MARKET")]
    assert D(placed[0]["price"]) == D("81000.00")
    assert all(c[1] == "https://testnet.binance.vision" for c in f.calls)


def test_testnet_public_check_needs_no_keys():
    import importlib.util, pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "binance_testnet_check.py"
    spec = importlib.util.spec_from_file_location("btc_check2", p)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    _, f = adapter()
    f.on("GET", "/api/v3/time", 200, {"serverTime": int(NOW.timestamp() * 1000)})
    f.on("GET", "/api/v3/klines", 200, [[1764936000000, "1", "2", "0.5", "1.5", "10", 1764936059999, "15", 3, "5", "7", "0"]])
    a = BinanceAdapter(Environment.PAPER, transport=f, clock=lambda: NOW)
    lines = []
    assert mod.run_public(a, out=lines.append), lines
    assert not any("X-MBX-APIKEY" in c[4] for c in f.calls)


def _load_script(name):
    import importlib.util, pathlib
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "binance_testnet_check.py"
    spec = importlib.util.spec_from_file_location(name, p)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod


def test_check_stage_sends_no_order_and_risk_blocks_bad_orders():
    mod = _load_script("btc_check3")
    a, f = adapter()
    f.on("GET", "/api/v3/time", 200, {"serverTime": int(NOW.timestamp() * 1000)})
    f.on("GET", "/api/v3/klines", 200, [[1764936000000, "1", "2", "0.5", "1.5", "10", 1764936059999, "15", 3, "5", "7", "0"]])
    f.on("GET", "/api/v3/openOrders", 200, [])
    lines = []
    assert mod.run(a, stage="check", out=lines.append, now=lambda: NOW), lines
    assert not any(c[0] in ("POST", "DELETE") for c in f.calls)
    text = "\n".join(lines)
    for label in ("testnet only", "risk engine approves", "risk engine blocks no stop-loss",
                  "risk engine blocks too large", "risk engine blocks live order"):
        assert f"[PASS] {label}" in text, text
    assert "No order was sent" in text


def test_check_stops_before_orders_when_a_check_fails():
    mod = _load_script("btc_check4")
    a, f = adapter()
    f.on("GET", "/api/v3/time", 200, {"serverTime": int(NOW.timestamp() * 1000) + 60_000})  # 60 s clock skew
    f.on("GET", "/api/v3/klines", 200, [])
    f.on("GET", "/api/v3/openOrders", 200, [])
    lines = []
    assert not mod.run(a, stage="fill", out=lines.append, now=lambda: NOW)
    assert not any(c[0] in ("POST", "DELETE") for c in f.calls)
    assert "FAILED at" in lines[-1]


def test_env_file_parser(tmp_path):
    mod = _load_script("btc_check5")
    p = tmp_path / ".env"
    p.write_text('# c\nBINANCE_TESTNET_API_KEY = "abc"\n\nBINANCE_TESTNET_API_SECRET=def\n', encoding="utf-8")
    assert mod.read_env_file(p) == {"BINANCE_TESTNET_API_KEY": "abc", "BINANCE_TESTNET_API_SECRET": "def"}
    assert mod.read_env_file(tmp_path / "missing") == {}


def test_my_trades_and_demo_script_against_fake(tmp_path, monkeypatch):
    import importlib.util, pathlib
    a, f = adapter()
    f.on("GET", "/api/v3/myTrades", 200, [{"symbol": "BTCUSDT", "id": 1, "orderId": 7, "price": "90000.10",
                                           "qty": "0.00016", "commission": "0.0000001", "commissionAsset": "BTC",
                                           "time": 1764936000000, "isBuyer": True}])
    a.connect({Market.CRYPTO_SPOT})
    assert a.my_trades(BTC)[0]["orderId"] == 7 and f.calls[-1][3]["limit"] == "20"
    f.on("POST", "/api/v3/order", lambda q: (200, {"orderId": 9, "status": "FILLED", "executedQty": q["quantity"],
                                                   "cummulativeQuoteQty": str(D(q["quantity"]) * D("90000.05")),
                                                   "fills": [{"commission": "0.1", "commissionAsset": "USDT"}]}))
    p = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "testnet_live_demo.py"
    spec = importlib.util.spec_from_file_location("demo", p)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "BACKEND", tmp_path)
    monkeypatch.setattr(mod, "LOG", tmp_path / "data" / "demo_log.txt")
    monkeypatch.setattr(mod, "load_testnet_keys", lambda b: (KEY, SECRET, "test"))
    monkeypatch.setattr(mod, "BinanceAdapter", lambda env, k, s: a)
    monkeypatch.setattr(mod.time, "sleep", lambda s: None)
    fake = {"t": 0}

    def tick():
        fake["t"] += 3
        return fake["t"]
    monkeypatch.setattr(mod.time, "time", tick)
    from datetime import timedelta as _td
    clock = lambda: NOW + _td(seconds=fake["t"])  # noqa: E731
    monkeypatch.setattr(mod, "_now", clock)
    a._clock = clock
    monkeypatch.setattr("sys.argv", ["demo", "--rounds", "2", "--hold", "5"])
    assert mod.main() == 0
    log = (tmp_path / "data" / "demo_log.txt").read_text()
    assert log.count("BOUGHT") == 2 and log.count("SOLD") == 2 and "APPROVED" in log
    assert [c[3]["side"] for c in f.calls if c[0] == "POST"] == ["BUY", "SELL", "BUY", "SELL"]
    assert all(c[1] == "https://testnet.binance.vision" for c in f.calls)
