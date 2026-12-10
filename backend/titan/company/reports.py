"""Unit reports with live numbers for the market-data units.

Seven report units, each owned by one of the existing 20 departments (the
department structure is unchanged; a unit is a report, not a new department):

    abyan_integration  تكامل أبيان المالية           -> us_equities (6)
    us_markets         تكامل الأسواق الأمريكية        -> monitoring (16)
    quant              التحليل الكمي والإحصائي        -> quant (4)
    saudi_desk         مكتب الأسهم السعودية           -> saudi_equities (7)
    saudi_data         بيانات السوق السعودي           -> saudi_equities (7)
    us_desk            مكتب الأسهم الأمريكية          -> us_equities (6)
    data_quality       هندسة البيانات وجودة التغذية   -> data_eng (17)

Every number comes from bars fetched now through titan.market.sources
(Abyan -> paid -> free yfinance). A symbol that cannot be fetched is listed
under "errors" and shown as غير متاح; nothing is estimated. Reports are for
monitoring: no quote here reaches the risk engine or the order path.

CLI:  python -m titan.company.reports --all          (human-readable)
      python -m titan.company.reports quant --json
"""
from __future__ import annotations

import json
import math
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal

from titan import config as caps
from titan.market import calendar as cal
from titan.market.feeds import FeedError
from titan.market.free import CRYPTO, NAMES, SAUDI_INDEX, SAUDI_STOCKS, US_INDEX_ETFS, US_STOCKS
from titan.market.sources import MarketData, abyan_keys_present, market_of
from titan.research import quant as Q

UNITS = {
    "abyan_integration": ("تكامل أبيان المالية", "Abyan integration", "us_equities"),
    "us_markets": ("تكامل الأسواق الأمريكية", "US markets integration", "monitoring"),
    "quant": ("التحليل الكمي والإحصائي", "Quantitative & statistical analysis", "quant"),
    "saudi_desk": ("مكتب الأسهم السعودية", "Saudi equities desk", "saudi_equities"),
    "saudi_data": ("بيانات السوق السعودي", "Saudi market data", "saudi_equities"),
    "us_desk": ("مكتب الأسهم الأمريكية", "US equities desk", "us_equities"),
    "data_quality": ("هندسة البيانات وجودة التغذية", "Data engineering & feed quality", "data_eng"),
}
NA = "غير متاح"


def _r(x, n=4):
    return None if x is None or (isinstance(x, float) and not math.isfinite(x)) else round(float(x), n)


def pct(x) -> str:
    return NA if x is None else f"{x * 100:+.2f}%"


def _closes(bars):
    return [float(b.close) for b in bars]


def _logrets(c):
    return [math.log(c[i] / c[i - 1]) for i in range(1, len(c)) if c[i - 1] > 0 and c[i] > 0]


def _aligned(a_bars, b_bars):
    bm = {x.ts.date(): float(x.close) for x in b_bars}
    pairs = [(float(x.close), bm[x.ts.date()]) for x in a_bars if x.ts.date() in bm]
    return [p[0] for p in pairs], [p[1] for p in pairs]


def beta_corr(a_bars, b_bars) -> tuple[float | None, float | None]:
    a, b = _aligned(a_bars, b_bars)
    ra, rb = _logrets(a), _logrets(b)
    n = min(len(ra), len(rb))
    if n < 30:
        return None, None
    ra, rb = ra[-n:], rb[-n:]
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb)) / n
    va = sum((x - ma) ** 2 for x in ra) / n
    vb = sum((y - mb) ** 2 for y in rb) / n
    if not va or not vb:
        return None, None
    return cov / vb, cov / math.sqrt(va * vb)


