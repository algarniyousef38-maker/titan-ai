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
import time
from urllib.parse import urlparse
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, StringConstraints

from titan.adapters import registry as brokers
from titan.company.departments import DEPARTMENTS, PERMISSIONS
from titan.company.runtime import ACCOUNT, CompanyRuntime
from titan.config import IBKR_OPTIONS_MAX_SAR, PLANNING_CAPITAL_SAR
from titan.unified.execution import paper_trading_enabled
from titan.unified.sessions import MarketSessionManager

DASH = Path(__file__).resolve().parents[3] / "dashboard" / "index.html"
CMDS = DASH.with_name("commands.html")
STATIC = DASH.with_name("static")
STATIC_TYPES = {".js": "text/javascript", ".glb": "model/gltf-binary", ".json": "application/json",
                ".md": "text/plain; charset=utf-8", ".txt": "text/plain; charset=utf-8", ".png": "image/png",
                ".jpg": "image/jpeg", ".webp": "image/webp"}


SESSION_COOKIE = "titan_session"
SESSION_TTL_S = 12 * 3600
MAX_FAILS, LOCKOUT_S = 10, 300          # per client IP
MAX_GLOBAL_FAILS = 100                   # all clients together, same window
GLOBAL_KEY = "*all*"


class TokenBody(BaseModel):
    token: str


class KillBody(BaseModel):
    reason: str = "owner pressed emergency stop"
    flatten: bool = False


def _canon(s: str) -> str:
    from titan.unified.symbols import SymbolError, canonical
    try:
        return canonical(s)
    except SymbolError:
        return s


class CEOQuestion(BaseModel):
    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    department: Annotated[str, StringConstraints(max_length=64)] | None = None


