"""eToro integration: read-only client, strategies, paper desk behind the risk engine, AI team, API."""
from __future__ import annotations

import json
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient

from fakes import DictSecrets, FakeBinance, FakeStooq
from titan.adapters.base import AdapterUnavailable, Bar
from titan.adapters.registry import directory
from titan.api.server import create_app
from titan.company.runtime import CompanyRuntime
from titan.config import ConfigError
from titan.domain.models import Environment, Market
from titan.etoro import strategies as strat
from titan.etoro.client import BlockedOperation, EtoroAuthError, EtoroClient, EtoroError, RateLimiter
from titan.etoro.desk import ACCOUNT, EtoroPaperBroker, PaperDesk, markets_from_env
from titan.llm.team import AITeam, SeatError
from titan.market import calendar as mcal

CRYPTO = {"BTC": 1, "ETH": 2, "SOL": 3}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for k in ("TITAN_AI_TEAM", "TITAN_ETORO_PAPER_SAR", "TITAN_ETORO_PAPER_MARKETS", "TITAN_ETORO_PROXY_AUTH", "OPENAI_API_KEY", "GEMINI_API_KEY",
              "ANTHROPIC_API_KEY", "TITAN_SECRET_OPENAI_API_KEY", "TITAN_SECRET_GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TITAN_FREE_DATA", "0")


def rising(n=700, source="etoro", seed=1):
    """Uptrend with noise, ending yesterday."""
    r, px, out = random.Random(seed), 100.0, []
    t0 = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=n)
    for i in range(n):
        o = px
        px *= 1 + 0.002 + r.gauss(0, 0.012)
        out.append(Bar(t0 + timedelta(days=i), D(str(o)), D(str(max(o, px) * 1.004)), D(str(min(o, px) * 0.996)),
                       D(str(px)), D("1000"), source))
    return out


class FakeEtoro:
    """Stands in for EtoroClient in service tests."""
    configured, calls = True, 0

    def __init__(self, auth=True):
        self.auth, self.bid, self.kind, self.age = auth, 100.0, "realtime", 0

    def catalog(self):
        return {"api_version": "v1", "skill_version": "1", "routes": 153, "groups": {}}

    def scopes(self):
        if not self.auth:
            raise EtoroAuthError("eToro rejected the key (InvalidKey)", 422, "InvalidKey")
        return ["etoro-public:market-data:read"]

    def instrument_types(self):
        return {10: "Crypto Currencies", 5: "Stocks"}

    def instruments(self):
        rows = [{"instrumentId": i, "internalSymbolFull": s, "displayname": s, "internalAssetClassId": 10,
                 "isCurrentlyTradable": True, "isBuyEnabled": True} for s, i in CRYPTO.items()]
        rows.append({"instrumentId": 9, "internalSymbolFull": "AAPL", "displayname": "Apple", "internalAssetClassId": 5,
                     "isCurrentlyTradable": False, "isBuyEnabled": True})
        rows.append({"instrumentId": 10, "internalSymbolFull": "OLD", "internalAssetClassId": 5, "isDelisted": True})
        rows.append({"instrumentId": -100000})     # eToro really lists one entry with no symbol
        return rows, True

    def daily_bars(self, iid, count=1000):
        return rising(seed=iid)

    def rates(self, ids):
        ts = (datetime.now(timezone.utc) - timedelta(seconds=self.age)).isoformat()
        return {i: {"instrumentId": i, "bid": self.bid, "ask": self.bid * 1.0005, "date": ts, "quoteType": self.kind}
                for i in ids}


def make(tmp_path, client=None, alloc="1000", secrets=None, markets=None):
    return CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=secrets or DictSecrets(),
                          seed=1, etoro_client=client or FakeEtoro(), etoro_allocation=D(alloc), etoro_markets=markets)


def signal(on=True):
    d = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    return {"BTC": {"date": d, "atr_pct": 0.03, "signals": {"breakout": on}}}


def desk_ready(rt):
    rt.etoro.desk.ids = dict(CRYPTO)
    return rt.etoro.desk


# ------------------------------------------------------------------ client
def reply(payload, status=200):
    return lambda body, headers: (status, "event: message\ndata: " + json.dumps(
        {"result": {"content": [{"type": "text", "text": json.dumps(payload)}]}}))


