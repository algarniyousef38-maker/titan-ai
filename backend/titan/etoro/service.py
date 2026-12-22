"""Coordinates the eToro link: connection check, market discovery, research, AI review, paper desk, report.

Runs in its own thread so a slow or rate-limited eToro call never delays the company's trading cycle.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from titan.etoro import strategies as strat
from titan.etoro.client import EtoroAuthError, EtoroClient, EtoroError
from titan.domain.models import Market
from titan.etoro.desk import PaperDesk, markets_from_env
from titan.etoro.universe import BY_SYMBOL, CLASS_AR, COSTS, GATES, UNIVERSE, classify
from titan.llm.team import AITeam
from titan.market import calendar as mcal
from titan.store.db import iso

AUTH_RETRY = timedelta(hours=1)
DAILY = timedelta(hours=24)
REVIEW_TTL = timedelta(days=30)


def allocation_from_env() -> Decimal:
    try:
        v = Decimal(os.environ.get("TITAN_ETORO_PAPER_SAR") or "0")
    except InvalidOperation:
        raise ValueError("TITAN_ETORO_PAPER_SAR must be a number") from None
    if not v.is_finite() or v < 0:
        raise ValueError("TITAN_ETORO_PAPER_SAR must be zero or more")
    return v


def client_from(secrets) -> EtoroClient:
    def get(name):
        try:
            return secrets.get(name) if secrets and secrets.has(name) else None
        except Exception:  # noqa: BLE001 - credential store unavailable: not configured
            return None
    return EtoroClient(get("etoro_user_key"), get("etoro_api_key"),
                       proxy_auth=os.environ.get("TITAN_ETORO_PROXY_AUTH") == "1")


class EtoroService:
    def __init__(self, rt, client: EtoroClient | None = None, allocation: Decimal | None = None,
                 team: AITeam | None = None, markets: frozenset[Market] | None = None):
        self.rt, self.store = rt, rt.store
        self.client = client or client_from(rt._secrets)
        self.team = team or AITeam(rt.store, rt._secrets)
        self.desk = PaperDesk(rt, self.client, allocation_from_env() if allocation is None else allocation,
                              markets_from_env() if markets is None else markets)
        self.busy: set[str] = set()
        self._lock = threading.Lock()
        self.code_hash = hashlib.sha256((inspect.getsource(strat) + json.dumps(
            [repr(UNIVERSE), COSTS, {k: sorted(v) for k, v in GATES.items()}])).encode()).hexdigest()[:12]
        self.desk.ids = self._ids()

    def _ids(self) -> dict[str, int]:
        return {s: v["id"] for s, v in (self.store.get("etoro:markets", {}).get("universe") or {}).items() if v.get("id")}

    def _age_ok(self, key: str, ttl: timedelta) -> bool:
        ts = (self.store.get(key) or {}).get("ts")
        return bool(ts) and datetime.now(timezone.utc) - datetime.fromisoformat(ts) < ttl

    @property
    def connected(self) -> bool:
        return self.store.get("etoro:status", {}).get("state") == "connected" and self.client.configured

    # ------------------------------------------------------------ connection
    def connect(self) -> dict:
        st: dict = {"ts": iso(), "state": "not_configured", "catalog": None, "scopes": None, "error": None}
        try:
            st["catalog"] = self.client.catalog()          # public: proves the official server is reachable
        except EtoroError as e:
            st.update(state="unreachable", error=str(e))
        if self.client.configured:
            try:
                st["scopes"] = self.client.scopes()
                st["state"] = "connected"
            except EtoroAuthError as e:
                st.update(state="auth_failed", error=str(e))
            except EtoroError as e:
                st.update(state="error", error=str(e))
        self.store.put("etoro:status", st)
        self.store.decision("etoro_link", "etoro", st["state"], {"error": st["error"], "scopes": st["scopes"]})
        return st

    # ------------------------------------------------------------ markets
    def discover(self) -> dict:
        if not self.connected:
            raise EtoroAuthError("eToro is not connected", 401, "NotConnected")
        types = self.client.instrument_types()
        items, complete = self.client.instruments()
        counts: dict[str, dict] = {}
        rows, by_symbol = [], {}
        for x in items:
            # The live search omits instrumentTypeID/instrumentType; the asset class carries the same ids.
            name = types.get(x.get("internalAssetClassId")) or x.get("internalAssetClassName") or "?"
            if x.get("isDelisted") or x.get("isHiddenFromClient") or not x.get("internalSymbolFull"):
                continue
            cls = classify(name)
            c = counts.setdefault(name, {"cls": cls, "listed": 0, "tradable": 0})
            c["listed"] += 1
            ok = bool(x.get("isCurrentlyTradable") and x.get("isBuyEnabled"))
            c["tradable"] += ok
            row = [x["instrumentId"], x.get("internalSymbolFull") or "", x.get("displayname") or "", cls,
                   x.get("internalExchangeName") or "", ok]
            rows.append(row)
            by_symbol[row[1].upper()] = row
        uni = {}
        for a in UNIVERSE:
            r = by_symbol.get(a.etoro.upper())
            uni[a.etoro] = {"id": r[0], "tradable": r[5]} if r and r[3] == a.cls else {"id": None, "tradable": False}
        data = {"ts": iso(), "complete": complete, "total": len(rows), "types": counts, "universe": uni}
        self.store.put("etoro:instruments", rows)
        self.store.put("etoro:markets", data)
        self.desk.ids = self._ids()
        return data

    def search(self, q: str = "", cls: str = "", limit: int = 100) -> list[dict]:
        q = q.strip().lower()
        out = []
        for i, sym, name, c, ex, ok in self.store.get("etoro:instruments", []):
            if (not cls or c == cls) and (not q or q in sym.lower() or q in name.lower()):
                out.append({"id": i, "symbol": sym, "name": name, "cls": c, "exchange": ex, "tradable": ok})
                if len(out) >= limit:
                    break
        return out

    # ------------------------------------------------------------ research
    def bars(self, asset) -> list:
        """Closed daily bars: eToro when connected and listed, else the free delayed feed."""
        out, iid = [], self.desk.ids.get(asset.etoro)
        if self.connected and iid:
            try:
                out = self.client.daily_bars(iid)
            except EtoroError as e:
                self.store.error("etoro", f"candles {asset.etoro}: {e}")
        if not out:
            if self.rt.free is None:
                raise ValueError("no data source")
            out = self.rt.free.bars(asset.yahoo, "10y")
        today = datetime.now(timezone.utc).date()
        return [b for b in out if b.ts.astimezone(timezone.utc).date() < today]

    def research(self) -> dict:
        def one(a):
            try:
                b = self.bars(a)
                return a, strat.evaluate_asset(b, COSTS[a.cls]), strat.analyse(b, a.cls), None
            except Exception as e:  # noqa: BLE001 - one missing asset must not hide the rest
                return a, None, None, f"{type(e).__name__}: {str(e)[:120]}"
        with ThreadPoolExecutor(4) as ex:
            done = list(ex.map(one, UNIVERSE))
        good = {a.etoro: r for a, r, _, e in done if e is None}
        board = strat.scoreboard(good, GATES)
        assets = []
        for a, r, an, e in done:
            row = {"symbol": a.etoro, "ar": a.name_ar, "cls": a.cls, "error": e}
            if e is None:
                row.update(analysis=an, start=r["start"], oos_start=r["oos_start"], end=r["end"], bars=r["bars"],
                           oos={k: strat._public(v["oos"]) for k, v in r["strategies"].items()},
                           buy_hold=strat._public(r["buy_hold"]))
            assets.append(row)
        data = {"ts": iso(), "code": self.code_hash, "scoreboard": board, "assets": assets,
                "sources": sorted({x["analysis"]["source"] for x in assets if not x["error"]}),
                "costs": {k: {"side_bps": v[0], "carry_bps_day": v[1]} for k, v in COSTS.items()}}
        self.store.put("etoro:research", data)
        self.store.decision("etoro_research", "strategies", "done",
                            {"scoreboard": board, "sources": data["sources"], "failed": [x["symbol"] for x in assets if x["error"]]})
        return data

    def review(self) -> dict:
        """Ask the AI team about the current scoreboard and keep the answers for this strategy code."""
        r = self.store.get("etoro:research")
        if not r:
            raise ValueError("run the research first")
        ans = self.team.consult("اعتماد استراتيجيات eToro للتداول الورقي",
                                {"scoreboard": r["scoreboard"], "costs": r["costs"], "data_sources": r["sources"],
                                 "method": inspect.getdoc(strat)}, [x["key"] for x in r["scoreboard"]])
        rec = {"ts": iso(), "code": r["code"], "seats": ans}
        self.store.put("etoro:review_attempt", rec)
        if ans["chatgpt"]["status"] == "answered":
            self.store.put("etoro:review", rec)
        return rec

    def adoption(self) -> dict[str, str]:
        """strategy -> adopted | failed_backtest | market_off | awaiting_chatgpt | rejected_by_chatgpt"""
        r, rev = self.store.get("etoro:research"), self.store.get("etoro:review", {})
        if not r or r["code"] != self.code_hash:
            return {}
        valid = rev.get("code") == self.code_hash and self._age_ok("etoro:review", REVIEW_TTL)
        votes = rev["seats"]["chatgpt"]["verdicts"] if valid else {}
        return {x["key"]: "failed_backtest" if not x["approved_for_paper"]
                else "market_off" if not self._entry_markets(x)
                else "awaiting_chatgpt" if x["key"] not in votes
                else "adopted" if votes[x["key"]] == "approve" else "rejected_by_chatgpt" for x in r["scoreboard"]}

    def _entry_markets(self, row: dict) -> set[str]:
        """Switched-on markets in which this strategy passed on its own."""
        return {m for m, v in row.get("markets", {}).items() if v["approved"]} & {m.value for m in self.desk.markets}

    def _bar_current(self, symbol: str, day: str) -> bool:
        """Entries need the newest closed bar: the last NYSE session for US symbols, two days for crypto."""
        d, today = datetime.fromisoformat(day).date(), datetime.now(timezone.utc).date()
        if BY_SYMBOL[symbol].market != Market.US_EQUITY:
            return (today - d).days <= 2
        last = today - timedelta(days=1)
        while not mcal.is_trading_day("us_equities", last):
            last -= timedelta(days=1)
        return d >= last

    def _research_due(self) -> bool:
        if not self._age_ok("etoro:research", DAILY):
            return True
        if Market.US_EQUITY not in self.desk.markets or self._age_ok("etoro:research", timedelta(hours=1)):
            return False
        return any(not x["error"] and BY_SYMBOL[x["symbol"]].market == Market.US_EQUITY
                   and not self._bar_current(x["symbol"], x["analysis"]["date"]) for x in self.store.get("etoro:research")["assets"]
                   if x["symbol"] in BY_SYMBOL)

    def trade(self) -> dict:
        r = self.store.get("etoro:research") or {"assets": [], "scoreboard": []}
        an, ok = {}, {x["key"]: self._entry_markets(x) for x in r["scoreboard"]}
        for x in r["assets"]:
            a = BY_SYMBOL.get(x["symbol"])
            if a and a.market and not x["error"] and x["analysis"]["source"] == "etoro" and \
                    self._bar_current(a.etoro, x["analysis"]["date"]):
                an[a.etoro] = {**x["analysis"], "entries": [k for k, v in ok.items() if a.market.value in v]}
        return self.desk.step(an, [k for k, v in self.adoption().items() if v == "adopted"])

    # ------------------------------------------------------------ report
    def blockers(self) -> list[str]:
        out, st = [], self.store.get("etoro:status", {}).get("state")
        if not self.client.configured:
            out.append("مفتاح eToro غير محفوظ على هذا الجهاز (etoro_user_key).")
        elif st == "auth_failed":
            out.append("eToro ترفض المفتاح الحالي. أنشئ User Key جديدًا للحساب التجريبي بصلاحية القراءة فقط.")
        if not self.desk.enabled:
            out.append("لم يُحدَّد مبلغ ورقي لحساب eToro (TITAN_ETORO_PAPER_SAR) ضمن سقف 5,000 ريال.")
        for s in self.team.status()["seats"]:
            if s["key"] != "claude" and s["state"] != "ready":
                out.append(f"{s['name']}: " + ("لا يوجد مفتاح API." if s["state"] == "not_configured"
                                               else "يحتاج موافقتك على خدمة مدفوعة (TITAN_AI_TEAM=1)."))
        return out

    def report(self) -> dict:
        r, mk, d = self.store.get("etoro:research"), self.store.get("etoro:markets"), self.desk.status()
        state = {"connected": "متصل", "auth_failed": "المفتاح مرفوض", "not_configured": "غير مهيأ",
                 "unreachable": "تعذر الوصول", "error": "خطأ"}.get(self.store.get("etoro:status", {}).get("state"), "لم يُفحص بعد")
        lines = [f"الربط مع eToro: {state}.",
                 f"الأسواق المكتشفة من eToro: {mk['total']} أداة." if mk else "الأسواق المكتشفة من eToro: غير متاح."]
        if r:
            ad = self.adoption()
            ok = [x["ar"] for x in r["scoreboard"] if x["approved_for_paper"]]
            up = [x["ar"] for x in r["assets"] if not x["error"] and x["analysis"]["trend"] == "up"]
            lines += [f"الاختبار التاريخي ({'، '.join(r['sources'])}): اجتازه {len(ok)} من {len(r['scoreboard'])}"
                      + (f" ({'، '.join(ok)})." if ok else "."),
                      f"المعتمد للتداول الورقي: {sum(v == 'adopted' for v in ad.values())}.",
                      f"أصول في اتجاه صاعد: {'، '.join(up) if up else 'لا يوجد'}."]
        else:
            lines.append("الاختبار التاريخي: لم يُشغَّل بعد.")
        lines.append(f"الأداء الورقي: حقوق الملكية {d['equity_sar']:.2f} ريال، صفقات مغلقة {d['closed_trades']}، "
                     f"صافي محقق {d['realized_sar'] if d['realized_sar'] is not None else 'غير متاح'}."
                     if d["enabled"] else "الأداء الورقي: غير متاح (لا يوجد مبلغ مخصص).")
        lines += [f"{s['name']}: " + {"ready": "جاهز", "not_configured": "غير مهيأ",
                                      "needs_owner_approval": "بانتظار موافقتك"}[s["state"]] + "." for s in self.team.status()["seats"]]
        rep = {"ts": iso(), "lines": lines, "blockers": self.blockers()}
        self.store.put("etoro:report", rep)
        return rep

    def snapshot(self) -> dict:
        g = self.store.get
        return {"mode": "PAPER", "configured": self.client.configured, "busy": sorted(self.busy),
                "status": g("etoro:status"), "calls_this_run": self.client.calls, "classes": CLASS_AR,
                "markets": g("etoro:markets"), "research": g("etoro:research"), "adoption": self.adoption(),
                "review": g("etoro:review_attempt"), "team": self.team.status(), "desk": self.desk.status(),
                "report": g("etoro:report"), "blockers": self.blockers(),
                "risk": {"total_cap_sar": 5000, "leverage": 1, "daily_loss_limit_pct": 2, "max_drawdown_pct": 10,
                         "risk_per_trade_pct": 0.5}}

    # ------------------------------------------------------------ background
    def start(self, name: str) -> bool:
        """Run one job in the background; False when it is already running."""
        with self._lock:
            if name in self.busy:
                return False
            self.busy.add(name)
        threading.Thread(target=self._guard, args=(name, lambda: self._job(name), True), daemon=True, name=f"etoro-{name}").start()
        return True

    def _job(self, name: str) -> None:
        if name == "refresh":
            if self.connect()["state"] == "connected":
                self.discover()
        else:
            {"research": self.research, "review": self.review}[name]()
        self.report()

    def _guard(self, name: str, fn, claimed: bool = False) -> None:
        with self._lock:
            if name in self.busy and not claimed:
                return
            self.busy.add(name)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            self.store.error("etoro", f"{name}: {type(e).__name__}: {str(e)[:200]}")
        finally:
            with self._lock:
                self.busy.discard(name)

    def tick(self) -> None:
        if self.client.configured:
            st = self.store.get("etoro:status", {}).get("state")
            # Never hammer eToro with a key it already refused.
            if not self._age_ok("etoro:status", DAILY if st == "connected" else AUTH_RETRY):
                self._guard("refresh", self.connect)
            if self.connected and not self._age_ok("etoro:markets", DAILY):
                self._guard("refresh", self.discover)
        if (self.connected or self.rt.free is not None) and self._research_due():
            self._guard("research", self.research)
        waiting = "awaiting_chatgpt" in self.adoption().values()
        if waiting and self.team.state("chatgpt") == "ready" and not self._age_ok("etoro:review_attempt", DAILY):
            self._guard("review", self.review)
        if self.connected and self.desk.enabled:
            self._guard("trade", self.trade)
        if not self._age_ok("etoro:report", DAILY):
            rep = self.report()
            self.store.notify("report", "تقرير eToro اليومي", "\n".join(rep["lines"]), True)

    def run_forever(self, stop: threading.Event, every_s: int = 60) -> None:
        while not stop.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001
                try:
                    self.store.error("etoro", f"tick: {type(e).__name__}")
                except Exception:  # noqa: BLE001,S110 - store down: the main loop reports it
                    pass
            stop.wait(every_s)