def metrics(bars, bench=None) -> dict:
    """Price, change, volume and quant indicators from daily bars (all real, none filled)."""
    c = _closes(bars)
    h = [float(b.high) for b in bars]
    lo = [float(b.low) for b in bars]
    v = [float(b.volume) for b in bars]
    periods = 365 if _is_crypto_series(bars) else 252
    lr = _logrets(c)
    mu = sum(lr) / len(lr) if lr else None
    sd = math.sqrt(sum((x - mu) ** 2 for x in lr) / len(lr)) if lr else None
    peak, mdd = c[0], 0.0
    for x in c:
        peak = max(peak, x)
        mdd = min(mdd, x / peak - 1)
    srt = sorted(lr)
    rsi, atr = Q.rsi(c)[-1], Q.atr(h, lo, c)[-1]
    m, ms = Q.macd(c)
    s20, s50, s200 = Q.sma(c, 20)[-1], Q.sma(c, 50)[-1], Q.sma(c, 200)[-1]
    win = c[-252:]
    vol20 = sum(v[-21:-1]) / 20 if len(v) > 21 else None
    out = {
        "price": _r(c[-1]), "prev_close": _r(c[-2]), "change_pct": _r(c[-1] / c[-2] - 1, 5),
        "volume": _r(v[-1], 0), "avg_volume_20d": _r(vol20, 0),
        "volume_ratio": _r(v[-1] / vol20, 3) if vol20 else None,
        "bar_date": bars[-1].ts.date().isoformat(), "bars": len(bars),
        "rsi14": _r(rsi, 2), "sma20": _r(s20), "sma50": _r(s50), "sma200": _r(s200),
        "macd": _r(m[-1]), "macd_signal": _r(ms[-1]),
        "macd_hist": _r(m[-1] - ms[-1]) if m[-1] is not None and ms[-1] is not None else None,
        "atr14_pct": _r(atr / c[-1], 5) if atr else None,
        "ret_1m": _r(c[-1] / c[-22] - 1, 5) if len(c) > 22 else None,
        "ret_3m": _r(c[-1] / c[-64] - 1, 5) if len(c) > 64 else None,
        "ret_period": _r(c[-1] / c[0] - 1, 5),
        "vol_annual": _r(sd * math.sqrt(periods), 5) if sd else None,
        "sharpe_rf0": _r(mu / sd * math.sqrt(periods), 3) if sd else None,
        "max_drawdown": _r(mdd, 5),
        "var95_1d": _r(-srt[int(0.05 * len(srt))], 5) if len(srt) >= 20 else None,
        "high_52w": _r(max(win)), "low_52w": _r(min(win)),
        "from_high_52w": _r(c[-1] / max(win) - 1, 5),
        "trend": (None if s200 is None else "above_sma200" if c[-1] > s200 else "below_sma200"),
    }
    if bench is not None:
        b, k = beta_corr(bars, bench)
        out["beta"], out["corr"] = _r(b, 3), _r(k, 3)
    return out


def _is_crypto_series(bars) -> bool:
    # crypto trades on weekends: any Saturday+Sunday bar pair marks a 7-day series
    return sum(1 for b in bars[-30:] if b.ts.weekday() >= 5) >= 4


def quality(symbol: str, bars) -> dict:
    """Feed checks: count, staleness, gaps, malformed rows, duplicates, zero volume."""
    now = datetime.now(timezone.utc)
    mk = market_of(symbol)
    issues = []
    age_d = (now - bars[-1].ts).total_seconds() / 86400
    stale_after = 3 if mk == "crypto" else 5          # weekends + one holiday
    if age_d > stale_after:
        issues.append(f"stale: last bar {age_d:.1f} days old")
    max_gap = 2 if mk == "crypto" else 10 if mk == "saudi" else 5     # Tadawul closes ~1 week for each Eid
    gaps = [(a.ts.date().isoformat(), b.ts.date().isoformat()) for a, b in zip(bars, bars[1:])
            if (b.ts - a.ts).days > max_gap]
    if gaps:
        issues.append(f"{len(gaps)} gaps > {max_gap} days")
    bad = sum(1 for b in bars if not (b.low <= min(b.open, b.close) and max(b.open, b.close) <= b.high and b.low > 0))
    if bad:
        issues.append(f"{bad} malformed OHLC rows")
    days = [b.ts.date() for b in bars]
    dup = len(days) - len(set(days))
    if dup:
        issues.append(f"{dup} duplicate dates")
    zero_vol = sum(1 for b in bars[-60:] if b.volume == 0) if symbol != SAUDI_INDEX else 0
    if zero_vol > 3:
        issues.append(f"{zero_vol} zero-volume days in last 60")
    if len(bars) < 200:
        issues.append(f"only {len(bars)} bars (< 200 for SMA200)")
    score = max(0, 100 - 25 * (age_d > stale_after) - 10 * min(len(gaps), 3) - 20 * bool(bad) - 10 * bool(dup)
                - 10 * (zero_vol > 3) - 10 * (len(bars) < 200))
    return {"symbol": symbol, "bars": len(bars), "first": days[0].isoformat(), "last": days[-1].isoformat(),
            "age_days": round(age_d, 2), "gaps": gaps[:5], "malformed": bad, "duplicates": dup,
            "zero_volume_60d": zero_vol, "issues": issues, "score": score}