def no_net(body, headers):
    raise AssertionError("network must not be reached")


@pytest.mark.parametrize("tool", ["execute-write", "place-trade", "place-close", "prepare-trade", "get-portfolio"])
def test_client_blocks_every_tool_outside_read_list(tool):
    with pytest.raises(BlockedOperation):
        EtoroClient("k", http=no_net).call(tool, {})


@pytest.mark.parametrize("path", [
    "/api/v2/trading/execution/demo/orders", "/api/v2/trading/info/real/costs", "/api/v2/trading/info/costs",
    "/api/v1/market-data/instruments/1/history/candles/desc/OneDay/10/../../../../trading",
    "/api/v2/market-data/rates\n", "https://evil.example/api/v2/market-data/rates", "", "/api/v1/money/transfer"])
def test_client_blocks_paths_outside_market_data(path):
    with pytest.raises(BlockedOperation):
        EtoroClient("k", http=no_net).read(path)


def test_client_without_key_never_calls_out():
    with pytest.raises(EtoroAuthError):
        EtoroClient(http=no_net).rates([1])


def test_invalid_key_is_auth_error_and_key_never_leaks():
    c = EtoroClient("SECRET-KEY", http=reply({"statusCode": 422, "isSuccess": False,
                                              "body": '{"errorCode":"InvalidKey","errorMessage":"Key is invalid"}'}))
    with pytest.raises(EtoroAuthError) as e:
        c.scopes()
    assert "SECRET-KEY" not in str(e.value) + repr(c) + str(c.last_error)


def test_scopes_drop_personal_data():
    c = EtoroClient("k", http=reply({"statusCode": 200, "profile": {"firstName": "X", "scopes": ["b", "a"]}}))
    assert c.scopes() == ["a", "b"]


def test_candles_parsed_oldest_first_and_bad_rows_dropped():
    k = [{"fromDate": f"2026-01-0{d}T00:00:00Z", "open": o, "high": 3, "low": 1, "close": 2, "volume": 5}
         for d, o in ((3, 2), (2, 0), (1, 2))]
    body = json.dumps({"candles": [{"candles": k}]})
    bars = EtoroClient("k", http=reply({"statusCode": 200, "body": body, "error": None})).daily_bars(7)
    assert [b.ts.day for b in bars] == [1, 3] and bars[0].source == "etoro"


def test_truncated_or_malformed_answers_are_errors():
    for p in ({"statusCode": 200, "body": "{", "bodyTruncated": True}, {"statusCode": 200, "body": "<html>"},
              {"statusCode": 429, "body": "slow down"}):
        with pytest.raises(EtoroError):
            EtoroClient("k", http=reply(p)).rates([1])
    with pytest.raises(EtoroError):
        EtoroClient("k", http=lambda b, h: (200, "not json")).rates([1])


def test_rate_limiter_waits_instead_of_exceeding_limit():
    t = [0.0]
    lim = RateLimiter({"m": (2, 60.0)}, clock=lambda: t[0], sleep=lambda s: t.__setitem__(0, t[0] + s))
    for _ in range(5):
        lim.wait("m")
    assert t[0] >= 120


# ------------------------------------------------------------------ strategies
def test_signals_do_not_look_ahead():
    bars = rising(500)
    full, cut = strat.columns(bars), strat.columns(bars[:400])
    for name, (_, fn) in strat.STRATEGIES.items():
        assert fn(*full)[:400] == fn(*cut), name


def test_costs_and_stops_are_charged():
    bars = rising(500)
    ts, cols = [b.ts for b in bars], strat.columns(bars)
    want = strat.sma_trend(*cols)
    free, paid = (strat.simulate(want, ts, cols, 200, 500, c, 0) for c in (0, 100))
    assert free["trades"] == paid["trades"] > 0 and paid["return"] < free["return"]
    o, h, l, c, v = (list(x) for x in cols)
    l[300] = o[300] = c[300] = 1.0                      # crash through the stop: filled at the open, not at the stop
    assert strat.simulate([True] * 500, ts, (o, h, l, c, v), 290, 301, 0, 0)["return"] < -0.9


def test_scoreboard_rejects_small_samples():
    a = strat.evaluate_asset(rising(), (10, 0))
    assert not any(r["approved_for_paper"] for r in strat.scoreboard({"X": a}))


