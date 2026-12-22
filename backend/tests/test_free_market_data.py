"""FreeMarketDataProvider (yfinance fallback) and the market desks that use it.
Offline: a fake history/info function stands in for Yahoo."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fakes import DictSecrets, FakeBinance

from titan.adapters.abyan import AbyanBroker
from titan.company.runtime import ABYAN_ACCOUNT, CompanyRuntime
from titan.domain.models import Environment, Instrument, Intent, Market, OrderRequest, OrderType, Side
from titan.market.feeds import FeedError
from titan.market.free import FreeMarketDataProvider, market_of, paid_sources


def _history(symbol, period, interval):
    if symbol == "NOPE":
        return []
    base = 30.0 if symbol.endswith(".SR") else 100.0 + len(symbol)
    now = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    rows = []
    for i in range(300):
        c = base * math.exp(0.0005 * i) * (1 + 0.03 * math.sin(i / 9 + len(symbol)))
        rows.append((now - timedelta(days=299 - i), c, c * 1.01, c * 0.99, c, 1000 + i))
    rows.insert(5, (now - timedelta(days=400), float("nan"), 1, 1, 1, 0))        # holiday NaN row dropped
    return rows


def _info(symbol):
    if symbol == "NOINFO":
        raise ConnectionError("boom")
    return {"last": 31.5 if symbol.endswith(".SR") else 150.25, "prev_close": 31.0 if symbol.endswith(".SR") else 150.0,
            "volume": 12345, "currency": "SAR" if symbol.endswith(".SR") else "USD"}


@pytest.fixture
def free():
    return FreeMarketDataProvider(history_fn=_history, info_fn=_info)


@pytest.fixture
def rt(tmp_path, free):
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), secret_store=DictSecrets(), seed=7, free_data=free)
    yield r
    r.workforce.shutdown()


def test_provider_bars_snapshot_quote(free):
    b = free.bars("2222.SR")
    assert len(b) == 300 and all(x.close > 0 for x in b) and b[-1].source == "yfinance-delayed"
    s = free.snapshot("2222.SR")
    assert s["price"] == 31.5 and s["currency"] == "SAR" and abs(s["chg_1d"] - (31.5 / 31 - 1)) < 1e-12
    q = free.quote("AAPL")
    assert q.is_delayed and q.bid == q.ask == Decimal("150.25") and q.instrument.market == Market.US_EQUITY
    with pytest.raises(FeedError):
        free.bars("NOPE")
    # live fields missing -> falls back to the last two bars
    s2 = free.snapshot("NOINFO")
    assert s2["price"] == pytest.approx(float(free.bars("NOINFO")[-1].close))


def test_daily_bars_keep_exchange_date():
    from zoneinfo import ZoneInfo
    riyadh = datetime(2026, 12, 10, tzinfo=ZoneInfo("Asia/Riyadh"))       # = 2026-12-09 21:00 UTC
    p = FreeMarketDataProvider(history_fn=lambda *a: [(riyadh, 26.7, 26.9, 26.6, 26.88, 7e6)], info_fn=_info)
    assert p.bars("2222.SR")[-1].ts.date().isoformat() == "2026-12-10"


def test_market_of_and_paid_priority():
    assert market_of("2222.SR") == Market.SAUDI_EQUITY and market_of("BTC-USD") == Market.CRYPTO_SPOT
    assert market_of("SPY") == Market.US_EQUITY
    assert paid_sources(DictSecrets(), {"ABYAN_API_KEY": "", "OTHER": "x"}) == []     # empty .env values don't count
    sec = DictSecrets()
    sec.set("alpha_vantage_key", "k")
    assert paid_sources(sec, {"ABYAN_API_KEY": "set"}) == ["abyan", "alpha_vantage"]


def test_runtime_falls_back_to_free_feed_without_paid_keys(rt):
    src = rt.data_sources()
    assert src["paid_configured"] == [] and src["us_equities"] == "yfinance-delayed"
    assert src["saudi_equities"] == "yfinance-delayed" and src["abyan_paper_quotes"] == "yfinance-delayed"


def test_paid_key_keeps_priority(tmp_path, free):
    sec = DictSecrets()
    sec.set("alpha_vantage_key", "k")
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), secret_store=sec, seed=1, free_data=free)
    try:
        assert type(r.stooq).__name__ == "AlphaVantageDaily" and r.data_sources()["paid_configured"] == ["alpha_vantage"]
    finally:
        r.workforce.shutdown()


def test_us_and_saudi_desks_report_real_numbers(rt):
    us = rt.workforce.run("us.monitor", use_cache=False, symbols=["SPY", "AAPL"])
    assert us.status == "ok" and len(us.data["rows"]) == 2
    row = us.data["rows"][0]
    for k in ("price", "chg_1d", "volume", "rsi14", "sma20", "sma50", "macd", "vol20_ann"):
        assert row[k] is not None, k
    assert row["price"] == 150.25 and us.data["abyan_paper_quotes"] == "yfinance-delayed"
    sa = rt.workforce.run("saudi.monitor", use_cache=False, symbols=["2222.SR", "1120.SR"])
    assert sa.status == "ok" and sa.data["rows"][0]["name_ar"] == "أرامكو" and sa.data["rows"][0]["price"] == 31.5


def test_quant_and_data_quality_on_free_feed(rt):
    q = rt.workforce.run("quant.stats", use_cache=False, symbols=["SPY", "2222.SR", "BTC-USD"])
    assert q.status == "ok"
    for s in ("SPY", "2222.SR", "BTC-USD"):
        assert q.data[s]["ann_vol"] > 0 and q.data[s]["bars"] == 300 and q.data[s]["max_drawdown"] >= 0
    assert set(q.data["correlation"]) == {"SPY~2222.SR", "SPY~BTC-USD", "2222.SR~BTC-USD"}
    dq = rt.workforce.run("data.quality", use_cache=False, symbol="2222.SR")
    assert dq.status == "ok" and dq.data["bars"] == 300 and dq.data["issues"] == []
    assert "2222.SR" not in rt.bars          # equity bars never mix into the crypto trading bars


def test_market_desks_report_covers_all_desks(rt):
    rep = rt.market_desks_report(us=["SPY", "QQQ", "AAPL"], saudi=["2222.SR"], crypto=["BTC-USD"])
    assert set(rep["desks"]) == {"us_equities", "saudi_equities", "quant", "data_eng"}
    assert all(d["status"] == "ok" for d in rep["desks"].values()), rep["desks"]


def test_saudi_blocked_without_any_source(tmp_path):
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), secret_store=DictSecrets(), seed=1)   # free feed off in tests
    try:
        res = r.workforce.run("saudi.monitor", use_cache=False)
        assert res.status == "blocked" and "Saudi" in res.data["reason"]
    finally:
        r.workforce.shutdown()


def test_abyan_paper_fill_uses_free_quote_and_stays_paper(rt):
    assert isinstance(rt.abyan, AbyanBroker)
    o = OrderRequest("ab-1", ABYAN_ACCOUNT, Environment.PAPER, Instrument("AAPL", Market.US_EQUITY, "USD"), Side.BUY,
                     Intent.OPEN, Decimal("1"), OrderType.MARKET)
    q = rt.abyan._sim._quote(o)
    assert q.is_delayed and q.source == "yfinance-delayed" and q.ask == Decimal("150.25")
    assert rt.abyan.environment == Environment.PAPER


def test_markets_report_api_requires_owner_and_returns_desks(rt):
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from titan.api.server import create_app
    c = TestClient(create_app(rt, start_loop=False))
    assert c.get("/api/reports/markets").status_code == 401
    r = c.get("/api/reports/markets", headers={"X-Titan-Token": rt.owner_token})
    assert r.status_code == 200
    body = r.json()
    assert {row["symbol"] for row in body["crypto"]["rows"]} == {"BTC-USD", "ETH-USD"}
    assert body["sources"]["saudi_equities"] == "yfinance-delayed"
    assert all(d["status"] == "ok" for d in body["desks"].values())
    hq = c.get("/api/hq", headers={"X-Titan-Token": rt.owner_token}).json()["markets"]
    assert hq["saudi_equities"]["feed"] == "delayed_eod"


def test_ceo_uses_owner_session_and_grounded_market_context(rt, monkeypatch):
    import io
    import json

    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from titan.api.server import create_app
    from titan.llm import ceo

    c = TestClient(create_app(rt, start_loop=False))
    question = {"question": "لخّص أداء الأسهم السعودية", "department": "saudi_equities"}
    assert c.post("/api/ceo/ask", json=question).status_code == 401
    assert c.post("/api/login", json={"token": rt.owner_token}).status_code == 200
    assert c.post("/api/ceo/ask", json=question).status_code == 403
    headers = {"X-Titan-CSRF": "1"}
    assert c.post("/api/ceo/ask", json={"question": "  "}, headers=headers).status_code == 422
    for env in ("TITAN_SECRET_OPENAI_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    assert c.post("/api/ceo/ask", json=question, headers=headers).status_code == 503

    def fake_openai(request, timeout):
        assert request.full_url == "https://api.openai.com/v1/chat/completions"
        assert request.get_header("Authorization") == "Bearer test-openai"
        payload = json.loads(request.data)
        assert payload["store"] is False
        context = json.loads(payload["messages"][-1]["content"])
        assert context["question"] == question["question"]
        assert context["requested_department"] == question["department"]
        assert len(context["department_directory"]) == 20
        assert context["department_directory"]["saudi_equities"]["activity"]["tasks"] >= 1
        report = context["market_report"]
        assert Decimal(str(report["desks"]["saudi_equities"]["data"]["rows"][0]["price"])) == Decimal("31.5")
        assert report["crypto"]["rows"][0]["symbol"] == "BTC-USD"
        assert report["sources"]["abyan_paper_quotes"] == "yfinance-delayed"
        assert rt.owner_token not in request.data.decode("utf-8")
        reply = {"reply": "ملخص تنفيذي", "departments": [
            {"key": "saudi_equities", "text": "أرامكو 31.5"},
            {"key": "unregistered", "text": "discard"},
        ]}
        return io.BytesIO(json.dumps({"choices": [{"finish_reason": "stop",
            "message": {"content": json.dumps(reply)}}]}).encode())

    monkeypatch.setenv("TITAN_SECRET_OPENAI_API_KEY", "test-openai")
    monkeypatch.setattr(ceo, "urlopen", fake_openai)
    response = c.post("/api/ceo/ask", json=question, headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["reply"] == "ملخص تنفيذي" and body["report_ts"]
    assert [d["key"] for d in body["departments"]] == ["saudi_equities"]

    def offline(*args, **kwargs):
        raise TimeoutError("provider diagnostics")

    monkeypatch.delenv("TITAN_SECRET_OPENAI_API_KEY")
    monkeypatch.setenv("OPENAI_API_KEY", "test-openai")
    assert c.post("/api/ceo/ask", json=question, headers=headers).status_code == 200
    monkeypatch.setattr(ceo, "urlopen", offline)
    response = c.post("/api/ceo/ask", json=question, headers=headers)
    assert response.status_code == 502
    assert "provider diagnostics" not in response.text
