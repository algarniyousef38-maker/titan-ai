"""Abyan paper adapter (through ExecutionGateway) and cloud-mode guards."""
from __future__ import annotations

from decimal import Decimal as D

import pytest

from conftest import AAPL, CALL, NOW, make_calendar, make_state, order, quote
from titan.adapters.abyan import AbyanBroker, commission_usd
from titan.adapters.base import AdapterStatus, AdapterUnavailable, BrokerAdapter, OrderStatus
from titan.adapters.notify import MemoryNotifier
from titan.config import AccountRiskConfig, SystemRiskConfig
from titan.domain.models import Environment, Market, OrderType, Side
from titan.execution.gateway import ExecutionGateway
from titan.risk.engine import RiskEngine
from titan.security.secrets import EnvBackend, SecretStore


def abyan_config():
    stk = AccountRiskConfig("ibkr-stk", "abyan", frozenset({Market.US_EQUITY}), D("2000"),
                            max_position_pct=D("0.5"), risk_per_trade_pct=D("0.02"))
    opt = AccountRiskConfig("ibkr-opt", "abyan", frozenset({Market.US_OPTIONS}), D("100"), is_options_allocation=True,
                            max_spread_bps=D("1000"), max_slippage_bps=D("600"))
    return SystemRiskConfig(accounts=(stk, opt))


def broker(acct="ibkr-stk", cash=D("2000")):
    return AbyanBroker(acct, cash, lambda o: quote(o.instrument) if o.instrument == AAPL else
                       quote(CALL, D("0.50"), D("0.52")), lambda: NOW)


def gateway(brokers):
    audit = []
    gw = ExecutionGateway(RiskEngine(abyan_config(), make_state(), make_calendar()), brokers, MemoryNotifier(),
                          lambda k, p: audit.append((k, p)))
    return gw, audit


def test_abyan_is_paper_only_and_has_no_fund_movement():
    b = broker()
    assert b.environment == Environment.PAPER and b.status() == AdapterStatus.PAPER_ONLY
    assert b.capabilities().markets == frozenset({Market.US_EQUITY, Market.US_OPTIONS})
    with pytest.raises(AdapterUnavailable):
        AbyanBroker("x", D("1"), lambda o: None, lambda: NOW, environment=Environment.LIVE)
    names = {n.lower() for n in dir(AbyanBroker)}
    assert not any(f in n for n in names for f in ("withdraw", "transfer", "move_funds"))
    assert issubclass(AbyanBroker, BrokerAdapter)


def test_abyan_order_goes_through_risk_engine_and_fills_simulated():
    b = broker()
    gw, audit = gateway({"ibkr-stk": b})
    res = gw.submit(order(limit_price=D("100.20")), quote(), NOW)   # marketable limit
    assert res.decision.approved, res.decision.reasons
    assert res.event.status == OrderStatus.FILLED and res.event.simulated
    assert res.event.avg_fill_price > D("100.05")            # far side + slippage, never mid
    assert [k for k, _ in audit][:1] == ["risk_decision"]
    assert b.account_snapshot("ibkr-stk").source == "abyan-paper"


def test_risk_rejection_never_reaches_abyan():
    b = broker()
    gw, _ = gateway({"ibkr-stk": b})
    res = gw.submit(order(quantity=D("1000")), quote(), NOW)   # far above the position cap
    assert not res.decision.approved and res.event is None
    assert b._sim.events == []


