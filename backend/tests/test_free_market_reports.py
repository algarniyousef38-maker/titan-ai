"""Free market data (yfinance) + the seven unit reports. Offline: bars are synthetic."""
from __future__ import annotations

import math
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from titan.adapters.base import Bar
from titan.company.reports import UNITS, Reporter, beta_corr, metrics, quality
from titan.market.feeds import FeedError
from titan.market.free import CRYPTO, SAUDI_INDEX, SAUDI_STOCKS, US_INDEX_ETFS, US_STOCKS, FreeMarketDataProvider
from titan.market.sources import MarketData, abyan_keys_present, market_of

ALL = US_INDEX_ETFS + US_STOCKS + [SAUDI_INDEX] + list(SAUDI_STOCKS) + CRYPTO


def series(symbol: str, n: int = 300, end: datetime | None = None, seed: int | None = None) -> list[Bar]:
    """Random-walk daily bars ending today (weekdays only unless crypto)."""
    rng = random.Random(seed if seed is not None else hash(symbol) & 0xFFFF)
    end = end or datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    crypto = market_of(symbol) == "crypto"
    days, d = [], end
    while len(days) < n:
        if crypto or d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    px, out = 100.0, []
    for t in days:
        o = px
        px = max(1.0, px * math.exp(rng.gauss(0.0004, 0.015)))
        hi, lo = max(o, px) * 1.004, min(o, px) * 0.996
        out.append(Bar(t, D(str(round(o, 4))), D(str(round(hi, 4))), D(str(round(lo, 4))), D(str(round(px, 4))),
                       D(str(rng.randint(1_000, 9_000) * 1000)), "yahoo-free"))
    return out


def fake_free(fail=()):
    calls = []

    def hist(symbol, period):
        calls.append(symbol)
        if symbol in fail:
            raise FeedError(f"{symbol}: no data returned")
        return series(symbol)
    p = FreeMarketDataProvider(history_fn=hist)
    p.calls = calls
    return p


def reporter(fail=(), env=None, **kw):
    return Reporter(MarketData(fake_free(fail), env=env or {}, **kw), env=env or {})


# ---------------------------------------------------------------- provider
def test_free_provider_caches_and_reports_errors():
    p = fake_free(fail={"BAD"})
    p.history("SPY"); p.history("SPY")
    assert p.calls == ["SPY"]
    q = p.quote("2222.SR")
    assert q["delayed"] is True and q["source"] == "yahoo-free" and q["price"] > 0
    assert math.isclose(q["change_pct"], q["price"] / q["prev_close"] - 1, rel_tol=1e-9)
    with pytest.raises(FeedError):
        p.history("BAD")
    assert "BAD" in p.last_error


def test_tests_never_reach_yahoo():
    with pytest.raises(FeedError, match="network disabled"):
        FreeMarketDataProvider().history("SPY")


def test_market_classification():
    assert market_of("2222.SR") == "saudi" and market_of(SAUDI_INDEX) == "saudi"
    assert market_of("BTC-USD") == "crypto" and market_of("AAPL") == "us"


# ------------------------------------------------------------ source chain
class FakeClient:
    def __init__(self, name, fail=False):
        self.name, self.fail, self.calls = name, fail, 0

    def bars(self, s):
        self.calls += 1
        if self.fail:
            raise FeedError("down")
        return series(s, seed=7)


def test_free_is_used_when_abyan_and_paid_keys_are_empty():
    md = MarketData(fake_free(), env={"ABYAN_API_KEY": ""})
    md.history("AAPL"); md.history("2222.SR")
    assert md.used == {"AAPL": "yahoo-free", "2222.SR": "yahoo-free"}
    ch = {c["source"]: c for c in md.chain("us")}
    assert ch["abyan"]["configured"] is False and ch["alpha_vantage"]["configured"] is False
    assert ch["yahoo-free"]["usable"] is True


def test_abyan_keys_take_priority_when_a_client_exists():
    ab = FakeClient("abyan")
    md = MarketData(fake_free(), env={"ABYAN_API_KEY": "k"}, abyan_client=ab, paid_us=FakeClient("av"))
    md.history("NVDA")
    assert md.used["NVDA"] == "abyan" and ab.calls == 1
    md.history("2222.SR")                       # Abyan is US-only: Saudi goes to the free source
    assert md.used["2222.SR"] == "yahoo-free"


