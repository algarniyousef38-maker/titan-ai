"""Local /titan runner: lease, phases, resume after crash, gates, status, watchdog.

Git is real (a bare 'origin' in tmp_path); GitHub, Claude and pytest are fakes."""
import json
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest

from titan.ops import commands as C
from titan.ops import runner as R
from test_ops_commands import BOT, OWNER, FakeGH

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(R, "HEARTBEAT_S", 3600)


class GH(FakeGH):
    repo = "o/r"

    def __init__(self):
        super().__init__()
        self.prs = []
        self.add_issue(9, "coordination")

    def call(self, method, path, body=None):
        p = path.split("?")[0]
        if p == "branches":
            return [{"name": "feat/titan-capital-company"}, {"name": "main"}]
        if p == "pulls":
            if method == "GET":
                head = path.split("head=")[1].split(":")[1]
                return [x for x in self.prs if x["head"] == head]
            pr = {"html_url": f"https://github.com/o/r/pull/{100 + len(self.prs)}", "head": body["head"],
                  "base": body["base"], "draft": body["draft"], "body": body["body"]}
            self.prs.append(pr)
            return pr
        return super().call(method, path, body)

    def pages(self, path, limit=10):
        return self.call("GET", path)


def git(*a, cwd):
    subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True,
                   env={**__import__("os").environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                        "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})


@pytest.fixture
def repo(tmp_path):
    origin = tmp_path / "origin.git"
    git("init", "--bare", "-q", str(origin), cwd=tmp_path)
    seed = tmp_path / "seed"
    git("init", "-q", "-b", "feat/titan-capital-company", str(seed), cwd=tmp_path)
    (seed / "backend").mkdir()
    (seed / "backend" / "x.py").write_text("x = 1\n")
    git("add", ".", cwd=seed)
    git("commit", "-qm", "seed", cwd=seed)
    git("remote", "add", "origin", str(origin), cwd=seed)
    git("push", "-q", "origin", "HEAD", cwd=seed)
    clone = tmp_path / "clone"
    git("clone", "-q", str(origin), str(clone), cwd=tmp_path)
    return clone, origin


def make(gh, repo, tmp_path, edit=("backend/x.py", "x = 2\n"), tests=(True, "5 passed in 0.1s"), name="pc-test"):
    r = R.Runner(gh, repo[0], home=tmp_path / "home", claude="claude", name=name, grace=timedelta(0))

    def fake_claude(job):
        if edit:
            f = Path(job.worktree) / edit[0]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(edit[1])
            git("add", "-A", cwd=job.worktree)
            git("commit", "-qm", "task", cwd=job.worktree)
    r.do_claude = fake_claude
    r.run_tests = lambda job: tests
    r._claude_seen = (float("inf"), True)                 # "logged in"
    return r


def queued(gh, text="/titan fix the overview bug P1"):
    gh.add_issue(30, text)
    gh.as_user = BOT
    C.scan(gh)
    return C.find_acks(gh, 30)["issue#30"]


def test_full_job_pushes_branch_opens_draft_pr_and_marks_done(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path)
    r.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "done" and st.pr.endswith("/pull/100") and "5 passed" in st.tests
    assert gh.prs[0]["draft"] is True and gh.prs[0]["base"] == "feat/titan-capital-company"
    assert "titan local runner" in gh.prs[0]["body"]
    heads = subprocess.run(["git", "ls-remote", "--heads", str(repo[1])], capture_output=True, text=True).stdout
    assert gh.prs[0]["head"] in heads
    assert r.load_job() is None and not Path(r.status["events"][-1].get("key", "x")).is_absolute()
    status = json.loads((tmp_path / "home" / "status.json").read_text(encoding="utf-8"))
    assert status["queue"]["commands"][0]["key"] == "issue#30" and status["mode"] == "local"
    audit = (tmp_path / "home" / "audit.jsonl").read_text(encoding="utf-8")
    assert "claimed" in audit and "finished: done" in audit
    # one status comment on the coordination issue, edited in place
    marks = [c for c in gh.comments.values() if c["issue"] == 9 and R.STATUS_MARK in c["body"]]
    assert len(marks) == 1
    r.report(force=True)
    assert len([c for c in gh.comments.values() if c["issue"] == 9 and R.STATUS_MARK in c["body"]]) == 1


def test_grace_leaves_fresh_queued_command_to_actions(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path)
    r.grace = timedelta(minutes=10)
    r.tick()
    assert C.find_acks(gh, 30)["issue#30"][1].status == "queued"


def test_protected_path_blocks_without_push(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path, edit=("backend/titan/risk/engine.py", "BAD = 1\n"))
    r.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "blocked" and "محمية" in st.note and not gh.prs


def test_failing_tests_give_blocked_draft_pr(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path, tests=(False, "1 failed, 4 passed"))
    r.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "blocked" and st.pr and "1 failed" in st.tests


def test_no_changes_is_failed(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path, edit=None)
    r.tick()
    assert C.find_acks(gh, 30)["issue#30"][1].status == "failed"


def test_risk_kind_is_never_executed(repo, tmp_path):
    gh = GH()
    queued(gh, "/titan review drawdown exposure numbers")
    r = make(gh, repo, tmp_path)
    r.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.kind == "risk" and st.status == "blocked" and not gh.prs


def test_resume_after_crash_continues_same_lease(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path)

    def crash(job):
        raise KeyboardInterrupt("power cut")
    r.do_claude = crash
    with pytest.raises(KeyboardInterrupt):
        r.tick()
    job = r.load_job()
    assert job and job.phase == "worktree"
    attempt = C.find_acks(gh, 30)["issue#30"][1].attempt
    r2 = make(gh, repo, tmp_path)                       # "after reboot"
    r2.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "done" and st.attempt == attempt  # resumed, not re-claimed


def test_lost_lease_drops_local_job(repo, tmp_path):
    gh = GH()
    cid, _, _ = queued(gh)
    r = make(gh, repo, tmp_path)
    r.do_claude = lambda job: (_ for _ in ()).throw(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        r.tick()
    C.finish(gh, cid, "blocked", note="owner stopped it")
    r2 = make(gh, repo, tmp_path)
    r2.tick()
    assert r2.load_job() is None and C.find_acks(gh, 30)["issue#30"][1].status == "blocked" and not gh.prs


def test_phase_retries_then_failed(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path)
    r.do_claude = lambda job: (_ for _ in ()).throw(RuntimeError("boom"))
    for _ in range(R.MAX_PHASE_RETRIES):
        r.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "failed" and "boom" in st.note and r.load_job() is None


def test_observe_and_pause_modes_do_not_claim(repo, tmp_path):
    gh = GH()
    queued(gh)
    r = make(gh, repo, tmp_path)
    r._claude_seen = (float("inf"), False)                # CLI present but not logged in
    assert r.mode == "observe"
    r.tick()
    assert C.find_acks(gh, 30)["issue#30"][1].status == "queued"
    r.claude = None
    assert r.mode == "observe"
    r.tick()
    assert C.find_acks(gh, 30)["issue#30"][1].status == "queued"
    r.claude = "claude"
    r._claude_seen = (float("inf"), True)
    (tmp_path / "home" / "pause").write_text("x")
    assert r.mode == "paused"
    r.tick()
    assert C.find_acks(gh, 30)["issue#30"][1].status == "queued"


def test_heartbeat_refreshes_lease_note_only_while_ours(repo, tmp_path):
    gh = GH()
    cid, _, _ = queued(gh)
    r = make(gh, repo, tmp_path)
    res = C.claim(gh, r.name, key="issue#30")
    job = R.Job(comment_id=cid, key="issue#30", issue=30, lease=res["state"]["runner"], base="b", branch="titan/x",
                worktree=str(tmp_path / "w"), taskdir=str(tmp_path), started_at=C.iso(C.now_utc()))
    import threading
    r.heartbeat(job, threading.Event())
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "in-progress" and "pc-test" in st.note
    C.finish(gh, cid, "done", note="finished elsewhere")
    r.heartbeat(job, threading.Event())
    assert C.find_acks(gh, 30)["issue#30"][1].status == "done"


def test_claude_env_strips_github_tokens(monkeypatch, tmp_path, repo):
    monkeypatch.setenv("GITHUB_TOKEN", "should-not-leak")
    monkeypatch.setenv("GH_TOKEN", "should-not-leak")
    r = make(GH(), repo, tmp_path)
    env = r.claude_env()
    assert "GITHUB_TOKEN" not in env and "GH_TOKEN" not in env and env["GIT_AUTHOR_NAME"] == "titan-runner"
    p = r.prompt(R.Job(1, "k", 1, "l", "b", "titan/k", "w", str(tmp_path)))
    assert "only instruction source" in p and "task.md" in p


def test_single_instance_lock(tmp_path):
    with R.SingleInstance(tmp_path / "l.lock"):
        with pytest.raises(RuntimeError):
            with R.SingleInstance(tmp_path / "l.lock"):
                pass


def test_health_and_watchdog(tmp_path, monkeypatch):
    home = tmp_path / "h"
    assert R.health(home)["configured"] is False
    home.mkdir()
    old = C.iso(C.now_utc() - timedelta(hours=1))
    (home / "status.json").write_text(json.dumps({"pid": 4242, "alive_at": old}), encoding="utf-8")
    killed = []
    monkeypatch.setattr(R, "pid_alive", lambda pid: True)
    monkeypatch.setattr(R.subprocess, "run", lambda args, **k: killed.append(args))
    monkeypatch.setattr(R.os, "kill", lambda pid, sig: killed.append(pid), raising=False)
    res = R.watchdog(home)
    assert res["action"] == "killed-hung" and killed
    h = R.health(home)
    assert h["configured"] is True and h["healthy"] is False


def test_cli_pause_resume_stop(tmp_path):
    home = tmp_path / "h"
    assert R.main(["pause", "--home", str(home)]) == 0 and (home / "pause").exists()
    assert R.main(["stop", "--home", str(home)]) == 0 and (home / "stop").exists()
    assert R.main(["resume", "--home", str(home)]) == 0 and not (home / "pause").exists()


def test_api_runner_panel_needs_token_and_reports_real_status(tmp_path, monkeypatch, repo):
    from fakes import DictSecrets, FakeBinance, FakeStooq
    from fastapi.testclient import TestClient

    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    monkeypatch.setenv("TITAN_RUNNER_HOME", str(tmp_path / "rh"))
    rt = CompanyRuntime(tmp_path / "rt", binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    try:
        c = TestClient(create_app(rt, start_loop=False))
        assert c.get("/api/runner").status_code == 401
        h = {"X-Titan-Token": rt.owner_token}
        assert c.get("/api/runner", headers=h).json()["configured"] is False      # not invented
        gh = GH()
        queued(gh)
        r = R.Runner(gh, repo[0], home=tmp_path / "rh", claude=None, name="pc-api")
        r.tick()
        j = c.get("/api/runner", headers=h).json()
        assert j["configured"] and j["runner"] == "pc-api" and j["mode"] == "observe"
        assert j["queue"]["commands"][0]["key"] == "issue#30" and j["healthy"] is True
    finally:
        rt.workforce.shutdown()


def test_ack_headline_and_ledger_and_progress(repo, tmp_path):
    import sqlite3
    gh = GH()
    cid, _, body = queued(gh)
    assert "**تم استلام الأمر من GitHub** — رقم الأمر: `issue#30`" in body and "قيد المعالجة" in body
    r = make(gh, repo, tmp_path)
    r.tick()
    done = gh.comments[cid]["body"]
    assert done.startswith("**تم تنفيذ الأمر والتحقق منه**")
    con = sqlite3.connect(tmp_path / "home" / "commands.db")
    r.tick()
    assert con.execute("SELECT status FROM command WHERE key='issue#30'").fetchone()[0] == "done"
    assert {s for (s,) in con.execute("SELECT status FROM transition WHERE key='issue#30'")} >= {"queued", "done"}
    job = R.Job(1, "k", 1, "l", "b", "titan/k", "w", str(tmp_path), phase="worktree")
    note = r.progress_note(job, 7)
    assert "25%" in note and "الآن: Claude" in note and "الاختبارات" in note and "العوائق" in note


def test_observer_reports_progress_for_actions_runs_only_while_running(repo, tmp_path):
    gh = GH()
    cid, _, _ = queued(gh)
    C.claim(gh, "github-action run 777", key="issue#30")
    state = {"status": "in_progress"}
    steps = [{"name": n, "status": s} for n, s in [("checkout", "completed"), ("claim", "completed"),
                                                   ("claude", "in_progress"), ("verify", "queued"),
                                                   ("publish", "queued"), ("finish", "queued")]]
    base_call = gh.call

    def call(method, path, body=None):
        if path == "actions/runs/777":
            return {"status": state["status"], "html_url": "https://github.com/o/r/actions/runs/777",
                    "run_started_at": C.iso(C.now_utc())}
        if path == "actions/runs/777/jobs":
            return {"jobs": [{"status": "in_progress", "steps": steps}]}
        return base_call(method, path, body)
    gh.call = call
    r = make(gh, repo, tmp_path)
    r.tick()
    st = C.find_acks(gh, 30)["issue#30"][1]
    assert st.status == "in-progress" and "actions/runs/777" in st.note and "الآن: claude" in st.note and "33%" in st.note
    assert r.status["observing"] == ["issue#30"] and not gh.prs          # not executed locally
    note = st.note
    r.status["observed"] = {}
    state["status"] = "completed"                                         # dead/finished run: no refresh
    r.tick()
    assert C.find_acks(gh, 30)["issue#30"][1].note == note
