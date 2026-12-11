"""Unified SA:/US: layer: symbol routing, FX risk, Saudi paper rules, execution routing, sessions (offline)."""
from datetime import date, datetime, timezone
from decimal import Decimal as D

import pytest

from titan.adapters.notify import MemoryNotifier
from titan.config import AccountRiskConfig, SystemRiskConfig
from titan.domain.models import AccountSnapshot, Environment, Intent, Market, OrderRequest, OrderType, Quote, Side
from titan.execution.gateway import ExecutionGateway
from titan.risk.engine import RiskEngine
from titan.risk.state import AccountState, RiskState
from titan.scheduling.sessions import SessionCalendar
from titan.unified import data as UD
from titan.unified import execution as UX
from titan.unified.fx import CurrencyConverter, fmt
from titan.unified.sessions import MarketSessionManager
from titan.unified.symbols import SymbolError, canonical, parse

# Tuesday 2026-12-08 07:30 UTC = 10:30 Riyadh (Tadawul open), 02:30 New York (US closed)
T_SA = datetime(2026, 12, 8, 7, 30, tzinfo=timezone.utc)
# Tuesday 2026-12-08 15:00 UTC = 10:00 New York (US open), 18:00 Riyadh (Tadawul closed)
T_US = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)


# ------------------------------------------------------------------ symbols

@pytest.mark.parametrize("raw,want", [("SA:2222", "SA:2222"), ("2222.SR", "SA:2222"), ("2222", "SA:2222"),
                                      ("^TASI.SR", "SA:^TASI"), ("aapl", "US:AAPL"), ("US:AAPL", "US:AAPL"),
                                      ("BRK.B", "US:BRK-B"), (" us:msft ", "US:MSFT")])
def test_symbols_normalise(raw, want):
    assert canonical(raw) == want


@pytest.mark.parametrize("bad", ["", "XX:1", "SA:22", "SA:ABCD1", "US:", "US:1AAPL"])
def test_bad_symbols_rejected(bad):
    with pytest.raises(SymbolError):
        parse(bad)


def test_symbol_metadata():
    s = parse("SA:2222")
    assert (s.market, s.currency, s.yahoo, s.instrument().symbol) == (Market.SAUDI_EQUITY, "SAR", "2222.SR", "SA:2222")
    u = parse("US:AAPL")
    assert (u.market, u.currency, u.yahoo) == (Market.US_EQUITY, "USD", "AAPL")


# ------------------------------------------------------------------ FX

def test_fx_peg_and_fail_closed():
    fx = CurrencyConverter()
    assert fx.convert(D("100"), "USD") == D("375.00")
    assert CurrencyConverter(base="USD").convert(D("375"), "SAR") == D("100")
    with pytest.raises(KeyError):
        fx.convert(D("1"), "EUR")
    e = fx.exposure([("SAR", D("1000")), ("USD", D("200")), ("USD", D("-100"))])
    assert e["total"] == D("1000") + D("300") * D("3.75")
    assert fx.fx_to_sar() == {"SAR": D("1"), "USD": D("3.75")}
    assert fmt(D("1234.5"), "SAR") == "1,234.50 ر.س" and fmt(D("10"), "USD") == "$10.00"


# ------------------------------------------------------------------ data router

class FakeProv(UD.BaseMarketDataProvider):
    def __init__(self, name, markets, fail=None, delayed=True):
        self.name, self.markets, self.fail, self.delayed, self.calls = name, frozenset(markets), fail, delayed, []

    def get_quote(self, sym):
        self.calls.append(sym.canonical)
        if self.fail:
            raise self.fail
        return UD.UnifiedQuote(sym.canonical, sym.currency, D("1"), D("1.01"), None, T_SA, self.name, self.delayed)

    def get_historical_bars(self, sym, start, end=None):
        return []


def test_router_routes_by_prefix_and_falls_back_with_reasons():
    sahmk = FakeProv("sahmk", {"SA"}, UD.ProviderNotConfigured("no key"))
    ysa = FakeProv("yahoo", {"SA", "US"})
    alp = FakeProv("alpaca", {"US"}, delayed=False)
    r = UD.MarketDataRouter({"SA": [sahmk, ysa], "US": [alp, ysa]})
    q = r.get_quote("2222.SR")
    assert q.provider == "yahoo" and q.value.symbol == "SA:2222" and q.value.currency == "SAR" and q.delayed
    assert q.skipped and q.skipped[0][0] == "sahmk"
    u = r.get_quote("AAPL")
    assert u.provider == "alpaca" and u.value.currency == "USD" and not u.delayed
    assert sahmk.calls == ["SA:2222"] and alp.calls == ["US:AAPL"]
    with pytest.raises(UD.ProviderError):
        UD.MarketDataRouter({"SA": [sahmk]}).get_quote("SA:2222")


