"""Free, keyless market data from official/public endpoints.

- Binance public REST (market data only, no key, no account access):
  https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints
  Tries api.binance.com, then the public mirror data-api.binance.vision.
- Stooq daily CSV for US equities: free, end-of-day/delayed. Quotes from it are
  marked is_delayed=True, so the risk engine refuses to open positions with
  them (monitoring and backtests only).

Nothing here can place orders.
"""
from __future__ import annotations

import csv
import io
import json
import urllib.error
import urllib.request
from datetime import datetime, timezone
from decimal import Decimal

from titan.adapters.base import Bar
from titan.domain.models import Instrument, Market, Quote

UA = {"User-Agent": "titan-capital/0.2 (local research)"}
BINANCE_HOSTS = ("https://api.binance.com", "https://data-api.binance.vision")


class FeedError(RuntimeError):
    pass


def _get(url: str, timeout: float = 8.0) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https hosts)
        return r.read()


class BinancePublic:
    def __init__(self, fetch=_get):
        self._fetch = fetch
        self.host_used: str | None = None
        self.last_ok: datetime | None = None
        self.last_error: str | None = None

    def _json(self, path: str):
        errs = []
        for h in ([self.host_used] if self.host_used else []) + [x for x in BINANCE_HOSTS if x != self.host_used]:
            try:
                data = json.loads(self._fetch(h + path))
                self.host_used, self.last_ok, self.last_error = h, datetime.now(timezone.utc), None
                return data
            except (urllib.error.URLError, OSError, ValueError) as e:
                errs.append(f"{h}: {type(e).__name__} {e}")
        self.last_error = "; ".join(errs)[:500]
        raise FeedError(self.last_error)

    def quote(self, symbol: str) -> Quote:
        d = self._json(f"/api/v3/ticker/bookTicker?symbol={symbol}")
        inst = Instrument(symbol, Market.CRYPTO_SPOT, "USDT")
        # bookTicker has no timestamp; we stamp receive time (documented limitation)
        return Quote(inst, Decimal(d["bidPrice"]), Decimal(d["askPrice"]), None,
                     datetime.now(timezone.utc), "binance-public", False)

    def klines(self, symbol: str, interval: str = "1h", limit: int = 500) -> list[Bar]:
        rows = self._json(f"/api/v3/klines?symbol={symbol}&interval={interval}&limit={limit}")
        now_ms = datetime.now(timezone.utc).timestamp() * 1000
        out = []
        for r in rows:
            if r[6] > now_ms:   # drop the still-forming candle (no look-ahead)
                continue
            out.append(Bar(datetime.fromtimestamp(r[0] / 1000, timezone.utc), Decimal(r[1]), Decimal(r[2]),
                           Decimal(r[3]), Decimal(r[4]), Decimal(r[5]), "binance-public"))
        return out


class StooqDaily:
    """US equities, daily bars, delayed. Monitoring/backtesting only."""

    def __init__(self, fetch=_get):
        self._fetch = fetch
        self.last_error: str | None = None

    def bars(self, symbol: str) -> list[Bar]:
        try:
            raw = self._fetch(f"https://stooq.com/q/d/l/?s={symbol.lower()}.us&i=d").decode()
        except (urllib.error.URLError, OSError) as e:
            self.last_error = f"{type(e).__name__} {e}"
            raise FeedError(self.last_error)
        rows = list(csv.DictReader(io.StringIO(raw)))
        if not rows or "Close" not in rows[0]:
            self.last_error = "no data (symbol unknown or provider limit)"
            raise FeedError(self.last_error)
        return [Bar(datetime.fromisoformat(r["Date"]).replace(tzinfo=timezone.utc), Decimal(r["Open"]),
                    Decimal(r["High"]), Decimal(r["Low"]), Decimal(r["Close"]), Decimal(r.get("Volume") or 0),
                    "stooq-delayed") for r in rows[-400:]]


