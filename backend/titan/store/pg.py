"""PostgreSQL store with the same interface as the SQLite `Store`.

Used when DATABASE_URL is set (cloud / docker compose). The application SQL is
written once (SQLite dialect, `?` placeholders); this module translates the
small set of differences instead of forking every query:

  * `?` -> `%s`, literal `%` -> `%%`
  * `INSERT OR IGNORE` -> `INSERT ... ON CONFLICT DO NOTHING`
  * `INSERT INTO <serial table>` gets `RETURNING id` so `cursor.lastrowid` works
  * `SUM(<boolean>)` and `json_array_length(<text>)` work via two helper SQL objects
  * schema: AUTOINCREMENT -> BIGSERIAL, REAL -> DOUBLE PRECISION, append-only
    triggers -> a PL/pgSQL function that raises, tables ordered by `rowid` get an explicit one

Append-only tables (orders, decisions, lab ledgers) stay append-only: UPDATE and
DELETE raise inside the database, exactly as in SQLite.
"""
from __future__ import annotations

import contextlib
import json
import re
import threading

from titan.store.db import SCHEMA, iso

HELPERS = """
CREATE OR REPLACE FUNCTION titan_append_only() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN RAISE EXCEPTION 'append-only'; END $$;
CREATE OR REPLACE FUNCTION titan_bool_add(acc bigint, v boolean) RETURNS bigint LANGUAGE sql IMMUTABLE AS
$$ SELECT acc + CASE WHEN v THEN 1 ELSE 0 END $$;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_aggregate a JOIN pg_proc p ON p.oid = a.aggfnoid
                 WHERE p.proname = 'sum' AND p.proargtypes::text = 'bool'::regtype::oid::text
                   AND p.pronamespace = current_schema()::regnamespace) THEN
    EXECUTE 'CREATE AGGREGATE sum(boolean) (SFUNC = titan_bool_add, STYPE = bigint, INITCOND = 0)';
  END IF;
END $$;
CREATE OR REPLACE FUNCTION json_array_length(t text) RETURNS int LANGUAGE sql IMMUTABLE AS
$$ SELECT json_array_length(t::json) $$;
"""

ROWID_TABLES = ("equity_curve", "lab_batch")   # queried with ORDER BY rowid

_TRIGGER = re.compile(r"CREATE TRIGGER IF NOT EXISTS (\w+) BEFORE (UPDATE|DELETE) ON (\w+) "
                      r"BEGIN SELECT RAISE\(ABORT,'append-only'\); END;")


def schema_to_pg(script: str) -> str:
    s = "\n".join(line for line in script.splitlines() if not line.strip().upper().startswith("PRAGMA"))
    s = s.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    s = s.replace("INTEGER PRIMARY KEY", "BIGINT PRIMARY KEY")
    s = re.sub(r"\bINTEGER\b", "BIGINT", s)
    s = re.sub(r"\bREAL\b", "DOUBLE PRECISION", s)
    for t in ROWID_TABLES:      # SQLite's implicit insertion-order rowid, made explicit
        s = s.replace(f"CREATE TABLE IF NOT EXISTS {t} (", f"CREATE TABLE IF NOT EXISTS {t} (rowid BIGSERIAL, ")
    s = _TRIGGER.sub(lambda m: f"CREATE OR REPLACE TRIGGER {m[1]} BEFORE {m[2]} ON {m[3]} "
                               f"FOR EACH ROW EXECUTE FUNCTION titan_append_only();", s)
    return s


_INSERT = re.compile(r"^\s*INSERT\s+(OR\s+IGNORE\s+)?INTO\s+(\w+)", re.I)


class _Result:
    def __init__(self, lastrowid=None, rowcount=-1, rows=None):
        self.lastrowid, self.rowcount, self._rows = lastrowid, rowcount, rows or []

    def fetchall(self):
        return self._rows

    def fetchone(self):
        return self._rows[0] if self._rows else None


