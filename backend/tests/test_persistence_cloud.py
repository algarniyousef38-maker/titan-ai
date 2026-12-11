"""PostgreSQL + Redis persistence, kill-switch fail-closed, SQLite -> PostgreSQL copy.

PostgreSQL/Redis tests run when TITAN_TEST_DATABASE_URL / TITAN_TEST_REDIS_URL are set
(the `pytest-postgres` CI job starts both services); the rest run everywhere.
"""
from __future__ import annotations

import os
import uuid

import pytest

from titan.security.sessions import MemorySessions, RedisSessions
from titan.store.db import open_store as REAL_OPEN_STORE
from titan.store.pg import schema_to_pg

PG = os.environ.get("TITAN_TEST_DATABASE_URL")
REDIS = os.environ.get("TITAN_TEST_REDIS_URL")
need_pg = pytest.mark.skipif(not PG, reason="TITAN_TEST_DATABASE_URL not set")
need_redis = pytest.mark.skipif(not REDIS, reason="TITAN_TEST_REDIS_URL not set")


def test_schema_translation_keeps_append_only_and_types():
    from titan.store.db import SCHEMA
    pg = schema_to_pg(SCHEMA)
    assert "PRAGMA" not in pg and "AUTOINCREMENT" not in pg and "RAISE(ABORT" not in pg
    assert "CREATE OR REPLACE TRIGGER orders_append_only_u BEFORE UPDATE ON orders FOR EACH ROW" in pg
    assert "CREATE OR REPLACE TRIGGER decisions_append_only_d BEFORE DELETE ON decisions FOR EACH ROW" in pg
    assert "equity_curve (rowid BIGSERIAL" in pg and "DOUBLE PRECISION" in pg


@pytest.fixture
def pg_schema():
    import psycopg
    name = "m_" + uuid.uuid4().hex[:12]
    yield name
    with psycopg.connect(PG, autocommit=True) as c:
        c.execute(f"DROP SCHEMA IF EXISTS {name} CASCADE")


@need_pg
def test_pg_store_contract_and_append_only(pg_schema):
    from titan.store.pg import PgStore
    s = PgStore(PG, schema=pg_schema)
    rid = s.exec("INSERT INTO orders(ts,client_order_id,account_id,symbol,side,intent,qty,price,status,simulated,"
                 "risk_approved,reasons,strategy) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 ("2026-12-10T00:00:00+00:00", "c1", "paper-crypto", "BTCUSDT", "buy", "open", "0.01", "100", "filled",
                  1, 1, "[]", "t")).lastrowid
    assert rid == 1
    with pytest.raises(Exception):
        s.exec("UPDATE orders SET status='x'")
    with pytest.raises(Exception):
        s.exec("DELETE FROM orders")
    s.put("kill_switch", {"on": True, "reason": "test"})
    s.exec("INSERT OR IGNORE INTO kv(k,v) VALUES(?,?)", ("kill_switch", '"ignored"'))
    assert s.q("SELECT SUM(status='filled') n FROM orders")[0]["n"] == 1     # boolean SUM works
    s.close()
    s2 = PgStore(PG, schema=pg_schema)                                        # "restart"
    assert s2.get("kill_switch")["on"] is True and s2.one("SELECT COUNT(*) FROM orders") == 1
    s2.close()


