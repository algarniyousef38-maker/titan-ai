"""Free, keyless daily history for research (read-only, no account access).

- Saudi + US equities: Yahoo Finance chart endpoint (v8). Unofficial and
  delayed; terms allow personal, non-commercial use. Research and
  monitoring only: quotes from it are never used to open positions.
  Uses adjusted closes (splits + dividends) so returns are total returns.
- Crypto: Binance public klines (official public market-data endpoint).

Every series carries its source, fetch time and the still-forming bar is
dropped (no look-ahead). Nothing here can place orders.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime, timezone

UA = {"User-Agent": "Mozilla/5.0 (titan-capital research; read-only)"}
YAHOO_HOSTS = ("https://query1.finance.yahoo.com", "https://query2.finance.yahoo.com")
BINANCE_HOSTS = ("https://data-api.binance.vision", "https://api.binance.com")


class HistoryError(RuntimeError):
    pass


def _get(url: str, timeout: float = 20.0) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https hosts)
        return r.read()


@dataclass
class Series:
    symbol: str
    source: str
    dates: list[str]            # ISO dates (exchange calendar days with a close)
    close: list[float]          # adjusted close (total return) where the source offers it
    raw_close: list[float]
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    notes: str = ""

    def as_dict(self) -> dict:
        return {"symbol": self.symbol, "source": self.source, "bars": len(self.dates),
                "first": self.dates[0] if self.dates else None, "last": self.dates[-1] if self.dates else None,
                "last_close": self.raw_close[-1] if self.raw_close else None, "fetched_at": self.fetched_at,
                "notes": self.notes}


def _session_final(symbol: str, day: str, now: datetime | None = None) -> bool:
    """True when the daily bar for `day` can no longer change."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from titan.market import calendar as cal
    key = "saudi_equities" if symbol.upper().endswith(".SR") else "us_equities"
    now = now or datetime.now(timezone.utc)
    d = date.fromisoformat(day)
    today = now.astimezone(ZoneInfo(cal.SPECS[key].tz)).date()
    if d < today:
        return True
    if d > today:
        return False                      # a bar from the future: never trust it
    ses = cal.session(key, d)
    return ses is not None and now >= ses[1] + timedelta(minutes=30)


def yahoo_daily(symbol: str, start: date, end: date | None = None, fetch=_get, tz_offset_h: int = 0,
                now: datetime | None = None) -> Series:
    end = end or datetime.now(timezone.utc).date()
    p1 = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp())
    p2 = int(datetime(end.year, end.month, end.day, 23, 59, tzinfo=timezone.utc).timestamp())
    q = urllib.parse.urlencode({"period1": p1, "period2": p2, "interval": "1d", "events": "div,splits",
                                "includeAdjustedClose": "true"})
    errs = []
    for host in YAHOO_HOSTS:
        try:
            d = json.loads(fetch(f"{host}/v8/finance/chart/{urllib.parse.quote(symbol)}?{q}"))
            break
        except (urllib.error.URLError, OSError, ValueError) as e:
            errs.append(f"{host}: {type(e).__name__} {e}"[:200])
    else:
        raise HistoryError("; ".join(errs))
    res = (d.get("chart") or {}).get("result") or []
    if not res:
        raise HistoryError(f"{symbol}: {((d.get('chart') or {}).get('error') or {}).get('description', 'no data')}")
    r = res[0]
    meta = r.get("meta", {})
    ts = r.get("timestamp") or []
    quote = (r.get("indicators", {}).get("quote") or [{}])[0]
    adj = ((r.get("indicators", {}).get("adjclose") or [{}])[0]).get("adjclose") or quote.get("close") or []
    gmt = int(meta.get("gmtoffset") or tz_offset_h * 3600)
    dates, close, raw = [], [], []
    for t, c, a in zip(ts, quote.get("close") or [], adj):
        if c is None or a is None or c <= 0 or a <= 0:
            continue
        dd = datetime.fromtimestamp(t + gmt, timezone.utc).date().isoformat()
        if dates and dd == dates[-1]:       # duplicate day (provider artefact): keep the later row
            dates.pop(); close.pop(); raw.pop()
        dates.append(dd); close.append(float(a)); raw.append(float(c))
    # Fail closed on the still-forming bar (review on PR #35): never trust provider metadata for this.
    # A bar dated today (exchange time) is kept only once our own calendar says that day's session,
    # incl. closing auction / trade-at-last, ended at least 30 minutes ago.
    if dates and not _session_final(symbol, dates[-1], now):
        dates.pop(); close.pop(); raw.pop()
    if not dates:
        raise HistoryError(f"{symbol}: empty series")
    return Series(symbol, "yahoo-chart-v8 (unofficial, delayed, adjusted close)", dates, close, raw,
                  notes=f"exchange={meta.get('exchangeName')} currency={meta.get('currency')} tz={meta.get('exchangeTimezoneName')}")


def binance_daily(symbol: str, start: date, fetch=_get) -> Series:
    ms = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    now_ms = time.time() * 1000
    rows, host_used, errs = [], None, []
    for host in BINANCE_HOSTS:
        try:
            cur = ms
            rows = []
            while True:
                chunk = json.loads(fetch(f"{host}/api/v3/klines?symbol={symbol}&interval=1d&startTime={cur}&limit=1000"))
                rows.extend(chunk)
                if len(chunk) < 1000:
                    break
                cur = chunk[-1][0] + 86_400_000
            host_used = host
            break
        except (urllib.error.URLError, OSError, ValueError) as e:
            errs.append(f"{host}: {type(e).__name__} {e}"[:200])
    if host_used is None:
        raise HistoryError("; ".join(errs))
    rows = [r for r in rows if r[6] < now_ms]          # closed candles only
    if not rows:
        raise HistoryError(f"{symbol}: empty series")
    dates = [datetime.fromtimestamp(r[0] / 1000, timezone.utc).date().isoformat() for r in rows]
    c = [float(r[4]) for r in rows]
    return Series(symbol, f"binance-public klines ({host_used})", dates, c, c)


def align(series: list[Series]) -> dict:
    """Common dates only (no filling): dates, adjusted closes (returns) and raw closes (price levels)."""
    common = None
    for s in series:
        common = set(s.dates) if common is None else common & set(s.dates)
    dates = sorted(common or [])
    closes, raw = {}, {}
    for s in series:
        m, mr = dict(zip(s.dates, s.close)), dict(zip(s.dates, s.raw_close))
        closes[s.symbol] = [m[d] for d in dates]
        raw[s.symbol] = [mr[d] for d in dates]
    return {"dates": dates, "closes": closes, "raw": raw}
