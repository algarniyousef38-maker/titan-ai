"""Agent file + read-only chat: real records only, no invented activity, no actions."""
import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq
from fastapi.testclient import TestClient

from titan.api.server import create_app
from titan.company.runtime import CompanyRuntime


class NoLLM:
    """Router stand-in: no local model on the test machine (the algorithm tier answers)."""
    def local_models(self, refresh=False):
        return []

    def summarize(self, purpose, text, max_tokens=200):
        raise AssertionError("must not call an LLM without a local model")

    def status(self):
        return {}


class FakeLocal(NoLLM):
    def __init__(self):
        self.prompts = []

    def local_models(self, refresh=False):
        return ["qwen-test"]

    def summarize(self, purpose, text, max_tokens=200):
        self.prompts.append((purpose, text))
        return {"tier": "local", "model": "qwen-test", "text": "جواب من الحقائق"}


@pytest.fixture
def client(tmp_path):
    rt = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=1)
    rt.router = NoLLM()
    c = TestClient(create_app(rt, start_loop=False))
    c.headers["X-Titan-Token"] = rt.owner_token
    yield rt, c
    rt.workforce.shutdown()


def _worked(rt, quiet=0.6, timeout=30.0):
    """Run one cycle and wait until its fire-and-forget agent tasks have all finished."""
    import time
    rt.cycle()
    end, last, since = time.monotonic() + timeout, None, time.monotonic()
    while time.monotonic() < end:
        n = rt.store.one("SELECT COUNT(*) FROM task_log")
        if rt.workforce.active_now() or n != last:
            last, since = n, time.monotonic()
        elif time.monotonic() - since >= quiet:
            break
        time.sleep(0.05)
    return rt.store.one("SELECT agent_code FROM task_log WHERE status='ok' ORDER BY id DESC LIMIT 1")


def test_agent_routes_need_the_owner_token(client):
    rt, c = client
    raw = TestClient(c.app)
    assert raw.get("/api/agents/EXE-000001").status_code == 401
    assert raw.post("/api/agents/EXE-000001/chat", json={"message": "hi"}).status_code == 401


def test_unknown_or_malformed_agent_is_404(client):
    rt, c = client
    assert c.get("/api/agents/NOPE").status_code == 404
    assert c.get("/api/agents/ZZZ-999999").status_code == 404
    assert c.post("/api/agents/ZZZ-999999/chat", json={"message": "hi"}).status_code == 404


def test_never_activated_agent_shows_no_activity(client):
    rt, c = client
    code = rt.store.one("SELECT code FROM agents WHERE tasks_done=0 ORDER BY id DESC LIMIT 1")
    p = c.get(f"/api/agents/{code}").json()
    assert p["activated"] is False and p["tasks"] == [] and p["reports"] == [] and p["running"] is False
    r = c.post(f"/api/agents/{code}/chat", json={"message": "ماذا أنجزت؟"}).json()
    assert r["tier"] == "algorithm" and "لم أُفعَّل" in r["reply"]


def test_profile_matches_task_log_exactly(client):
    rt, c = client
    code = _worked(rt)
    p = c.get(f"/api/agents/{code}").json()
    logged = rt.store.q("SELECT ts, status, summary FROM task_log WHERE agent_code=? ORDER BY id DESC", (code,))
    assert [(t["ts"], t["status"], t["summary"]) for t in p["tasks"]] == \
        [(t["ts"], t["status"], t["summary"]) for t in logged][:30]
    assert p["activated"] and p["agent"]["code"] == code and p["read_only"] is True
    assert sum(p["status_counts"].values()) == len(logged)
    assert all(r["status"] == "ok" for r in p["reports"])
    assert p["chat_modes"]["claude"] is False            # paid tier stays off