def test_default_router_without_keys_uses_free_fallback_only():
    class S:
        def get(self, k):
            return None
    r = UD.MarketDataRouter.default(S(), fetch=lambda url: b"{}")
    st = r.status()
    assert [p["provider"] for p in st["SA"]] == ["sahmk", "mubasher", "yahoo-delayed"]
    assert not any(p["configured"] for p in st["SA"][:2]) and not st["US"][0]["configured"]


def test_alpaca_data_parses_quote_with_nanoseconds():
    class S:
        def get(self, k):
            return "x"
    def fetch(url, headers=None):
        assert "feed=iex" in url and headers["APCA-API-KEY-ID"] == "x"
        return {"quote": {"bp": 189.1, "ap": 189.2, "t": "2026-12-08T15:00:01.123456789Z"}}
    q = UD.AlpacaDataProvider(S(), fetch).get_quote(parse("US:AAPL"))
    assert q.bid == D("189.1") and q.ts.microsecond == 123456 and not q.delayed


# ------------------------------------------------------------------ Tadawul rules

@pytest.mark.parametrize("px,tick", [("9.99", "0.01"), ("24.99", "0.01"), ("25", "0.02"), ("60", "0.05"),
                                     ("120", "0.10"), ("300", "0.20"), ("800", "0.50")])
def test_tadawul_ticks(px, tick):
    assert UX.tadawul_tick(D(px)) == D(tick)


def test_round_to_tick_never_more_aggressive():
    assert UX.round_to_tick(D("26.73"), Side.BUY) == D("26.72")
    assert UX.round_to_tick(D("26.73"), Side.SELL) == D("26.74")
    assert UX.on_tick(D("26.74")) and not UX.on_tick(D("26.73"))


# ------------------------------------------------------------------ execution router (real gateway + risk engine)

SA_ACCT, US_ACCT = "paper-sa", "paper-us"
ARAMCO = parse("SA:2222").instrument()
AAPL = parse("US:AAPL").instrument()


def _engine():
    cfg = SystemRiskConfig(accounts=(
        AccountRiskConfig(SA_ACCT, "paper", frozenset({Market.SAUDI_EQUITY}), D("2000"), max_position_pct=D("0.5"),
                          risk_per_trade_pct=D("0.02")),
        AccountRiskConfig(US_ACCT, "paper", frozenset({Market.US_EQUITY}), D("2000"), max_position_pct=D("0.5"),
                          risk_per_trade_pct=D("0.02"))), fx_to_sar=CurrencyConverter().fx_to_sar())
    st = RiskState()
    for a, now in ((SA_ACCT, T_SA), (US_ACCT, T_US)):
        snap = AccountSnapshot(a, Environment.PAPER, "SAR", D("2000"), D("2000"), (), now, "test")
        st.accounts[a] = AccountState(D("2000"), D("2000"), D("2000"), snap, now, now, True, now)
    cal = SessionCalendar()
    cal.verified_years = {Market.SAUDI_EQUITY: {2026}, Market.US_EQUITY: {2026}}
    return RiskEngine(cfg, st, cal), st


def _router(sa_quote, us_quote, clock):
    eng, st = _engine()
    sa = UX.SaudiPaperSimulator(SA_ACCT, D("2000"), lambda o: sa_quote, clock)
    us = __import__("titan.adapters.paper", fromlist=["PaperBroker"]).PaperBroker(US_ACCT, "USD", D("533"),
                                                                                 lambda o: us_quote, clock)
    gw = ExecutionGateway(eng, {SA_ACCT: sa, US_ACCT: us}, MemoryNotifier(), lambda k, d: None)
    return UX.ExecutionRouter(gw, {"SA": SA_ACCT, "US": US_ACCT}, {"SA": sa.validate}, paper_flag=lambda: True), sa, st


_n = [0]


def _order(inst, acct, qty, px, stop, side=Side.BUY, env=Environment.PAPER, **kw):
    _n[0] += 1
    return OrderRequest(f"u{_n[0]}", acct, env, inst, side, Intent.OPEN, D(qty), OrderType.LIMIT, limit_price=D(px),
                        protective_stop=D(stop), **kw)