def test_liquidity_units_per_asset_class():
    y = rising(source="yfinance-delayed")
    assert strat.traded_value(y, "crypto") == 1000 < strat.traded_value(y, "stock")
    assert strat.traded_value(y, "index") is None and strat.traded_value(rising(), "stock") is None


# ------------------------------------------------------------------ paper desk
def test_real_broker_cannot_be_built():
    with pytest.raises(AdapterUnavailable):
        EtoroPaperBroker(D("1"), None, None, environment=Environment.LIVE)


def test_default_has_no_account_and_existing_config_is_unchanged(tmp_path):
    rt = make(tmp_path, alloc="0")
    assert [a.account_id for a in rt.config.accounts] == ["paper-crypto"] and ACCOUNT not in rt.state.accounts
    assert rt.etoro.desk.step(signal(), ["breakout"]) == {"skipped": "no allocation"}


def test_total_cap_still_enforced(tmp_path):
    with pytest.raises(ConfigError):
        make(tmp_path, alloc="3000.01")


def test_entry_is_sized_by_risk_and_never_duplicated(tmp_path):
    rt = make(tmp_path)
    d = desk_ready(rt)
    out = d.step(signal(), ["breakout"])
    assert out["actions"][0]["status"] == "filled", out
    p = next(iter(d.broker.positions.values()))
    assert p.quantity * p.avg_price * D("3.75") <= D("200")            # 20% of 1,000 SAR
    d.flatten("test")
    assert d.step(signal(), ["breakout"])["actions"] == []              # same bar, same strategy: once only
    again = make(tmp_path)                                              # ...also after a restart
    assert desk_ready(again).step(signal(), ["breakout"])["actions"] == []
    assert again.etoro.desk.broker.cash == d.broker.cash and len(rt.store.get("etoro:trades")) == 1


def test_stop_loss_closes_position(tmp_path):
    c = FakeEtoro()
    d = desk_ready(make(tmp_path, c))
    d.step(signal(), ["breakout"])
    c.bid = 85.0
    d._quotes.clear()
    out = d.step(signal(), ["breakout"])
    assert out["actions"][0]["strategy"] == "stop-loss" and not d.broker.positions
    assert d.rt.store.get("etoro:trades")[0]["pnl_sar"] < 0


@pytest.mark.parametrize("field,value,reason", [("kind", "delayed", "QUOTE_DELAYED"), ("age", 60, "QUOTE_STALE")])
def test_bad_quotes_cannot_open(tmp_path, field, value, reason):
    c = FakeEtoro()
    setattr(c, field, value)
    d = desk_ready(make(tmp_path, c))
    out = d.step(signal(), ["breakout"])
    assert reason in out["actions"][0]["reasons"] and not d.broker.positions


def test_kill_switch_blocks_entries_and_flatten_covers_etoro(tmp_path):
    rt = make(tmp_path)
    d = desk_ready(rt)
    d.step(signal(), ["breakout"])
    rt.engage_kill("test")
    assert rt.flatten_all("test") and not d.broker.positions
    assert d.step({"ETH": signal()["BTC"]}, ["breakout"])["blocked"] == "kill switch"


# ------------------------------------------------------------------ service + AI team
def answer(verdict):
    def call(key, system, user):
        keys = json.loads(user)["strategy_keys"]
        return json.dumps({"verdicts": {k: verdict for k in keys}, "summary_ar": "م", "risks_ar": []}), "m", 100, 50
    return call


def team_rt(tmp_path, monkeypatch, verdict="approve", approved=True, markets=None):
    monkeypatch.setenv("TITAN_AI_TEAM", "1")
    s = DictSecrets()
    s.set("openai_api_key", "k")
    rt = make(tmp_path, secrets=s)
    rt.etoro.team._calls = {"chatgpt": answer(verdict)}
    rt.store.put("etoro:research", {"ts": datetime.now(timezone.utc).isoformat(), "code": rt.etoro.code_hash, "assets": [],
                                    "sources": ["etoro"], "costs": {},
                                    "scoreboard": [{"key": "breakout", "ar": "x", "approved_for_paper": approved,
                                                    "markets": markets or {"crypto_spot": {"approved": approved}}}]})
    return rt