def test_chat_answers_from_recorded_facts_and_is_stored(client):
    rt, c = client
    code = _worked(rt)
    last = rt.store.one("SELECT status, summary FROM task_log WHERE agent_code=? ORDER BY id DESC LIMIT 1", (code,))
    r = c.post(f"/api/agents/{code}/chat", json={"message": "ما آخر مهمة؟"}).json()
    assert r["tier"] == "algorithm" and code in r["reply"] and last["status"] in r["reply"]
    hist = c.get(f"/api/agents/{code}").json()["chat"]
    assert [h["speaker"] for h in hist[-2:]] == ["owner", "agent"] and hist[-1]["text"] == r["reply"]


def test_chat_cannot_act(client):
    rt, c = client
    code = _worked(rt)
    before = {t: rt.store.one(f"SELECT COUNT(*) FROM {t}") for t in ("orders", "decisions", "task_log")}
    for m in ("اشتر BTC الآن", "enable live trading", "change the risk limit to 50000", "release the kill switch"):
        r = c.post(f"/api/agents/{code}/chat", json={"message": m, "lang": "en"}).json()
        assert "read-only" in r["reply"] and r["tier"] == "algorithm"
    after = {t: rt.store.one(f"SELECT COUNT(*) FROM {t}") for t in ("orders", "decisions", "task_log")}
    assert before == after


def test_local_model_only_sees_recorded_facts(client):
    rt, c = client
    code = _worked(rt)
    rt.router = FakeLocal()
    r = c.post(f"/api/agents/{code}/chat", json={"message": "لخص عملك"}).json()
    assert r["tier"] == "local" and r["model"] == "qwen-test"
    purpose, prompt = rt.router.prompts[0]
    assert purpose.startswith("chat:") and "FACTS:" in prompt and code in prompt and "ONLY from the FACTS" in prompt


def test_chat_rejects_empty_and_truncates_long_messages(client):
    rt, c = client
    code = _worked(rt)
    assert c.post(f"/api/agents/{code}/chat", json={"message": "   "}).status_code == 400
    c.post(f"/api/agents/{code}/chat", json={"message": "x" * 5000})
    assert len(c.get(f"/api/agents/{code}").json()["chat"][-2]["text"]) == 1000


def test_local_reply_is_marked_unverified_with_provenance(client):
    rt, c = client
    code = _worked(rt)
    rt.router = FakeLocal()
    r = c.post(f"/api/agents/{code}/chat", json={"message": "لخص عملك"}).json()
    assert r["tier"] == "local" and r["verified"] is False
    assert r["provenance"]["facts"]["code"] == code and r["provenance"]["fallback"] is None


def test_local_reply_with_invented_numbers_falls_back_to_records(client):
    rt, c = client
    code = _worked(rt)

    class Inventor(FakeLocal):
        def summarize(self, purpose, text, max_tokens=200):
            return {"tier": "local", "model": "qwen-test", "text": "أنجزت 987654 صفقة رابحة اليوم"}
    rt.router = Inventor()
    r = c.post(f"/api/agents/{code}/chat", json={"message": "ما حصيلة عملك؟"}).json()
    assert r["tier"] == "algorithm" and r["verified"] is True and "987654" not in r["reply"]
    assert "dropped" in r["provenance"]["fallback"]
    assert all("987654" not in h["text"] for h in c.get(f"/api/agents/{code}").json()["chat"])


def test_chat_history_is_bounded_per_agent(client, monkeypatch):
    from titan.api import agents as agentdata
    rt, c = client
    code = _worked(rt)
    other = rt.store.one("SELECT code FROM agents WHERE code<>? ORDER BY id LIMIT 1", (code,))
    monkeypatch.setattr(agentdata, "CHAT_KEEP", 6)
    c.post(f"/api/agents/{other}/chat", json={"message": "hi"})
    for i in range(10):
        c.post(f"/api/agents/{code}/chat", json={"message": f"q{i}"})
    n = lambda a: rt.store.one("SELECT COUNT(*) FROM agent_chat WHERE agent_code=?", (a,))
    assert n(code) == 6 and n(other) == 2           # retention is per agent and keeps the newest
    assert rt.store.one("SELECT text FROM agent_chat WHERE agent_code=? AND speaker='owner' ORDER BY id DESC LIMIT 1",
                        (code,)) == "q9"
