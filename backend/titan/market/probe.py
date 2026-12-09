"""Read-only market connectivity probe.

`python -m titan.market.probe [--json out.json]`

A market counts as connected only when a real request returned a recent
closed bar during this run. Each row records source, latency, the last bar
date and its age, or the exact error. No keys are read and no orders can
be sent; the IBKR check only opens a TCP socket to a local *paper* port to
see whether TWS/IB Gateway is listening (no API handshake, no login).
"""
from __future__ import annotations

import argparse
import json
import platform
import socket
import sys
import time
from datetime import date, datetime, timedelta, timezone

from titan.market import history as H

# (market, symbol, fetcher, max age in calendar days for a "fresh" bar)
CHECKS = (
    ("saudi_equities", "^TASI.SR", "yahoo", 6),
    ("saudi_equities", "2222.SR", "yahoo", 6),
    ("saudi_equities", "1120.SR", "yahoo", 6),
    ("us_equities", "SPY", "yahoo", 6),
    ("us_equities", "QQQ", "yahoo", 6),
    ("crypto_spot", "BTCUSDT", "binance", 2),
    ("crypto_spot", "ETHUSDT", "binance", 2),
)
IBKR_PAPER_PORTS = (7497, 4002)


def _bar_check(market, symbol, kind, max_age, fetch=H._get) -> dict:
    t0 = time.monotonic()
    start = datetime.now(timezone.utc).date() - timedelta(days=20)
    row = {"market": market, "symbol": symbol}
    try:
        s = H.yahoo_daily(symbol, start, fetch=fetch) if kind == "yahoo" else H.binance_daily(symbol, start, fetch=fetch)
        age = (datetime.now(timezone.utc).date() - date.fromisoformat(s.dates[-1])).days
        row.update(ok=age <= max_age, source=s.source, last_bar=s.dates[-1], last_close=s.raw_close[-1],
                   age_days=age, bars=len(s.dates), notes=s.notes,
                   error=None if age <= max_age else f"stale: last bar {age} days old")
    except H.HistoryError as e:
        row.update(ok=False, source=kind, error=str(e)[:300])
    row["latency_ms"] = int((time.monotonic() - t0) * 1000)
    return row


def _ibkr_check(host: str = "127.0.0.1", timeout: float = 1.5) -> list[dict]:
    out = []
    for port in IBKR_PAPER_PORTS:
        row = {"market": "ibkr_paper", "symbol": f"{host}:{port}", "source": "tcp socket (no handshake)"}
        try:
            with socket.create_connection((host, port), timeout=timeout):
                row.update(ok=True, error=None, notes="paper port listening; API login not verified")
        except OSError as e:
            row.update(ok=False, error=f"{type(e).__name__}: nothing listening (TWS/IB Gateway paper not running)"
                       if isinstance(e, ConnectionRefusedError) else f"{type(e).__name__} {e}"[:200])
        out.append(row)
    return out


def run(fetch=H._get, ibkr: bool = True) -> dict:
    rows = [_bar_check(*c, fetch=fetch) for c in CHECKS]
    if ibkr:
        rows += _ibkr_check()
    summary = {}
    for r in rows:
        summary.setdefault(r["market"], []).append(r["ok"])
    return {"probe_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "host": platform.node(),
            "python": sys.version.split()[0], "rows": rows,
            "markets": {m: ("connected" if all(v) else "partial" if any(v) else "not_connected") for m, v in summary.items()}}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json")
    ap.add_argument("--no-ibkr", action="store_true")
    a = ap.parse_args(argv)
    rep = run(ibkr=not a.no_ibkr)
    for r in rep["rows"]:
        print(f"{'OK ' if r['ok'] else 'NO '} {r['market']:<15} {r['symbol']:<16} last={r.get('last_bar')} "
              f"close={r.get('last_close')} age={r.get('age_days')}d {r.get('latency_ms', '')}ms {r.get('error') or ''}")
    print(json.dumps(rep["markets"]))
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rep, f, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