class Reporter:
    def __init__(self, md: MarketData | None = None, secrets_has=None, abyan_allocation_sar=None, env=None):
        self.md = md or MarketData(secrets_has=secrets_has, env=env)
        self._secrets_has = secrets_has or (lambda _n: False)
        self._env = env
        self.abyan_allocation_sar = abyan_allocation_sar

    # ----------------------------------------------------------- fetch
    def fetch(self, symbols: list[str]) -> tuple[dict, dict]:
        def one(s):
            try:
                return s, self.md.history(s), None
            except FeedError as e:
                return s, None, str(e)[:300]
        with ThreadPoolExecutor(max_workers=min(8, len(symbols))) as ex:
            res = list(ex.map(one, symbols))
        return {s: b for s, b, _ in res if b}, {s: e for s, _, e in res if e}

    def _rows(self, symbols, bench_sym=None):
        need = list(dict.fromkeys(symbols + ([bench_sym] if bench_sym else [])))
        data, errs = self.fetch(need)
        bench = data.get(bench_sym) if bench_sym else None
        rows = []
        for s in symbols:
            if s in data:
                m = metrics(data[s], bench if s != bench_sym else None)
                rows.append({"symbol": s, "name_ar": NAMES.get(s, (s, s))[0], "name_en": NAMES.get(s, (s, s))[1],
                             "source": self.md.used.get(s), **m})
        return rows, errs, data

    def _wrap(self, unit, payload, rows_ok, errs, total, summary_ar, summary_en, sources):
        ar, en, dept = UNITS[unit]
        status = "ok" if rows_ok == total else "partial" if rows_ok else "unavailable"
        return {"unit": unit, "ar": ar, "en": en, "department": dept, "status": status,
                "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "data_note": "أسعار مؤجلة من مصدر مجاني غير رسمي؛ للمراقبة والتقارير فقط وليست للتنفيذ"
                if any(s.get("source") == self.md.free.name and s.get("usable") for s in sources) else None,
                "sources": sources, "symbols_ok": rows_ok, "symbols_total": total, "errors": errs,
                "summary_ar": summary_ar if rows_ok else f"{NA}: لم يُرجع أي مصدر بيانات",
                "summary_en": summary_en if rows_ok else "not available: no source returned data", **payload}

    @staticmethod
    def _movers(rows):
        rs = sorted(rows, key=lambda r: r["change_pct"])
        return rs[-1], rs[0]

    @staticmethod
    def _pct(x):
        return pct(x)

    # ---------------------------------------------------------- units
    def us_desk(self):
        syms = US_STOCKS + US_INDEX_ETFS
        rows, errs, _ = self._rows(syms, "SPY")
        if rows:
            up, dn = self._movers(rows)
            ob = [r["symbol"] for r in rows if (r["rsi14"] or 0) >= 70]
            os_ = [r["symbol"] for r in rows if r["rsi14"] is not None and r["rsi14"] <= 30]
            s_ar = (f"الأعلى ارتفاعًا {up['symbol']} {self._pct(up['change_pct'])}، والأكثر انخفاضًا {dn['symbol']} "
                    f"{self._pct(dn['change_pct'])}. فوق متوسط 200 يوم: "
                    f"{sum(1 for r in rows if r['trend'] == 'above_sma200')}/{len(rows)}. "
                    f"تشبع شرائي (RSI≥70): {', '.join(ob) or 'لا يوجد'}؛ تشبع بيعي (RSI≤30): {', '.join(os_) or 'لا يوجد'}.")
            s_en = f"Top {up['symbol']} {self._pct(up['change_pct'])}, bottom {dn['symbol']} {self._pct(dn['change_pct'])}."
        else:
            s_ar = s_en = ""
        return self._wrap("us_desk", {"rows": rows}, len(rows), errs, len(syms), s_ar, s_en, self.md.chain("us"))

    def us_markets(self):
        rows, errs, _ = self._rows(US_INDEX_ETFS)
        st = cal.status("us_equities")
        if rows:
            s_ar = " | ".join(f"{r['symbol']} {r['price']:.2f}$ ({self._pct(r['change_pct'])})، RSI {r['rsi14']:.0f}"
                              for r in rows if r["rsi14"] is not None)
            s_ar += f". السوق الأمريكي {'مفتوح' if st['open'] else 'مغلق'} الآن ({st['local_date']} نيويورك)."
            s_en = " | ".join(f"{r['symbol']} {r['price']:.2f} ({self._pct(r['change_pct'])})" for r in rows)
        else:
            s_ar = s_en = ""
        return self._wrap("us_markets", {"rows": rows, "session": st}, len(rows), errs, len(US_INDEX_ETFS),
                          s_ar, s_en, self.md.chain("us"))

    def saudi_desk(self):
        syms = list(SAUDI_STOCKS)
        rows, errs, _ = self._rows(syms, SAUDI_INDEX)
        if rows:
            up, dn = self._movers(rows)
            s_ar = (f"الأعلى ارتفاعًا {up['name_ar']} ({up['symbol']}) {self._pct(up['change_pct'])} عند {up['price']:.2f} ر.س، "
                    f"والأكثر انخفاضًا {dn['name_ar']} {self._pct(dn['change_pct'])}. فوق متوسط 200 يوم: "
                    f"{sum(1 for r in rows if r['trend'] == 'above_sma200')}/{len(rows)}.")
            s_en = f"Top {up['symbol']} {self._pct(up['change_pct'])}, bottom {dn['symbol']} {self._pct(dn['change_pct'])}."
        else:
            s_ar = s_en = ""
        return self._wrap("saudi_desk", {"rows": rows, "currency": "SAR"}, len(rows), errs, len(syms), s_ar, s_en,
                          self.md.chain("saudi"))

    def saudi_data(self):
        syms = [SAUDI_INDEX] + list(SAUDI_STOCKS)
        data, errs = self.fetch(syms)
        st = cal.status("saudi_equities")
        idx = metrics(data[SAUDI_INDEX]) if SAUDI_INDEX in data else None
        if idx is None:
            # Yahoo currently keeps only the latest TASI bar (no history): show that bar as it is,
            # with change vs the previous close left unavailable rather than guessed.
            try:
                one = self.md.free.history(SAUDI_INDEX, "1mo")
            except FeedError:
                one = []
            if one:
                b = one[-1]
                idx = {"price": _r(b.close), "open": _r(b.open), "high": _r(b.high), "low": _r(b.low),
                       "volume": _r(b.volume, 0), "bar_date": b.ts.date().isoformat(), "bars": len(one),
                       "change_pct": None, "change_vs_open_pct": _r(b.close / b.open - 1, 5) if b.open else None,
                       "rsi14": None, "vol_annual": None, "max_drawdown": None,
                       "note": "latest bar only; the free source has no TASI history (change vs previous close unavailable)"}
        cover = [{"symbol": s, "last_bar": data[s][-1].ts.date().isoformat(), "bars": len(data[s]),
                  "source": self.md.used.get(s)} for s in syms if s in data]
        n_ok = sum(1 for s in SAUDI_STOCKS if s in data)
        if idx and idx.get("note") and n_ok:
            breadth = sum(1 for s in SAUDI_STOCKS if s in data and data[s][-1].close > data[s][-2].close)
            s_ar = (f"تاسي {idx['price']:.2f} (آخر شمعة {idx['bar_date']}، من الافتتاح {pct(idx['change_vs_open_pct'])}؛ "
                    f"التغير عن الإغلاق السابق {NA} لعدم توفر تاريخ المؤشر في المصدر المجاني). "
                    f"اتساع السوق (العينة): {breadth}/{n_ok} مرتفعة. تداول {'مفتوح' if st['open'] else 'مغلق'} الآن.")
            s_en = f"TASI {idx['price']:.2f} (latest bar only)"
        elif not idx and n_ok:
            breadth = sum(1 for s in SAUDI_STOCKS if s in data and data[s][-1].close > data[s][-2].close)
            s_ar = (f"مؤشر تاسي {NA} من المصدر الحالي. اتساع السوق (العينة): {breadth}/{n_ok} مرتفعة. "
                    f"تداول {'مفتوح' if st['open'] else 'مغلق'} الآن.")
            s_en = f"TASI not available; breadth {breadth}/{n_ok} up"
        elif idx:
            breadth = sum(1 for s in SAUDI_STOCKS if s in data and data[s][-1].close > data[s][-2].close)
            s_ar = (f"تاسي {idx['price']:.2f} ({self._pct(idx['change_pct'])})، RSI {idx['rsi14'] or 0:.0f}، "
                    f"تقلب سنوي {self._pct(idx['vol_annual'])[1:]}. اتساع السوق (العينة): {breadth}/"
                    f"{sum(1 for s in SAUDI_STOCKS if s in data)} مرتفعة. تداول {'مفتوح' if st['open'] else 'مغلق'} الآن.")
            s_en = f"TASI {idx['price']:.2f} ({self._pct(idx['change_pct'])})"
        else:
            s_ar = s_en = ""
        return self._wrap("saudi_data", {"index": idx, "coverage": cover, "session": st}, len(cover), errs,
                          len(syms), s_ar, s_en, self.md.chain("saudi"))

    def quant(self):
        groups = {"us": (US_STOCKS + US_INDEX_ETFS, "SPY"), "saudi": (list(SAUDI_STOCKS), SAUDI_INDEX),
                  "crypto": (CRYPTO, "BTC-USD")}
        allsyms = list(dict.fromkeys(US_STOCKS + US_INDEX_ETFS + list(SAUDI_STOCKS) + [SAUDI_INDEX] + CRYPTO))
        data, errs = self.fetch(allsyms)
        rows = []
        for g, (syms, bench) in groups.items():
            for s in syms:
                if s in data:
                    m = metrics(data[s], data.get(bench) if s != bench else None)
                    rows.append({"symbol": s, "group": g, "source": self.md.used.get(s),
                                 **{k: m.get(k) for k in ("price", "change_pct", "ret_1m", "ret_3m", "ret_period",
                                                          "vol_annual", "sharpe_rf0", "max_drawdown", "var95_1d",
                                                          "atr14_pct", "rsi14", "beta", "corr", "trend")}})
        corr = {}
        for a, b in (("SPY", "QQQ"), ("SPY", SAUDI_INDEX), ("SPY", "BTC-USD"), ("2222.SR", SAUDI_INDEX),
                     ("BTC-USD", "ETH-USD")):
            if a in data and b in data:
                corr[f"{a}~{b}"] = _r(beta_corr(data[b], data[a])[1], 3)
        if rows:
            best = max((r for r in rows if r["sharpe_rf0"] is not None), key=lambda r: r["sharpe_rf0"], default=None)
            hv = max((r for r in rows if r["vol_annual"] is not None), key=lambda r: r["vol_annual"], default=None)
            s_ar = (f"{len(rows)} أداة محللة. أعلى شارب (سنة): {best['symbol']} {best['sharpe_rf0']:.2f}. "
                    f"الأعلى تقلبًا: {hv['symbol']} {hv['vol_annual'] * 100:.1f}% سنويًا. "
                    + "، ".join(f"ارتباط {k} = {v}" for k, v in list(corr.items())[:3]) + ".") if best and hv else ""
            s_en = f"{len(rows)} instruments; best Sharpe {best['symbol'] if best else NA}."
        else:
            s_ar = s_en = ""
        return self._wrap("quant", {"rows": rows, "correlations": corr,
                                    "method": "daily log returns, 1y; Sharpe rf=0; VaR95 historical 1-day; "
                                              "beta/corr vs SPY, TASI or BTC on aligned dates"},
                          len(rows), errs, len(allsyms) - 1, s_ar, s_en,
                          self.md.chain("us") + self.md.chain("saudi"))

    def data_quality(self):
        allsyms = list(dict.fromkeys(US_INDEX_ETFS + US_STOCKS + [SAUDI_INDEX] + list(SAUDI_STOCKS) + CRYPTO))
        data, errs = self.fetch(allsyms)
        checks = [{**quality(s, data[s]), "source": self.md.used.get(s)} for s in allsyms if s in data]
        if checks:
            avg = sum(c["score"] for c in checks) / len(checks)
            flagged = [c["symbol"] for c in checks if c["issues"]]
            s_ar = (f"متوسط جودة التغذية {avg:.0f}/100 على {len(checks)} من {len(allsyms)} رمزًا. "
                    f"رموز عليها ملاحظات: {', '.join(flagged) or 'لا يوجد'}. فشل الجلب: {len(errs)}.")
            s_en = f"feed quality {avg:.0f}/100 over {len(checks)}/{len(allsyms)}; flagged {len(flagged)}."
        else:
            s_ar = s_en = ""
        return self._wrap("data_quality", {"checks": checks}, len(checks), errs, len(allsyms), s_ar, s_en,
                          self.md.chain("us") + self.md.chain("saudi"))

    def abyan_integration(self):
        syms = US_STOCKS + US_INDEX_ETFS
        rows, errs, _ = self._rows(syms)
        from titan.adapters.abyan import EQ_CAP_PCT, EQ_MIN, EQ_PER_SHARE, STANDARD_MULTIPLIER
        peg = float(caps.USD_SAR_PEG)
        for r in rows:
            px = Decimal(str(r["price"]))
            fee = min(max(EQ_PER_SHARE, EQ_MIN), EQ_CAP_PCT * px) * STANDARD_MULTIPLIER
            r["price_sar"] = _r(r["price"] * peg, 2)
            r["est_commission_1_share_usd"] = _r(fee, 4)
            r["est_commission_1_share_pct"] = _r(fee / px, 5)
        keys = abyan_keys_present(self._env, self._secrets_has)
        alloc = self.abyan_allocation_sar
        status = {"mode": "PAPER", "live": False, "abyan_keys": keys,
                  "data_api": "not available (Abyan has no public server API; MCP connector only)",
                  "paper_allocation_sar": alloc,
                  "orders": "rejected (UNKNOWN_ACCOUNT) until the owner assigns capital within the 5,000 SAR cap"
                  if not alloc else "allowed within allocation, PAPER only",
                  "shariah_status": NA + " (needs the Abyan connector; not fetched by the server)"}
        if rows:
            s_ar = (f"وضع ورقي فقط. مفاتيح ABYAN_*: {'موجودة لكن لا توجد واجهة بيانات خادمية لأبيان' if keys else 'غير مضافة'}؛ "
                    f"الأسعار من المصدر المجاني. {len(rows)} سهمًا قابلًا للتداول في أبيان مسعّرة بالريال (ربط 3.75)؛ "
                    f"عمولة سهم واحد التقديرية {rows[0]['est_commission_1_share_usd']:.2f}$ للحد الأدنى. "
                    f"تخصيص رأس المال: {'لا يوجد، الأوامر الورقية مرفوضة حتى يخصص المالك' if not alloc else f'{alloc} ر.س'}.")
            s_en = f"PAPER only; {len(rows)} Abyan-tradable symbols priced; ABYAN keys {'set' if keys else 'not set'}."
        else:
            s_ar = s_en = ""
        return self._wrap("abyan_integration", {"rows": rows, "integration": status}, len(rows), errs, len(syms),
                          s_ar, s_en, self.md.chain("us"))

    def run(self, unit: str) -> dict:
        if unit not in UNITS:
            raise KeyError(unit)
        return getattr(self, unit)()

    def run_all(self) -> dict:
        return {u: self.run(u) for u in UNITS}


