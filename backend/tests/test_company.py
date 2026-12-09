"""TITAN CAPITAL AI company layer: registry, workforce, review board,
improvement guardrails, paper trading path, kill switch, API auth."""
from __future__ import annotations

import random
import time
from dataclasses import asdict
from decimal import Decimal

import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq

from titan.company import review
from titan.company.departments import DEPARTMENTS, PERMISSIONS, TOTAL_AGENTS
from titan.company.improvement import ProtectedSetting, StrategyRegistry, guard
from titan.company.runtime import ACCOUNT, CompanyRuntime
from titan.domain.models import Instrument, Market
from titan.research import quant as Q


@pytest.fixture
def rt(tmp_path):
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    yield r
    r.workforce.shutdown()


def test_twenty_departments_and_100k_identities(rt):
    assert len(DEPARTMENTS) == 20
    assert rt.workforce.stats()["registered"] == TOTAL_AGENTS == 100_000
    for d in DEPARTMENTS:
        assert d.roles and d.kpis and d.authorities and d.manager_ar and d.manager_en
        for r in d.roles:
            assert r.function in rt.handlers, r.function


def test_no_department_can_move_money_or_enable_live():
    forbidden = {"withdraw", "transfer", "enable_live_trading", "change_risk_limits"}
    assert not forbidden & set(PERMISSIONS)
    for d in DEPARTMENTS:
        assert set(d.authorities) <= set(PERMISSIONS)


def test_lazy_activation_is_measured_not_claimed(rt):
    s = rt.workforce.stats()
    assert s["activated_ever"] == 0 and s["active_now"] == 0
    rt.cycle()
    time.sleep(0.5)
    s = rt.workforce.stats()
    assert 0 < s["activated_ever"] < 200
    assert s["peak_concurrent"] <= rt.workforce.max_workers


def test_cache_prevents_duplicate_analysis(rt):
    rt.workforce.run("data.quality", symbol="BTCUSDT")
    r2 = rt.workforce.run("data.quality", symbol="BTCUSDT")
    assert r2.cached


def test_blocked_departments_say_why(rt):
    class Down:
        last_error = "HTTP 403"

        def bars(self, s):
            raise OSError("HTTP 403")
    rt.saudi = Down()
    r = rt.workforce.run("saudi.monitor", use_cache=False)
    assert r.status == "blocked" and "Saudi" in r.data["reason"]
    assert rt.workforce.run("news.sentiment").status == "blocked"


def test_saudi_desk_reads_delayed_data_only(rt):
    r = rt.workforce.run("saudi.monitor", use_cache=False)
    assert r.status == "ok" and all(x["delayed"] for x in r.data["rows"])
    assert "2222.SR" in rt.saudi_bars and not rt.broker.positions


def test_review_board_five_anonymous_parallel(rt):
    rt.cycle()
    p = {"symbol": "BTCUSDT", "side": "buy", "entry": 100.0, "stop": 98.0, "take": 104.0,
         "oos": {"trades": 9, "profit_factor": 1.3, "max_drawdown": 0.05}, "forecast": {"vol_horizon": 0.03,
         "expected_move_pct": 0.5}, "quote_age_s": 1, "spread_bps": 2, "bars_ok": True, "kill_switch": False,
         "open_positions": 0, "max_open_positions": 3, "proposer": "TEC-000001", "strategy_name": "x"}
    v = review.run_board(rt.workforce, p, random.Random(1))
    assert v["approved"] and v["yes"] == 5
    assert set(v["slots"]) == set("ABCDE")
    assert len(set(v["revealed_reviewers"].values())) == 5
    assert all(a.startswith("RSK-") for a in v["revealed_reviewers"].values())
    assert "proposer" not in review.anonymize(p) and "strategy_name" not in review.anonymize(p)


def test_risk_lens_has_veto():
    votes = [{"lens": l, "approve": l != "risk"} for l in review.LENSES]
    assert not review.decide(votes)["approved"]


def test_improvement_cannot_touch_safety():
    with pytest.raises(ProtectedSetting):
        guard({"max_drawdown_pct": 0.5})
    with pytest.raises(ProtectedSetting):
        guard({"live_trading_enabled": True})
    guard({"fast": 10})


def test_promotion_uses_out_of_sample_and_keeps_history(rt):
    rt.cycle()
    bars = {s: tuple([float(getattr(b, k)) for b in v] for k in ("open", "high", "low", "close")) for s, v in rt.bars.items()}
    res = rt.registry.evaluate_and_maybe_promote(bars, random.Random(3))
    assert res["action"] in ("promoted", "kept_champion")
    assert len(rt.registry.history()) >= 2


def test_auto_rollback_after_losing_promoted_version(rt):
    reg = rt.registry
    cid, p, _ = reg.champion()
    rt.store.exec("UPDATE strategies SET status='retired' WHERE id=?", (cid,))
    child = reg._insert(Q.TrendParams(fast=10, slow=40), "champion", {}, cid, "promoted: test")
    out = reg.rollback_if_failing([-1.0] * 8)
    assert out["action"] == "rolled_back"
    _, restored, _ = reg.champion()
    assert restored == p and child != out["id"]
    assert reg.rollback_if_failing([-1.0] * 8)["action"] == "none"     # no oscillation