def test_invalid_key_is_reported_and_not_retried_every_minute(tmp_path):
    c = FakeEtoro(auth=False)
    rt = make(tmp_path, c)
    n = []
    c.catalog = lambda: n.append(1) or {}
    rt.etoro.tick()
    rt.etoro.tick()
    assert len(n) == 1 and not rt.etoro.connected
    assert rt.store.get("etoro:status")["state"] == "auth_failed" and any("ترفض المفتاح" in b for b in rt.etoro.blockers())


def test_discovery_counts_markets_and_reports_missing_symbols(tmp_path):
    rt = make(tmp_path)
    rt.etoro.connect()
    m = rt.etoro.discover()
    assert m["total"] == 4 and m["types"]["Stocks"] == {"cls": "stock", "listed": 1, "tradable": 0}
    assert m["universe"]["BTC"]["id"] == 1 and m["universe"]["GOLD"]["id"] is None
    assert [x["symbol"] for x in rt.etoro.search("app")] == ["AAPL"]
    r = rt.etoro.research()
    assert r["sources"] == ["etoro"] and sum(1 for a in r["assets"] if a["error"]) == len(r["assets"]) - 4


def test_adoption_needs_backtest_and_chatgpt(tmp_path, monkeypatch):
    rt = team_rt(tmp_path, monkeypatch)
    assert rt.etoro.adoption() == {"breakout": "awaiting_chatgpt"}
    rt.etoro.review()
    assert rt.etoro.adoption() == {"breakout": "adopted"}
    assert rt.store.one("SELECT SUM(tokens_in+tokens_out) FROM token_usage") == 150
    for i, v in enumerate(("reject", "needs_changes", "yes!")):
        r2 = team_rt(tmp_path / str(i), monkeypatch, v)
        r2.etoro.review()
        assert r2.etoro.adoption() == {"breakout": "rejected_by_chatgpt"}
    r3 = team_rt(tmp_path / "z", monkeypatch, approved=False)
    r3.etoro.review()
    assert r3.etoro.adoption() == {"breakout": "failed_backtest"}


def test_team_never_calls_out_without_owner_approval_or_budget(tmp_path, monkeypatch):
    s = DictSecrets()
    s.set("openai_api_key", "k")
    boom = {"chatgpt": lambda *a: pytest.fail("called without approval")}
    rt = make(tmp_path)
    t = AITeam(rt.store, s, boom)
    r = t.consult("t", {}, ["breakout"])
    assert r["chatgpt"]["status"] == "needs_owner_approval" and r["gemini"]["status"] == "not_configured"
    monkeypatch.setenv("TITAN_AI_TEAM", "1")
    monkeypatch.setenv("TITAN_AI_TEAM_DAILY_TOKENS", "100")
    assert AITeam(rt.store, s, boom).consult("t", {}, ["x"])["chatgpt"]["status"] == "budget_reached"


def test_team_failure_is_recorded_not_invented(tmp_path, monkeypatch):
    rt = team_rt(tmp_path, monkeypatch)

    def fail(*a):
        raise SeatError("HTTP 429")
    for fn in (fail, lambda *a: ("not json", "m", 1, 1), lambda *a: ('{"verdicts": null}', "m", 1, 1)):
        rt.etoro.team._calls = {"chatgpt": fn}
        assert rt.etoro.review()["seats"]["chatgpt"]["status"] == "error"
        assert rt.etoro.adoption() == {"breakout": "awaiting_chatgpt"}


# ------------------------------------------------------------------ API
def test_api_needs_owner_and_has_no_trading_route(tmp_path):
    rt = make(tmp_path)
    c = TestClient(create_app(rt, start_loop=False))
    assert c.get("/etoro").status_code == 200 and c.get("/api/etoro").status_code == 401
    assert c.post("/api/etoro/refresh").status_code == 401
    h = {"X-Titan-Token": rt.owner_token}
    d = c.get("/api/etoro", headers=h).json()
    assert d["mode"] == "PAPER" and d["desk"]["real_trading"] == "disabled in code" and d["research"] is None
    for bad in ("trade", "order", "buy"):
        assert c.post(f"/api/etoro/{bad}", headers=h).status_code == 422
    entry = next(b for b in directory(rt) if b["key"] == "etoro")
    assert entry["mode"] == "PAPER" and entry["status"] == "not_configured"      # link not checked yet


