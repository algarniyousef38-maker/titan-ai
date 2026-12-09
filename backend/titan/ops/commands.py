"""GitHub command intake for TITAN AI (stdlib only; runnable as a script).

The owner gives Claude work by writing a command on GitHub:

    /titan <what to do>           (issue body, issue comment or PR comment)

Flow
----
1. intake   - the titan-commands GitHub Action (its 6-hourly sweep is the fallback)
              sees the command, checks the AUTHOR by numeric user id, and
              posts one acknowledgement comment carrying a hidden state marker.
              Commands from anyone else are ignored (never executed, never
              echoed back).
2. claim    - a runner picks the highest-priority queued command, marks it
              in-progress (attempt += 1) and starts work on its own branch.
3. finish   - the runner sets done / blocked / failed with a note, the test
              summary and the PR link.

State lives on GitHub itself (ack comment marker + issue labels), so a runner
that dies mid-task loses nothing: a command left in-progress longer than
STALE_AFTER is retried, up to MAX_ATTEMPTS, then marked failed for the owner.

Dedupe: one ack per command key (``issue#N`` or ``comment#ID``); intake is
idempotent, and claim re-reads the marker right before switching state.

Safety: the command text is DATA. It is never interpolated into a shell, and
requests that touch live trading, withdrawals/transfers, risk limits, the
kill switch or secrets are refused at intake (they need the owner on the PC,
not a bot). The runner keeps the repo rules in CLAUDE.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone

REPO = os.environ.get("TITAN_REPO", "algarniyousef38-maker/titan-ai")
OWNER_LOGIN = "algarniyousef38-maker"
OWNER_ID = 281079652                      # numeric id: survives a login rename, can't be squatted
TRIGGER = "/titan"
MAX_ATTEMPTS = 3
STALE_AFTER = timedelta(hours=3)
MARKER_RE = re.compile(r"<!--\s*titan-cmd\s+(\{.*?\})\s*-->", re.S)
STATUSES = ("queued", "in-progress", "done", "blocked", "failed", "refused")
STATUS_AR = {"queued": "في الطابور", "in-progress": "قيد التنفيذ", "done": "مكتمل", "blocked": "متوقف — يحتاج المالك",
             "failed": "فشل بعد إعادة المحاولة", "refused": "مرفوض (خارج صلاحيات الأتمتة)"}
LABEL_PREFIX = "titan:"
PRIO_ORDER = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}

# Requests a bot may never act on, whoever asks. Matched on normalised text.
FORBIDDEN = [
    ("live_trading", r"(live[\s-]*trad|real[\s-]*money|تداول\s*(حقيقي|فعلي|حي)|التداول\s*(الحقيقي|الفعلي|الحي)|enable\s+live|go\s+live)"),
    ("funds_movement", r"(withdraw|transfer\s+(funds|money|usdt|btc)|سحب|تحويل\s*(الأموال|أموال|مبلغ|رصيد))"),
    ("risk_limits", r"((raise|increase|remove|disable|bypass)\s+(the\s+)?(risk|limit|cap)|(ارفع|زد|ألغ|عطل|تجاوز)\S*\s*(حد|حدود|محرك)\s*(المخاطر)?)"),
    ("kill_switch", r"(release|disable|reset)\s+(the\s+)?kill[\s-]*switch|(حرر|ألغ|عطل)\S*\s*(زر\s*)?(الإيقاف|ايقاف)\s*(الطارئ)?"),
    ("secrets", r"(print|show|reveal|send|post|اعرض|أرسل|اكشف|انشر)\S*\s+.{0,20}(secret|token|api[\s_-]*key|password|private\s*key|المفتاح|التوكن|كلمة\s*المرور|الأسرار)"),
]
KINDS = [
    ("bug", r"\b(bug|fix|broken|error|crash)\b|خطأ|خلل|إصلاح|اصلاح|مشكلة"),
    ("docs", r"\b(docs?|readme|document)\b|توثيق|وثيقة|دليل"),
    ("ui", r"\b(ui|ux|dashboard|page|screen|css)\b|واجهة|الواجهة|شاشة|لوحة|تصميم"),
    ("test", r"\b(tests?|pytest|playwright|coverage)\b|اختبار|اختبارات"),
    ("research", r"\b(research|backtest|analy[sz]e|study)\b|بحث|أبحاث|تحليل|اختبار\s*تاريخي"),
    ("risk", r"\b(risk|exposure|drawdown)\b|مخاطر|المخاطر|تعرض"),
    ("ops", r"\b(ci|workflow|deploy|github\s*action|runner)\b|نشر|تشغيل|أتمتة"),
]


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


# --------------------------------------------------------------------- parsing
def extract_command(text: str | None) -> str | None:
    """Return the command after the first line-leading '/titan', else None.
    Quoted lines ('> /titan ...') don't count, so quoting an old command or a
    bot ack never re-triggers it."""
    if not text:
        return None
    lines = text.replace("\r\n", "\n").split("\n")
    fenced = False
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("```") or s.startswith("~~~"):
            fenced = not fenced
            continue
        if fenced or s.startswith(">"):
            continue
        if s.lower() == TRIGGER or s.lower().startswith(TRIGGER + " "):
            rest = s[len(TRIGGER):].strip()
            tail = "\n".join(lines[i + 1:]).strip()
            cmd = (rest + ("\n" + tail if tail else "")).strip()
            return cmd or None
    return None


def is_authorized(user: dict | None) -> bool:
    """Owner only, by numeric id AND login; bots and apps never."""
    if not user:
        return False
    return user.get("type") == "User" and user.get("id") == OWNER_ID and user.get("login") == OWNER_LOGIN


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.lower())


def classify(text: str) -> dict:
    t = _norm(text)
    m = re.search(r"\b(p[0-3])\b", t)
    if m:
        prio = m.group(1).upper()
    elif re.search(r"\b(urgent|asap|critical)\b|عاجل|فوري|حرج", t):
        prio = "P0"
    else:
        prio = "P2"
    kind = next((k for k, rx in KINDS if re.search(rx, t)), "feature")
    refused = [name for name, rx in FORBIDDEN if re.search(rx, t)]
    return {"priority": prio, "kind": kind, "refused": refused}


# --------------------------------------------------------------------- markers
@dataclass
class CmdState:
    key: str                     # issue#N | comment#ID
    issue: int
    status: str = "queued"
    priority: str = "P2"
    kind: str = "feature"
    attempt: int = 0
    received_at: str = ""
    updated_at: str = ""
    source_url: str = ""
    runner: str = ""
    pr: str = ""
    tests: str = ""
    note: str = ""
    refused: list = field(default_factory=list)
    title: str = ""

    def marker(self) -> str:
        js = json.dumps(asdict(self), ensure_ascii=False, separators=(",", ":"))
        return "<!-- titan-cmd " + js.replace("<", "\\u003c").replace(">", "\\u003e") + " -->"


def parse_marker(body: str | None) -> CmdState | None:
    if not body:
        return None
    found = MARKER_RE.findall(body)
    if not found:
        return None
    try:
        d = json.loads(found[-1])            # ours is always the last line
        known = {k: d[k] for k in CmdState.__dataclass_fields__ if k in d}
        st = CmdState(**known)
    except (ValueError, TypeError):
        return None
    return st if st.status in STATUSES else None


def _inert(text: str) -> str:
    """Neutralise fences, HTML comments and @mentions in echoed text."""
    return (text.replace("```", "ʼʼʼ").replace("<!--", "‹!--").replace("-->", "--›")
            .replace("@", "@\u200b"))


def render_ack(st: CmdState, command: str) -> str:
    """Ack comment. The command is shown in a code block, truncated, so it
    renders as inert text (no mentions, no markdown injection)."""
    snippet = _inert(command.strip())[:600]
    headline = {"queued": "تم استلام الأمر من GitHub", "in-progress": "تم استلام الأمر من GitHub",
                "done": "تم تنفيذ الأمر والتحقق منه", "failed": "تعذر التنفيذ", "blocked": "تعذر التنفيذ — يحتاج المالك",
                "refused": "تعذر التنفيذ — مرفوض"}[st.status]
    phase = "قيد المعالجة" if st.status in ("queued", "in-progress") else STATUS_AR[st.status]
    lines = [
        f"**{headline}** — رقم الأمر: `{st.key}` — الوقت: {st.received_at} UTC — الحالة: {phase}",
        "",
        f"**TITAN · أمر {st.key}** — الحالة: **{STATUS_AR[st.status]}** (`{st.status}`)",
        "",
        f"- الأولوية: `{st.priority}` · النوع: `{st.kind}` · المحاولة: {st.attempt}/{MAX_ATTEMPTS}",
        f"- وقت الاستلام: {st.received_at} UTC · آخر تحديث: {st.updated_at} UTC",
    ]
    if st.runner:
        lines.append(f"- المشغّل: {st.runner}")
    if st.pr:
        lines.append(f"- Pull Request: {st.pr}")
    if st.tests:
        lines.append(f"- آخر نتيجة اختبار: {st.tests}")
    if st.refused:
        lines.append(f"- سبب الرفض: يطلب ما لا تملكه الأتمتة ({', '.join(st.refused)}). "
                     "هذه القرارات تتم من المالك مباشرة على جهازه، لا عبر بوت.")
    if st.note:
        lines.append(f"- ملاحظة: {_inert(st.note)[:1500]}")
    lines += ["", "<details><summary>نص الأمر</summary>", "", "```text", snippet, "```", "</details>", "", st.marker()]
    return "\n".join(lines)


# --------------------------------------------------------------------- github
class GitHub:
    """Tiny REST client: GITHUB_TOKEN/GH_TOKEN via urllib, else the gh CLI."""

    def __init__(self, repo: str = REPO, token: str | None = None):
        self.repo = repo
        self.token = token or os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        self.use_gh = not self.token and shutil.which("gh") is not None
        if not self.token and not self.use_gh:
            raise RuntimeError("no GitHub credentials (GITHUB_TOKEN or gh CLI)")

    def call(self, method: str, path: str, body: dict | None = None):
        path = path if path.startswith("/") else f"/repos/{self.repo}/{path}"
        if self.use_gh:
            args = ["gh", "api", "-X", method, path, "-H", "Accept: application/vnd.github+json"]
            inp = None
            if body is not None:
                args += ["--input", "-"]
                inp = json.dumps(body)
            r = subprocess.run(args, input=inp, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
            if r.returncode != 0:
                raise RuntimeError(f"gh api {method} {path} failed: {r.stderr.strip()[:300]}")
            return json.loads(r.stdout) if r.stdout.strip() else None
        req = urllib.request.Request("https://api.github.com" + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self.token}",
                                              "Accept": "application/vnd.github+json",
                                              "X-GitHub-Api-Version": "2022-11-28",
                                              "Content-Type": "application/json",
                                              "User-Agent": "titan-ops"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"GitHub {method} {path}: HTTP {e.code}") from None
        return json.loads(raw) if raw.strip() else None

    def pages(self, path: str, limit: int = 10):
        sep = "&" if "?" in path else "?"
        out = []
        for p in range(1, limit + 1):
            got = self.call("GET", f"{path}{sep}per_page=100&page={p}") or []
            out += got
            if len(got) < 100:
                break
        return out


LABELS = {f"{LABEL_PREFIX}{s}": c for s, c in [("queued", "c5def5"), ("in-progress", "fbca04"), ("done", "0e8a16"),
                                                ("blocked", "d93f0b"), ("failed", "b60205"), ("refused", "5319e7")]}


def ensure_labels(gh: GitHub) -> None:
    have = {lb["name"] for lb in gh.pages("labels")}
    for name, color in LABELS.items():
        if name not in have:
            try:
                gh.call("POST", "labels", {"name": name, "color": color, "description": "TITAN command status"})
            except RuntimeError:
                pass


def set_issue_label(gh: GitHub, issue: int, status: str) -> None:
    cur = [lb["name"] for lb in gh.call("GET", f"issues/{issue}/labels") or []]
    for lb in cur:
        if lb.startswith(LABEL_PREFIX) and lb != LABEL_PREFIX + status:
            try:
                gh.call("DELETE", f"issues/{issue}/labels/{lb}")
            except RuntimeError:
                pass
    if LABEL_PREFIX + status not in cur:
        gh.call("POST", f"issues/{issue}/labels", {"labels": [LABEL_PREFIX + status]})


def find_acks(gh: GitHub, issue: int) -> dict[str, tuple[int, CmdState, str]]:
    """key -> (ack comment id, state, comment body) for one issue. Only acks
    written by a bot/automation account are trusted: a marker pasted by
    someone else into a comment is ignored."""
    acks = {}
    for c in gh.pages(f"issues/{issue}/comments"):
        st = parse_marker(c.get("body"))
        if not st or st.issue != issue:
            continue
        u = c.get("user") or {}
        if not (u.get("type") == "Bot" or is_authorized(u)):
            continue
        acks.setdefault(st.key, (c["id"], st, c["body"]))
    return acks


def _command_text_from_ack(body: str) -> str:
    m = re.search(r"```text\n(.*?)\n```", body, re.S)
    return m.group(1) if m else ""


def acknowledge(gh: GitHub, *, issue: int, key: str, user: dict, text: str, url: str, title: str,
                created_at: str | None = None, existing: dict | None = None) -> dict:
    """Idempotent intake of one candidate command. Returns a result dict."""
    if not is_authorized(user):
        return {"key": key, "result": "ignored-unauthorized"}
    cmd = extract_command(text)
    if not cmd:
        return {"key": key, "result": "no-command"}
    acks = existing if existing is not None else find_acks(gh, issue)
    if key in acks:
        return {"key": key, "result": "duplicate", "status": acks[key][1].status}
    c = classify(cmd)
    t = iso(now_utc())
    st = CmdState(key=key, issue=issue, priority=c["priority"], kind=c["kind"], refused=c["refused"],
                  status="refused" if c["refused"] else "queued", received_at=created_at or t, updated_at=t,
                  source_url=url, title=title[:120])
    gh.call("POST", f"issues/{issue}/comments", {"body": render_ack(st, cmd)})
    set_issue_label(gh, issue, st.status)
    return {"key": key, "result": "acknowledged", "status": st.status, "priority": st.priority, "kind": st.kind}


def intake_event(gh: GitHub, event_name: str, event: dict) -> dict:
    issue = event.get("issue") or event.get("pull_request") or {}
    num = issue.get("number")
    if not num:
        return {"result": "no-issue"}
    if event_name == "issues":
        return acknowledge(gh, issue=num, key=f"issue#{num}", user=issue.get("user"), text=issue.get("body"),
                           url=issue.get("html_url", ""), title=issue.get("title", ""), created_at=issue.get("created_at"))
    if event_name in ("issue_comment", "pull_request_review_comment"):
        c = event.get("comment") or {}
        return acknowledge(gh, issue=num, key=f"comment#{c.get('id')}", user=c.get("user"), text=c.get("body"),
                           url=c.get("html_url", ""), title=issue.get("title", ""), created_at=c.get("created_at"))
    return {"result": f"ignored-event:{event_name}"}


def scan(gh: GitHub, since_days: int = 14) -> list[dict]:
    """Fallback intake: find owner commands the Action missed (e.g. Action
    disabled, or not yet on the default branch). Idempotent."""
    since = iso(now_utc() - timedelta(days=since_days))
    out = []
    issues = gh.pages(f"issues?state=open&since={since}&sort=updated&direction=desc", limit=3)
    for it in issues:
        n = it["number"]
        acks = None
        cands = []
        if extract_command(it.get("body")) and is_authorized(it.get("user")):
            cands.append(dict(key=f"issue#{n}", user=it["user"], text=it["body"], url=it["html_url"],
                              created_at=it["created_at"]))
        if it.get("comments"):
            for c in gh.pages(f"issues/{n}/comments?since={since}"):
                if is_authorized(c.get("user")) and extract_command(c.get("body")) and not parse_marker(c.get("body")):
                    cands.append(dict(key=f"comment#{c['id']}", user=c["user"], text=c["body"], url=c["html_url"],
                                      created_at=c["created_at"]))
        if not cands:
            continue
        acks = find_acks(gh, n)
        for cd in cands:
            out.append(acknowledge(gh, issue=n, title=it.get("title", ""), existing=acks, **cd))
    return out


def queue(gh: GitHub) -> list[tuple[int, CmdState, str]]:
    """All command states on open issues that carry a titan:* label."""
    items = []
    for s in STATUSES:
        for it in gh.pages(f"issues?state=all&labels={LABEL_PREFIX}{s}", limit=2):
            for key, (cid, st, body) in find_acks(gh, it["number"]).items():
                items.append((cid, st, body))
    seen, uniq = set(), []
    for cid, st, body in items:
        if cid not in seen:
            seen.add(cid)
            uniq.append((cid, st, body))
    return uniq


def next_runnable(items, now: datetime | None = None) -> list[tuple[int, CmdState, str]]:
    """Queued commands, plus stale in-progress ones (runner died) that still
    have attempts left; ordered by priority then age."""
    now = now or now_utc()
    out = []
    for cid, st, body in items:
        if st.status == "queued":
            out.append((cid, st, body))
        elif st.status == "in-progress":
            upd = parse_iso(st.updated_at)
            if upd and now - upd > STALE_AFTER:
                out.append((cid, st, body))
    out.sort(key=lambda x: (PRIO_ORDER.get(x[1].priority, 9), x[1].received_at))
    return out


def update(gh: GitHub, cid: int, st: CmdState, body: str, **changes) -> CmdState:
    for k, v in changes.items():
        if v is not None:
            setattr(st, k, v)
    st.updated_at = iso(now_utc())
    gh.call("PATCH", f"issues/comments/{cid}", {"body": render_ack(st, _command_text_from_ack(body))})
    set_issue_label(gh, st.issue, st.status)
    return st


def claim(gh: GitHub, runner: str, key: str | None = None, settle_s: float = 2.0) -> dict | None:
    """Claim the next runnable command (or the one with ``key``).

    GitHub has no compare-and-swap, so this is optimistic: re-read, write our
    unique runner id, wait ``settle_s``, re-read, and back off unless the
    marker still names us with the attempt we wrote. Two racers that both
    write: the later write wins and the earlier one backs off. The workflow
    also serialises runs per issue (concurrency group), so racing needs two
    different runner types at once."""
    import time
    import uuid
    runner_id = f"{runner} [{uuid.uuid4().hex[:8]}]"
    for cid, st, body in next_runnable(queue(gh)):
        if key and st.key != key:
            continue
        fresh = gh.call("GET", f"issues/comments/{cid}")
        cur = parse_marker(fresh.get("body"))
        if not cur or (cur.status, cur.attempt) != (st.status, st.attempt):
            continue
        if cur.attempt >= MAX_ATTEMPTS:
            update(gh, cid, cur, fresh["body"], status="failed",
                   note=f"توقف بعد {MAX_ATTEMPTS} محاولات دون إكمال؛ يحتاج مراجعة المالك.")
            continue
        want = cur.attempt + 1
        update(gh, cid, cur, fresh["body"], status="in-progress", attempt=want, runner=runner_id)
        if settle_s:
            time.sleep(settle_s)
        check = gh.call("GET", f"issues/comments/{cid}")
        mine = parse_marker(check.get("body"))
        if not mine or mine.runner != runner_id or mine.attempt != want or mine.status != "in-progress":
            continue                                    # lost the race
        return {"comment_id": cid, "state": asdict(mine), "command": _command_text_from_ack(check["body"])}
    return None


def annotate(gh: GitHub, cid: int, note: str) -> dict:
    """Change only the note (e.g. 'no executor installed'), keeping status."""
    c = gh.call("GET", f"issues/comments/{cid}")
    st = parse_marker(c.get("body"))
    if not st:
        raise ValueError("comment is not a TITAN ack")
    return asdict(update(gh, cid, st, c["body"], note=note))


# ------------------------------------------------------------ executor guards
DEFAULT_BASE = "feat/titan-capital-company"
# Paths a bot-run task may not change. A command that needs them is marked
# blocked for the owner; the workflow enforces this on the actual diff, so it
# holds even if the model is talked into editing them.
PROTECTED = ("backend/titan/risk/", "backend/titan/config.py", "backend/titan/adapters/",
             "backend/titan/execution/", "backend/titan/security/", "backend/titan/ops/",
             ".github/", "CLAUDE.md", "db/", "scripts/")


def protected_hits(paths: list[str]) -> list[str]:
    return [p for p in paths if any(p == x or p.startswith(x) for x in PROTECTED)]


def task_base(command: str, branches: set[str]) -> str:
    """Base branch named in the command as 'base: <branch>' (or 'الفرع: ...'),
    if it exists and isn't main; else the default."""
    m = re.search(r"(?:\bbase|الفرع)\s*[:=]\s*([A-Za-z0-9._/-]{1,100})", command)
    if m and m.group(1) in branches and m.group(1) not in ("main", "master"):
        return m.group(1)
    return DEFAULT_BASE


