"""Regression tests for review #10 P0 findings."""
from __future__ import annotations

import threading
from dataclasses import asdict
from decimal import Decimal as D

import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq

import titan.company.runtime as R
from titan.company.runtime import ACCOUNT, CompanyRuntime
from titan.company.workforce import TaskResult


@pytest.fixture
def rt(tmp_path, monkeypatch):
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=3)
    r.cycle()
    monkeypatch.setattr(R, "run_board", lambda *a, **k: {"approved": True, "yes": 5})
    orig = r.workforce.run
    monkeypatch.setattr(r.workforce, "run", lambda fn, use_cache=True, **kw: TaskResult(fn, "x", "ok", {
        "out_of_sample": {"trades": 12, "profit_factor": 1.4, "max_drawdown": 0.04}}) if fn == "quant.backtest"
        else orig(fn, use_cache, **kw))
    yield r
    r.workforce.shutdown()


def sig(rt, sym="BTCUSDT", bar="b1"):
    px = float(rt.quotes[sym].ask)
    return {"action": "buy", "stop": px * 0.98, "take": px * 1.05, "bar_ts": bar}


def params(rt):
    return asdict(rt.registry.champion()[1])


def test_cycles_are_serialized(rt):
    rt._exec.acquire()
    try:
        out = {}
        t = threading.Thread(target=lambda: out.setdefault("r", rt.cycle(blocking=False)))
        t.start(); t.join()
        assert out["r"] == {"skipped": "a cycle is already running"}
    finally:
        rt._exec.release()


def test_flatten_waits_for_running_cycle(rt):
    rt._try_entry("BTCUSDT", sig(rt), params(rt), 1)
    assert rt.positions()
    rt._exec.acquire()
    done = threading.Event()
    th = threading.Thread(target=lambda: (rt.flatten_all("emergency"), done.set()))
    th.start()
    assert not done.wait(0.3)          # blocked behind the execution lock
    rt._exec.release()
    assert done.wait(5) and not rt.positions()


def test_unknown_outcome_blocks_entries_until_reconciled(rt, monkeypatch):
    def boom(order):
        raise TimeoutError("network")
    monkeypatch.setattr(rt.broker, "place_order", boom)
    out = rt._try_entry("BTCUSDT", sig(rt), params(rt), 1)
    assert out["status"] == "unknown"
    assert rt.store.q("SELECT status FROM orders")[-1]["status"] == "unknown"
    assert rt.risk.state.accounts[ACCOUNT].working            # still counted as exposure
    assert rt._try_entry("ETHUSDT", sig(rt, "ETHUSDT"), params(rt), 1)["skipped"].startswith("unresolved")
    rt.mark_to_market()
    assert rt.state.accounts[ACCOUNT].reconciliation_ok is False
    res = rt.reconcile_unknown()
    assert res and res[0]["resolved"] and not rt.unknown_orders()
    assert not rt.risk.state.accounts[ACCOUNT].working


def test_net_pnl_includes_entry_and_exit_fees(rt):
    rt._try_entry("BTCUSDT", sig(rt), params(rt), 1)
    rt.flatten_all("t")
    t = rt.store.get(rt.k("closed_trades"))[-1]
    assert t["pnl"] < 0 and t["sid"] == 1     # flat price -> fees + spread make it negative


def test_partial_close_keeps_protection(rt, monkeypatch):
    rt._try_entry("BTCUSDT", sig(rt), params(rt), 1)
    pos = list(rt.broker.positions.values())[0]
    half = (pos.quantity / 2).quantize(D("0.00001"))
    real = rt.broker.place_order

    def partial(order):
        from dataclasses import replace
        ev = real(replace(order, quantity=half))
        return ev
    monkeypatch.setattr(rt.broker, "place_order", partial)
    rt.flatten_all("t")
    assert rt.positions() and rt.positions()[0]["stop"] is not None


def test_testnet_down_blocks_new_exposure(tmp_path, monkeypatch):
    s = DictSecrets(); s.set("binance_testnet_key", "k"); s.set("binance_testnet_secret", "s")
    from titan.adapters import binance_testnet as BT
    monkeypatch.setattr(BT.BinanceTestnetBroker, "ping_account", lambda self: False)
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=s, seed=1)
    assert r.ledger == "paper-crypto@testnet" and r.execution_venue == "Binance Spot testnet"
    r.cycle()
    assert r.venue_ok is False and r.risk_report()["reconciliation_ok"] is False
    r.workforce.shutdown()


def test_api_hardening(rt):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    c = TestClient(create_app(rt, start_loop=False))
    h = {"X-Titan-Token": rt.owner_token}
    r = c.get("/api/overview", headers=h)
    assert r.headers["cache-control"] == "no-store" and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert c.get("/api/overview", headers={**h, "host": "evil.example"}).status_code == 421
    assert c.get("/api/overview", headers={**h, "origin": "https://evil.example"}).status_code == 403
    assert c.get("/api/departments/crypto/agents?limit=-1", headers=h).status_code == 422
    assert c.get("/api/departments/crypto/agents?limit=500", headers=h).status_code == 422
    for _ in range(10):
        assert c.get("/api/overview", headers={"X-Titan-Token": "bad"}).status_code == 401
    assert c.get("/api/overview", headers={"X-Titan-Token": "bad"}).status_code == 429


def test_no_plaintext_token_without_opt_in(tmp_path, monkeypatch):
    monkeypatch.delenv("TITAN_ALLOW_FILE_TOKEN", raising=False)
    with pytest.raises(RuntimeError):
        CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=None)


def test_owner_token_rotation(tmp_path):
    s = DictSecrets()
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=s, seed=1)
    old = r.owner_token
    new = r.rotate_owner_token()
    assert new != old and not r.verify_owner(old) and r.verify_owner(new)
    assert s.get("owner_token") == new
    r2 = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=s, seed=1)
    assert r2.verify_owner(new) and not r2.verify_owner(old)