class AlphaVantageDaily:
    """US equities daily bars via Alpha Vantage (free key, ~25 requests/day).
    Delayed data: monitoring/backtesting only. Key: alpha_vantage_key."""

    def __init__(self, key: str, fetch=_get):
        self._key, self._fetch = key, fetch
        self.last_error: str | None = None

    def bars(self, symbol: str) -> list[Bar]:
        try:
            d = json.loads(self._fetch("https://www.alphavantage.co/query?function=TIME_SERIES_DAILY"
                                       f"&symbol={symbol.upper()}&outputsize=compact&apikey={self._key}"))
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.last_error = type(e).__name__
            raise FeedError(self.last_error)
        ts = d.get("Time Series (Daily)")
        if not ts:
            self.last_error = (d.get("Note") or d.get("Information") or d.get("Error Message") or "no data")[:200]
            raise FeedError(self.last_error)
        return [Bar(datetime.fromisoformat(k).replace(tzinfo=timezone.utc), Decimal(v["1. open"]), Decimal(v["2. high"]),
                    Decimal(v["3. low"]), Decimal(v["4. close"]), Decimal(v["5. volume"]), "alphavantage-delayed")
                for k, v in sorted(ts.items())]


class EdgarFacts:
    """SEC EDGAR XBRL company facts (free, official). SEC asks for a
    descriptive User-Agent with contact info; set TITAN_SEC_UA on the PC."""

    TICKERS = "https://www.sec.gov/files/company_tickers.json"

    def __init__(self, user_agent: str | None, fetch=None):
        self.ua = user_agent
        self._fetch = fetch
        self._cik: dict[str, int] = {}

    def _get(self, url):
        if self._fetch:
            return self._fetch(url)
        req = urllib.request.Request(url, headers={"User-Agent": self.ua or ""})
        with urllib.request.urlopen(req, timeout=10) as r:  # noqa: S310
            return r.read()

    def latest(self, ticker: str) -> dict:
        if not self.ua:
            raise FeedError("TITAN_SEC_UA not set (SEC requires a contact User-Agent)")
        if not self._cik:
            for v in json.loads(self._get(self.TICKERS)).values():
                self._cik[v["ticker"].upper()] = int(v["cik_str"])
        cik = self._cik.get(ticker.upper())
        if cik is None:
            raise FeedError(f"unknown ticker {ticker}")
        facts = json.loads(self._get(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"))
        gaap = facts.get("facts", {}).get("us-gaap", {})
        out = {"ticker": ticker.upper(), "cik": cik}
        for tag in ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "NetIncomeLoss", "Assets",
                    "Liabilities"):
            units = gaap.get(tag, {}).get("units", {}).get("USD", [])
            annual = [u for u in units if u.get("form") == "10-K" and u.get("fp") == "FY"]
            if annual:
                last = max(annual, key=lambda u: u["end"])
                out[tag] = {"value": last["val"], "period_end": last["end"], "filed": last["filed"]}
        return out


class YahooDaily:
    """Saudi (Tadawul, e.g. 2222.SR, ^TASI.SR) and US daily bars from Yahoo's chart
    endpoint: free, keyless, unofficial and delayed (personal-use terms). Bars are
    marked "yahoo-delayed"; like Stooq, they are for monitoring and research only
    and are never used as quotes for orders."""

    def __init__(self, fetch=None, days: int = 600):
        from titan.market import history as _h
        self._h = _h
        self._fetch = fetch or _h._get
        self._days = days
        self.last_error: str | None = None
        self.last_ok: datetime | None = None

    def bars(self, symbol: str) -> list[Bar]:
        from datetime import timedelta
        start = (datetime.now(timezone.utc) - timedelta(days=self._days)).date()
        try:
            s = self._h.yahoo_daily(symbol, start, fetch=self._fetch)
        except self._h.HistoryError as e:
            self.last_error = f"{symbol}: {e}"[:300]
            raise FeedError(self.last_error)
        self.last_error, self.last_ok = None, datetime.now(timezone.utc)
        return [Bar(datetime.fromisoformat(d).replace(tzinfo=timezone.utc), Decimal(str(c)), Decimal(str(c)),
                    Decimal(str(c)), Decimal(str(c)), Decimal(0), "yahoo-delayed")
                for d, c in zip(s.dates, s.raw_close)]