def test_abyan_keys_without_a_data_api_fall_through_honestly():
    md = MarketData(fake_free(), env={"ABYAN_CLIENT_ID": "x"})
    assert abyan_keys_present({"ABYAN_CLIENT_ID": "x"})
    md.history("MSFT")
    assert md.used["MSFT"] == "yahoo-free"
    ab = md.chain("us")[0]
    assert ab["configured"] is True and ab["usable"] is False and "no server data API" in ab["reason"]


def test_paid_failure_falls_back_to_free_and_all_failures_raise():
    md = MarketData(fake_free(fail={"GOOGL"}), env={}, paid_us=FakeClient("av", fail=True))
    md.history("AAPL")
    assert md.used["AAPL"] == "yahoo-free"
    with pytest.raises(FeedError, match="no source returned data"):
        md.history("GOOGL")


def test_sahmk_key_is_reported_but_not_pretended():
    md = MarketData(fake_free(), env={}, secrets_has=lambda n: n == "sahmk_api_key")
    s = md.chain("saudi")[0]
    assert s["source"] == "sahmk" and s["configured"] and not s["usable"]


# ----------------------------------------------------------------- metrics
def test_metrics_are_computed_from_the_bars():
    b = series("AAPL")
    m = metrics(b, b)
    c = [float(x.close) for x in b]
    assert m["price"] == round(c[-1], 4) and m["prev_close"] == round(c[-2], 4)
    assert 0 <= m["rsi14"] <= 100 and m["sma200"] is not None and m["vol_annual"] > 0
    assert m["max_drawdown"] <= 0 and m["var95_1d"] > 0
    assert m["beta"] == pytest.approx(1.0) and m["corr"] == pytest.approx(1.0)
    assert m["trend"] in ("above_sma200", "below_sma200")


def test_beta_needs_enough_overlap():
    assert beta_corr(series("AAPL", 20), series("SPY", 20)) == (None, None)


def test_quality_flags_stale_gaps_and_malformed():
    old = series("SPY", 260, end=datetime.now(timezone.utc) - timedelta(days=30))
    q = quality("SPY", old)
    assert any("stale" in i for i in q["issues"]) and q["score"] < 100
    b = series("AAPL", 260)
    gap = b[:100] + b[110:]
    assert any("gaps" in i for i in quality("AAPL", gap)["issues"])
    x = b[-1]
    broken = b[:-1] + [Bar(x.ts, x.open, x.low - 1, x.low, x.close, x.volume, x.source)]
    assert quality("AAPL", broken)["malformed"] == 1
    assert quality("NVDA", series("NVDA"))["issues"] == []


# ------------------------------------------------------------ unit reports
@pytest.mark.parametrize("unit", list(UNITS))
def test_every_unit_produces_a_full_report_with_numbers(unit):
    rep = reporter().run(unit)
    assert rep["status"] == "ok", rep["errors"]
    assert rep["symbols_ok"] == rep["symbols_total"] > 0 and not rep["errors"]
    assert rep["summary_ar"] and "غير متاح" not in rep["summary_ar"].split(".")[0]
    assert rep["department"] in {"us_equities", "monitoring", "quant", "saudi_equities", "data_eng"}
    rows = rep.get("rows") or rep.get("checks") or rep.get("coverage")
    assert rows
    if rep.get("rows"):
        assert all(r["price"] > 0 and r["source"] == "yahoo-free" for r in rows)


def test_units_cover_the_requested_symbols():
    r = reporter()
    assert {x["symbol"] for x in r.run("saudi_desk")["rows"]} == set(SAUDI_STOCKS)
    assert {x["symbol"] for x in r.run("us_desk")["rows"]} == set(US_STOCKS + US_INDEX_ETFS)
    q = r.run("quant")
    assert {"BTC-USD", "ETH-USD", "2222.SR", "SPY"} <= {x["symbol"] for x in q["rows"]}
    assert "SPY~QQQ" in q["correlations"]
    assert r.run("saudi_data")["index"]["price"] > 0
    assert {c["symbol"] for c in r.run("data_quality")["checks"]} == set(ALL)