def render_text(rep: dict) -> str:
    lines = [f"== {rep['ar']} / {rep['en']}  [{rep['status']}]  {rep['symbols_ok']}/{rep['symbols_total']}",
             "   " + rep["summary_ar"]]
    for r in rep.get("rows", [])[:12]:
        lines.append(f"   {r['symbol']:<9} {r.get('price') or NA!s:>11}  chg {pct(r.get('change_pct')):>8}"
                     f"  RSI {r.get('rsi14') if r.get('rsi14') is not None else NA}  vol {r.get('vol_annual')}"
                     f"  src {r.get('source')}")
    for c in rep.get("checks", [])[:15]:
        lines.append(f"   {c['symbol']:<9} score {c['score']:>3}  bars {c['bars']}  last {c['last']}  {'; '.join(c['issues'])}")
    if rep.get("index"):
        i = rep["index"]
        lines.append(f"   TASI {i['price']}  chg {pct(i['change_pct'])}  RSI {i['rsi14']}  DD {i['max_drawdown']}")
    if rep.get("correlations"):
        lines.append("   corr " + ", ".join(f"{k}={v}" for k, v in rep["correlations"].items()))
    for s, e in list(rep["errors"].items())[:5]:
        lines.append(f"   ! {s}: {e[:160]}")
    return "\n".join(lines)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    as_json = "--json" in argv
    units = [a for a in argv if not a.startswith("--")] or (list(UNITS) if "--all" in argv else [])
    if not units:
        print("usage: python -m titan.company.reports (--all | UNIT...) [--json]\nunits: " + ", ".join(UNITS))
        return 2
    rep = Reporter()
    out = {u: rep.run(u) for u in units}
    if as_json:
        print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    else:
        for r in out.values():
            print(render_text(r))
    return 0 if all(r["status"] != "unavailable" for r in out.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
