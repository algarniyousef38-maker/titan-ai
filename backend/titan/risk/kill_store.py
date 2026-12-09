"""Durable kill-switch state, read fail-closed.

Two backends hold the same single fact (engaged, reason):
- KvKillSwitchStore: the local SQLite kv table (default, Windows install).
- PostgresKillSwitchStore: the `titan.kill_switch_state` row from db/schema.sql,
  used when TITAN_DATABASE_URL is set.

`load_fail_closed` is the only way the runtime reads it at startup: a missing,
unreadable or malformed record means ENGAGED. Only the owner releases it.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol


@dataclass(frozen=True)
class KillState:
    engaged: bool
    reason: str | None = None


class KillSwitchStore(Protocol):
    def load(self) -> KillState | None:
        """The stored state, or None if no record exists. May raise."""

    def save(self, engaged: bool, reason: str | None, changed_by: str) -> None: ...


def load_fail_closed(store: KillSwitchStore) -> KillState:
    try:
        st = store.load()
    except Exception as e:  # noqa: BLE001 - any read failure keeps trading stopped
        return KillState(True, f"kill switch state unreadable ({type(e).__name__}); fail-closed")
    if st is None:
        return KillState(True, "kill switch state missing; fail-closed")
    if not isinstance(st.engaged, bool):
        return KillState(True, "kill switch state malformed; fail-closed")
    return st


class KvKillSwitchStore:
    """SQLite kv backend. Key `kill_switch` = {"on": bool, "reason": str|None, "ts": iso, "by": str}."""

    KEY = "kill_switch"
    MARKER = "kill_switch_v2"   # set once the key is guaranteed to exist

    def __init__(self, kv):
        self._kv = kv

    def initialize(self, fresh_install: bool) -> None:
        """Make sure a record exists, so that a later missing key means tampering or
        corruption (-> engaged), not "never written".

        A genuinely fresh install may start released. On a pre-existing database,
        a missing key is ambiguous (legacy unset vs. lost/corrupt record), so
        migrate to ENGAGED and require an explicit owner release.
        """
        if self._kv.get(self.MARKER) is not None:
            return
        if self._kv.get(self.KEY) is None:
            if fresh_install:
                self.save(False, None, "install")
            else:
                self.save(True, "legacy kill switch state missing; fail-closed", "migration")
        self._kv.put(self.MARKER, True)

    def load(self) -> KillState | None:
        v = self._kv.get(self.KEY)
        if v is None:
            return None
        if not isinstance(v, dict) or not isinstance(v.get("on"), bool):
            raise ValueError("malformed kill_switch record")
        return KillState(v["on"], v.get("reason"))

    def save(self, engaged: bool, reason: str | None, changed_by: str) -> None:
        self._kv.put(self.KEY, {"on": engaged, "reason": reason, "by": changed_by,
                                "ts": datetime.now(timezone.utc).isoformat()})


class PostgresKillSwitchStore:
    """`titan.kill_switch_state` (single row, id = TRUE). A missing row is engaged,
    as the schema documents; it is never created implicitly on read."""

    def __init__(self, connect: Callable[[], object]):
        self._connect = connect   # returns a DB-API connection (psycopg 3)

    @classmethod
    def from_url(cls, url: str) -> "PostgresKillSwitchStore":
        import psycopg   # optional dependency: pip install -e "backend[pg]"
        return cls(lambda: psycopg.connect(url, connect_timeout=5))

    def load(self) -> KillState | None:
        with self._connect() as con, con.cursor() as cur:
            cur.execute("SELECT engaged, reason FROM titan.kill_switch_state WHERE id")
            row = cur.fetchone()
        if row is None:
            return None
        return KillState(row[0], row[1])

    def save(self, engaged: bool, reason: str | None, changed_by: str) -> None:
        with self._connect() as con, con.cursor() as cur:
            cur.execute(
                "INSERT INTO titan.kill_switch_state (id, engaged, reason, changed_at, changed_by) "
                "VALUES (TRUE, %s, %s, now(), %s) "
                "ON CONFLICT (id) DO UPDATE SET engaged = EXCLUDED.engaged, reason = EXCLUDED.reason, "
                "changed_at = EXCLUDED.changed_at, changed_by = EXCLUDED.changed_by",
                (engaged, reason, changed_by))
            con.commit()


class UnavailableKillSwitchStore:
    """Stand-in when the configured backend cannot be opened: every read and write
    fails, so startup is engaged and release is refused."""

    def __init__(self, why: str):
        self.why = why

    def load(self) -> KillState | None:
        raise RuntimeError(f"kill switch store unavailable: {self.why}")

    def save(self, engaged: bool, reason: str | None, changed_by: str) -> None:
        raise RuntimeError(f"kill switch store unavailable: {self.why}")
