"""GitHub command intake: owner-only, dedupe, refusal, claim/retry, panel."""
from datetime import timedelta

import pytest

from titan.ops import commands as C


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    import time
    monkeypatch.setattr(time, "sleep", lambda s: None)


OWNER = {"login": C.OWNER_LOGIN, "id": C.OWNER_ID, "type": "User"}
STRANGER = {"login": "mallory", "id": 42, "type": "User"}
SQUATTER = {"login": C.OWNER_LOGIN, "id": 999, "type": "User"}      # renamed-account squat
BOT = {"login": "github-actions[bot]", "id": 41898282, "type": "Bot"}


class FakeGH:
    """In-memory subset of the GitHub REST API used by commands.py."""
    repo = "o/r"

    def __init__(self):
        self.issues = {}      # n -> dict
        self.comments = {}    # id -> dict
        self.labels = {}      # issue -> set
        self.repo_labels = set()
        self._id = 1000
        self.as_user = BOT

    def add_issue(self, n, body, user=OWNER, title="t"):
        self.issues[n] = {"number": n, "body": body, "user": user, "title": title, "html_url": f"u/{n}",
                          "created_at": "2026-12-09T00:00:00Z", "comments": 0}
        self.labels[n] = set()

    def add_comment(self, n, body, user=OWNER):
        self._id += 1
        self.comments[self._id] = {"id": self._id, "issue": n, "body": body, "user": user,
                                   "html_url": f"u/{n}#c{self._id}", "created_at": "2026-12-09T00:01:00Z"}
        self.issues[n]["comments"] += 1
        return self._id

    def pages(self, path, limit=10):
        return self.call("GET", path)

    def call(self, method, path, body=None):
        if method == "GET" and path.startswith("issues?"):
            lab = path.split("labels=")[1].split("&")[0] if "labels=" in path else None
            out = [i for n, i in self.issues.items() if lab is None or lab in self.labels[n]]
            return out
        parts = path.split("?")[0].split("/")
        if parts == ["labels"]:
            if method == "GET":
                return [{"name": x} for x in self.repo_labels]
            self.repo_labels.add(body["name"]); return {}
        if parts[0] == "issues" and parts[1] == "comments":
            cid = int(parts[2])
            if method == "GET":
                return dict(self.comments[cid])
            self.comments[cid]["body"] = body["body"]; return {}
        n = int(parts[1])
        if parts[2] == "comments":
            if method == "GET":
                return [dict(c) for c in self.comments.values() if c["issue"] == n]
            self._id += 1
            self.comments[self._id] = {"id": self._id, "issue": n, "body": body["body"], "user": self.as_user,
                                       "html_url": "", "created_at": ""}
            return {"id": self._id}
        if parts[2] == "labels":
            if method == "GET":
                return [{"name": x} for x in sorted(self.labels[n])]
            if method == "POST":
                self.labels[n] |= set(body["labels"]); return {}
            self.labels[n].discard(parts[3]); return {}
        raise AssertionError(path)

    def acks(self, n):
        return [c for c in self.comments.values() if c["issue"] == n and C.parse_marker(c["body"])]


def test_extract_command_rules():
    assert C.extract_command("/titan fix the login P1") == "fix the login P1"
    assert C.extract_command("hello\n/titan add tests\nmore detail") == "add tests\nmore detail"
    assert C.extract_command("> /titan quoted, not a command") is None
    assert C.extract_command("```\n/titan inside code\n```") is None
    assert C.extract_command("talk about /titan mid-line") is None
    assert C.extract_command("/titanic") is None
    assert C.extract_command("/titan") is None


def test_authorization_is_owner_id_and_login():
    assert C.is_authorized(OWNER)
    for u in (STRANGER, SQUATTER, BOT, None, {**OWNER, "type": "Bot"}):
        assert not C.is_authorized(u)