class PgStore:
    backend = "postgres"

    def __init__(self, url: str, schema: str | None = None):
        import psycopg
        from psycopg.rows import dict_row
        self.path = "postgres"
        self._lock = threading.RLock()
        if schema and not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", schema):
            raise ValueError("bad schema name")
        self._url, self._schema, self._closed = url, schema, False
        self._connect = lambda: psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=5)
        self._conn = None
        self._open()
        self._serial: set[str] = set()
        self._sql: dict[str, tuple[str, bool]] = {}
        with self._lock:
            self._c.execute("SELECT pg_advisory_lock(7101)")      # one process creates the schema at a time
            try:
                self._c.execute(HELPERS)
                self.executescript(SCHEMA)
            finally:
                self._c.execute("SELECT pg_advisory_unlock(7101)")

    def _open(self):
        c = self._connect()
        if self._schema:                             # isolated namespace (tests / side-by-side installs)
            c.execute(f"CREATE SCHEMA IF NOT EXISTS {self._schema}")
            c.execute(f"SET search_path TO {self._schema}")
        self._conn = c

    @property
    def _c(self):
        """The live connection. After a database outage the failed call raises (callers fail
        closed); the next call reconnects instead of staying broken forever."""
        if not self._closed and (self._conn is None or self._conn.broken or self._conn.closed):
            self._open()
        return self._conn

    # ---- schema helpers (portable API also offered by the SQLite Store)
    def executescript(self, script: str) -> None:
        pg = schema_to_pg(script)
        self._serial |= set(re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \(\s*id BIGSERIAL PRIMARY KEY", pg))
        with self._lock:
            self._c.execute(pg)

    def columns(self, table: str) -> set[str]:
        return {r["column_name"] for r in self.q(
            "SELECT column_name FROM information_schema.columns WHERE table_name=? AND table_schema=current_schema()",
            (table,))}

    def _translate(self, sql: str) -> tuple[str, bool]:
        hit = self._sql.get(sql)
        if hit:
            return hit
        out = sql.replace("%", "%%").replace("?", "%s")
        m = _INSERT.match(out)
        returning = False
        if m:
            if m[1]:
                out = _INSERT.sub(lambda x: f"INSERT INTO {x[2]}", out, count=1).rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
            if m[2] in self._serial and "RETURNING" not in out.upper():
                out = out.rstrip().rstrip(";") + " RETURNING id"
                returning = True
        self._sql[sql] = (out, returning)
        return out, returning

    # ---- generic (same contract as titan.store.db.Store)
    def exec(self, sql: str, args: tuple = ()):
        q, returning = self._translate(sql)
        with self._lock:
            cur = self._c.execute(q, args)
            if returning:
                row = cur.fetchone()
                return _Result(row["id"] if row else None, cur.rowcount)
            rows = cur.fetchall() if cur.description else []
            return _Result(None, cur.rowcount, rows)

    @contextlib.contextmanager
    def immediate(self):
        """Serialized read-check-write across threads and processes (transaction-scoped advisory lock)."""
        with self._lock:
            self._c.execute("BEGIN")
            try:
                self._c.execute("SELECT pg_advisory_xact_lock(7102)")
                yield self
            except BaseException:
                self._c.execute("ROLLBACK")
                raise
            self._c.execute("COMMIT")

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

    def many(self, sql: str, rows) -> None:
        q, _ = self._translate(sql)
        q = q.replace(" RETURNING id", "")
        with self.transaction():
            with self._c.cursor() as cur:
                cur.executemany(q, list(rows))

    def many_in_tx(self, sql: str, rows) -> None:
        q, _ = self._translate(sql)
        with self._lock, self._c.cursor() as cur:
            cur.executemany(q.replace(" RETURNING id", ""), list(rows))

    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        q, _ = self._translate(sql)
        with self._lock:
            return list(self._c.execute(q, args).fetchall())

    def one(self, sql: str, args: tuple = ()):
        q, _ = self._translate(sql)
        with self._lock:
            r = self._c.execute(q, args).fetchone()
        return None if r is None else (next(iter(r.values())) if len(r) == 1 else dict(r))

    def ping(self) -> bool:
        with self._lock:
            return self._c.execute("SELECT 1 AS ok").fetchone()["ok"] == 1

    # ---- kv / logs (identical semantics)
    def get(self, k: str, default=None):
        v = self.one("SELECT v FROM kv WHERE k=?", (k,))
        return default if v is None else json.loads(v)

    def put(self, k: str, v) -> None:
        self.exec("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, json.dumps(v)))

    def decision(self, kind: str, subject: str, outcome: str, detail) -> None:
        self.exec("INSERT INTO decisions(ts,kind,subject,outcome,detail) VALUES(?,?,?,?,?)",
                  (iso(), kind, subject, outcome, detail if isinstance(detail, str) else json.dumps(detail, default=str)))

    def error(self, source: str, message: str) -> None:
        self.exec("INSERT INTO errors(ts,source,message) VALUES(?,?,?)", (iso(), source, message[:2000]))

    def notify(self, kind: str, title: str, body: str, simulated: bool) -> None:
        self.exec("INSERT INTO notifications(ts,kind,title,body,simulated) VALUES(?,?,?,?,?)",
                  (iso(), kind, title, body, int(simulated)))

    def close(self) -> None:
        with self._lock:          # never close under a query running on another thread
            self._closed = True
            if self._conn is not None:
                self._conn.close()