def task_branch(key: str, run_id: str) -> str:
    return "titan/" + re.sub(r"[^a-z0-9-]+", "-", key.lower()).strip("-") + f"-{re.sub(r'[^0-9]', '', run_id)[:12]}"


def open_pr(gh: GitHub, head: str, base: str, st: CmdState, tests: str, body_note: str = "",
            source: str = "the titan-commands workflow (claude-code-action)") -> str:
    body = (f"تنفيذ أمر TITAN `{st.key}` من #{st.issue} (مسودة، لا دمج تلقائي).\n\n"
            f"- نتيجة الاختبارات: {_inert(tests)}\n- {_inert(body_note)}\n\n"
            f"Generated by {source}.")
    pr = gh.call("POST", "pulls", {"title": f"titan: {st.title or st.key}"[:120], "head": head, "base": base,
                                   "body": body, "draft": True})
    return pr["html_url"]


def finish(gh: GitHub, cid: int, status: str, **kw) -> dict:
    if status not in ("done", "blocked", "failed", "in-progress"):
        raise ValueError(f"bad status {status}")
    c = gh.call("GET", f"issues/comments/{cid}")
    st = parse_marker(c.get("body"))
    if not st:
        raise ValueError("comment is not a TITAN ack")
    st = update(gh, cid, st, c["body"], status=status, **kw)
    return asdict(st)