def test_failed_symbols_are_listed_never_invented():
    rep = reporter(fail={"1120.SR"}).run("saudi_desk")
    assert rep["status"] == "partial" and "1120.SR" in rep["errors"]
    assert "1120.SR" not in {r["symbol"] for r in rep["rows"]}
    none = reporter(fail=set(ALL)).run("us_desk")
    assert none["status"] == "unavailable" and none["rows"] == [] and none["summary_ar"].startswith("غير متاح")


def test_abyan_report_stays_paper_and_shows_missing_allocation():
    rep = reporter(env={}).run("abyan_integration")
    i = rep["integration"]
    assert i["mode"] == "PAPER" and i["live"] is False and i["paper_allocation_sar"] is None
    assert "UNKNOWN_ACCOUNT" in i["orders"] and "غير متاح" in i["shariah_status"]
    r0 = rep["rows"][0]
    assert r0["price_sar"] == pytest.approx(r0["price"] * 3.75, abs=0.01)
    assert r0["est_commission_1_share_usd"] > 0


def test_cli_prints_reports(monkeypatch, capsys):
    from titan.company import reports
    monkeypatch.setattr(reports, "Reporter", lambda: reporter())
    assert reports.main(["--all"]) == 0
    out = capsys.readouterr().out
    for ar, _en, _d in UNITS.values():
        assert ar in out
    assert reports.main([]) == 2


# --------------------------------------------------------------- runtime/API
def test_api_reports_need_auth_and_return_live_numbers():
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    rt.reporter = reporter()
    c = TestClient(create_app(rt, start_loop=False))
    assert c.get("/api/reports/quant").status_code == 401
    h = {"X-Titan-Token": rt.owner_token}
    idx = c.get("/api/reports", headers=h).json()["units"]
    assert [u["key"] for u in idx] == list(UNITS)
    rep = c.get("/api/reports/saudi_desk", headers=h).json()
    assert rep["status"] == "ok" and len(rep["rows"]) == 5
    assert c.get("/api/reports/nope", headers=h).status_code == 404
    assert rt.store.get("unit_report:saudi_desk")["unit"] == "saudi_desk"


def test_saudi_and_us_monitors_use_the_free_source():
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    rt.market_data = MarketData(fake_free(), env={})
    rt.stooq = rt.market_data
    s = rt.workforce.run("saudi.monitor", use_cache=False)
    assert s.status == "ok" and len(s.data["rows"]) == 6 and s.data["rows"][0]["source"] == "yahoo-free"
    u = rt.workforce.run("us.monitor", use_cache=False, symbols=["AAPL", "SPY"])
    assert u.status == "ok" and u.data["rows"][0]["source"] == "yahoo-free"


def test_monitors_block_honestly_when_offline():
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    s = rt.workforce.run("saudi.monitor", use_cache=False)
    assert s.status == "blocked" and "no Saudi source returned data" in s.summary


def test_saudi_data_without_tasi_still_reports_breadth_honestly():
    rep = reporter(fail={SAUDI_INDEX}).run("saudi_data")
    assert rep["status"] == "partial" and rep["index"] is None and SAUDI_INDEX in rep["errors"]
    assert "تاسي غير متاح" in rep["summary_ar"] and "اتساع السوق" in rep["summary_ar"]


def test_saudi_eid_closure_is_not_a_feed_gap():
    b = series("2222.SR", 260)
    eid = b[:100] + b[104:]                     # ~7 calendar days closed (Eid)
    assert not any("gaps" in i for i in quality("2222.SR", eid)["issues"])


def test_tasi_single_bar_is_shown_without_inventing_a_change():
    def hist(symbol, period):
        return series(symbol)[-1:] if symbol == SAUDI_INDEX else series(symbol)
    rep = Reporter(MarketData(FreeMarketDataProvider(history_fn=hist), env={}), env={}).run("saudi_data")
    i = rep["index"]
    assert i["price"] > 0 and i["change_pct"] is None and "latest bar only" in i["note"]
    assert "تاسي" in rep["summary_ar"] and "غير متاح" in rep["summary_ar"]
