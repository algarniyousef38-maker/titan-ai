"""The work each role actually does. One handler per `function` key.

Handlers that need a data source the owner has not configured return
status="blocked" with the reason. They never invent output.
"""
from __future__ import annotations

import hashlib
import json
import os
import socket
from datetime import datetime, timezone

from titan import config as caps
from titan.company.review import review_lens
from titan.company.workforce import TaskResult
from titan.research import quant as Q


def _f(bars):
    return ([float(b.open) for b in bars], [float(b.high) for b in bars], [float(b.low) for b in bars],
            [float(b.close) for b in bars])


def caps_values() -> dict:
    return {"planning_capital_sar": str(caps.PLANNING_CAPITAL_SAR), "options_max_sar": str(caps.IBKR_OPTIONS_MAX_SAR),
            "withdrawals": caps.WITHDRAWALS_ALLOWED, "transfers": caps.AUTO_TRANSFERS_ALLOWED,
            "live_default": caps.LIVE_TRADING_DEFAULT, "usd_sar_peg": str(caps.USD_SAR_PEG),
            "ceilings": {k: str(v) for k, v in caps.CEILINGS.items()}, "max_futures_leverage": str(caps.MAX_FUTURES_LEVERAGE),
            "max_age_s": dict(caps.MAX_AGE_S)}


# Owner-approved values (TITAN AI brief). A legacy pin is migrated ONLY when the
# values in force equal these; otherwise the mismatch stands and needs the owner.
OWNER_APPROVED_CAPS = {
    "planning_capital_sar": "5000", "options_max_sar": "100", "withdrawals": False, "transfers": False,
    "live_default": False, "usd_sar_peg": "3.75",
    "ceilings": {"daily_loss_limit_pct": "0.05", "max_drawdown_pct": "0.20", "risk_per_trade_pct": "0.02"},
    "max_futures_leverage": "3", "max_age_s": {"max_quote_age_s": 60, "max_heartbeat_age_s": 120,
                                               "max_reconciliation_age_s": 900}}


def caps_fingerprint() -> str:
    """Hash of the hard-cap VALUES (not the source text, so comments/docstrings
    don't trip it). Any value change vs the pin engages the kill switch."""
    return "v2:" + hashlib.sha256(json.dumps(caps_values(), sort_keys=True).encode()).hexdigest()[:16]