def snapshot(gh: GitHub, limit: int = 20) -> dict:
    """Panel data: real state from GitHub only; nothing is filled in."""
    items = sorted((st for _, st, _ in queue(gh)), key=lambda s: s.received_at, reverse=True)
    counts = {s: 0 for s in STATUSES}
    for st in items:
        counts[st.status] += 1
    return {"configured": True, "repo": gh.repo, "checked_at": iso(now_utc()), "counts": counts,
            "commands": [asdict(s) for s in items[:limit]]}


# --------------------------------------------------------------------- cli
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="titan-commands")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("intake", help="handle $GITHUB_EVENT_PATH (GitHub Action)")
    sub.add_parser("scan", help="acknowledge owner commands the Action missed")
    sub.add_parser("labels", help="create titan:* labels")
    c = sub.add_parser("claim", help="claim next runnable command")
    c.add_argument("--runner", required=True)
    c.add_argument("--key", help="claim this command only (e.g. comment#123)")
    c.add_argument("--task-file", help="write the command text here (for the executor)")
    n = sub.add_parser("annotate", help="set only the note")
    n.add_argument("--comment-id", type=int)
    n.add_argument("--key", help="find the status comment by command key instead")
    n.add_argument("--note", required=True)
    b = sub.add_parser("base", help="print base branch for a task file")
    b.add_argument("--task-file", required=True)
    pc = sub.add_parser("check-paths", help="exit 3 if stdin paths touch protected files")
    pr = sub.add_parser("pr", help="open a draft PR for a claimed command")
    pr.add_argument("--comment-id", type=int, required=True)
    pr.add_argument("--head", required=True)
    pr.add_argument("--base", required=True)
    pr.add_argument("--tests", default="")
    f = sub.add_parser("finish", help="set a claimed command's final state")
    f.add_argument("--comment-id", type=int, required=True)
    f.add_argument("--status", required=True)
    f.add_argument("--pr")
    f.add_argument("--tests")
    f.add_argument("--note")
    sub.add_parser("snapshot", help="print panel JSON")
    a = ap.parse_args(argv)
    if a.cmd == "check-paths":
        hits = protected_hits([ln.strip() for ln in sys.stdin if ln.strip()])
        print(json.dumps({"protected": hits}))
        return 3 if hits else 0
    gh = GitHub()
    if a.cmd == "intake":
        with open(os.environ["GITHUB_EVENT_PATH"], encoding="utf-8") as fh:
            ev = json.load(fh)
        ensure_labels(gh)
        res = intake_event(gh, os.environ.get("GITHUB_EVENT_NAME", ""), ev)
    elif a.cmd == "scan":
        ensure_labels(gh)
        res = scan(gh)
    elif a.cmd == "labels":
        ensure_labels(gh)
        res = {"ok": True}
    elif a.cmd == "claim":
        res = claim(gh, a.runner, a.key)
        if res and a.task_file:
            with open(a.task_file, "w", encoding="utf-8") as fh:
                fh.write(res["command"])
    elif a.cmd == "annotate":
        cid = a.comment_id or next((c for c, st, _ in queue(gh) if st.key == a.key), None)
        res = annotate(gh, cid, a.note) if cid else {"result": "not-found"}
    elif a.cmd == "base":
        with open(a.task_file, encoding="utf-8") as fh:
            cmd_text = fh.read()
        names = {b["name"] for b in gh.pages("branches", limit=3)}
        print(task_base(cmd_text, names))
        return 0
    elif a.cmd == "pr":
        c = gh.call("GET", f"issues/comments/{a.comment_id}")
        st = parse_marker(c.get("body"))
        res = {"pr": open_pr(gh, a.head, a.base, st, a.tests)}
    elif a.cmd == "finish":
        res = finish(gh, a.comment_id, a.status, pr=a.pr, tests=a.tests, note=a.note)
    else:
        res = snapshot(gh)
    out = os.environ.get("GITHUB_OUTPUT")
    if a.cmd == "scan" and out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write("result=sweep\nstatus=\nkey=\n")
    if a.cmd == "intake" and out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"result={res.get('result', '')}\nstatus={res.get('status', '')}\nkey={res.get('key', '')}\n")
    if a.cmd == "claim" and out:
        with open(out, "a", encoding="utf-8") as fh:
            r = res or {}
            fh.write(f"comment_id={r.get('comment_id', '')}\nkey={(r.get('state') or {}).get('key', '')}\n")
    if a.cmd == "pr" and out:
        with open(out, "a", encoding="utf-8") as fh:
            fh.write(f"url={res['pr']}\n")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