def _buy_signal(rt, sym="BTCUSDT"):
    q = rt.quotes[sym]
    px = float(q.ask)
    return {"action": "buy", "stop": px * 0.98, "take": px * 1.05, "bar_ts": "t1"}


def test_paper_entry_goes_through_board_and_risk(rt, monkeypatch):
    rt.cycle()
    # make the statistics lens see a healthy backtest so the full path is exercised
    from titan.company.workforce import TaskResult
    orig = rt.workforce.run

    def run(fn, use_cache=True, **kw):
        if fn == "quant.backtest":
            return TaskResult(fn, "BKT-000001", "ok", {"out_of_sample": {"trades": 12, "profit_factor": 1.4,
                                                                          "max_drawdown": 0.04}})
        return orig(fn, use_cache, **kw)
    monkeypatch.setattr(rt.workforce, "run", run)
    _, params, _ = rt.registry.champion()
    out = rt._try_entry("BTCUSDT", _buy_signal(rt), asdict(params), 1)
    assert out.get("risk_approved") is True, out
    assert out["status"] == "filled"
    o = rt.store.q("SELECT * FROM orders")[0]
    assert o["simulated"] == 1 and o["risk_approved"] == 1
    pos = rt.positions()[0]
    notional_sar = pos["qty"] * pos["avg"] * 3.75
    assert notional_sar <= 0.20 * 2000 + 1e-6              # max position 20% of allocation
    assert (pos["avg"] - pos["stop"]) * pos["qty"] * 3.75 <= 0.005 * 2000 + 0.5   # ~risk per trade
    # same bar is never traded twice
    assert rt._try_entry("BTCUSDT", _buy_signal(rt), asdict(params), 1)["skipped"]
    # notification recorded and labelled simulated
    assert rt.store.q("SELECT simulated FROM notifications WHERE kind='order_filled'")[0]["simulated"] == 1
    # exit path
    closed = rt.flatten_all("test")
    assert closed[0]["approved"] and not rt.positions()
    assert len(rt.store.get("closed_trades")) == 1


def test_kill_switch_blocks_new_entries_and_persists(rt, tmp_path, monkeypatch):
    rt.cycle()
    rt.engage_kill("test")
    from titan.company.workforce import TaskResult
    monkeypatch.setattr(rt.workforce, "run", lambda fn, use_cache=True, **kw: TaskResult(fn, "x", "ok", {
        "out_of_sample": {"trades": 12, "profit_factor": 1.4, "max_drawdown": 0.04}}))
    monkeypatch.setattr(review, "run_board", lambda *a, **k: {"approved": True, "yes": 5})
    import titan.company.runtime as R
    monkeypatch.setattr(R, "run_board", lambda *a, **k: {"approved": True, "yes": 5})
    _, params, _ = rt.registry.champion()
    out = rt._try_entry("ETHUSDT", _buy_signal(rt, "ETHUSDT"), asdict(params), 1)
    assert out["skipped"] == "kill switch engaged"
    assert not rt.positions()
    rt2 = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets())
    assert rt2.state.kill_switch          # survives restart
    with pytest.raises(PermissionError):
        rt.release_kill("wrong")
    rt.release_kill(rt.owner_token)
    assert not rt.state.kill_switch


def test_drawdown_monitor_engages_kill(rt):
    rt.cycle()
    st = rt.state.accounts[ACCOUNT]
    st.current_equity_sar = st.peak_equity_sar * Decimal("0.85")
    rt.risk_report()
    assert rt.state.kill_switch


def test_live_is_impossible(rt):
    assert rt.config.live_trading_enabled is False
    assert rt.broker.environment.value == "paper"


def test_api_requires_owner_token_and_has_no_live_switch(rt):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    app = create_app(rt, start_loop=False)
    paths = {r.path for r in app.routes}
    assert not any("live" in p or "withdraw" in p or "transfer" in p or "limits" in p for p in paths)
    c = TestClient(app)
    assert c.get("/api/overview").status_code == 401
    h = {"X-Titan-Token": rt.owner_token}
    rt.cycle()
    ov = c.get("/api/overview", headers=h).json()
    assert ov["mode"] == "PAPER" and ov["agents"]["registered"] == 100_000
    assert len(c.get("/api/departments", headers=h).json()) == 20
    assert c.get("/api/departments/crypto/agents", headers=h).status_code == 200
    for p in ("/api/markets", "/api/positions", "/api/equity", "/api/strategies", "/api/resources", "/api/log",
              "/api/notifications", "/api/permissions", "/api/report"):
        assert c.get(p, headers=h).status_code == 200, p
    assert c.post("/api/kill", headers=h, json={"reason": "t"}).json()["kill_switch"] is True
    assert c.post("/api/kill/release", headers=h, json={"token": "nope"}).status_code in (401, 403)
    assert c.post("/api/kill/release", headers=h, json={"token": rt.owner_token}).json()["kill_switch"] is False
    assert c.get("/").status_code == 200