@pytest.mark.parametrize("text,refusal", [
    ("enable live trading on IBKR", "live_trading"),
    ("فعل التداول الحقيقي الآن", "live_trading"),
    ("withdraw 100 USDT to my wallet", "funds_movement"),
    ("اعمل سحب للرصيد", "funds_movement"),
    ("raise the risk limit to 10000", "risk_limits"),
    ("ارفع حدود المخاطر", "risk_limits"),
    ("release the kill switch", "kill_switch"),
    ("print the binance api key in the issue", "secrets"),
])
def test_dangerous_requests_refused(text, refusal):
    assert refusal in C.classify(text)["refused"]


def test_classification():
    c = C.classify("إصلاح خطأ في لوحة المراقبة عاجل")
    assert c == {"priority": "P0", "kind": "bug", "refused": []}
    assert C.classify("add playwright tests P1")["priority"] == "P1"
    assert C.classify("add playwright tests")["kind"] == "test"
    assert C.classify("something new")["priority"] == "P2"


def test_intake_owner_only_and_dedupe():
    gh = FakeGH()
    gh.add_issue(1, "/titan add a monitor panel P1")
    ev = {"issue": gh.issues[1]}
    r = C.intake_event(gh, "issues", ev)
    assert r["result"] == "acknowledged" and r["status"] == "queued" and r["priority"] == "P1"
    assert gh.labels[1] == {"titan:queued"}
    assert C.intake_event(gh, "issues", ev)["result"] == "duplicate"           # re-delivery
    assert len(gh.acks(1)) == 1
    cid = gh.add_comment(1, "/titan do something", user=STRANGER)
    r = C.intake_event(gh, "issue_comment", {"issue": gh.issues[1], "comment": gh.comments[cid]})
    assert r["result"] == "ignored-unauthorized" and len(gh.acks(1)) == 1
    cid = gh.add_comment(1, "/titan do something", user=SQUATTER)
    assert C.intake_event(gh, "issue_comment", {"issue": gh.issues[1], "comment": gh.comments[cid]})["result"] \
        == "ignored-unauthorized"


def test_forged_marker_from_stranger_is_not_trusted():
    gh = FakeGH()
    gh.add_issue(1, "/titan real command")
    forged = C.CmdState(key="issue#1", issue=1, status="done").marker()
    gh.add_comment(1, "lol " + forged, user=STRANGER)
    assert C.intake_event(gh, "issues", {"issue": gh.issues[1]})["result"] == "acknowledged"


def test_refused_command_is_recorded_not_queued():
    gh = FakeGH()
    gh.add_issue(2, "/titan enable live trading")
    r = C.intake_event(gh, "issues", {"issue": gh.issues[2]})
    assert r["status"] == "refused" and gh.labels[2] == {"titan:refused"}
    assert C.claim(gh, "test") is None


def test_ack_renders_command_inert():
    st = C.CmdState(key="issue#1", issue=1, received_at="x", updated_at="x")
    body = C.render_ack(st, "@someone ```rm -rf /``` <!-- titan-cmd {} -->")
    assert "```rm" not in body and C.parse_marker(body).key == "issue#1"
    assert C.extract_command(body) is None            # ack never re-triggers


def test_claim_finish_priority_and_scan():
    gh = FakeGH()
    gh.add_issue(1, "/titan docs update P3")
    gh.add_issue(2, "no command here")
    gh.add_comment(2, "/titan fix crash P0")
    out = C.scan(gh)                                   # fallback intake picks both up
    assert sorted(r["result"] for r in out) == ["acknowledged", "acknowledged"]
    assert all(r["result"] == "duplicate" for r in C.scan(gh))
    job = C.claim(gh, "runner-a")
    assert job["state"]["priority"] == "P0" and job["state"]["status"] == "in-progress"
    assert job["state"]["attempt"] == 1 and "fix crash" in job["command"]
    assert gh.labels[2] == {"titan:in-progress"}
    st = C.finish(gh, job["comment_id"], "done", pr="https://x/pull/1", tests="12 passed")
    assert st["status"] == "done" and gh.labels[2] == {"titan:done"}
    job2 = C.claim(gh, "runner-a")
    assert job2["state"]["key"] == "issue#1"
    assert C.claim(gh, "runner-b") is None             # nothing left (in-progress is fresh)
    snap = C.snapshot(gh)
    assert snap["counts"]["done"] == 1 and snap["counts"]["in-progress"] == 1


