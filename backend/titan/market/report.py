"""Live market-desks report from the command line (real data, no keys needed).

    python -m titan.market.report            # Arabic text report
    python -m titan.market.report --json     # raw JSON

Runs the US desk (with the Abyan paper quote feed), the Saudi desk, the quant
desk and data engineering on the configured source: a paid key when set, else
the free yfinance feed (delayed, monitoring only). Uses a throwaway in-memory
store, so the company database is not touched.
"""
from __future__ import annotations

import argparse
import json
import os
import sys


def collect(rt) -> dict:
    """Build the dashboard report from the existing desks and crypto watchlist."""
    from titan.market.feeds import FeedError
    from titan.market.free import CRYPTO_WATCH

    report = rt.market_desks_report()
    rows, missing = [], []
    for symbol in CRYPTO_WATCH:
        if rt.free is None:
            missing.append(symbol)
            continue
        try:
            rows.append(rt.free.snapshot(symbol))
        except FeedError:
            missing.append(symbol)
    report["crypto"] = {"rows": rows, "missing": missing}
    return report


def _pct(x):
    return "—" if x is None else f"{x:+.2%}"


def _num(x, nd=2):
    return "—" if x is None else f"{x:,.{nd}f}"


def render(rep: dict) -> str:
    src, d = rep["sources"], rep["desks"]
    out = [f"# تقرير مكاتب الأسواق — {rep['ts']}",
           f"المصادر: الأمريكي={src['us_equities']} | السعودي={src['saudi_equities']} | "
           f"أسعار أبيان الورقية={src['abyan_paper_quotes']} | مدفوع مهيأ={src['paid_configured'] or 'لا يوجد'}",
           "تنبيه: بيانات مجانية متأخرة للمراقبة فقط؛ لا تُستخدم لفتح مراكز.", ""]
    for key, title in (("us_equities", "مكتب الأسهم الأمريكية / تكامل الأسواق الأمريكية وأبيان"),
                       ("saudi_equities", "مكتب الأسهم السعودية / بيانات السوق السعودي")):
        desk = d[key]
        out.append(f"## {title} — {desk['status']}")
        if desk["status"] != "ok":
            out += [f"- {desk['summary']}", ""]
            continue
        out.append("| الرمز | السعر | التغير اليومي | الحجم | RSI14 | SMA20 | SMA50 | تقلب 20ي سنوي | الاتجاه |")
        out.append("|---|---|---|---|---|---|---|---|---|")
        for r in desk["data"]["rows"]:
            name = f"{r['symbol']} {r.get('name_ar') or ''}".strip()
            out.append(f"| {name} | {_num(r['price'])} | {_pct(r['chg_1d'])} | {_num(r['volume'], 0)} | "
                       f"{_num(r['rsi14'], 1)} | {_num(r['sma20'])} | {_num(r['sma50'])} | {_pct(r['vol20_ann'])} | "
                       f"{r['trend']} |")
        if desk["data"].get("errors"):
            out.append(f"- أخطاء: {desk['data']['errors']}")
        out.append("")
    q = d["quant"]
    out.append(f"## التحليل الكمي والإحصائي — {q['status']}")
    if q["status"] == "ok":
        out.append("| الرمز | أيام | تقلب سنوي | عائد سنة | أقصى تراجع | شارب (كامل الفترة، rf=0) | VaR95 يومي |")
        out.append("|---|---|---|---|---|---|---|")
        for s, st in q["data"].items():
            if s in ("correlation", "errors"):
                continue
            out.append(f"| {s} | {st['bars']} | {_pct(st['ann_vol'])} | {_pct(st['ret_1y'])} | "
                       f"{_pct(-st['max_drawdown'])} | {_num(st['sharpe_0rf'])} | {_pct(-st['var95_1bar'])} |")
        out.append("الارتباط (عوائد يومية على التواريخ المشتركة): " + ", ".join(
            f"{k}={_num(v)}" for k, v in q["data"]["correlation"].items()))
    else:
        out.append(f"- {q['summary']}")
    out.append("")
    de = d["data_eng"]
    out.append(f"## هندسة البيانات وجودة التغذية — {de['status']}")
    for s, r in de["data"].items():
        if r:
            out.append(f"- {s}: {r.get('bars')} شمعة، آخر شمعة {r.get('last_bar', '—')}، المصدر {r.get('source', '—')}، "
                       f"المشاكل: {', '.join(r['issues']) if r.get('issues') else 'لا يوجد'}")
        else:
            out.append(f"- {s}: غير متاح")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    os.environ.setdefault("TITAN_ALLOW_FILE_TOKEN", "1")
    from titan.company.runtime import CompanyRuntime
    secrets = None
    try:
        import keyring

        from titan.security.secrets import SecretStore

        class _ReadOnly:                   # the report only checks which keys exist; it never writes
            def get_password(self, service, username):
                return keyring.get_password(service, username)

            def set_password(self, service, username, password):
                raise RuntimeError("read-only")
        secrets = SecretStore(_ReadOnly())
    except Exception:  # noqa: BLE001 - no keyring: free sources only
        secrets = None
    rt = CompanyRuntime(":memory:", secret_store=secrets, max_workers=6)
    try:
        rep = rt.market_desks_report()
    finally:
        rt.workforce.shutdown()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(rep, ensure_ascii=False, indent=1, default=str) if a.json else render(rep))
    ok = sum(1 for d in rep["desks"].values() if d["status"] == "ok")
    return 0 if ok == len(rep["desks"]) else 1


if __name__ == "__main__":
    raise SystemExit(main())
