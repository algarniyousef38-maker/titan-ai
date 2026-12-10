"""One agent's file and a read-only conversation with it.

Everything shown comes from the database: the agents registry, task_log, errors and token_usage.
The conversation never acts: it cannot place orders, change limits, modes or permissions, or touch
the kill switch. Replies are built from the agent's recorded facts (algorithm tier, free); when a
local Ollama model is available within its daily budget it may phrase the answer, but only from
those facts. Missing data is reported as unavailable, never guessed.

Safety boundary: the API itself has no route from chat to any action (orders, limits, mode, kill
switch, permissions). ACTION_RE only gives a clear refusal text; it is not the security boundary.
A local-model reply is generated text: it is marked unverified, carries the facts it was given as
provenance, and is dropped for the deterministic answer if it states a number absent from those facts.
"""
from __future__ import annotations

import json
import re

from titan.store.db import iso

CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_chat (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, agent_code TEXT NOT NULL,
  speaker TEXT NOT NULL, text TEXT NOT NULL, tier TEXT, model TEXT);
CREATE INDEX IF NOT EXISTS ix_chat_agent ON agent_chat(agent_code, id);
"""
CODE_RE = re.compile(r"^[A-Z]{2,4}-\d{6}$")
MAX_MSG = 1000
CHAT_KEEP = 200          # retention: newest messages kept per agent
NUM_RE = re.compile(r"\d+(?:\.\d+)?")
# requests to act are refused: the chat is read-only by design
ACTION_RE = re.compile(r"\b(buy|sell|order|trade|live|withdraw|transfer|leverage|limit|kill|release|approve|"
                       r"delete|api key|secret|token)\b|اشتر|بيع|بع |أمر|صفق|حقيقي|سحب|تحويل|رافعة|حدود|حد |"
                       r"مفتاح|سري|إيقاف|اعتمد|وافق|احذف", re.I)


def ensure_schema(store) -> None:
    """Additive table for the chat log; portable across the SQLite and PostgreSQL stores."""
    if not getattr(store, "_agent_chat_ready", False):
        store.executescript(CHAT_SCHEMA)
        store._agent_chat_ready = True


def _role(rt, dept: str, role: str) -> tuple[dict, dict]:
    for d in rt.departments():
        if d["key"] == dept:
            return d, next((r for r in d["roles"] if r["key"] == role), {})
    return {}, {}


def profile(rt, code: str, tasks: int = 30) -> dict | None:
    if not CODE_RE.match(code or ""):
        return None
    a = rt.store.one("SELECT code, dept, role, function, tasks_done, errors, last_active FROM agents WHERE code=?",
                     (code,))
    if not a:
        return None
    ensure_schema(rt.store)
    d, r = _role(rt, a["dept"], a["role"])
    running = any(x["agent"] == code for x in rt.workforce.active_now())
    rows = rt.store.q("SELECT ts, function, status, cached, ms, summary FROM task_log WHERE agent_code=? "
                      "ORDER BY id DESC LIMIT ?", (code, tasks))
    counts = {x["status"]: x["n"] for x in rt.store.q(
        "SELECT status, COUNT(*) n FROM task_log WHERE agent_code=? GROUP BY status", (code,))}
    errs = rt.store.q("SELECT ts, message FROM errors WHERE source=? ORDER BY id DESC LIMIT 10", (f"agent:{code}",))
    # a "report" is a finished task whose summary is the agent's written output
    reports = [x for x in rows if x["status"] == "ok" and x["summary"]][:5]
    models = rt.store.q("SELECT model, tier, COUNT(*) calls, MAX(ts) last FROM token_usage WHERE purpose=? "
                        "GROUP BY model, tier", (a["function"],))
    chat = rt.store.q("SELECT ts, speaker, text, tier, model FROM agent_chat WHERE agent_code=? "
                      "ORDER BY id DESC LIMIT 40", (code,))[::-1]
    return {
        "agent": a, "running": running,
        "dept": {"key": a["dept"], "num": d.get("num"), "ar": d.get("ar"), "en": d.get("en"),
                 "manager_ar": d.get("manager_ar"), "manager_en": d.get("manager_en")},
        "role": {"key": a["role"], "ar": r.get("ar"), "en": r.get("en"), "headcount": r.get("headcount")},
        "activated": a["tasks_done"] > 0 or bool(rows),
        "status_counts": counts, "tasks": rows, "reports": reports, "errors": errs,
        "models_for_function": models, "chat": chat,
        "chat_modes": {"algorithm": True, "local": bool(rt.router.local_models()),
                       "claude": False},          # paid: off until the owner approves a budget
        "read_only": True, "source": "agents · task_log · errors · token_usage · agent_chat",
        "generated_at": iso(),
    }


def _facts(p: dict) -> dict:
    a, last = p["agent"], (p["tasks"][0] if p["tasks"] else None)
    return {"code": a["code"], "department": p["dept"]["en"], "department_ar": p["dept"]["ar"],
            "role": p["role"]["en"], "role_ar": p["role"]["ar"], "function": a["function"],
            "running_now": p["running"], "tasks_done": a["tasks_done"], "errors": a["errors"],
            "last_active": a["last_active"], "status_counts": p["status_counts"],
            "last_task": last and {k: last[k] for k in ("ts", "status", "summary", "ms")},
            "recent_reports": [{"ts": x["ts"], "summary": x["summary"]} for x in p["reports"][:3]],
            "recent_errors": [{"ts": x["ts"], "message": x["message"][:200]} for x in p["errors"][:3]]}


def _grounded(p: dict, msg: str, ar: bool) -> str:
    """Deterministic answer from recorded facts only."""
    f, na = _facts(p), ("غير متاح" if ar else "not available")
    if ACTION_RE.search(msg):
        return ("هذه المحادثة للقراءة فقط: لا أستطيع تنفيذ أوامر تداول أو تغيير الحدود أو الوضع أو الصلاحيات. "
                "القرارات تمر عبر محرك المخاطر ومجلس المراجعة واعتمادك." if ar else
                "This conversation is read-only: I cannot place orders or change limits, mode or permissions. "
                "Decisions go through the risk engine, the review board and your approval.")
    if not p["activated"]:
        return (f"أنا {f['code']} ({f['role_ar']}، {f['department_ar']}). لم أُفعَّل بعد: لا توجد لي أي مهمة مسجلة، "
                "لذلك لا توجد نتائج أو تقارير أعرضها." if ar else
                f"I am {f['code']} ({f['role']}, {f['department']}). I have not been activated yet: no task is "
                "recorded for me, so there are no results or reports to show.")
    lt = f["last_task"]
    if ar:
        s = [f"أنا {f['code']} — {f['role_ar']} في {f['department_ar']}، وظيفتي {f['function']}.",
             "أعمل الآن على مهمة." if f["running_now"] else "لا أعمل على مهمة في هذه اللحظة.",
             f"المهام المنجزة: {f['tasks_done']}، الأخطاء: {f['errors']}، آخر نشاط: {f['last_active'] or na}."]
        s.append(f"آخر مهمة ({lt['ts']}): الحالة {lt['status']} — {lt['summary'] or na}." if lt else f"آخر مهمة: {na}.")
        if f["recent_errors"]:
            s.append(f"آخر خطأ مسجل ({f['recent_errors'][0]['ts']}): {f['recent_errors'][0]['message']}")
    else:
        s = [f"I am {f['code']} — {f['role']} in {f['department']}; my function is {f['function']}.",
             "I am running a task right now." if f["running_now"] else "I am not running a task at this moment.",
             f"Tasks done: {f['tasks_done']}, errors: {f['errors']}, last active: {f['last_active'] or na}."]
        s.append(f"Last task ({lt['ts']}): {lt['status']} — {lt['summary'] or na}." if lt else f"Last task: {na}.")
        if f["recent_errors"]:
            s.append(f"Last recorded error ({f['recent_errors'][0]['ts']}): {f['recent_errors'][0]['message']}")
    return " ".join(s)


def chat(rt, code: str, msg: str, lang: str = "ar") -> dict | None:
    p = profile(rt, code)
    if p is None:
        return None
    msg = (msg or "").strip()[:MAX_MSG]
    ar = lang != "en"
    rt.store.exec("INSERT INTO agent_chat(ts,agent_code,speaker,text,tier,model) VALUES(?,?,?,?,?,?)",
                  (iso(), code, "owner", msg, None, None))
    text, tier, model, fallback = _grounded(p, msg, ar), "algorithm", None, None
    if p["activated"] and p["chat_modes"]["local"] and not ACTION_RE.search(msg):
        prompt = ("You are a TITAN CAPITAL agent answering the owner. Answer ONLY from the FACTS JSON below. "
                  "If the answer is not in the facts, say it is not available. Never invent numbers, trades or "
                  "activity. You cannot take actions. Reply in " + ("Arabic" if ar else "English") +
                  " in at most 4 sentences.\nFACTS: " + json.dumps(_facts(p), ensure_ascii=False) +
                  "\nOWNER: " + msg + "\nANSWER:")
        r = rt.router.summarize("chat:" + p["agent"]["function"], prompt, max_tokens=220)
        if r.get("tier") == "local" and r.get("text"):
            if grounded_numbers(r["text"], _facts(p)):
                text, tier, model = r["text"], "local", r.get("model")
            else:
                fallback = "local reply dropped: it stated numbers not in the agent's records"
    rt.store.exec("INSERT INTO agent_chat(ts,agent_code,speaker,text,tier,model) VALUES(?,?,?,?,?,?)",
                  (iso(), code, "agent", text, tier, model))
    rt.store.exec("DELETE FROM agent_chat WHERE agent_code=? AND id NOT IN "
                  "(SELECT id FROM agent_chat WHERE agent_code=? ORDER BY id DESC LIMIT ?)", (code, code, CHAT_KEEP))
    return {"reply": text, "tier": tier, "model": model, "read_only": True,
            "verified": tier == "algorithm",        # deterministic text from records; model text is generated
            "provenance": {"facts": _facts(p), "source": "agents · task_log · errors", "fallback": fallback}}


def grounded_numbers(text: str, facts: dict) -> bool:
    """Every number the model states must appear somewhere in the facts it was given."""
    known = set(NUM_RE.findall(json.dumps(facts, ensure_ascii=False)))
    return all(n in known for n in NUM_RE.findall(text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))))
