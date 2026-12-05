"""Connector parsing tests. Responses are shaped exactly like the official
documentation examples; values are placeholders, not market data."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from titan.adapters.base import AdapterNotConfigured
from titan.adapters.binance_market import BinancePublicData
from titan.adapters.saudi import SahmkDataAdapter
from titan.domain.models import Instrument, Market
from titan.net.http import HttpError, UrllibClient
from titan.security.secrets import SecretStore

T0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
MS = lambda dt: int(dt.timestamp() * 1000)
BTC = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")


class FakeHttp:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get_json(self, base, path, params=None, headers=None):
        self.calls.append((base, path, params, headers))
        r = self.routes[path]
        return r(params) if callable(r) else r


def kline(open_dt, close="1.5"):
    return [MS(open_dt), "1.0", "2.0", "0.5", close, "10.0", MS(open_dt + timedelta(minutes=1)) - 1,
            "15.0", 3, "5.0", "7.5", "0"]


def test_binance_book_ticker_parsing():
    http = FakeHttp({"/api/v3/ticker/bookTicker": {"symbol": "BTCUSDT", "bidPrice": "1.00", "bidQty": "1",
                                                   "askPrice": "1.01", "askQty": "1"}})
    q = BinancePublicData(http, clock=lambda: T0).get_quote(BTC)
    assert (q.bid, q.ask, q.ts, q.is_delayed) == (D("1.00"), D("1.01"), T0, False)
    assert q.source == "binance:recv_ts"


def test_binance_symbol_mismatch_rejected():
    http = FakeHttp({"/api/v3/ticker/bookTicker": {"symbol": "ETHUSDT", "bidPrice": "1", "askPrice": "1"}})
    with pytest.raises(ValueError):
        BinancePublicData(http, clock=lambda: T0).get_quote(BTC)


def test_binance_klines_drop_forming_bar_and_paginate():
    now = T0 + timedelta(minutes=1500)
    def route(p):
        start = datetime.fromtimestamp(p["startTime"] / 1000, tz=timezone.utc)
        n = min(1000, int((now - start).total_seconds() // 60) + 1)
        return [kline(start + timedelta(minutes=i)) for i in range(n)]
    http = FakeHttp({"/api/v3/klines": route})
    bars = BinancePublicData(http, clock=lambda: now).get_bars(BTC, "1m", T0, now)
    assert len(http.calls) == 2
    assert bars[-1].ts < now  # the bar still forming at `now` is excluded
    assert len(bars) == 1500
    assert bars[0].close == D("1.5")


def test_binance_futures_funding_and_oi():
    http = FakeHttp({
        "/fapi/v1/premiumIndex": {"symbol": "BTCUSDT", "markPrice": "1.0", "indexPrice": "1.0", "lastFundingRate": "0.0001",
                                  "nextFundingTime": MS(T0), "time": MS(T0)},
        "/fapi/v1/openInterest": {"symbol": "BTCUSDT", "openInterest": "123.4", "time": MS(T0)}})
    a = BinancePublicData(http)
    assert a.funding("BTCUSDT")["last_funding_rate"] == D("0.0001")
    assert a.open_interest("BTCUSDT")["open_interest"] == D("123.4")
    assert http.calls[0][0] == "https://fapi.binance.com"


def test_binance_rejects_naive_time_and_bad_interval():
    a = BinancePublicData(FakeHttp({}))
    with pytest.raises(ValueError):
        a.get_bars(BTC, "7m", T0, T0)
    with pytest.raises(ValueError):
        a.get_bars(BTC, "1m", datetime(2026, 1, 1), T0)


class Kr:
    def __init__(self, d=None): self.d = d or {}
    def get_password(self, s, u): return self.d.get((s, u))
    def set_password(self, s, u, p): self.d[(s, u)] = p


def test_sahmk_last_price_uses_header_and_parses():
    http = FakeHttp({"/quote/2222/": {"symbol": "2222", "price": 1.23, "change_percent": 0.5, "volume": 100}})
    s = SahmkDataAdapter(SecretStore(Kr({("titan-ai", "sahmk_api_key"): "k"})), http, clock=lambda: T0)
    lp = s.last_price("2222")
    assert lp.price == D("1.23") and lp.received_at == T0
    assert http.calls[0][3] == {"X-API-Key": "k"}


def test_sahmk_without_key_or_bid_ask():
    s = SahmkDataAdapter(SecretStore(Kr()), FakeHttp({}))
    with pytest.raises(AdapterNotConfigured):
        s.last_price("2222")
    with pytest.raises(AdapterNotConfigured):
        s.get_quote(Instrument("2222", Market.SAUDI_EQUITY, "SAR"))


def test_http_error_does_not_include_query_string():
    e = HttpError(401, "bad", "/api/v3/account")
    assert "signature" not in str(e) and "/api/v3/account" in str(e)