def test_abyan_refuses_products_it_does_not_offer():
    b = broker()
    btc = AAPL.__class__("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
    assert b.place_order(order(instrument=btc)).status == OrderStatus.REJECTED
    assert b.place_order(order(instrument=CALL, order_type=OrderType.MARKET, limit_price=None)).status == OrderStatus.REJECTED
    assert b.place_order(order(instrument=CALL, side=Side.SELL, limit_price=D("0.5"))).status == OrderStatus.REJECTED
    assert b.place_order(order(environment=Environment.LIVE)).status == OrderStatus.REJECTED


def test_abyan_commission_schedule():
    eq = order(quantity=D("10"))
    assert commission_usd(eq, D("100"), multiplier=D("1")) == D("0.9450")        # minimum per order
    assert commission_usd(order(quantity=D("1000")), D("100"), D("1")) == D("7.5000")
    assert commission_usd(order(quantity=D("1")), D("1"), D("1")) == D("0.0500")  # 5% of value cap
    assert commission_usd(order(instrument=CALL, quantity=D("1")), D("0.05"), D("1")) == D("0.4950")
    assert commission_usd(order(instrument=CALL, quantity=D("3")), D("0.50"), D("1")) == D("1.4850")
    assert commission_usd(eq, D("100")) == D("1.8900")                            # conservative 2x default


def test_runtime_registers_abyan_behind_gateway_without_allocation(tmp_path):
    from titan.company.runtime import ABYAN_ACCOUNT, CompanyRuntime
    from titan.adapters.registry import directory
    rt = CompanyRuntime(":memory:")
    assert rt.gateway._brokers[ABYAN_ACCOUNT] is rt.abyan
    assert rt.config.account(ABYAN_ACCOUNT) is None             # no capital assigned without the owner
    res = rt.gateway.submit(order(account_id=ABYAN_ACCOUNT), quote(), NOW)
    assert not res.decision.approved and "UNKNOWN_ACCOUNT" in res.decision.reasons
    ab = next(b for b in directory(rt) if b["key"] == "abyan")
    assert ab["status"] == "paper_only" and ab["mode"] == "PAPER" and ab["ar"] == "أبيان تداول"
    assert sum(a.allocation_sar for a in rt.config.accounts) <= D("5000")


def test_env_secrets_are_read_only():
    s = SecretStore(EnvBackend({"TITAN_SECRET_OWNER_TOKEN": "t" * 40}))
    assert s.has("owner_token") and not s.has("binance_testnet_key")
    with pytest.raises(RuntimeError):
        s.set("owner_token", "x")
    assert "t" * 40 not in repr(s)


def test_cloud_preflight():
    from titan.__main__ import cloud_preflight
    ok = {"TITAN_ALLOWED_HOSTS": "titan.onrender.com", "TITAN_SECRET_OWNER_TOKEN": "x" * 32}
    assert cloud_preflight(ok) is None
    assert cloud_preflight({**ok, "TITAN_ALLOWED_HOSTS": ""})
    assert cloud_preflight({**ok, "TITAN_ALLOWED_HOSTS": "*"})
    assert cloud_preflight({**ok, "TITAN_SECRET_OWNER_TOKEN": "short"})
    assert cloud_preflight({**ok, "TITAN_LIVE_TRADING": "1"})


def test_main_refuses_cloud_without_config(monkeypatch, capsys):
    from titan.__main__ import main
    monkeypatch.delenv("TITAN_ALLOWED_HOSTS", raising=False)
    monkeypatch.delenv("TITAN_SECRET_OWNER_TOKEN", raising=False)
    assert main(["--cloud"]) == 2
    assert main(["--host", "0.0.0.0"]) == 2                    # non-cloud stays loopback-only


def test_cloud_app_hsts_and_brokers(monkeypatch):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    c = TestClient(create_app(rt, start_loop=False, cloud=True))
    h = c.get("/api/health")
    assert h.json()["mode"] == "PAPER" and h.json()["deployment"] == "cloud"
    assert "max-age" in h.headers["Strict-Transport-Security"]
    assert c.get("/api/markets").status_code == 401
    m = c.get("/api/markets", headers={"X-Titan-Token": rt.owner_token}).json()
    assert "abyan" in m["brokers"] and any(b["key"] == "abyan" for b in m["broker_directory"])
    hq = c.get("/api/hq", headers={"X-Titan-Token": rt.owner_token}).json()
    assert [b["key"] for b in hq["brokers"]] == ["paper", "binance", "abyan", "etoro", "ibkr", "sahmk", "saudi"]
    assert all(b["mode"] in ("PAPER", "DATA") for b in hq["brokers"])


def _client(cloud=False):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    return rt, TestClient(create_app(rt, start_loop=False, cloud=cloud), base_url="https://testserver" if cloud else "http://testserver")


def test_owner_login_sets_httponly_strict_cookie_and_logout_ends_it():
    rt, c = _client(cloud=True)
    assert c.get("/api/session").json()["authenticated"] is False
    assert c.post("/api/login", json={"token": "wrong"}).status_code == 401
    r = c.post("/api/login", json={"token": rt.owner_token})
    assert r.status_code == 200
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=strict" in sc and "secure" in sc
    assert rt.owner_token not in r.text and rt.owner_token not in r.headers["set-cookie"]
    assert c.get("/api/session").json() == {"authenticated": True, "mode": "PAPER"}
    assert c.get("/api/overview").status_code == 200
    c.post("/api/logout", headers={"X-Titan-CSRF": "1"})
    assert c.get("/api/session").json()["authenticated"] is False
    assert c.get("/api/overview").status_code == 401


def test_cookie_writes_need_csrf_header_and_kill_switch_is_protected():
    rt, c = _client()
    assert c.post("/api/kill", json={}).status_code == 401              # anonymous: refused
    c.post("/api/login", json={"token": rt.owner_token})
    assert c.post("/api/kill", json={}).status_code == 403              # cookie without CSRF header
    assert c.post("/api/kill", json={}, headers={"Origin": "https://evil.example", "X-Titan-CSRF": "1"}).status_code == 403
    assert c.post("/api/kill", json={}, headers={"X-Titan-CSRF": "1"}).json()["kill_switch"] is True
    # release needs the token re-entered even with a valid session
    assert c.post("/api/kill/release", json={"token": "nope"}, headers={"X-Titan-CSRF": "1"}).status_code == 401
    assert c.post("/api/kill/release", json={"token": rt.owner_token}, headers={"X-Titan-CSRF": "1"}).status_code == 200


def test_login_lockout_after_repeated_failures():
    rt, c = _client()
    for _ in range(10):
        assert c.post("/api/login", json={"token": "x"}).status_code == 401
    assert c.post("/api/login", json={"token": rt.owner_token}).status_code == 429


def test_no_endpoint_can_enable_live_or_change_caps():
    rt, c = _client()
    paths = {r.path for r in c.app.routes}
    assert not any(w in p for p in paths for w in ("live", "withdraw", "transfer", "limits", "caps"))
    from titan import config
    assert config.LIVE_TRADING_DEFAULT is False and config.PLANNING_CAPITAL_SAR == D("5000")
    assert config.IBKR_OPTIONS_MAX_SAR == D("100")