def test_backtest_costs_reduce_returns():
    fb = FakeBinance()
    bars = fb.klines("BTCUSDT")
    o, h, l, c = ([float(getattr(b, k)) for b in bars] for k in ("open", "high", "low", "close"))
    p = Q.TrendParams(fast=10, slow=30)
    free = Q.backtest(p, o, h, l, c, fee_bps=0, slip_bps=0)
    paid = Q.backtest(p, o, h, l, c, fee_bps=10, slip_bps=5)
    assert free.trades == paid.trades and (paid.trades == 0 or paid.total_return < free.total_return)


def test_indicators_basic():
    x = [float(i) for i in range(1, 60)]
    assert Q.sma(x, 3)[-1] == pytest.approx(58.0)
    assert Q.rsi(x)[-1] == 100.0
    bs = Q.black_scholes(100, 100, 1, 0.2, rate=0.0)
    assert bs["price"] == pytest.approx(7.9656, abs=1e-3)


def test_promotion_rule_rejects_negative_in_sample():
    from titan.company.improvement import promotion_ok
    base = {"is_sharpe": 0.5, "oos_sharpe": 0.3, "oos_max_dd": 0.03, "oos_trades": 10, "oos_pf": 1.1}
    lucky = {"is_sharpe": -3.46, "oos_sharpe": 1.28, "oos_max_dd": 0.025, "oos_trades": 12, "oos_pf": 1.77}
    good = {"is_sharpe": 0.8, "oos_sharpe": 0.9, "oos_max_dd": 0.03, "oos_trades": 12, "oos_pf": 1.4}
    assert not promotion_ok(lucky, base)
    assert promotion_ok(good, base)


def test_weak_champion_is_rolled_back_on_start(tmp_path):
    import json
    from titan.store.db import Store
    s = Store(tmp_path / "x.db")
    reg = StrategyRegistry(s)
    cid, p, _ = reg.champion()
    s.exec("UPDATE strategies SET status='retired' WHERE id=?", (cid,))
    reg._insert(Q.TrendParams(fast=10, slow=40), "champion", {"is_sharpe": -3.46, "oos_sharpe": 1.28}, cid, "promoted: old rule")
    reg2 = StrategyRegistry(s)
    _, restored, _ = reg2.champion()
    assert restored == p


def test_equity_exact_without_trades(rt):
    rt.cycle()
    assert rt.risk_report()["equity_sar"] == 2000.0


def test_statistics_lens_rejects_negative_in_sample():
    p = {"oos": {"trades": 14, "profit_factor": 1.4, "max_drawdown": 0.02}, "ins": {"sharpe": -6.58}}
    v = review.review_lens("statistics", p)
    assert not v["approve"] and "in-sample" in v["notes"][0]


def test_no_rollback_loop_on_restart(tmp_path):
    from titan.store.db import Store
    s = Store(tmp_path / "x.db")
    reg = StrategyRegistry(s)
    cid, p, _ = reg.champion()
    s.exec("UPDATE strategies SET status='retired' WHERE id=?", (cid,))
    reg._insert(Q.TrendParams(fast=10, slow=40), "champion", {"is_sharpe": -3.0}, cid, "promoted: x")
    StrategyRegistry(s)                                 # rolls back once
    cid2, _, _ = StrategyRegistry(s).champion()
    s.exec("UPDATE strategies SET metrics=? WHERE id=?", ('{"is_sharpe": -8.0}', cid2))
    for _ in range(3):
        StrategyRegistry(s)
    assert StrategyRegistry(s).champion()[0] == cid2      # stable across restarts


def test_caps_pin_ignores_docstrings_and_migrates_legacy(rt):
    from titan.company.functions import caps_fingerprint
    rt.store.put("caps_fingerprint", "abcdef0123456789")    # legacy source-hash pin
    r = rt.workforce.run("security.audit", use_cache=False)
    assert r.data["findings"] == [] and not rt.state.kill_switch
    assert rt.store.get("caps_fingerprint") == caps_fingerprint()
    rt.store.put("caps_fingerprint", "v2:0000000000000000")  # a real value change
    r = rt.workforce.run("security.audit", use_cache=False)
    assert r.data["findings"] and rt.state.kill_switch


def test_legacy_pin_not_migrated_if_values_differ(rt, monkeypatch):
    import titan.company.functions as F
    rt.store.put("caps_fingerprint", "abcdef0123456789")
    monkeypatch.setattr(F, "OWNER_APPROVED_CAPS", {"planning_capital_sar": "9999"})
    r = rt.workforce.run("security.audit", use_cache=False)
    assert r.data["findings"] and rt.state.kill_switch


def test_statistics_and_data_quality_are_vetoes():
    base = [{"lens": l, "approve": True} for l in review.LENSES]
    for lens in ("statistics", "data_quality", "risk"):
        votes = [dict(v, approve=(v["lens"] != lens)) for v in base]
        d = review.decide(votes)
        assert d["yes"] == 4 and not d["approved"] and lens in d["vetoes"]
    votes = [dict(v, approve=(v["lens"] != "regime")) for v in base]
    assert review.decide(votes)["approved"]                 # costs/regime remain ordinary votes