def test_carry_never_loses_more_than_everything():
    ts = [datetime(2020, 1, 1, tzinfo=timezone.utc) + timedelta(days=i) for i in range(1500)]
    px = [100.0 * 0.999 ** i for i in range(1500)]
    m = strat.simulate([True] * 1500, ts, (px, px, px, px, px), 300, 1500, 0.0, 5.5, use_stops=False)
    flat = [100.0 + (i % 2) for i in range(1500)]
    f = strat.simulate([True] * 1500, ts, (flat, flat, flat, flat, flat), 300, 1500, 0.0, 5.5, use_stops=False)
    assert -1 < m["return"] < -0.7 and m["max_drawdown"] <= 1
    assert f["return"] == pytest.approx((1 - 5.5e-4) ** 1199 * flat[1499] / flat[300] - 1)


def bt(win, loss, trades=70):
    m = {"trades": trades, "gross_win": win, "gross_loss": loss, "return": 0.1, "sharpe": 1.0, "max_drawdown": 0.1}
    return {"strategies": {k: {"in_sample": m, "oos": m, "oos_2x_cost": m} for k in strat.STRATEGIES},
            "buy_hold": {"sharpe": 0.0}}


def test_strategy_must_also_pass_in_the_market_we_can_trade():
    a, g = {"SPY": bt(9.0, 1.0), "BTC": bt(0.9, 1.0)}, {"us": {"SPY"}, "crypto": {"BTC"}}
    for r in strat.scoreboard(a, g):
        assert r["approved_for_paper"] and r["markets"]["us"]["approved"] and not r["markets"]["crypto"]["approved"]
    assert not any(r["approved_for_paper"] for r in strat.scoreboard(a, {"crypto": {"BTC"}}))
    # a market whose basket is incomplete gets no verdict, and too few trades is a failure
    assert not any(r["approved_for_paper"] for r in strat.scoreboard({"SPY": a["SPY"]}, {"us": {"SPY", "QQQ"}}))
    few = {"SPY": bt(9.0, 1.0), "BTC": bt(9.0, 1.0, trades=22)}
    assert not any(r["markets"]["crypto"]["approved"] for r in strat.scoreboard(few, g))


# ------------------------------------------------------------------ US stocks and funds
CR, US = Market.CRYPTO_SPOT, Market.US_EQUITY
OPEN = datetime(2026, 12, 23, 15, 0, tzinfo=timezone.utc)          # Wednesday 10:00 New York


def us_desk(tmp_path, monkeypatch, now=OPEN, client=None, markets=frozenset({US})):
    clock = {"now": now}
    monkeypatch.setattr(PaperDesk, "_now", staticmethod(lambda: clock["now"]))
    c = client or FakeEtoro()
    c.rates = lambda ids: {i: {"instrumentId": i, "bid": c.bid, "ask": c.bid * 1.0002, "quoteType": "realtime",
                               "date": (clock["now"] - timedelta(seconds=c.age)).isoformat()} for i in ids}
    rt = make(tmp_path, c, alloc="3000", markets=markets)
    rt.etoro.desk.ids = {"SPY": 3000, "BTC": 1}
    return rt, rt.etoro.desk, c, clock


def us_signal(on=True):
    return {"SPY": {"date": "2026-12-22", "atr_pct": 0.01, "signals": {"breakout": on}, "entries": ["breakout"]}}


def test_us_market_is_off_until_the_owner_enables_it(tmp_path, monkeypatch):
    rt, d, _, _ = us_desk(tmp_path, monkeypatch, markets=None)
    assert d.markets == {CR} and d.step(us_signal(), ["breakout"])["actions"] == []
    assert not rt.risk.calendar.is_open_for_new_positions(US, OPEN)
    monkeypatch.setenv("TITAN_ETORO_PAPER_MARKETS", "us, crypto")
    assert markets_from_env() == {CR, US}
    monkeypatch.setenv("TITAN_ETORO_PAPER_MARKETS", "futures")
    with pytest.raises(ValueError):
        markets_from_env()