@need_pg
def test_open_store_uses_database_url(pg_schema, monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", PG)
    monkeypatch.setenv("TITAN_DB_SCHEMA", pg_schema)
    s = REAL_OPEN_STORE(tmp_path)
    assert s.backend == "postgres"
    s.close()
    monkeypatch.delenv("DATABASE_URL")
    assert REAL_OPEN_STORE(tmp_path).backend == "sqlite"


@need_pg
def test_runtime_on_postgres_survives_restart_with_kill_switch(pg_schema, monkeypatch):
    from titan.company.runtime import CompanyRuntime
    from titan.store import db
    from titan.store.pg import PgStore
    monkeypatch.setattr(db, "open_store", lambda _d: PgStore(PG, schema=pg_schema))
    rt = CompanyRuntime(":memory:")
    assert rt.store.backend == "postgres"
    rt.engage_kill("owner pressed emergency stop")
    rt.workforce.shutdown()
    rt.store.close()
    rt2 = CompanyRuntime(":memory:")                                          # restart: same database
    assert rt2.state.kill_switch and rt2.kill_guard()
    assert rt2.store.one("SELECT COUNT(*) FROM decisions WHERE kind='kill_switch'") == 1
    rt2.workforce.shutdown()
    rt2.store.close()


@need_pg
def test_migrate_sqlite_to_postgres_copy_only(tmp_path, pg_schema):
    from titan.store.db import Store
    from titan.store.migrate import migrate
    from titan.store.pg import PgStore
    src = Store(tmp_path / "titan.db")
    from titan.research.lab import ensure_schema
    ensure_schema(src)
    for i in range(3):
        src.decision("test", f"s{i}", "ok", {"i": i})
    src.exec("INSERT INTO equity_curve(ts,account_id,equity_sar,cash_sar) VALUES(?,?,?,?)", ("t", "a", 2000.0, 2000.0))
    src.put("kill_switch", {"on": True, "reason": "x"})
    src._c.close()                                                            # checkpoint WAL, then snapshot
    before = (tmp_path / "titan.db").read_bytes()
    pg = PgStore(PG, schema=pg_schema)
    counts = migrate(str(tmp_path / "titan.db"), pg)
    assert counts["decisions"] == 3 and counts["equity_curve"] == 1
    assert pg.get("kill_switch")["on"] is True
    pg.decision("after", "", "ok", {})
    assert pg.one("SELECT MAX(id) FROM decisions") == 4                       # sequence advanced past copied ids
    with pytest.raises(SystemExit):
        migrate(str(tmp_path / "titan.db"), pg)                              # never merges two ledgers
    assert (tmp_path / "titan.db").read_bytes() == before                     # source untouched
    pg.close()


@pytest.mark.parametrize("backend", ["memory", "redis"])
def test_session_store(backend):
    if backend == "redis":
        if not REDIS:
            pytest.skip("TITAN_TEST_REDIS_URL not set")
        s = RedisSessions(REDIS)
        s.PREFIX = f"titan-test-{uuid.uuid4().hex[:8]}:"
    else:
        s = MemorySessions()
    sid = s.create(60)
    assert s.valid(sid) and not s.valid("nope") and not s.valid(None)
    s.drop(sid)
    assert not s.valid(sid)
    for _ in range(3):
        s.fail("1.2.3.4", 300)
    assert s.failures("1.2.3.4", 300) == 3 and s.failures("5.6.7.8", 300) == 0


@need_redis
def test_sessions_survive_app_restart_with_redis():
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    store = RedisSessions(REDIS)
    store.PREFIX = f"titan-test-{uuid.uuid4().hex[:8]}:"
    c1 = TestClient(create_app(rt, start_loop=False, session_store=store))
    c1.post("/api/login", json={"token": rt.owner_token})
    cookie = c1.cookies.get("titan_session")
    c2 = TestClient(create_app(rt, start_loop=False, session_store=store))   # new app process, same Redis
    c2.cookies.set("titan_session", cookie)
    assert c2.get("/api/session").json()["authenticated"] is True


class _Down:
    kind = "redis"

    def __getattr__(self, name):
        def boom(*a, **k):
            raise ConnectionError("redis down")
        return boom


def test_login_fails_closed_when_session_store_down():
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    c = TestClient(create_app(rt, start_loop=False, session_store=_Down()))
    assert c.post("/api/login", json={"token": rt.owner_token}).status_code == 503
    assert c.get("/api/overview").status_code == 503
    c.cookies.set("titan_session", "anything")
    assert c.get("/api/session").status_code == 503


def test_kill_guard_fails_closed_when_store_unreadable():
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    assert rt.kill_guard() is False
    real_get = rt.store.get
    rt.store.get = lambda *a, **k: (_ for _ in ()).throw(ConnectionError("db down"))
    assert rt.kill_guard() is True and "fail-closed" in rt.state.kill_reason
    rt.store.get = real_get


def test_kill_switch_engaged_elsewhere_is_honoured_and_release_needs_persist():
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    rt.store.put("kill_switch", {"on": True, "reason": "engaged by another instance"})
    assert rt.kill_guard() is True and rt.state.kill_switch
    real_put = rt.store.put
    rt.store.put = lambda *a, **k: (_ for _ in ()).throw(ConnectionError("db down"))
    with pytest.raises(ConnectionError):
        rt.release_kill(rt.owner_token)
    assert rt.state.kill_switch                                               # still engaged: write failed
    rt.store.put = real_put
    with pytest.raises(PermissionError):
        rt.release_kill("wrong")
    rt.release_kill(rt.owner_token)
    assert not rt.state.kill_switch and rt.store.get("kill_switch")["on"] is False


def test_security_audit_cloud_guard(monkeypatch):
    from titan.company.runtime import CompanyRuntime
    monkeypatch.setenv("TITAN_ALLOWED_HOSTS", "titan.example.com")
    monkeypatch.setenv("TITAN_SECRET_OWNER_TOKEN", "x" * 40)
    rt = CompanyRuntime(":memory:", bind_host="0.0.0.0", cloud=True)
    assert rt.workforce.run("security.audit", use_cache=False).data["findings"] == []
    assert not rt.state.kill_switch
    monkeypatch.setenv("TITAN_ALLOWED_HOSTS", "*")                            # guard broken -> stop trading
    assert rt.workforce.run("security.audit", use_cache=False).data["findings"]
    assert rt.state.kill_switch
    local = CompanyRuntime(":memory:", bind_host="0.0.0.0")                    # non-cloud: loopback rule kept
    local.workforce.run("security.audit", use_cache=False)
    assert local.state.kill_switch


@need_pg
def test_pg_store_reconnects_after_outage(pg_schema):
    import psycopg

    from titan.store.pg import PgStore
    s = PgStore(PG, schema=pg_schema)
    pid = s.one("SELECT pg_backend_pid()")
    with psycopg.connect(PG, autocommit=True) as admin:
        admin.execute("SELECT pg_terminate_backend(%s)", (pid,))
    with pytest.raises(Exception):
        s.get("kill_switch")                                                  # outage: the call fails (fail closed)
    s.put("kill_switch", {"on": True})                                         # next call reconnects
    assert s.get("kill_switch") == {"on": True}
    s.close()


# ---- forwarded-header trust boundary (review comment 7587134089) ------------------------------
def _lockout_client(trusted=None):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(":memory:")
    return rt, TestClient(create_app(rt, start_loop=False, cloud=True, trusted_proxies=trusted))


def test_forged_xff_cannot_evade_lockout_without_trusted_proxies():
    rt, c = _lockout_client()
    for i in range(10):
        r = c.post("/api/login", json={"token": "bad"}, headers={"X-Forwarded-For": f"203.0.113.{i}"})
        assert r.status_code == 401
    r = c.post("/api/login", json={"token": rt.owner_token}, headers={"X-Forwarded-For": "198.51.100.77"})
    assert r.status_code == 429                                              # rotated XFF is ignored


def test_forged_xff_from_untrusted_peer_is_ignored():
    rt, c = _lockout_client(trusted=["10.9.8.7"])                             # the test client is not that proxy
    for i in range(10):
        c.post("/api/login", json={"token": "bad"}, headers={"X-Forwarded-For": f"203.0.113.{i}"})
    assert c.post("/api/login", json={"token": rt.owner_token},
                  headers={"X-Forwarded-For": "198.51.100.77"}).status_code == 429


def test_trusted_proxy_xff_gives_per_client_lockout_and_global_cap():
    rt, c = _lockout_client(trusted=["testclient"])                           # peer = the trusted proxy
    for _ in range(10):
        c.post("/api/login", json={"token": "bad"}, headers={"X-Forwarded-For": "203.0.113.1"})
    assert c.post("/api/login", json={"token": rt.owner_token},
                  headers={"X-Forwarded-For": "203.0.113.1"}).status_code == 429
    assert c.post("/api/login", json={"token": rt.owner_token},
                  headers={"X-Forwarded-For": "203.0.113.2"}).status_code == 200   # other client unaffected
    for i in range(100):                                                      # many IPs: global cap still bites
        c.post("/api/login", json={"token": "bad"}, headers={"X-Forwarded-For": f"198.51.{i // 9}.{i % 9 + 1}"})
    assert c.post("/api/login", json={"token": rt.owner_token},
                  headers={"X-Forwarded-For": "192.0.2.200"}).status_code == 429


def test_trusted_proxies_config_is_validated():
    from titan.__main__ import cloud_preflight, trusted_proxies
    ok = {"TITAN_ALLOWED_HOSTS": "titan.example.com", "TITAN_SECRET_OWNER_TOKEN": "x" * 32}
    assert trusted_proxies({}) == [] and cloud_preflight(ok) is None
    assert trusted_proxies({"TITAN_TRUSTED_PROXIES": "172.30.0.10, 10.0.0.0/16"}) == ["172.30.0.10", "10.0.0.0/16"]
    for bad in ("*", "0.0.0.0/0", "::/0", "1.0.0.0/4", "proxy.example.com"):
        assert cloud_preflight({**ok, "TITAN_TRUSTED_PROXIES": bad}), bad


def test_main_never_lets_uvicorn_trust_forwarded_headers():
    import inspect

    import titan.__main__ as m
    src = inspect.getsource(m.main)
    assert "proxy_headers=False" in src and 'forwarded_allow_ips="*"' not in src


def test_deployment_files_trust_only_caddy():
    import pathlib

    yaml = pytest.importorskip("yaml")
    root = pathlib.Path(__file__).resolve().parents[2]
    comp = yaml.safe_load((root / "docker-compose.yml").read_text())
    caddy_ip = comp["services"]["caddy"]["networks"]["default"]["ipv4_address"]
    app = comp["services"]["app"]
    assert app["environment"]["TITAN_TRUSTED_PROXIES"] == caddy_ip
    assert all(str(p).startswith("${TITAN_PUBLISH:-127.0.0.1:") for p in app["ports"])   # not public by default
    assert "ports" not in comp["services"]["postgres"] and "ports" not in comp["services"]["redis"]
    render = yaml.safe_load((root / "render.yaml").read_text())
    keys = {e["key"] for s in render["services"] for e in s.get("envVars", [])}
    assert "TITAN_TRUSTED_PROXIES" not in keys                                # Render: socket peer only
