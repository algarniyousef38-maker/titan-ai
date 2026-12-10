"""Copy a local SQLite TITAN database into PostgreSQL (copy only; the source is never changed).

    python -m titan.store.migrate --sqlite data/titan.db --to "$DATABASE_URL"

Refuses if the target already holds trading history (orders/decisions), so it cannot
merge two ledgers or overwrite anything. Append-only rows are copied as-is, ids kept,
and serial sequences are advanced past the copied ids.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys

from titan.store.pg import ROWID_TABLES, PgStore

TABLES = ("agents", "task_log", "decisions", "orders", "equity_curve", "notifications", "errors", "strategies",
          "token_usage", "kv", "paper_book", "lab_dataset", "lab_experiment", "lab_holdout_access", "lab_batch",
          "lab_batch_done", "agent_chat")


def migrate(sqlite_path: str, pg: PgStore) -> dict[str, int]:
    from titan.api.agents import ensure_schema as ensure_chat
    from titan.research.lab import ensure_schema
    ensure_schema(pg)
    ensure_chat(pg)
    if (pg.one("SELECT COUNT(*) FROM orders") or 0) or (pg.one("SELECT COUNT(*) FROM decisions") or 0):
        raise SystemExit("target already has orders/decisions; refusing to merge ledgers")
    src = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)   # read-only: source cannot change
    src.row_factory = sqlite3.Row
    have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    counts: dict[str, int] = {}
    with pg.transaction():
        pg.exec("DELETE FROM agents")            # seeded registry only (no history); replaced by the source's
        pg.exec("DELETE FROM kv")                # startup bookkeeping of the empty target
        pg.exec("DELETE FROM paper_book")
        for t in TABLES:
            if t not in have:
                continue
            cols = [c for c in pg.columns(t) if c != "rowid" or t not in ROWID_TABLES]
            src_cols = [r[1] for r in src.execute(f"PRAGMA table_info({t})")]
            use = [c for c in src_cols if c in cols]
            order = "rowid" if t in ROWID_TABLES else "1"
            rows = [tuple(r[c] for c in use) for r in src.execute(f"SELECT {','.join(use)} FROM {t} ORDER BY {order}")]
            if rows:
                q = ",".join(f'"{c}"' for c in use)
                pg.many_in_tx(f"INSERT INTO {t}({q}) VALUES({','.join('?' * len(use))})", rows)
            counts[t] = len(rows)
        for t in pg._serial:
            pg.exec(f"SELECT setval(pg_get_serial_sequence('{t}','id'), COALESCE((SELECT MAX(id) FROM {t}),0)+1, false)")
    src.close()
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="titan.store.migrate")
    ap.add_argument("--sqlite", required=True)
    ap.add_argument("--to", required=True, help="postgresql://... (DATABASE_URL)")
    a = ap.parse_args(argv)
    counts = migrate(a.sqlite, PgStore(a.to))
    for t, n in counts.items():
        print(f"{t:22s} {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
