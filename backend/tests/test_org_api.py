"""Canonical org API: exact coverage of the registry, no invented hierarchy or activity."""
import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq
from fastapi.testclient import TestClient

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


def test_org_matches_canonical_registry_exactly(client):
    rt, c = client
    o = c.get("/api/org").json()
    assert [(u["id"], u["num"], u["ar"], u["en"], u["manager_en"]) for u in o["units"]] == \
           [(d.key, d.num, d.ar, d.en, d.manager_en) for d in DEPARTMENTS]
    assert all(u["parent"] is None for u in o["units"]) and o["reporting_lines"] is None
    assert o["total_registered"] == 100_000
    assert "Claude" not in str(o["owner"]) and all("Claude" not in u["manager_en"] for u in o["units"])


def test_activity_states_are_measured_not_invented(client):
    rt, c = client
    o = c.get("/api/org").json()
    assert {u["state"] for u in o["units"]} == {"never_activated"}       # nothing has run yet
    rt.cycle()
    o = c.get("/api/org").json()
    for u in o["units"]:                       # "running" only when the pool reports active agents of that unit
        assert (u["state"] == "running") == (u["active_now"] > 0)
        assert u["state"] != "never_activated" or u["activated"] == 0


def test_unit_detail_and_unknown_unit(client):
    rt, c = client
    rt.cycle()
    d = c.get("/api/departments/crypto/agents").json()
    assert d["functions"] == ["crypto.monitor"] and d["queued"] is None and isinstance(d["models_verified"], list)
    assert c.get("/api/departments/not_a_unit/agents").status_code == 404
    assert TestClient(c.app).get("/api/org").status_code == 401          # auth required