def test_saudi_paper_order_fills_on_tick_with_sar_commission():
    q = Quote(ARAMCO, D("26.72"), D("26.74"), None, T_SA, "test", False)
    r, sa, _ = _router(q, None, lambda: T_SA)
    out = r.submit(_order(ARAMCO, SA_ACCT, "10", "26.80", "26.20"), q, T_SA, prev_close=D("26.70"))
    assert out["routed"] and out["event"]["status"] == "filled" and out["event"]["simulated"], out
    fill = D(out["event"]["price"])
    assert UX.on_tick(fill) and fill >= D("26.74")
    assert sa.cash < D("2000") - fill * 10                       # commission + VAT charged in SAR


def test_saudi_validation_rejects_fractional_off_tick_and_price_limit():
    q = Quote(ARAMCO, D("26.72"), D("26.74"), None, T_SA, "test", False)
    r, _, _ = _router(q, None, lambda: T_SA)
    out = r.submit(_order(ARAMCO, SA_ACCT, "1.5", "26.73", "26.20"), q, T_SA, prev_close=D("26.70"))
    assert not out["routed"] and "TADAWUL_WHOLE_SHARES_ONLY" in out["reasons"]
    assert any(x.startswith("OFF_TICK") for x in out["reasons"])
    out = r.submit(_order(ARAMCO, SA_ACCT, "1", "30.00", "26.20"), q, T_SA, prev_close=D("26.70"))
    assert "OUTSIDE_DAILY_PRICE_LIMIT" in out["reasons"]


def test_session_gate_per_market():
    q = Quote(ARAMCO, D("26.72"), D("26.74"), None, T_US, "test", False)
    r, _, _ = _router(q, None, lambda: T_US)
    out = r.submit(_order(ARAMCO, SA_ACCT, "1", "26.80", "26.20"), q, T_US)
    assert not out["routed"] and any(x.startswith("SESSION_") for x in out["reasons"])


def test_us_order_risk_checked_in_sar_via_fx():
    # 5 x $190 = $950: under 1,000 if USD were mistaken for SAR, but 3,562.5 SAR > 50 % of 2,000 SAR
    q = Quote(AAPL, D("189.90"), D("190.00"), None, T_US, "test", False)
    r, _, _ = _router(None, q, lambda: T_US)
    out = r.submit(_order(AAPL, US_ACCT, "5", "190.00", "189.50"), q, T_US)
    assert not out["routed"] and out["reasons"] == ["MAX_POSITION_EXPOSURE"], out
    out = r.submit(_order(AAPL, US_ACCT, "3", "190.00", "186.00"), q, T_US)       # 45 SAR loss-to-stop > 40 SAR
    assert out["reasons"] == ["RISK_PER_TRADE_LIMIT"], out
    ok = r.submit(_order(AAPL, US_ACCT, "1", "190.00", "186.00"), q, T_US)
    assert ok["routed"] and ok["event"]["simulated"], ok


def test_live_and_flag_off_are_refused():
    q = Quote(AAPL, D("189.90"), D("190.00"), None, T_US, "test", False)
    r, _, _ = _router(None, q, lambda: T_US)
    out = r.submit(_order(AAPL, US_ACCT, "1", "190.00", "186.00", env=Environment.LIVE), q, T_US)
    assert not out["routed"] and "LIVE_ROUTING_NOT_AVAILABLE" in out["reasons"]
    r._paper = lambda: False
    out = r.submit(_order(AAPL, US_ACCT, "1", "190.00", "186.00"), q, T_US)
    assert not out["routed"] and any(x.startswith("PAPER_TRADING_FLAG_OFF") for x in out["reasons"])


def test_delayed_quote_cannot_open_a_position():
    q = Quote(AAPL, D("189.90"), D("190.00"), None, T_US, "yahoo-delayed", True)
    r, _, _ = _router(None, q, lambda: T_US)
    out = r.submit(_order(AAPL, US_ACCT, "1", "190.00", "186.00"), q, T_US)
    assert not out["routed"]


