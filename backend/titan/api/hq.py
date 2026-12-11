"""Data for the 3D virtual HQ (/api/hq).

Everything here is read from the runtime, the database or the official market
calendar. Nothing is invented: when a value is not measured, it is returned as
None / "not_configured" and the UI shows "غير متاح" / "غير مهيأ".

Floor layout is presentation only. It groups the 20 canonical departments
(titan.company.departments) on four office floors without changing the
structure, numbering or reporting lines (there are none between units).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from titan.adapters.registry import directory as broker_directory
from titan.market import calendar as cal

# Presentation grouping only: floor -> department keys (each of the 20 appears exactly once).
FLOORS: dict[int, dict] = {
    1: {"ar": "الاستراتيجيات والعمليات والبيانات", "en": "Strategy, operations & data",
        "units": ["strategy_lab", "backtesting", "portfolio", "monitoring", "data_eng"]},
    2: {"ar": "الأبحاث والتحليل", "en": "Research & analysis",
        "units": ["technical", "fundamental", "ai_forecast", "macro", "news"]},
    3: {"ar": "الأسواق والتداول", "en": "Markets & trading",
        "units": ["us_equities", "saudi_equities", "crypto", "options", "quant"]},
    4: {"ar": "الإدارة والمخاطر والحوكمة", "en": "Executive, risk & governance",
        "units": ["executive", "risk", "compliance", "security", "improvement"]},
}

# Which market session drives an office's lights. Departments not listed are not market-bound.
UNIT_MARKET = {"us_equities": "us_equities", "options": "us_options",
               "saudi_equities": "saudi_equities", "crypto": "crypto_spot"}

RECENT_MIN = 15          # an agent counts as "recently active" if it logged a task within this window
FEED_STALE_S = 300       # a crypto quote feed older than this is treated as a data outage


def _iso(dt):
    return dt.isoformat() if dt else None


def markets(rt, now: datetime | None = None) -> dict:
    """Per-market session state from the approved calendar + feed health.

    session: open | closed | calendar_incomplete (holiday table missing for the year -> not tradable)
    feed:    ok | stale | error | no_data_yet | delayed_eod | not_configured
    state:   the single value the building shows: open | closed | data_outage | not_configured
    """
    now = now or datetime.now(timezone.utc)
    b = rt.binance
    b_ok, b_err = getattr(b, "last_ok", None), getattr(b, "last_error", None)
    if b_err:
        crypto_feed = "error"
    elif b_ok is None:
        crypto_feed = "ok" if rt.quotes else "no_data_yet"
    else:
        crypto_feed = "ok" if (now - b_ok).total_seconds() <= FEED_STALE_S else "stale"
    us_err = getattr(rt.stooq, "last_error", None)
    free = getattr(rt, "free", None)
    if free is None:
        # No verified authorised Saudi data API, and the free delayed feed is not installed.
        saudi = ("not_configured", None, None, "no Saudi feed configured")
    else:
        sa_bars = [k for k in getattr(rt, "eq_bars", {}) if k.endswith(".SR")]
        saudi = ("error" if free.last_error and not sa_bars else ("delayed_eod" if sa_bars else "no_data_yet"),
                 free.name + " (delayed, monitoring only)", _iso(free.last_ok), free.last_error)
    feeds = {
        "crypto_spot": (crypto_feed, getattr(b, "host_used", None), _iso(b_ok), b_err),
        "us_equities": ("error" if us_err else ("delayed_eod" if rt.us_bars else "no_data_yet"),
                        getattr(rt, "us_source", type(rt.stooq).__name__) + " (delayed)", None, us_err),
        # Options need IB Gateway + a paper login on the owner's PC; not connected here.
        "us_options": ("not_configured", None, None, "IBKR not connected"),
        "saudi_equities": saudi,
    }
    out = {}
    for key, (feed, source, last_ok, err) in feeds.items():
        cal_key = "us_equities" if key == "us_options" else key
        s = cal.status(cal_key, now)
        session = "open" if s["open"] else ("calendar_incomplete" if not s["calendar_complete"] else "closed")
        if feed == "not_configured":
            state = "not_configured"
        elif feed in ("error", "stale"):
            state = "data_outage"
        elif session == "open":
            state = "open"
        else:
            state = "closed"
        out[key] = {"session": session, "feed": feed, "state": state, "source": source, "last_ok": last_ok,
                    "error": err, "local_date": s["local_date"], "calendar": "titan.market.calendar"}
    return out


def recent_agents(rt, minutes: int = RECENT_MIN, per_unit: int = 4) -> dict[str, list[dict]]:
    """Agents that actually logged a task in the last `minutes`, newest first, per department."""
    since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat(timespec="seconds")
    rows = rt.store.q(
        "SELECT t.dept, t.agent_code, t.function, t.status, t.summary, t.ts FROM task_log t "
        "JOIN (SELECT agent_code, MAX(id) mid FROM task_log WHERE ts >= ? GROUP BY agent_code) m ON t.id = m.mid "
        "ORDER BY t.id DESC", (since,))
    running = {a["agent"] for a in rt.workforce.active_now()}
    out: dict[str, list[dict]] = {}
    for r in rows:
        lst = out.setdefault(r["dept"], [])
        if len(lst) < per_unit:
            lst.append({"code": r["agent_code"], "function": r["function"], "status": r["status"],
                        "summary": (r["summary"] or "")[:200], "ts": r["ts"], "running": r["agent_code"] in running})
    # agents running right now but without a finished task yet
    for a in rt.workforce.active_now():
        for d in rt.departments():
            if any(a["function"] == ro["function"] for ro in d["roles"]):
                lst = out.setdefault(d["key"], [])
                if len(lst) < per_unit and not any(x["code"] == a["agent"] for x in lst):
                    lst.insert(0, {"code": a["agent"], "function": a["function"], "status": "running",
                                   "summary": "", "ts": None, "running": True})
                break
    return out


def last_review(rt) -> dict | None:
    """Most recent five-reviewer board decision as recorded in the decisions table, or None."""
    row = rt.store.q("SELECT id, ts, subject, outcome, detail FROM decisions WHERE kind='review_board' "
                     "ORDER BY id DESC LIMIT 1")
    if not row:
        return None
    r = row[0]
    try:
        detail = json.loads(r["detail"] or "{}")
    except ValueError:
        return {"id": r["id"], "ts": r["ts"], "subject": r["subject"], "outcome": r["outcome"], "parse_error": True}
    v = detail.get("verdict") or {}
    slots = v.get("slots") or {}
    seats = [{"slot": k, "lens": s.get("lens"), "approve": bool(s.get("approve")), "notes": s.get("notes") or [],
              "veto_lens": s.get("lens") in ("risk", "statistics", "data_quality")}
             for k, s in sorted(slots.items())]
    p = detail.get("proposal") or {}
    return {"id": r["id"], "ts": r["ts"], "subject": r["subject"], "outcome": r["outcome"],
            "approved": v.get("approved"), "yes": v.get("yes"), "no": v.get("no"), "vetoes": v.get("vetoes") or [],
            "seats": seats, "reviewers": v.get("revealed_reviewers") or {},
            "proposal": {k: p.get(k) for k in ("symbol", "side", "entry", "stop", "take")},
            # The board's schema records approve/reject only; there is no "request more evidence" vote.
            "request_more_evidence": None,
            "source": "decisions(kind=review_board)"}


def snapshot(rt) -> dict:
    org = {d["key"]: d for d in rt.departments()}
    recent = recent_agents(rt)
    floors = []
    for n, f in FLOORS.items():
        floors.append({"floor": n, "ar": f["ar"], "en": f["en"], "units": f["units"]})
    units = {}
    for k, d in org.items():
        active, act = d.get("active_now", 0), d.get("activated", 0)
        state = ("running" if active else "error" if d.get("last_status") == "error" else
                 "blocked" if d.get("last_status") == "blocked" else "idle" if act else "never_activated")
        units[k] = {"key": k, "num": d["num"], "ar": d["ar"], "en": d["en"], "manager_ar": d["manager_ar"],
                    "manager_en": d["manager_en"], "registered": d["registered"], "active_now": active,
                    "activated": act, "tasks": d.get("tasks", 0), "errors": d.get("errors", 0), "state": state,
                    "last_ts": d.get("last_ts"), "last_summary": (d.get("last_summary") or "")[:200],
                    "market": UNIT_MARKET.get(k), "recent_agents": recent.get(k, [])}
    return {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "mode": "PAPER", "kill_switch": rt.state.kill_switch, "floors": floors, "units": units,
            "markets": markets(rt), "brokers": broker_directory(rt), "review": last_review(rt), "recent_window_min": RECENT_MIN,
            "sources": {"units": "titan.company.departments + task_log", "markets": "titan.market.calendar + feeds",
                        "review": "decisions(kind=review_board)", "brokers": "titan.adapters.registry"}}