def create_app(rt: CompanyRuntime, start_loop: bool = True, every_s: int = 60, cloud: bool = False,
               session_store=None, trusted_proxies: list[str] | None = None) -> FastAPI:
    stop = threading.Event()

    @asynccontextmanager
    async def lifespan(_app):
        if start_loop:
            threading.Thread(target=rt.run_forever, args=(every_s, stop), daemon=True, name="company-loop").start()
        yield
        stop.set()
        rt.workforce.shutdown()

    app = FastAPI(title="TITAN CAPITAL AI", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    if trusted_proxies:
        # X-Forwarded-For is honoured ONLY when the socket peer is one of these proxies; from anyone
        # else it is ignored, so a client cannot pick the IP its login lockout is counted against.
        from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=list(trusted_proxies))
    extra = [h.strip().lower() for h in os.environ.get("TITAN_ALLOWED_HOSTS", "").split(",") if h.strip()]
    allowed_hosts = {"127.0.0.1", "localhost", "[::1]", "testserver", *extra}

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.headers.get("host") or "").lower().rsplit(":", 1)[0] if not (request.headers.get("host") or "").startswith("[") \
            else (request.headers.get("host") or "").lower().split("]")[0] + "]"
        if host not in allowed_hosts:                       # DNS-rebinding / stray proxy protection
            return JSONResponse({"detail": "host not allowed"}, 421)
        origin = request.headers.get("origin")
        if origin and urlparse(origin).hostname not in {h.strip("[]") for h in allowed_hosts}:
            return JSONResponse({"detail": "origin not allowed"}, 403)
        resp = await call_next(request)
        # Static UI assets (no secrets) may be cached briefly; everything else, never.
        resp.headers["Cache-Control"] = "private, max-age=3600" if request.url.path.startswith("/static/") else "no-store"
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        if cloud:                                            # public HTTPS host: pin TLS in the browser
            resp.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self' blob:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        return resp

    from titan.security.sessions import from_env as _sessions_from_env
    sessions = session_store if session_store is not None else _sessions_from_env()

    def _ip(request: Request) -> str:
        return request.client.host if request.client else "?"

    def _guarded(fn, *a):
        try:
            return fn(*a)
        except HTTPException:
            raise
        except Exception:  # noqa: BLE001 - session store down: fail closed, nobody gets in
            raise HTTPException(503, "session store unavailable")

    def _check_token(request: Request, token: str) -> None:
        ip = _ip(request)
        if (_guarded(sessions.failures, ip, LOCKOUT_S) >= MAX_FAILS
                or _guarded(sessions.failures, GLOBAL_KEY, LOCKOUT_S) >= MAX_GLOBAL_FAILS):
            raise HTTPException(429, "too many failed attempts; wait 5 minutes")
        if not rt.verify_owner(token):
            _guarded(sessions.fail, ip, LOCKOUT_S)
            _guarded(sessions.fail, GLOBAL_KEY, LOCKOUT_S)   # caps guessing even across many source IPs
            raise HTTPException(401, "owner token required")

    def _session_ok(sid: str | None) -> bool:
        return bool(sid) and _guarded(sessions.valid, sid)

    def auth(request: Request, x_titan_token: str = Header(default="")):
        """Owner only. Either the X-Titan-Token header (scripts/API clients) or the HttpOnly session
        cookie set by /api/login. Cookie-authenticated writes also need X-Titan-CSRF: a cross-site
        page cannot add that header without a CORS preflight, which this app never grants."""
        if x_titan_token:
            return _check_token(request, x_titan_token)
        if _session_ok(request.cookies.get(SESSION_COOKIE)):
            if request.method not in ("GET", "HEAD") and request.headers.get("x-titan-csrf") != "1":
                raise HTTPException(403, "missing CSRF header")
            return None
        _check_token(request, "")

    @app.post("/api/login")
    def login(request: Request, body: TokenBody):
        _check_token(request, body.token)
        sid = _guarded(sessions.create, SESSION_TTL_S)
        rt.store.decision("owner_login", "", "ok", {"ip": _ip(request), "sessions": sessions.kind})
        resp = JSONResponse({"ok": True, "expires_in_s": SESSION_TTL_S})
        resp.set_cookie(SESSION_COOKIE, sid, max_age=SESSION_TTL_S, httponly=True, secure=cloud, samesite="strict",
                        path="/")
        return resp

    @app.post("/api/logout")
    def logout(request: Request):
        _guarded(sessions.drop, request.cookies.get(SESSION_COOKIE))
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    @app.get("/api/session")
    def session(request: Request):
        """Is this browser logged in? Never 401, so the login page loads without console errors."""
        return {"authenticated": _session_ok(request.cookies.get(SESSION_COOKIE)), "mode": "PAPER"}

    @app.get("/", include_in_schema=False)
    def index():
        return FileResponse(DASH)

    @app.get("/commands", include_in_schema=False)
    def commands_page():
        return FileResponse(CMDS)

    @app.get("/static/{path:path}", include_in_schema=False)
    def static(path: str):
        """Public, non-secret UI assets (Three.js, licensed 3D models). Whitelisted types; no traversal."""
        f = (STATIC / path).resolve()
        if STATIC.resolve() not in f.parents or not f.is_file() or f.suffix.lower() not in STATIC_TYPES:
            raise HTTPException(404, "not found")
        resp = FileResponse(f, media_type=STATIC_TYPES[f.suffix.lower()])
        return resp

    @app.get("/api/hq", dependencies=[Depends(auth)])
    def hq():
        """3D HQ snapshot: units + recent measured activity, market sessions, last review board."""
        from titan.api import hq as hqdata
        return hqdata.snapshot(rt)

    cmd_cache: dict = {"at": 0.0, "data": None, "last_ok": None}

    @app.get("/api/commands", dependencies=[Depends(auth)])
    def commands(refresh: bool = False):
        """GitHub command queue, read live from GitHub (cached 60s).
        Needs a read-only token in Credential Manager (github_token) or
        TITAN_GITHUB_TOKEN. Without one: configured=false, no made-up data."""
        from titan.ops import commands as ops
        if not refresh and cmd_cache["data"] is not None and time.time() - cmd_cache["at"] < 60:
            return cmd_cache["data"]
        token = os.environ.get("TITAN_GITHUB_TOKEN")
        if not token and rt.secrets_has("github_token"):
            try:
                token = rt._secrets.get("github_token")
            except Exception:  # noqa: BLE001
                token = None
        if not token:
            data = {"configured": False, "repo": ops.REPO, "last_ok": cmd_cache["last_ok"],
                    "reason": "github_token not set (scripts\\set-secret.ps1 github_token)"}
        else:
            try:
                data = ops.snapshot(ops.GitHub(token=token))
                cmd_cache["last_ok"] = data["checked_at"]
                data["last_ok"] = data["checked_at"]
                data["ok"] = True
            except Exception as e:  # noqa: BLE001 - report, never leak the token
                data = {"configured": True, "ok": False, "repo": ops.REPO, "last_ok": cmd_cache["last_ok"],
                        "error": str(e).replace(token, "***")[:300]}
        cmd_cache.update(at=time.time(), data=data)
        return data

    @app.get("/api/health")
    def health():
        try:
            db_ok = rt.store.ping()
        except Exception:  # noqa: BLE001
            db_ok = False
        return {"ok": db_ok, "running": rt.running, "cycle": rt.cycle_no, "mode": "PAPER",
                "deployment": "cloud" if cloud else "local", "db": getattr(rt.store, "backend", "sqlite"),
                "sessions": sessions.kind, "kill_switch": rt.state.kill_switch}

    @app.get("/api/overview", dependencies=[Depends(auth)])
    def overview():
        ws = rt.workforce.stats()
        rep = rt.risk_report()
        ct = rt.trade_pnls()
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
            "evidence": evidence(),
        }

    def evidence():
        fn = {r["function"]: r for r in rt.store.q(
            "SELECT function, SUM(status='ok') ok, SUM(status='blocked') blocked, SUM(status='error') err, MAX(ts) last "
            "FROM task_log GROUP BY function")}
        all_fns = sorted(rt.handlers)
        sid, _, _ = rt.registry.champion()
        ver = rt.store.one("SELECT version FROM strategies WHERE id=?", (sid,))
        return {
            "venue": rt.execution_venue, "venue_ok": rt.venue_ok, "venue_error": rt.venue_error,
            "reconciliation_ok": rt.state.accounts[ACCOUNT].reconciliation_ok,
            "unknown_orders": len(rt.unknown_orders()),
            "market_data": {"source": getattr(rt.binance, "host_used", None),
                            "last_ok": (lambda t: t.isoformat() if t else None)(getattr(rt.binance, "last_ok", None)),
                            "last_error": getattr(rt.binance, "last_error", None)},
            "strategy": {"name": "trend_rsi", "version": ver, "auto_promotion": False},
            "functions_working": [f for f in all_fns if (fn.get(f) or {}).get("ok")],
            "functions_blocked": [f for f in all_fns if (fn.get(f) or {}).get("blocked") and not (fn.get(f) or {}).get("ok")],
            "functions_not_run": [f for f in all_fns if f not in fn],
            "stops_are_polled_not_resting": True,
            "pnl_is_simulated_net_of_modelled_fees": True,
        }

    @app.get("/api/departments", dependencies=[Depends(auth)])
    def departments():
        return rt.departments()

    @app.get("/api/org", dependencies=[Depends(auth)])
    def org():
        """Canonical organisation (titan.company.departments) + measured activity. No reporting lines are
        defined in the canonical registry, so none are returned; the owner is the only role above the units."""
        units = []
        for d in rt.departments():
            active, act = d.get("active_now", 0), d.get("activated", 0)
            state = ("running" if active else "error" if d.get("last_status") == "error" else
                     "blocked" if d.get("last_status") == "blocked" else "idle" if act else "never_activated")
            units.append({**d, "id": d["key"], "parent": None, "state": state})
        return {"source": "titan.company.departments (canonical)", "reporting_lines": None,
                "owner": {"id": "owner", "ar": "المالك", "en": "Owner", "human": True,
                          "owner_only": ["enable_live_trading", "change_risk_limits", "release_kill_switch",
                                         "add_broker_keys"]},
                "units": units, "total_registered": sum(u["registered"] for u in units),
                "llm": rt.router.status() if hasattr(rt.router, "status") else None}

    @app.get("/api/departments/{key}/agents", dependencies=[Depends(auth)])
    def dept_agents(key: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0, le=100_000)):
        if key not in {d["key"] for d in rt.departments()}:
            raise HTTPException(404, "unknown unit")
        rows = rt.store.q("SELECT code, role, function, tasks_done, errors, last_active FROM agents WHERE dept=? "
                          "ORDER BY (last_active IS NULL), last_active DESC, id LIMIT ? OFFSET ?",
                          (key, limit, offset))
        tasks = rt.store.q("SELECT ts, agent_code, function, status, ms, summary FROM task_log WHERE dept=? "
                           "ORDER BY id DESC LIMIT 30", (key,))
        fns = sorted({r["function"] for d in rt.departments() if d["key"] == key for r in d["roles"]})
        ph = ",".join("?" * len(fns)) or "''"
        models = rt.store.q(f"SELECT model, tier, COUNT(*) calls, MAX(ts) last FROM token_usage WHERE purpose IN ({ph}) "
                            "GROUP BY model, tier", tuple(fns))
        return {"agents": rows, "recent_tasks": tasks, "functions": fns, "models_verified": models,
                "queued": None,                     # the worker pool exposes no per-unit queue: unavailable
                "decisions": rt.store.q("SELECT ts, kind, subject, outcome FROM decisions WHERE kind LIKE ? "
                                        "ORDER BY id DESC LIMIT 10", (f"%{key}%",))}

    @app.get("/api/markets", dependencies=[Depends(auth)])
    def markets():
        q = {s: {"bid": float(v.bid), "ask": float(v.ask), "spread_bps": float(v.spread_bps), "ts": v.ts.isoformat()}
             for s, v in rt.quotes.items()}
        from titan.market import calendar as cal
        return {
            "sessions": {k: cal.status(k) for k in cal.SPECS},
            "crypto": {"source": rt.binance.host_used, "last_error": rt.binance.last_error, "quotes": q,
                       "forecasts": rt.forecasts, "bars_quality": {k: {"ok": v[0], "issue": v[1]} for k, v in rt.bars_ok.items()}},
            "us": {"source": type(rt.stooq).__name__ + " (delayed EOD)", "last": {s: {"close": float(b[-1].close), "date": b[-1].ts.date().isoformat()}
                                                            for s, b in rt.us_bars.items()}, "last_error": rt.stooq.last_error},
            "saudi": {"source": (getattr(rt.free, "name", None) or "not configured") + " (delayed, research only)",
                      "last": {s: {"close": float(b[-1].close), "date": b[-1].ts.date().isoformat(),
                                   "symbol": _canon(s), "currency": "SAR"}
                               for s, b in rt.eq_bars.items() if s.upper().endswith(".SR")},
                      "last_error": getattr(rt.free, "last_error", None)},
            "us_unified": {s: {"close": float(b[-1].close), "date": b[-1].ts.date().isoformat(), "symbol": _canon(s),
                               "currency": "USD"} for s, b in rt.us_bars.items()},
            "unified_sessions": MarketSessionManager().all(),
            "brokers": {b["key"]: b["detail_en"] for b in brokers.directory(rt)},
            "broker_directory": brokers.directory(rt),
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
                "tokens_by_day": rt.store.q("SELECT substr(ts,1,10) AS day, tier, SUM(tokens_in+tokens_out) tokens "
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

    @app.get("/api/research", dependencies=[Depends(auth)])
    def research():
        import json as _j
        from titan.research import lab
        exps = rt.store.q("SELECT id, created, hypothesis, dataset_hash, code_hash, seed, chosen, holdout, baselines, "
                          "stress, trials, verdict, notes FROM lab_experiment ORDER BY id DESC LIMIT 60")
        for e in exps:
            for k in ("chosen", "holdout", "baselines", "stress"):
                e[k] = _j.loads(e[k]) if e[k] else None
        return {"catalog": [{"key": h.key, "ar": h.title_ar, "en": h.title_en, "source": h.source, "assumptions": h.assumptions,
                             "data": h.data, "falsify": h.falsify, "tradable_now": h.tradable_now,
                             "available": "crypto_daily" in h.needs} for h in lab.CATALOG],
                "datasets": rt.store.q("SELECT hash, created, source, symbols, interval, start, \"end\", bars, gaps, provenance "
                                       "FROM lab_dataset ORDER BY created DESC LIMIT 10"),
                "experiments": exps,
                "markets": list(lab.MARKETS),
                "ranking": lab.rank_candidates({e["hypothesis"]: e for e in reversed(exps)})}

    @app.post("/api/research/run", dependencies=[Depends(auth)])
    def research_run():
        f = rt.workforce.submit("research.run", use_cache=False, seed=rt.rng.randrange(1 << 30))
        return {"queued": True, "done": f.done()}

    @app.get("/api/research/markets", dependencies=[Depends(auth)])
    def research_markets():
        """Multi-market lab (Saudi, US, crypto): latest stored report + run history. Research only."""
        from titan.research import markets as MK
        return {"protocol": MK.PROTOCOL_VERSION, "runs": MK.latest_runs(rt.store), "latest": MK.latest_report(rt.store),
                "forward": (fw := MK.forward_performance(MK.forward_rows(rt.store))),
                "readiness": MK.readiness(MK.latest_report(rt.store), fw),
                "hypotheses": [{"key": h.key, "ar": h.ar, "source": h.source} for h in MK.HYPOTHESES]}

    @app.post("/api/research/markets/run", dependencies=[Depends(auth)])
    def research_markets_run():
        f = rt.workforce.submit("research.markets", use_cache=False)
        return {"queued": True, "done": f.done()}

    @app.get("/api/unified/sessions", dependencies=[Depends(auth)])
    def unified_sessions():
        return MarketSessionManager().all()

    @app.get("/api/unified/providers", dependencies=[Depends(auth)])
    def unified_providers():
        return {"providers": rt.data_router.status(), "paper_trading": paper_trading_enabled(),
                "live_routing": "not available in code"}

    @app.get("/api/unified/quote", dependencies=[Depends(auth)])
    def unified_quote(symbol: str = Query(..., max_length=20)):
        from titan.unified.data import ProviderError
        from titan.unified.symbols import SymbolError
        try:
            r = rt.data_router.get_quote(symbol)
        except SymbolError as e:
            raise HTTPException(400, str(e))
        except ProviderError as e:
            raise HTTPException(503, str(e)[:300])
        return {"quote": r.value.to_dict(), "provider": r.provider, "delayed": r.delayed, "skipped": r.skipped}

    @app.get("/api/reports/markets", dependencies=[Depends(auth)])
    def markets_report():
        from titan.market.report import collect

        try:
            return collect(rt)
        except TimeoutError:
            raise HTTPException(504, "انتهت مهلة جلب تقرير الأسواق.") from None

    @app.post("/api/ceo/ask", dependencies=[Depends(auth)])
    def ceo_ask(body: CEOQuestion):
        from titan.llm import ceo

        if body.department is not None and body.department not in {d.key for d in DEPARTMENTS}:
            raise HTTPException(422, "القسم المحدد غير موجود.")
        key = os.environ.get("TITAN_SECRET_OPENAI_API_KEY") or os.environ.get("OPENAI_API_KEY")
        if not key:
            raise HTTPException(503, "مفتاح OpenAI غير مهيأ على الخادم.")
        try:
            report = markets_report()
        except HTTPException as exc:
            if exc.status_code != 504:
                raise
            report = {"status": "unavailable", "reason": exc.detail}
        try:
            return ceo.answer(key, body.question, body.department, report, rt.workforce.dept_stats())
        except ceo.CEOUnavailable:
            raise HTTPException(502, "تعذّر الحصول على رد من OpenAI. حاول مرة أخرى.") from None

    @app.get("/api/report", dependencies=[Depends(auth)])
    def report():
        return rt.store.get("last_exec_report") or rt.daily_report()

    @app.post("/api/kill", dependencies=[Depends(auth)])
    def kill(body: KillBody):
        rt.engage_kill(body.reason)
        closed = rt.flatten_all("emergency flatten") if body.flatten else []
        return {"kill_switch": True, "closed": closed}

    @app.post("/api/kill/release", dependencies=[Depends(auth)])
    def release(request: Request, body: TokenBody):
        _check_token(request, body.token)         # token re-entered even with a session; failures count
        try:
            rt.release_kill(body.token)          # token re-entered: second factor of intent
        except PermissionError as e:
            raise HTTPException(403, str(e))
        return {"kill_switch": False}

    @app.get("/api/runner", dependencies=[Depends(auth)])
    def runner_status():
        """Local /titan command runner: health, queue, current job, events, log tail.
        Read from the runner's own status file; nothing is filled in."""
        from titan.ops.runner import health
        return health()

    @app.post("/api/cycle", dependencies=[Depends(auth)])
    def run_cycle():
        return rt.cycle(blocking=False)

    return app