def build_handlers(rt) -> dict:
    """rt is the CompanyRuntime (feeds, store, router, registry, risk...)."""

    def ok(fn, data, summary):
        return TaskResult(fn, None, "ok", data, summary=summary)

    def blocked(fn, why):
        return TaskResult(fn, None, "blocked", {"reason": why}, summary=f"blocked: {why}")

    # ---------------------------------------------------------- market
    def market_scan(symbol: str):
        q = rt.binance.quote(symbol)
        rt.quotes[symbol] = q
        return ok("market.scan", {"symbol": symbol, "bid": str(q.bid), "ask": str(q.ask),
                                  "spread_bps": float(q.spread_bps), "ts": q.ts.isoformat()},
                  f"{symbol} bid {float(q.bid):.6g} ask {float(q.ask):.6g}")

    def klines(symbol):
        bars = rt.binance.klines(symbol, rt.interval, 1000)
        rt.bars[symbol] = bars
        return bars

    def data_quality(symbol: str):
        bars = klines(symbol)
        issues = []
        if len(bars) < 200:
            issues.append(f"only {len(bars)} bars")
        step = rt.interval_s
        gaps = sum(1 for a, b in zip(bars, bars[1:]) if (b.ts - a.ts).total_seconds() != step)
        if gaps:
            issues.append(f"{gaps} gaps")
        age = (datetime.now(timezone.utc) - bars[-1].ts).total_seconds() if bars else 1e9
        if age > 3 * step:
            issues.append(f"last bar {age/60:.0f} min old")
        bad = sum(1 for b in bars if not (b.low <= b.open <= b.high and b.low <= b.close <= b.high))
        if bad:
            issues.append(f"{bad} malformed bars")
        rt.bars_ok[symbol] = (not issues, "; ".join(issues))
        return ok("data.quality", {"symbol": symbol, "bars": len(bars), "issues": issues},
                  f"{symbol}: {len(bars)} bars, " + ("clean" if not issues else ", ".join(issues)))

    def ta_indicators(symbol: str):
        o, h, l, c = _f(rt.bars[symbol])
        ind = Q.indicators(o, h, l, c)
        return ok("ta.indicators", ind, f"{symbol} RSI {ind['rsi14']:.1f}" if ind["rsi14"] else symbol)

    def ta_signal(symbol: str, params: dict):
        o, h, l, c = _f(rt.bars[symbol])
        s = Q.signal(Q.TrendParams(**params), h, l, c)
        s["bar_ts"] = rt.bars[symbol][-1].ts.isoformat()
        return ok("ta.signal", s, f"{symbol}: {s['action']} ({s.get('reason','')})")

    def quant_stats(symbols: list[str]):
        out = {s: Q.stats(_f(rt.bars[s])[3]) for s in symbols if s in rt.bars}
        if len(symbols) >= 2 and symbols[0] in rt.bars and symbols[1] in rt.bars:
            out["corr_" + symbols[0] + "_" + symbols[1]] = Q.correlation(_f(rt.bars[symbols[0]])[3], _f(rt.bars[symbols[1]])[3])
        return ok("quant.stats", out, f"stats for {len(out)} series")

    def ai_forecast(symbol: str):
        fc = Q.forecast(_f(rt.bars[symbol])[3], horizon=24)
        rt.forecasts[symbol] = fc
        if "vol_horizon" not in fc:
            return ok("ai.forecast", fc, f"{symbol}: {fc.get('status')}")
        return ok("ai.forecast", fc, f"{symbol}: vol {fc['vol_horizon']:.2%}/24 bars, drift {fc['expected_move_pct']:+.2f}%, "
                                     f"hist. direction hit {fc['direction_hit_rate'] or 0:.0%}")

    def backtest(symbol: str, params: dict):
        o, h, l, c = _f(rt.bars[symbol])
        wf = Q.walk_forward(Q.TrendParams(**params), o, h, l, c, bars_per_year=rt.bars_per_year)
        oos = wf["out_of_sample"]
        return ok("quant.backtest", wf, f"{symbol} OOS: {oos['trades']} trades, ret {oos['total_return']:+.2%}, "
                                        f"PF {min(oos['profit_factor'], 99):.2f}, DD {oos['max_drawdown']:.2%}")

    # ------------------------------------------------------------ desks
    def crypto_monitor(symbols: list[str]):
        rows = []
        for s in symbols:
            q = rt.quotes.get(s)
            b = rt.bars.get(s)
            if q and b and len(b) > 96:
                rows.append({"symbol": s, "mid": float(q.mid), "chg_24h": float(q.mid) / float(b[-96].close) - 1})
        return ok("crypto.monitor", rows, ", ".join(f"{r['symbol']} {r['chg_24h']:+.2%}" for r in rows))

    def us_monitor(symbols: list[str]):
        rows, errs = [], []
        for s in symbols:
            try:
                b = rt.stooq.bars(s)
                rt.us_bars[s] = b
                rows.append({"symbol": s, "close": float(b[-1].close), "date": b[-1].ts.date().isoformat(),
                             "chg_1d": float(b[-1].close / b[-2].close - 1), "delayed": True})
            except Exception as e:  # noqa: BLE001
                errs.append(f"{s}: {e}")
        if not rows:
            return blocked("us.monitor", "no US data source: " + "; ".join(errs)[:200])
        return ok("us.monitor", {"rows": rows, "errors": errs},
                  "delayed EOD: " + ", ".join(f"{r['symbol']} {r['chg_1d']:+.2%}" for r in rows))

    def saudi_monitor(symbols: list[str] | None = None):
        """Tadawul desk: delayed daily closes (Yahoo chart, unofficial). Monitoring and research only;
        a licensed real-time provider (e.g. SAHMK) and an authorised broker API are still needed to trade."""
        from titan.company.runtime import SAUDI_WATCH
        rows, errs = [], []
        for s in symbols or SAUDI_WATCH:
            try:
                b = rt.saudi.bars(s)
                rt.saudi_bars[s] = b
                rows.append({"symbol": s, "close": float(b[-1].close), "date": b[-1].ts.date().isoformat(),
                             "chg_1d": float(b[-1].close / b[-2].close - 1), "delayed": True})
            except Exception as e:  # noqa: BLE001
                errs.append(f"{s}: {e}")
        if not rows:
            return blocked("saudi.monitor", "no Saudi data: " + "; ".join(errs)[:200])
        return ok("saudi.monitor", {"rows": rows, "errors": errs, "source": "yahoo chart (delayed, research only)"},
                  "delayed EOD: " + ", ".join(f"{r['symbol']} {r['chg_1d']:+.2%}" for r in rows))

    def research_markets():
        """Multi-market lab (research/markets.py) on fresh daily history. Research only: the report is
        stored and appended to mkt_run; nothing is routed to execution and nothing is auto-promoted."""
        from titan.research import markets as MK
        rep = MK.run_all()
        rid = MK.record_run(rt.store, rep)
        sup = [f"{e['market']}/{e['hypothesis']}" for e in rep["experiments"] if e["verdict"] == "supported"]
        n = len(rep["experiments"])
        return ok("research.markets", {"run_id": rid, "experiments": n, "supported": sup},
                  f"{n} experiments, {len(sup)} supported ({MK.PROTOCOL_VERSION})")

    def macro_monitor():
        if not rt.secrets_has("fred_api_key"):
            return blocked("macro.monitor", "FRED API key not set (free at fred.stlouisfed.org)")
        return blocked("macro.monitor", "FRED adapter pending")

    def news_sentiment():
        return blocked("news.sentiment", "no news source licensed/configured yet")

    def fundamental_edgar(ticker: str):
        if not rt.sec_ua:
            return blocked("fundamental.edgar", "set TITAN_SEC_UA='Name email' (SEC requirement)")
        d = rt.edgar.latest(ticker)
        return ok("fundamental.edgar", d, f"{ticker}: latest 10-K facts read ({len(d) - 2} items)")

    def options_price(symbol: str):
        b = rt.us_bars.get(symbol)
        if not b:
            return blocked("options.price", f"no {symbol} price yet (US monitor)")
        c = [float(x.close) for x in b]
        vol = Q.stats(c[-60:])["stdev"] * (252 ** 0.5)
        spot = c[-1]
        strike = round(spot * 1.10)
        bs = Q.black_scholes(spot, strike, 30 / 365, vol, right="call")
        prem_sar = bs["price"] * 100 * float(caps.USD_SAR_PEG)
        fits = prem_sar <= float(caps.IBKR_OPTIONS_MAX_SAR)
        return ok("options.price", {"symbol": symbol, "spot": spot, "strike": strike, "days": 30, "hist_vol": vol,
                                    "model_price": bs["price"], "contract_sar": prem_sar, "fits_100_sar_cap": fits},
                  f"{symbol} 30d {strike}C model {bs['price']:.2f} USD = {prem_sar:.0f} SAR/contract "
                  f"({'fits' if fits else 'exceeds'} 100 SAR cap)")

    # ------------------------------------------------------- risk/portfolio
    def portfolio_mark():
        snap = rt.mark_to_market()
        return ok("portfolio.mark", snap, f"equity {snap['equity_sar']:.2f} SAR, {len(snap['positions'])} positions")

    def risk_report():
        rep = rt.risk_report()
        return ok("risk.report", rep, f"DD {rep['drawdown_pct']:.2%}, day P&L {rep['day_pnl_pct']:+.2%}, "
                                      f"kill={'ON' if rep['kill_switch'] else 'off'}")

    def lens(lens: str, proposal: dict):
        v = review_lens(lens, proposal)
        return ok("review.lens", v, f"{lens}: {'approve' if v['approve'] else 'reject'}")

    # ------------------------------------------------------ governance
    def security_audit():
        findings = []
        if caps.LIVE_TRADING_DEFAULT or caps.WITHDRAWALS_ALLOWED or caps.AUTO_TRANSFERS_ALLOWED:
            findings.append("a hard safety flag is not False")
        fp = caps_fingerprint()
        pinned = rt.store.get("caps_fingerprint")
        if pinned is not None and not str(pinned).startswith("v2:") and caps_values() == OWNER_APPROVED_CAPS:
            # legacy source-text pin (v0.2.0): cannot be compared with a value pin. Re-pin to the
            # values in force now and log it; an already engaged kill switch still needs the owner.
            rt.store.decision("caps_pin_migrated", "security", "re-pinned", {"old": pinned, "new": fp,
                                                                              "values": caps_values()})
            rt.store.put("caps_fingerprint", fp)
            pinned = fp
        if pinned is None:
            rt.store.put("caps_fingerprint", fp)
        elif pinned != fp:
            findings.append("hard-cap source changed since pin (re-pin requires owner)")
        if getattr(rt, "cloud", False):
            # cloud: 0.0.0.0 is expected inside the container; the guard is the host allow-list,
            # a strong owner token and no live flag. Re-checked on every audit, not only at start.
            from titan.__main__ import cloud_preflight
            problem = cloud_preflight(os.environ)
            if problem:
                findings.append(f"cloud guard: {problem}")
        elif rt.bind_host not in ("127.0.0.1", "localhost", "::1"):
            findings.append(f"dashboard bound to {rt.bind_host}, not loopback")
        if rt.risk.config.live_trading_enabled:
            findings.append("live trading flag is on")
        if findings:
            rt.engage_kill("security audit: " + "; ".join(findings))
        return ok("security.audit", {"findings": findings, "caps_fingerprint": fp, "host": socket.gethostname()},
                  "pass" if not findings else "FAIL: " + "; ".join(findings))

    def compliance_audit():
        s = rt.store
        live = s.one("SELECT COUNT(*) FROM orders WHERE simulated=0")
        unapproved_fills = s.one("SELECT COUNT(*) FROM orders WHERE risk_approved=0 AND status='filled'")
        findings = []
        if live:
            findings.append(f"{live} non-simulated orders found")
        if unapproved_fills:
            findings.append(f"{unapproved_fills} fills without risk approval")
        if findings:
            rt.engage_kill("compliance: " + "; ".join(findings))
        n = s.one("SELECT COUNT(*) FROM orders")
        return ok("compliance.audit", {"orders_checked": n, "findings": findings},
                  f"{n} orders checked: " + ("pass" if not findings else "FAIL " + "; ".join(findings)))

    def strategy_mutate(params: dict, seed: int):
        import random
        out = [p.__dict__ for p in rt.registry.mutate(Q.TrendParams(**params), random.Random(seed))]
        return ok("strategy.mutate", out, f"{len(out)} variants proposed")

    def improve_evaluate(seed: int):
        import random
        bars = {s: _f(b) for s, b in rt.bars.items() if len(b) >= 500}
        if not bars:
            return blocked("improve.evaluate", "not enough history loaded")
        res = rt.registry.evaluate_and_maybe_promote(bars, random.Random(seed))
        rb = rt.registry.rollback_if_failing(rt.store.get(rt.k("closed_trades"), []))
        res["rollback"] = rb
        return ok("improve.evaluate", res, f"{res['action']}; rollback: {rb['action']}")

    # --------------------------------------------------------- research lab
    def research_run(seed: int):
        from titan.research import lab
        bars = {}
        for sym in rt.research_symbols:
            bars[sym] = rt.binance.klines(sym, "1d", 1000)
        ds = lab.dataset_from_bars(bars, "1d", getattr(rt.binance, "host_used", None) or "binance-public")
        st = lab.batch_state(rt.store, ds)
        if st["state"] == "completed":
            # identical data already fully evaluated: re-running only inflates the trial count
            return ok("research.run", {"dataset": ds["hash"], "bars": ds["bars"], "skipped": "dataset unchanged"},
                      f"dataset {ds['hash']} already evaluated in batch {st['batch']}: skipped (no new trials)")
        lab.save_dataset(rt.store, ds)
        if st["state"] == "incomplete":                 # resume the same frozen manifest
            batch, todo = st["batch"], [h for h in st["hypotheses"] if h not in st["recorded"]]
        else:
            batch = f"{ds['hash']}:{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S')}:{seed}"
            done = {r["hypothesis"] for r in rt.store.q("SELECT DISTINCT hypothesis FROM lab_experiment "
                                                          "WHERE dataset_hash=?", (ds["hash"],))}
            todo = [h.key for h in lab.CATALOG if h.key not in done]    # catalog additions only
            if not todo:
                return ok("research.run", {"dataset": ds["hash"], "bars": ds["bars"], "skipped": "dataset unchanged"},
                          f"dataset {ds['hash']}: every catalog hypothesis already evaluated (no new trials)")
            lab.open_batch(rt.store, ds, todo, batch)
        fam = lab.batch_family_trials(rt.store)
        out = {}
        for hk in todo:
            out[hk] = lab.run_and_record(rt.store, ds, hk, seed, batch, family_trials=fam).verdict
        lab.close_batch(rt.store, batch)
        return ok("research.run", {"dataset": ds["hash"], "bars": ds["bars"], "verdicts": out},
                  f"dataset {ds['hash']} ({ds['bars']} daily bars): " + ", ".join(f"{k}={v}" for k, v in out.items()))

    # ------------------------------------------------------------ exec
    def exec_health():
        st = rt.workforce.stats()
        return ok("exec.health", st, f"{st['tasks_total']} tasks, {st['active_now']} active now")

    def exec_report():
        rep = rt.daily_report()
        text = json.dumps(rep, default=str)[:3000]
        llm = rt.router.summarize("exec.report", "Summarize this trading company status in 3 short bullet points, "
                                                 "Arabic, no advice, no invented numbers:\n" + text, 220)
        rep["summary_llm"] = llm
        rt.store.put("last_exec_report", rep)
        return ok("exec.report", rep, f"report ready (summary tier: {llm['tier']})")

    return {
        "market.scan": market_scan, "data.quality": data_quality, "ta.indicators": ta_indicators,
        "ta.signal": ta_signal, "quant.stats": quant_stats, "ai.forecast": ai_forecast,
        "quant.backtest": backtest, "crypto.monitor": crypto_monitor, "us.monitor": us_monitor,
        "saudi.monitor": saudi_monitor, "macro.monitor": macro_monitor, "news.sentiment": news_sentiment,
        "fundamental.edgar": fundamental_edgar, "options.price": options_price,
        "portfolio.mark": portfolio_mark, "risk.report": risk_report, "review.lens": lens,
        "security.audit": security_audit, "compliance.audit": compliance_audit,
        "strategy.mutate": strategy_mutate, "improve.evaluate": improve_evaluate,
        "exec.health": exec_health, "exec.report": exec_report, "research.run": research_run,
        "research.markets": research_markets,
    }
