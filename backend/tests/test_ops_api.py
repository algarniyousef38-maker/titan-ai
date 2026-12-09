"""/commands panel API: honest when unconfigured, never leaks the token."""
import pytest

from titan.ops import commands as C
from test_ops_commands import FakeGH


@pytest.fixture
def rt(tmp_path):
    from fakes import DictSecrets, FakeBinance, FakeStooq
    from titan.company.runtime import CompanyRuntime
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    yield r
    r.workforce.shutdown()


def test_api_commands_panel_honest_when_unconfigured(rt, monkeypatch):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    monkeypatch.delenv("TITAN_GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(rt, "secrets_has", lambda name: False)
    c = TestClient(create_app(rt, start_loop=False))
    assert c.get("/api/commands").status_code == 401
    d = c.get("/api/commands", headers={"X-Titan-Token": rt.owner_token}).json()
    assert d["configured"] is False and "commands" not in d
    assert c.get("/commands").status_code == 200


def test_api_commands_panel_reads_github_and_hides_token(rt, monkeypatch):
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    gh = FakeGH()
    gh.add_issue(7, "/titan add panel P1", title="panel")
    C.scan(gh)
    monkeypatch.setenv("TITAN_GITHUB_TOKEN", "ghp_SECRET123")
    monkeypatch.setattr(C, "GitHub", lambda token=None, **k: gh)
    c = TestClient(create_app(rt, start_loop=False))
    d = c.get("/api/commands?refresh=true", headers={"X-Titan-Token": rt.owner_token}).json()
    assert d["ok"] and d["counts"]["queued"] == 1 and d["commands"][0]["title"] == "panel"

    def boom(*a, **k):
        raise RuntimeError("401 bad ghp_SECRET123")
    monkeypatch.setattr(C, "snapshot", boom)
    d = c.get("/api/commands?refresh=true", headers={"X-Titan-Token": rt.owner_token}).json()
    assert d["ok"] is False and "ghp_SECRET123" not in str(d) and d["last_ok"]