def test_us_round_trip_charges_the_us_fee(tmp_path, monkeypatch):
    rt, d, _, _ = us_desk(tmp_path, monkeypatch)
    a = d.step(us_signal(), ["breakout"])["actions"][0]
    assert a["status"] == "filled", a
    p = next(iter(d.broker.positions.values()))
    assert p.instrument.market == US and p.quantity * p.avg_price * D("3.75") <= D("600")
    assert d.broker.cash == D("800") - p.quantity * p.avg_price * D("1.0015")
    assert d.step(us_signal(False), ["breakout"])["actions"][0]["strategy"] == "exit signal" and not d.broker.positions


@pytest.mark.parametrize("now,is_open", [
    (OPEN, True), (OPEN.replace(hour=14, minute=29), False), (OPEN.replace(hour=21), False),
    (datetime(2026, 12, 24, 17, 59, tzinfo=timezone.utc), True),       # early close 13:00 New York
    (datetime(2026, 12, 24, 18, 0, tzinfo=timezone.utc), False),
    (datetime(2026, 12, 25, 15, 0, tzinfo=timezone.utc), False),       # Christmas
    (datetime(2026, 12, 26, 15, 0, tzinfo=timezone.utc), False),       # Saturday
    (datetime(2028, 1, 5, 15, 0, tzinfo=timezone.utc), False)])        # no verified calendar for 2028
def test_us_entries_only_in_a_verified_session(tmp_path, monkeypatch, now, is_open):
    rt, d, _, _ = us_desk(tmp_path, monkeypatch, now)
    assert rt.risk.calendar.is_open_for_new_positions(US, now) is is_open is mcal.status("us_equities", now)["open"]
    assert bool(d.step(us_signal(), ["breakout"])["actions"]) is is_open


def test_us_exits_wait_for_the_open_and_a_fresh_price(tmp_path, monkeypatch):
    rt, d, c, clock = us_desk(tmp_path, monkeypatch)
    d.step(us_signal(), ["breakout"])
    c.bid = 80.0                                                       # far below the stop, but the market is closed
    clock["now"] = OPEN.replace(hour=23)
    assert d.step(us_signal(), ["breakout"])["actions"] == [] and d.broker.positions
    assert d.flatten("owner")[0]["status"] == "deferred_to_open" and d.status()["close_at_open"] == ["SPY"]
    clock["now"], c.age = datetime(2026, 12, 24, 14, 31, tzinfo=timezone.utc), 600
    assert d.step({}, [])["actions"] == []                             # stale quote right after the open
    c.age = 0
    clock["now"] += timedelta(seconds=60)
    rt.state.engage_kill_switch("test")                                # exits still work with the kill switch on
    assert d.step({}, [])["actions"][0]["strategy"] == "owner" and not d.broker.positions
    assert d.status()["close_at_open"] == []


def test_position_can_be_closed_after_its_market_is_switched_off(tmp_path, monkeypatch):
    rt, d, c, _ = us_desk(tmp_path, monkeypatch)
    d.step(us_signal(), ["breakout"])
    _, d2, _, _ = us_desk(tmp_path, monkeypatch, markets=frozenset({CR}))
    out = d2.flatten("off")
    assert out[0]["status"] == "filled", out[0]["reasons"]


def test_strategy_enters_only_markets_it_passed_in(tmp_path, monkeypatch):
    rt, d, _, _ = us_desk(tmp_path, monkeypatch, markets=frozenset({CR, US}))
    a = {**us_signal(), "BTC": {"date": "2026-12-22", "atr_pct": 0.01, "signals": {"breakout": True}, "entries": []}}
    assert [x["symbol"] for x in d.step(a, ["breakout"])["actions"]] == ["SPY"]


def test_us_needs_the_last_session_bar(tmp_path):
    e = make(tmp_path, markets=frozenset({US})).etoro
    last = datetime.now(timezone.utc).date() - timedelta(days=1)
    while not mcal.is_trading_day("us_equities", last):
        last -= timedelta(days=1)
    assert e._bar_current("SPY", last.isoformat()) and not e._bar_current("SPY", (last - timedelta(days=1)).isoformat())


def test_passing_only_in_a_switched_off_market_is_not_adopted(tmp_path, monkeypatch):
    rt = team_rt(tmp_path, monkeypatch, markets={US.value: {"approved": True}, CR.value: {"approved": False}})
    rt.etoro.review()
    assert rt.etoro.adoption() == {"breakout": "market_off"}