def test_wrong_account_and_non_canonical_symbol():
    q = Quote(AAPL, D("189.90"), D("190.00"), None, T_US, "test", False)
    r, _, _ = _router(None, q, lambda: T_US)
    out = r.submit(_order(AAPL, SA_ACCT, "1", "190.00", "186.00"), q, T_US)
    assert any(x.startswith("WRONG_ACCOUNT_FOR_US") for x in out["reasons"])
    from titan.domain.models import Instrument
    raw = Instrument("AAPL", Market.US_EQUITY, "USD")
    out = r.submit(_order(raw, US_ACCT, "1", "190.00", "186.00"), q, T_US)
    assert any(x.startswith("NON_CANONICAL_SYMBOL") for x in out["reasons"])


def test_alpaca_paper_host_is_fixed_and_live_orders_refused():
    calls = []

    class S:
        def get(self, k):
            return "k"

    def http(method, path, headers, body=None):
        calls.append((method, path, body))
        return {"id": "a1", "status": "accepted", "filled_qty": "0"}
    b = UX.AlpacaPaperBroker(S(), http)
    assert b.HOST == "https://paper-api.alpaca.markets"
    ev = b.place_order(_order(AAPL, US_ACCT, "1", "190.00", "186.00"))
    assert ev.simulated and calls[0][1] == "/v2/orders" and calls[0][2]["symbol"] == "AAPL"
    with pytest.raises(ValueError):
        b.place_order(_order(AAPL, US_ACCT, "1", "190.00", "186.00", env=Environment.LIVE))
    assert UX.AlpacaPaperBroker(type("N", (), {"get": lambda s, k: None})()).status().value == "not_configured"


def test_paper_flag_defaults_true(monkeypatch):
    monkeypatch.delenv("TITAN_PAPER_TRADING", raising=False)
    assert UX.paper_trading_enabled()
    monkeypatch.setenv("TITAN_PAPER_TRADING", "false")
    assert not UX.paper_trading_enabled()


# ------------------------------------------------------------------ sessions

def test_sessions_in_riyadh_time_with_dst():
    m = MarketSessionManager()
    sa = m.status("SA", T_SA)
    assert sa["phase"] == "open" and sa["tradable"] and sa["today_riyadh"][1] == ("open", "10:00", "15:00")
    assert m.status("SA", datetime(2026, 12, 8, 6, 45, tzinfo=timezone.utc))["phase"] == "pre_open"
    assert m.status("SA", datetime(2026, 12, 8, 12, 5, tzinfo=timezone.utc))["phase"] == "closing_auction"
    assert m.status("SA", datetime(2026, 12, 11, 8, 0, tzinfo=timezone.utc))["phase"] == "closed"     # Friday
    us = m.status("US", T_US)
    assert us["phase"] == "open" and us["today_riyadh"][1] == ("open", "17:30", "00:00")             # EST: +8h
    summer = m.status("US", datetime(2026, 7, 7, 14, 0, tzinfo=timezone.utc))
    assert summer["today_riyadh"][1] == ("open", "16:30", "23:00")                                    # EDT: +7h
    assert m.status("US", datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc))["phase"] == "pre_market"
    assert m.status("SA", datetime(2026, 3, 18, 8, 0, tzinfo=timezone.utc))["phase"] == "closed"     # Eid al-Fitr
    assert m.status("SA", datetime(2027, 1, 3, 8, 0, tzinfo=timezone.utc))["tradable"] is False      # 2027 unknown
    assert m.next_open("SA", datetime(2026, 12, 10, 13, 0, tzinfo=timezone.utc)).date() == date(2026, 12, 13)


def test_api_sessions_providers_and_quote(tmp_path, monkeypatch):
    from fakes import DictSecrets, FakeBinance, FakeStooq
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=1)
    rt.data_router = UD.MarketDataRouter({"SA": [FakeProv("fake", {"SA"})], "US": [FakeProv("fake", {"US"})]})
    c = TestClient(create_app(rt, start_loop=False))
    c.headers["X-Titan-Token"] = rt.owner_token
    s = c.get("/api/unified/sessions").json()
    assert set(s) == {"SA", "US"} and s["SA"]["currency"] == "SAR"
    q = c.get("/api/unified/quote", params={"symbol": "2222.SR"}).json()
    assert q["quote"]["symbol"] == "SA:2222" and q["quote"]["currency"] == "SAR"
    assert c.get("/api/unified/quote", params={"symbol": "XX:1"}).status_code == 400
    p = c.get("/api/unified/providers").json()
    assert p["paper_trading"] is True and p["live_routing"] == "not available in code"
    m = c.get("/api/markets").json()
    assert "unified_sessions" in m and all(v["currency"] == "USD" for v in m["us_unified"].values())
    rt.workforce.shutdown()
