"""Agent registry, task queue and worker pool.

- 100,000 identities are rows in SQLite (created once, ~1 s).
- An identity is *active* only while it runs a task. The pool has a small
  fixed number of worker threads, so at most `max_workers` agents are active
  at once. The dashboard shows exactly these numbers, measured, not estimated.
- Results are cached by (function, args) for a TTL, so two agents never
  repeat the same analysis inside the window (dedup).
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable

from titan.company.departments import DEPARTMENTS, all_roles
from titan.store.db import Store, iso

PREFIX = {
    "executive": "EXE", "technical": "TEC", "fundamental": "FUN", "quant": "QNT", "ai_forecast": "AIF",
    "us_equities": "USE", "saudi_equities": "SAU", "crypto": "CRY", "options": "OPT", "macro": "MAC",
    "news": "NEW", "risk": "RSK", "strategy_lab": "LAB", "backtesting": "BKT", "portfolio": "PFM",
    "monitoring": "MON", "data_eng": "DAT", "security": "SEC", "compliance": "CMP", "improvement": "IMP",
}


def _registry_rows() -> list[tuple]:
    rows, i, per_dept = [], 0, {}
    for d, r in all_roles():
        for _ in range(r.headcount):
            i += 1
            per_dept[d.key] = per_dept.get(d.key, 0) + 1
            rows.append((i, f"{PREFIX[d.key]}-{per_dept[d.key]:06d}", d.key, r.key, r.function))
    return rows


def seed_registry(store: Store) -> int:
    """Create the identities, or re-align them when the org chart changed.

    Idempotent. A database seeded by an older version keeps its row count but
    can lack a role added later (e.g. research_scientist); the workforce then
    has no agent for that function and its tasks die before they are logged.
    So the stored registry is compared with the current org chart and rebuilt
    on any difference, keeping each agent's counters when its code and role
    are unchanged.
    """
    rows = _registry_rows()
    want: dict[tuple, list] = {}
    for i, _code, dept, role, fn in rows:            # ids are contiguous per role, so ranges describe the chart
        w = want.setdefault((dept, role, fn), [i, i, 0])
        w[1], w[2] = i, w[2] + 1
    have = {(r["dept"], r["role"], r["function"]): [r["lo"], r["hi"], r["n"]] for r in store.q(
        "SELECT dept, role, function, MIN(id) lo, MAX(id) hi, COUNT(*) n FROM agents GROUP BY dept, role, function")}
    if have == want:
        return len(rows)
    if not have:
        store.many("INSERT INTO agents(id,code,dept,role,function) VALUES(?,?,?,?,?)", rows)
        return len(rows)
    kept = {(r["code"], r["role"]): (r["tasks_done"], r["errors"], r["last_active"])
            for r in store.q("SELECT code, role, tasks_done, errors, last_active FROM agents")}
    full = [row + kept.get((row[1], row[3]), (0, 0, None)) for row in rows]
    with store._lock:
        c = store._c
        c.execute("BEGIN")
        try:
            c.execute("DELETE FROM agents")
            c.executemany("INSERT INTO agents(id,code,dept,role,function,tasks_done,errors,last_active) "
                          "VALUES(?,?,?,?,?,?,?,?)", full)
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    return len(rows)


@dataclass
class TaskResult:
    function: str
    agent: str | None
    status: str                # ok | blocked | error
    data: Any = None
    cached: bool = False
    ms: int = 0
    summary: str = ""


@dataclass
class Workforce:
    store: Store
    handlers: dict[str, Callable[..., TaskResult]]
    max_workers: int = 8
    cache_ttl_s: int = 60
    _pool: ThreadPoolExecutor = field(init=False)
    _cache: dict[str, tuple[float, TaskResult]] = field(default_factory=dict)
    _active: dict[str, str] = field(default_factory=dict)       # agent code -> function
    _cursor: dict[str, int] = field(default_factory=dict)       # role -> next index (round robin)
    _role_ids: dict[str, tuple[int, int]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    peak_active: int = 0
    tasks_total: int = 0
    cache_hits: int = 0

    def __post_init__(self):
        self._pool = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="agent")
        for row in self.store.q("SELECT role, MIN(id) lo, MAX(id) hi FROM agents GROUP BY role"):
            self._role_ids[row["role"]] = (row["lo"], row["hi"])
        self._fn_role = {}
        for d, r in all_roles():
            self._fn_role.setdefault(r.function, (d.key, r.key))

    # -------------------------------------------------------------- helpers
    def _next_agent(self, role: str) -> str:
        lo, hi = self._role_ids[role]
        with self._lock:
            idx = self._cursor.get(role, lo)
            self._cursor[role] = lo if idx >= hi else idx + 1
        return self.store.one("SELECT code FROM agents WHERE id=?", (idx,))

    @staticmethod
    def _key(fn: str, kwargs: dict) -> str:
        return fn + ":" + hashlib.sha1(json.dumps(kwargs, sort_keys=True, default=str).encode()).hexdigest()

    # ------------------------------------------------------------------ api
    def submit(self, function: str, use_cache: bool = True, **kwargs) -> Future:
        try:
            return self._pool.submit(self.run, function, use_cache, **kwargs)
        except RuntimeError as e:          # pool shut down (stopping): answer instead of raising in callbacks
            f: Future = Future()
            f.set_result(TaskResult(function, None, "blocked", None, summary=f"workforce stopped: {e}"[:300]))
            return f

    def run(self, function: str, use_cache: bool = True, **kwargs) -> TaskResult:
        key = self._key(function, kwargs)
        now = time.time()
        if use_cache:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self.cache_ttl_s:
                with self._lock:
                    self.cache_hits += 1
                r = hit[1]
                return TaskResult(r.function, r.agent, r.status, r.data, True, 0, r.summary)
        try:
            dept, role = self._fn_role[function]
            agent = self._next_agent(role)
        except Exception as e:  # no agent can take it: record instead of dying silently in the Future
            msg = f"no agent for {function}: {type(e).__name__}: {e}"[:300]
            self.store.error("workforce", msg)
            return TaskResult(function, "-", "error", None, summary=msg)
        with self._lock:
            self._active[agent] = function
            self.peak_active = max(self.peak_active, len(self._active))
            self.tasks_total += 1
        t0 = time.perf_counter()
        try:
            res = self.handlers[function](**kwargs)
        except Exception as e:  # a failing agent never takes the company down
            res = TaskResult(function, agent, "error", None, summary=f"{type(e).__name__}: {e}"[:300])
            self.store.error(f"agent:{agent}", res.summary)
        finally:
            with self._lock:
                self._active.pop(agent, None)
        res.agent, res.ms = agent, int((time.perf_counter() - t0) * 1000)
        self.store.exec("UPDATE agents SET tasks_done=tasks_done+1, errors=errors+?, last_active=? WHERE code=?",
                        (1 if res.status == "error" else 0, iso(), agent))
        self.store.exec("INSERT INTO task_log(ts,agent_code,dept,function,status,cached,ms,summary) VALUES(?,?,?,?,?,?,?,?)",
                        (iso(), agent, dept, function, res.status, 0, res.ms, res.summary[:300]))
        if res.status == "ok":
            self._cache[key] = (now, res)
        return res

    def active_now(self) -> list[dict]:
        with self._lock:
            return [{"agent": a, "function": f} for a, f in self._active.items()]

    def stats(self) -> dict:
        s = self.store
        return {
            "registered": s.one("SELECT COUNT(*) FROM agents"),
            "active_now": len(self._active),
            "peak_concurrent": self.peak_active,
            "max_concurrent": self.max_workers,
            "activated_24h": s.one("SELECT COUNT(*) FROM agents WHERE last_active >= datetime('now','-1 day')"),
            "activated_ever": s.one("SELECT COUNT(*) FROM agents WHERE last_active IS NOT NULL"),
            "tasks_total": s.one("SELECT COUNT(*) FROM task_log"),
            "cache_hits_session": self.cache_hits,
        }

    def dept_stats(self) -> list[dict]:
        rows = {r["dept"]: r for r in self.store.q(
            "SELECT dept, SUM(tasks_done) tasks, SUM(errors) errs, "
            "SUM(CASE WHEN last_active IS NOT NULL THEN 1 ELSE 0 END) activated FROM agents GROUP BY dept")}
        last = {r["dept"]: r for r in self.store.q(
            "SELECT dept, status, summary, ts FROM task_log WHERE id IN (SELECT MAX(id) FROM task_log GROUP BY dept)")}
        out = []
        for d in DEPARTMENTS:
            r = rows.get(d.key, {})
            lt = last.get(d.key)
            out.append({"key": d.key, "registered": d.headcount, "tasks": r.get("tasks") or 0,
                        "errors": r.get("errs") or 0, "activated": r.get("activated") or 0,
                        "active_now": sum(1 for a, _ in self._active.items() if a.startswith(PREFIX[d.key])),
                        "last_status": lt and lt["status"], "last_summary": lt and lt["summary"],
                        "last_ts": lt and lt["ts"]})
        return out

    def shutdown(self):
        self._pool.shutdown(wait=False, cancel_futures=True)
