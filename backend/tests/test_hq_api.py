"""3D HQ data (/api/hq) and static assets: measured data only, nothing invented, no file leaks."""
from datetime import datetime, timedelta, timezone

import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq
from fastapi.testclient import TestClient

from titan.api import hq as hqdata
from titan.api.server import create_app
from titan.company.departments import DEPARTMENTS
from titan.company.runtime import CompanyRuntime


@pytest.fixture
def client(tmp_path):
    rt = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=1)
    c = TestClient(create_app(rt, start_loop=False))
    c.headers["X-Titan-Token"] = rt.owner_token
    yield rt, c
    rt.workforce.shutdown()


def test_hq_requires_owner_token(client):
    rt, c = client
    assert TestClient(c.app).get("/api/hq").status_code == 401


def test_floors_hold_the_20_canonical_units_exactly_once(client):
    rt, c = client
    d = c.get("/api/hq").json()
    keys = [k for f in d["floors"] for k in f["units"]]
    assert len(d["floors"]) == 4 and all(len(f["units"]) == 5 for f in d["floors"])
    assert sorted(keys) == sorted(x.key for x in DEPARTMENTS) and len(set(keys)) == 20
    assert {k: (u["num"], u["ar"]) for k, u in d["units"].items()} == {x.key: (x.num, x.ar) for x in DEPARTMENTS}
    assert d["mode"] == "PAPER"


def test_no_figures_before_any_recorded_activity(client):
    rt, c = client
    d = c.get("/api/hq").json()
    assert all(u["recent_agents"] == [] for u in d["units"].values())
    assert d["review"] is None                    # no board decision recorded -> empty hall


def _settle(rt, timeout=30.0, quiet=0.6):
    """Wait until the fire-and-forget agent tasks of a cycle have all finished (slow Windows CI):
    nothing running and task_log unchanged for `quiet` seconds, so the snapshot and task_log agree."""
    import time
    end, last, since = time.monotonic() + timeout, None, time.monotonic()
    while time.monotonic() < end:
        n = rt.store.one("SELECT COUNT(*) FROM task_log")
        if rt.workforce.active_now() or n != last:
            last, since = n, time.monotonic()
        elif time.monotonic() - since >= quiet:
            return
        time.sleep(0.05)
    raise AssertionError("background agent tasks did not settle")


def test_figures_come_only_from_task_log_within_the_window(client):
    rt, c = client
    rt.cycle()
    _settle(rt)
    d = c.get("/api/hq").json()
    since = (datetime.now(timezone.utc) - timedelta(minutes=hqdata.RECENT_MIN)).isoformat(timespec="seconds")
    logged = {r["agent_code"]: r["dept"] for r in rt.store.q("SELECT agent_code, dept FROM task_log WHERE ts >= ?", (since,))}
    shown = {a["code"]: k for k, u in d["units"].items() for a in u["recent_agents"]}
    assert shown, "a cycle logs tasks"
    bad = {c: (k, logged.get(c)) for c, k in shown.items() if logged.get(c) != k}
    assert not bad, bad
    assert all(len(u["recent_agents"]) <= 4 for u in d["units"].values())
    # old activity falls out of the window: only agents the pool reports as running right now may remain
    rt.store.exec("UPDATE task_log SET ts = '2000-01-01T00:00:00+00:00'")
    d2 = c.get("/api/hq").json()
    assert all(u["recent_agents"] == [] for u in d2["units"].values())


def test_market_states_distinguish_open_closed_outage_and_not_configured(client):
    rt, c = client
    m = c.get("/api/hq").json()["markets"]
    assert m["us_options"]["state"] == "not_configured"
    # Saudi has a delayed research feed now: never "not_configured", and an outage if the feed errors
    assert m["saudi_equities"]["state"] in ("open", "closed", "data_outage")
    rt.saudi = type("Down", (), {"last_error": "HTTP 403"})()
    assert hqdata.markets(rt)["saudi_equities"]["state"] == "data_outage"
    assert m["us_equities"]["state"] in ("open", "closed")
    assert m["us_equities"]["calendar"] == "titan.market.calendar"
    # a feed error is a data outage, never "open"
    rt.binance.last_error = "HTTP 451"
    try:
        assert hqdata.markets(rt)["crypto_spot"]["state"] == "data_outage"
    finally:
        rt.binance.last_error = None
    # a stale feed is an outage too
    rt.binance.last_ok = datetime.now(timezone.utc) - timedelta(hours=1)
    assert hqdata.markets(rt)["crypto_spot"]["feed"] == "stale"


def test_us_session_follows_the_official_calendar(client):
    rt, c = client
    # Saturday: closed regardless of anything else
    sat = datetime(2026, 12, 12, 16, 0, tzinfo=timezone.utc)
    assert hqdata.markets(rt, sat)["us_equities"]["session"] in ("closed", "calendar_incomplete")
    # Christmas Day 2026 (Friday) is a US market holiday
    xmas = datetime(2026, 12, 25, 16, 0, tzinfo=timezone.utc)
    assert hqdata.markets(rt, xmas)["us_equities"]["session"] != "open"


def test_review_hall_reflects_the_recorded_decision(client):
    rt, c = client
    verdict = {"approved": False, "yes": 4, "no": 1, "vetoes": ["statistics"],
               "slots": {"A": {"lens": "statistics", "approve": False, "notes": ["only 3 out-of-sample trades (<5)"]},
                         "B": {"lens": "risk", "approve": True, "notes": ["no objections"]},
                         "C": {"lens": "costs", "approve": True, "notes": ["no objections"]},
                         "D": {"lens": "regime", "approve": True, "notes": ["no objections"]},
                         "E": {"lens": "data_quality", "approve": True, "notes": ["no objections"]}},
               "revealed_reviewers": {"risk": "RSK-000002"}}
    rt.store.decision("review_board", "BTCUSDT", "rejected", {"proposal": {"symbol": "BTCUSDT", "entry": 1.0}, "verdict": verdict})
    r = c.get("/api/hq").json()["review"]
    assert r["subject"] == "BTCUSDT" and r["approved"] is False and r["vetoes"] == ["statistics"]
    assert [s["slot"] for s in r["seats"]] == list("ABCDE")
    assert r["seats"][0]["approve"] is False and r["seats"][0]["veto_lens"] is True
    assert r["request_more_evidence"] is None      # not part of the board's schema: never invented


def test_static_assets_are_served_safely(client):
    rt, c = client
    r = c.get("/static/hq3d/hq3d.js")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert "max-age" in r.headers["cache-control"]
    assert c.get("/static/hq3d/models/anims_m.glb").headers["content-type"] == "model/gltf-binary"
    for bad in ("/static/../index.html", "/static/%2e%2e/index.html", "/static/hq3d/../../index.html",
                "/static/../../backend/titan/config.py", "/static/nope.js", "/static/hq3d/"):
        assert c.get(bad).status_code == 404, bad
    # API responses stay uncached; the page CSP allows blob: only for images/fetch (GLB textures)
    assert c.get("/api/hq").headers["cache-control"] == "no-store"
    csp = c.get("/").headers["content-security-policy"]
    assert "img-src 'self' data: blob:" in csp and "connect-src 'self' blob:" in csp and "script-src 'self' 'unsafe-inline'" in csp


def test_model_licenses_are_shipped():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2] / "dashboard" / "static"
    assert "MIT License" in (root / "hq3d" / "models" / "ROCKETBOX_LICENSE.md").read_text()
    assert "MIT License" in (root / "vendor" / "three" / "LICENSE.txt").read_text()
