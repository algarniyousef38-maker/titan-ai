"""Offline load test for the 100k-agent registry and worker pool.

    python -m titan.loadtest [--tasks 20000] [--workers 8] [--data <dir>]

Uses a throwaway database and synthetic CPU-light handlers (no network, no
broker, no orders). Reports seeding time, throughput, latency percentiles,
peak active agents and distinct agents used. Numbers are measured, not assumed.
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import tempfile
import time
from concurrent.futures import wait
from pathlib import Path

from titan.company.departments import all_roles
from titan.company.workforce import TaskResult, Workforce, seed_registry
from titan.store.db import Store


def _handler(fn: str, io_ms: float):
    def h(**kw):
        if io_ms:
            time.sleep(io_ms / 1000)   # stands in for a network/data wait
        xs = [random.random() for _ in range(200)]
        return TaskResult(fn, None, "ok", {"mean": statistics.fmean(xs)}, summary="synthetic")
    return h


def run(tasks: int = 20000, workers: int = 8, data: str | None = None, io_ms: float = 5) -> dict:
    tmp = Path(data or tempfile.mkdtemp(prefix="titan-load-"))
    tmp.mkdir(parents=True, exist_ok=True)
    store = Store(tmp / "load.db")
    t0 = time.perf_counter()
    seeded = seed_registry(store)
    seed_s = time.perf_counter() - t0
    fns = sorted({r.function for _, r in all_roles()})
    wf = Workforce(store, {f: _handler(f, io_ms) for f in fns}, max_workers=workers)
    lat: list[float] = []

    def timed(fn, i):
        s = time.perf_counter()
        res = wf.run(fn, use_cache=False, i=i)
        lat.append(time.perf_counter() - s)
        return res

    t1 = time.perf_counter()
    futs = [wf._pool.submit(timed, fns[i % len(fns)], i) for i in range(tasks)]
    wait(futs)
    run_s = time.perf_counter() - t1
    ok = sum(1 for f in futs if f.result().status == "ok")
    used = store.one("SELECT COUNT(DISTINCT agent_code) FROM task_log")
    st = wf.stats()
    wf.shutdown()
    lat.sort()
    out = {
        "registered": st.get("registered"), "seeded_now": seeded, "seed_s": round(seed_s, 2),
        "tasks": tasks, "simulated_io_ms": io_ms, "ok": ok, "workers": workers, "run_s": round(run_s, 2),
        "tasks_per_s": round(tasks / run_s, 1) if run_s else None,
        "p50_ms": round(lat[len(lat) // 2] * 1000, 2), "p99_ms": round(lat[int(len(lat) * .99) - 1] * 1000, 2),
        "peak_active": wf.peak_active, "distinct_agents_used": used,
        "db_mb": round((tmp / "load.db").stat().st_size / 1e6, 1), "data_dir": str(tmp),
    }
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="titan.loadtest")
    ap.add_argument("--tasks", type=int, default=20000)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--data")
    ap.add_argument("--io-ms", type=float, default=5, help="simulated I/O wait per task")
    a = ap.parse_args(argv)
    print(json.dumps(run(a.tasks, a.workers, a.data, a.io_ms), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