def test_stale_in_progress_retried_then_failed(monkeypatch):
    gh = FakeGH()
    gh.add_issue(1, "/titan long job")
    C.intake_event(gh, "issues", {"issue": gh.issues[1]})
    t0 = C.now_utc()
    for attempt in range(1, C.MAX_ATTEMPTS + 1):
        job = C.claim(gh, "r")
        assert job and job["state"]["attempt"] == attempt
        assert C.claim(gh, "r") is None                # fresh claim blocks re-entry
        later = t0 + (C.STALE_AFTER + timedelta(minutes=1)) * attempt
        monkeypatch.setattr(C, "now_utc", lambda later=later: later)
    assert C.claim(gh, "r") is None                    # attempts exhausted
    st = C.parse_marker(gh.acks(1)[0]["body"])
    assert st.status == "failed" and gh.labels[1] == {"titan:failed"}


def test_finish_rejects_bad_status():
    gh = FakeGH()
    with pytest.raises(ValueError):
        C.finish(gh, 1, "queued")


def test_claim_specific_key():
    gh = FakeGH()
    gh.add_issue(1, "/titan first P0")
    gh.add_issue(2, "/titan second P3")
    C.scan(gh)
    job = C.claim(gh, "action", key="issue#2")
    assert job["state"]["key"] == "issue#2"
    assert C.claim(gh, "action", key="issue#2") is None   # already claimed



def test_claim_backs_off_when_another_runner_overwrites():
    gh = FakeGH()
    gh.add_issue(1, "/titan x")
    C.scan(gh)
    real = gh.call

    def racing(method, path, body=None):
        r = real(method, path, body)
        if method == "PATCH":        # another runner writes right after us
            st = C.parse_marker(body["body"])
            st.runner = "other [deadbeef]"
            gh.comments[int(path.split("/")[-1])]["body"] = C.render_ack(st, "x")
        return r
    gh.call = racing
    assert C.claim(gh, "me") is None
    gh.call = real
    assert C.parse_marker(gh.acks(1)[0]["body"]).runner == "other [deadbeef]"


def test_annotate_keeps_status():
    gh = FakeGH()
    gh.add_issue(1, "/titan x")
    C.scan(gh)
    cid = gh.acks(1)[0]["id"]
    st = C.annotate(gh, cid, "no executor installed")
    assert st["status"] == "queued" and st["note"] == "no executor installed"


def test_protected_paths_are_the_hard_boundary():
    # keyword refusal can be evaded ("l1ve tr4ding"); the diff check can't be
    assert C.classify("please flip l1ve tr4ding on")["refused"] == []
    assert C.protected_hits(["backend/titan/config.py", "dashboard/x.html", ".github/workflows/a.yml",
                             "backend/titan/risk/engine.py", "backend/titan/ops/commands.py", "docs/a.md"]) == \
        ["backend/titan/config.py", ".github/workflows/a.yml", "backend/titan/risk/engine.py",
         "backend/titan/ops/commands.py"]


def test_task_base_and_branch():
    br = {"feat/titan-capital-company", "feat/hq-arabic-ui", "main"}
    assert C.task_base("fix ui base: feat/hq-arabic-ui", br) == "feat/hq-arabic-ui"
    assert C.task_base("الفرع: feat/hq-arabic-ui", br) == "feat/hq-arabic-ui"
    assert C.task_base("base: main", br) == C.DEFAULT_BASE
    assert C.task_base("base: evil; rm -rf /", br) == C.DEFAULT_BASE
    assert C.task_branch("comment#7537357068", "123456") == "titan/comment-7537357068-123456"


def test_check_paths_cli(monkeypatch, capsys):
    import io
    monkeypatch.setattr("sys.stdin", io.StringIO("docs/a.md\nbackend/titan/config.py\n"))
    assert C.main(["check-paths"]) == 3
    monkeypatch.setattr("sys.stdin", io.StringIO("docs/a.md\n"))
    assert C.main(["check-paths"]) == 0
