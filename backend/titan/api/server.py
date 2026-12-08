"""Command-center API. Binds to 127.0.0.1 by default; phone access goes
through a private tunnel (Tailscale) that terminates on this PC.

Auth: every /api route except /api/health needs the owner token
(X-Titan-Token header). The token is created on first start and kept in
Windows Credential Manager (or data/owner_token.txt if keyring is missing).
There is deliberately NO endpoint that enables live trading, changes risk
limits, or moves funds.
"""
from __future__ import annotations

import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

from titan.company.departments import PERMISSIONS
from titan.company.runtime import CompanyRuntime
from titan.config import IBKR_OPTIONS_MAX_SAR, PLANNING_CAPITAL_SAR

DASH = Path(__file__).resolve().parents[3] / "dashboard" / "index.html"


class TokenBody(BaseModel):
    token: str


class KillBody(BaseModel):
    reason: str = "owner pressed emergency stop"
    flatten: bool = False


def create_app(rt: CompanyRuntime, start_loop: bool = True, every_s: int = 60) -> FastAPI:
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app):
        if start_loop:
            threading.Thread(target=rt.run_forever, args=(every_s, stop), daemon=True, name="company-loop").start()
        yield
        stop.set()
        rt.workforce.shutdown()

    app = FastAPI(title="TITAN CAPITAL AI", docs_url=None, redoc_url=None, lifespan=lifespan)

    def auth(x_titan_token: str = Header(default="")):
        if not rt.verify_owner(x_titan_token):
            raise HTTPException(401, "owner token required")

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(DASH)

    @app.get("/api/health")
    def health():
        return {"ok": True, "running": rt.running, "cycle": rt.cycle_no}

    @app.get("/api/overview", dependencies=[Depends(auth)])
    def overview():
        ws = rt.workforce.stats()
        rep = rt.risk_report()
        ct = rt.store.get("closed_trades", [])
        return {
            "mode": "PAPER", "live_trading": False, "cycle": rt.cycle_no, "last_cycle": rt.last_cycle,
            "running": rt.running, "agents": ws, "active_list": rt.workforce.active_now(), "risk": rep,
            "pnl": {"realized_sar": round(sum(ct), 2), "closed_trades": len(ct),
                    "unrealized_sar": round(sum(p["upnl_sar"] for p in rt.positions()), 2),
                    "win_rate": (sum(1 for x in ct if x > 0) / len(ct)) if ct else None},
            "caps": {"planning_capital_sar": float(PLANNING_CAPITAL_SAR), "options_max_sar": float(IBKR_OPTIONS_MAX_SAR),
                     "paper_allocation_sar": float(rt.config.accounts[0].allocation_sar), "withdrawals": False,
                     "transfers": False},
            "registry_seed_ms": rt.store.get("registry_seed_ms"),
        }

    @app.get("/api/departments", dependencies=[Depends(auth)])
    def departments():
        return rt.departments()

    @app.get("/api/departments/{key}/agents", dependencies=[Depends(auth)])
    def dept_agents(key: str, limit: int = 50, offset: int = 0):
        rows = rt.store.q("SELECT code, role, function, tasks_done, errors, last_active FROM agents WHERE dept=? "
                          "ORDER BY (last_active IS NULL), last_active DESC, id LIMIT ? OFFSET ?",
                          (key, min(limit, 200), offset))
        tasks = rt.store.q("SELECT ts, agent_code, function, status, ms, summary FROM task_log WHERE dept=? "
                           "ORDER BY id DESC LIMIT 30", (key,))
        return {"agents": rows, "recent_tasks": tasks}

    @app.get("/api/markets", dependencies=[Depends(auth)])
    def markets():
        q = {s: {"bid": float(v.bid), "ask": float(v.ask), "spread_bps": float(v.spread_bps), "ts": v.ts.isoformat()}
             for s, v in rt.quotes.items()}
        return {
            "crypto": {"source": rt.binance.host_used, "last_error": rt.binance.last_error, "quotes": q,
                       "forecasts": rt.forecasts, "bars_quality": {k: {"ok": v[0], "issue": v[1]} for k, v in rt.bars_ok.items()}},
            "us": {"source": type(rt.stooq).__name__ + " (delayed EOD)", "last": {s: {"close": float(b[-1].close), "date": b[-1].ts.date().isoformat()}
                                                            for s, b in rt.us_bars.items()}, "last_error": rt.stooq.last_error},
            "brokers": {
                "paper": f"connected ({rt.execution_venue})",
                "binance": "market data: public API (no key). Execution: " + (
                    "Spot TESTNET connected (test funds)" if rt.execution_venue == "Binance Spot testnet"
                    else "not connected (needs testnet keys: scripts/set-secret.ps1)"),
                "ibkr": "not connected (needs IB Gateway + paper account login on this PC)",
                "saudi": "not connected (no verified authorized execution API)",
            },
        }

    @app.get("/api/positions", dependencies=[Depends(auth)])
    def positions():
        return {"positions": rt.positions(),
                "orders": rt.store.q("SELECT * FROM orders ORDER BY id DESC LIMIT 100")}

    @app.get("/api/equity", dependencies=[Depends(auth)])
    def equity():
        rows = rt.store.q("SELECT ts, equity_sar FROM equity_curve ORDER BY rowid DESC LIMIT 1500")
        return list(reversed(rows[::3] if len(rows) > 500 else rows))

    @app.get("/api/strategies", dependencies=[Depends(auth)])
    def strategies():
        return rt.registry.history()

    @app.get("/api/resources", dependencies=[Depends(auth)])
    def resources():
        import shutil
        db = rt.data_dir / "titan.db"
        return {"llm": rt.router.status(),
                "tokens_by_day": rt.store.q("SELECT substr(ts,1,10) day, tier, SUM(tokens_in+tokens_out) tokens "
                                            "FROM token_usage GROUP BY day, tier ORDER BY day DESC LIMIT 30"),
                "workers": {"max": rt.workforce.max_workers, "active": rt.workforce.stats()["active_now"]},
                "tasks_by_function": rt.store.q("SELECT function, COUNT(*) n, AVG(ms) avg_ms, SUM(status='error') errors, "
                                                "SUM(status='blocked') blocked FROM task_log GROUP BY function ORDER BY n DESC"),
                "cache_hits_session": rt.workforce.cache_hits,
                "db_mb": round(db.stat().st_size / 1e6, 2) if db.exists() else None,
                "disk_free_gb": round(shutil.disk_usage(rt.data_dir.resolve().anchor or "/").free / 1e9, 1),
                "cpu_count": os.cpu_count()}

    @app.get("/api/log", dependencies=[Depends(auth)])
    def log():
        return {"decisions": rt.store.q("SELECT * FROM decisions ORDER BY id DESC LIMIT 100"),
                "errors": rt.store.q("SELECT * FROM errors ORDER BY id DESC LIMIT 100")}

    @app.get("/api/notifications", dependencies=[Depends(auth)])
    def notifications():
        return rt.store.q("SELECT * FROM notifications ORDER BY id DESC LIMIT 100")

    @app.get("/api/permissions", dependencies=[Depends(auth)])
    def permissions():
        return {"permissions": {k: {"ar": v[0], "en": v[1]} for k, v in PERMISSIONS.items()},
                "matrix": {d["key"]: d["authorities"] for d in rt.departments()},
                "owner_only": ["enable_live_trading", "change_risk_limits", "release_kill_switch", "add_broker_keys"],
                "never": ["withdraw", "transfer"]}

    @app.get("/api/report", dependencies=[Depends(auth)])
    def report():
        return rt.store.get("last_exec_report") or rt.daily_report()

    @app.post("/api/kill", dependencies=[Depends(auth)])
    def kill(body: KillBody):
        rt.engage_kill(body.reason)
        closed = rt.flatten_all("emergency flatten") if body.flatten else []
        return {"kill_switch": True, "closed": closed}

    @app.post("/api/kill/release", dependencies=[Depends(auth)])
    def release(body: TokenBody):
        try:
            rt.release_kill(body.token)          # token re-entered: second factor of intent
        except PermissionError as e:
            raise HTTPException(403, str(e))
        return {"kill_switch": False}

    @app.post("/api/cycle", dependencies=[Depends(auth)])
    def run_cycle():
        return rt.cycle()

    return app
