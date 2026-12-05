"""Dashboard API: read-only, demo data flagged, caps reported from config."""
import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from titan import config as caps  # noqa: E402
from titan.api import app as api  # noqa: E402

client = TestClient(api.app)


def test_only_get_routes_exist():
    for r in api.app.routes:
        methods = getattr(r, "methods", None) or set()
        assert methods <= {"GET", "HEAD"}, f"{r.path} exposes {methods}"


def test_api_does_not_import_execution_or_account_adapters():
    lines = open(api.__file__, encoding="utf-8").read().splitlines()
    imports = [ln for ln in lines if ln.strip().startswith(("import ", "from "))]
    for banned in ("execution", "gateway", "adapters.ibkr", "adapters.binance ", "adapters.saudi", "risk.engine"):
        assert not any(banned in ln for ln in imports), banned
    assert not any("place_order" in ln for ln in lines)


def test_post_rejected():
    assert client.post("/api/status").status_code == 405


def test_status_reports_caps_and_live_off():
    s = client.get("/api/status").json()
    assert s["environment"] == "paper"
    assert s["live_trading_enabled"] is False
    assert s["hard_caps"]["planning_capital_sar"] == float(caps.PLANNING_CAPITAL_SAR) == 5000.0
    assert s["hard_caps"]["ibkr_options_max_sar"] == 100.0
    assert s["hard_caps"]["withdrawals_allowed"] is False


def test_markets_never_live():
    m = client.get("/api/markets").json()
    assert all(x["live_trading"] is False for x in m["markets"])
    assert {w["symbol"] for w in m["watchlist"]} >= {"BTCUSDT", "2222", "AAPL"}


def test_demo_bars_flagged_and_indicators_no_nan():
    r = client.get("/api/bars", params={"symbol": "BTCUSDT", "source": "demo", "limit": 120}).json()
    assert r["demo"] is True and r["source"] == "demo"
    assert len(r["bars"]) == 120
    times = [b["time"] for b in r["bars"]]
    assert times == sorted(times) and len(set(times)) == len(times)
    # warm-up rows are dropped, not zero-filled
    assert len(r["indicators"]["sma20"]) == 120 - 19
    assert all(p["value"] is not None for p in r["indicators"]["rsi14"])


def test_live_source_refused_for_unconnected_market():
    r = client.get("/api/bars", params={"symbol": "2222", "source": "binance"})
    assert r.status_code == 409


def test_binance_failure_is_an_error_not_demo(monkeypatch):
    def boom(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(api, "_fetch_binance", boom)
    r = client.get("/api/bars", params={"symbol": "BTCUSDT"})
    assert r.status_code == 502


def test_unknown_symbol_and_interval():
    assert client.get("/api/bars", params={"symbol": "XYZ", "source": "demo"}).status_code == 404
    assert client.get("/api/bars", params={"symbol": "BTCUSDT", "interval": "7m", "source": "demo"}).status_code == 400


def test_portfolio_has_no_fabricated_balances():
    p = client.get("/api/portfolio").json()
    assert p["positions"] == [] and p["equity_sar"] is None
    assert p["allocation"]["split_decided"] is False
    assert p["risk_limits"]["default_per_account"]["live_enabled"] is False


def test_backtest_demo_and_capital_cap():
    r = client.get("/api/backtest", params={"symbol": "ETHUSDT", "source": "demo", "strategy": "sma_cross"})
    assert r.status_code == 200
    b = r.json()
    assert b["demo"] is True and len(b["equity"]) == len(b["benchmark"]) == 500
    assert b["cost_model"]["fee_bps"] == 10.0
    assert any("not evidence" in n for n in b["notes"])
    too_much = client.get("/api/backtest", params={"symbol": "ETHUSDT", "source": "demo", "capital_sar": 5001})
    assert too_much.status_code == 422
    bad = client.get("/api/backtest", params={"symbol": "ETHUSDT", "source": "demo", "fast": 50, "slow": 20})
    assert bad.status_code == 400


def test_cors_only_local_dashboard():
    ok = client.get("/api/health", headers={"Origin": "http://localhost:3000"})
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:3000"
    evil = client.get("/api/health", headers={"Origin": "https://evil.example"})
    assert "access-control-allow-origin" not in evil.headers
