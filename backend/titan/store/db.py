"""Store for the company runtime: SQLite locally, PostgreSQL in the cloud.

SQLite (stdlib) keeps the Windows install dependency-free. When DATABASE_URL
is set, `open_store` returns titan.store.pg.PgStore (same interface), so paper
trades, the audit trail and the kill-switch state survive restarts.
Audit, decision and order tables are append-only by convention and by a
trigger that refuses UPDATE/DELETE.
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS agents (
  id INTEGER PRIMARY KEY,           -- 1..100000
  code TEXT UNIQUE NOT NULL,        -- e.g. CRY-004512
  dept TEXT NOT NULL,
  role TEXT NOT NULL,
  function TEXT NOT NULL,
  tasks_done INTEGER NOT NULL DEFAULT 0,
  errors INTEGER NOT NULL DEFAULT 0,
  last_active TEXT
);
CREATE INDEX IF NOT EXISTS ix_agents_role ON agents(role);
CREATE INDEX IF NOT EXISTS ix_agents_last ON agents(last_active);
CREATE TABLE IF NOT EXISTS task_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, agent_code TEXT, dept TEXT, function TEXT,
  status TEXT, cached INTEGER, ms INTEGER, summary TEXT);
CREATE INDEX IF NOT EXISTS ix_task_ts ON task_log(ts);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT, subject TEXT, outcome TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, client_order_id TEXT, account_id TEXT, symbol TEXT,
  side TEXT, intent TEXT, qty TEXT, price TEXT, status TEXT, simulated INTEGER, risk_approved INTEGER,
  reasons TEXT, strategy TEXT);
CREATE TABLE IF NOT EXISTS equity_curve (ts TEXT NOT NULL, account_id TEXT, equity_sar REAL, cash_sar REAL);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, kind TEXT, title TEXT, body TEXT, simulated INTEGER);
CREATE TABLE IF NOT EXISTS errors (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, source TEXT, message TEXT);
CREATE TABLE IF NOT EXISTS strategies (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT NOT NULL, name TEXT, version INTEGER, params TEXT,
  status TEXT, metrics TEXT, parent INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS token_usage (ts TEXT NOT NULL, tier TEXT, model TEXT, tokens_in INTEGER, tokens_out INTEGER, purpose TEXT);
CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS paper_book (account_id TEXT PRIMARY KEY, cash TEXT, positions TEXT);
CREATE TRIGGER IF NOT EXISTS orders_append_only_u BEFORE UPDATE ON orders BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS orders_append_only_d BEFORE DELETE ON orders BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS decisions_append_only_u BEFORE UPDATE ON decisions BEGIN SELECT RAISE(ABORT,'append-only'); END;
CREATE TRIGGER IF NOT EXISTS decisions_append_only_d BEFORE DELETE ON decisions BEGIN SELECT RAISE(ABORT,'append-only'); END;
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).isoformat(timespec="seconds")


class Store:
    backend = "sqlite"

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._c = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self._c.row_factory = sqlite3.Row
        self._c.executescript(SCHEMA)

    # ---- schema helpers (portable API, also offered by PgStore)
    def executescript(self, script: str) -> None:
        with self._lock:
            self._c.executescript(script)

    def columns(self, table: str) -> set[str]:
        if not table.isidentifier():
            raise ValueError("bad table name")
        return {r["name"] for r in self.q(f"PRAGMA table_info({table})")}

    @contextlib.contextmanager
    def transaction(self):
        with self._lock:
            self._c.execute("BEGIN")
            try:
                yield self
            except BaseException:
                self._c.execute("ROLLBACK")
                raise
            self._c.execute("COMMIT")

    def many_in_tx(self, sql: str, rows) -> None:
        """executemany inside a transaction the caller already opened."""
        with self._lock:
            self._c.executemany(sql, rows)

    def ping(self) -> bool:
        return self.one("SELECT 1") == 1

    # ---- generic
    def exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._c.execute(sql, args)

    @contextlib.contextmanager
    def immediate(self):
        """Serialized read-check-write across threads AND processes (SQLite BEGIN IMMEDIATE)."""
        with self._lock:
            self._c.execute("BEGIN IMMEDIATE")
            try:
                yield self
            except BaseException:
                self._c.execute("ROLLBACK")
                raise
            self._c.execute("COMMIT")

    def many(self, sql: str, rows) -> None:
        with self._lock:
            self._c.execute("BEGIN")
            self._c.executemany(sql, rows)
            self._c.execute("COMMIT")

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._c.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()):
        with self._lock:
            r = self._c.execute(sql, args).fetchone()
            return None if r is None else (r[0] if len(r) == 1 else dict(r))

    # ---- kv
    def get(self, k: str, default=None):
        v = self.one("SELECT v FROM kv WHERE k=?", (k,))
        return default if v is None else json.loads(v)

    def put(self, k: str, v) -> None:
        self.exec("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    # ---- logs
    def decision(self, kind: str, subject: str, outcome: str, detail: dict | str) -> None:
        self.exec("INSERT INTO decisions(ts,kind,subject,outcome,detail) VALUES(?,?,?,?,?)",
                  (iso(), kind, subject, outcome, detail if isinstance(detail, str) else json.dumps(detail, default=str)))

    def error(self, source: str, message: str) -> None:
        self.exec("INSERT INTO errors(ts,source,message) VALUES(?,?,?)", (iso(), source, message[:2000]))

    def notify(self, kind: str, title: str, body: str, simulated: bool) -> None:
        self.exec("INSERT INTO notifications(ts,kind,title,body,simulated) VALUES(?,?,?,?,?)",
                  (iso(), kind, title, body, int(simulated)))


def open_store(data_dir: str | Path):
    """PostgreSQL when DATABASE_URL is set (cloud), else SQLite under data_dir (local / tests)."""
    url = os.environ.get("DATABASE_URL", "")
    if url.startswith(("postgres://", "postgresql://")):
        from titan.store.pg import PgStore
        return PgStore(url, schema=os.environ.get("TITAN_DB_SCHEMA") or None)
    if str(data_dir) == ":memory:":
        return Store(":memory:")
    return Store(Path(data_dir) / "titan.db")
