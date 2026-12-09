"""MarketDataRouter: one interface for Saudi (SA:) and US (US:) data.

Providers per market are tried in order; a provider that is not configured (no key) or fails
is skipped and the reason recorded, so the caller always knows which source answered and
whether it is delayed. Delayed data is labelled and the RiskEngine refuses to open positions
on it (existing rule), so the free fallbacks are safe for monitoring and research.

Default routing (best first):
  SA:  SAHMK (licensed; needs `sahmk_api_key`)  -> Mubasher (needs contract)  -> Yahoo (delayed, free)
  US:  Alpaca IEX (free paper account keys)    -> Polygon (key; real-time is a paid plan) -> Yahoo
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from titan.unified.symbols import UnifiedSymbol, parse


class ProviderNotConfigured(RuntimeError):
    pass


class ProviderError(RuntimeError):
    pass


@dataclass(frozen=True)
class UnifiedQuote:
    symbol: str             # canonical SA:/US:
    currency: str
    bid: Decimal | None
    ask: Decimal | None
    last: Decimal | None
    ts: datetime            # provider timestamp (or bar date for EOD sources)
    source: str
    delayed: bool

    def to_dict(self) -> dict:
        d = asdict(self)
        d["ts"] = self.ts.isoformat()
        for k in ("bid", "ask", "last"):
            d[k] = None if d[k] is None else float(d[k])
        return d


@dataclass(frozen=True)
class UnifiedBar:
    symbol: str
    currency: str
    day: date
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal
    adj_close: Decimal | None
    source: str
    delayed: bool


def _get_json(url: str, headers: dict | None = None, timeout: float = 15.0):
    req = urllib.request.Request(url, headers={"User-Agent": "titan-capital/0.3 (read-only)", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 (fixed https hosts)
        return json.loads(r.read())


def _rfc3339(t: str) -> datetime:
    """'2026-12-09T15:30:01.123456789Z' -> aware datetime (fraction cut to microseconds)."""
    t = t.replace("Z", "+00:00")
    if "." in t:
        head, rest = t.split(".", 1)
        frac = "".join(ch for ch in rest if ch.isdigit())
        tz = rest[len(frac):] or "+00:00"
        t = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    return datetime.fromisoformat(t)


class BaseMarketDataProvider(ABC):
    name = "base"
    markets: frozenset[str] = frozenset()      # {"SA"}, {"US"} or both
    delayed = True

    @abstractmethod
    def get_quote(self, sym: UnifiedSymbol) -> UnifiedQuote: ...

    @abstractmethod
    def get_historical_bars(self, sym: UnifiedSymbol, start: date, end: date | None = None) -> list[UnifiedBar]: ...

    def get_fundamentals(self, sym: UnifiedSymbol) -> dict:
        raise ProviderNotConfigured(f"{self.name}: fundamentals not offered")

    def configured(self) -> bool:
        return True


# ------------------------------------------------------------------ Yahoo (free fallback)

class YahooProvider(BaseMarketDataProvider):
    """Free, keyless, unofficial and delayed (same endpoint as titan.market.history). This is the
    'yfinance' role without adding the yfinance dependency: SA:2222 -> 2222.SR."""
    name, markets, delayed = "yahoo-delayed", frozenset({"SA", "US"}), True

    def __init__(self, fetch=None):
        from titan.market import history
        self._h = history
        self._fetch = fetch or history._get

    def get_historical_bars(self, sym, start, end=None):
        try:
            s = self._h.yahoo_daily(sym.yahoo, start, end, fetch=self._fetch)
        except self._h.HistoryError as e:
            raise ProviderError(str(e)) from None
        D = lambda x: Decimal(str(x))  # noqa: E731
        return [UnifiedBar(sym.canonical, sym.currency, date.fromisoformat(d), D(c), D(c), D(c), D(c), Decimal(0),
                           D(a), self.name, True) for d, c, a in zip(s.dates, s.raw_close, s.close)]

    def get_quote(self, sym):
        bars = self.get_historical_bars(sym, datetime.now(timezone.utc).date() - timedelta(days=14))
        b = bars[-1]
        return UnifiedQuote(sym.canonical, sym.currency, None, None, b.close,
                            datetime(b.day.year, b.day.month, b.day.day, tzinfo=timezone.utc), self.name, True)


# ------------------------------------------------------------------ US: Alpaca, Polygon

class AlpacaDataProvider(BaseMarketDataProvider):
    """Alpaca Market Data v2, IEX feed (free with an Alpaca paper account). Keys: alpaca_key_id,
    alpaca_secret_key. Docs: https://docs.alpaca.markets/reference/stocklatestquotesingle"""
    name, markets, delayed = "alpaca-iex", frozenset({"US"}), False
    HOST = "https://data.alpaca.markets"

    def __init__(self, secrets=None, fetch=_get_json, feed: str = "iex"):
        self._s, self._fetch, self.feed = secrets, fetch, feed

    def _keys(self):
        try:
            k, s = self._s.get("alpaca_key_id"), self._s.get("alpaca_secret_key")
        except Exception:  # noqa: BLE001
            k = s = None
        if not (k and s):
            raise ProviderNotConfigured("alpaca keys not set (free paper account: scripts\\set-secret.ps1)")
        return {"APCA-API-KEY-ID": k, "APCA-API-SECRET-KEY": s}

    def configured(self):
        try:
            self._keys()
            return True
        except ProviderNotConfigured:
            return False

    def get_quote(self, sym):
        h = self._keys()
        d = self._fetch(f"{self.HOST}/v2/stocks/{urllib.parse.quote(sym.ticker)}/quotes/latest?feed={self.feed}", h)
        q = d["quote"]
        return UnifiedQuote(sym.canonical, "USD", Decimal(str(q["bp"])), Decimal(str(q["ap"])), None,
                            _rfc3339(q["t"]), self.name, False)

    def get_historical_bars(self, sym, start, end=None):
        h = self._keys()
        q = urllib.parse.urlencode({"timeframe": "1Day", "start": start.isoformat(), "adjustment": "all",
                                    "feed": self.feed, "limit": 10000, **({"end": end.isoformat()} if end else {})})
        d = self._fetch(f"{self.HOST}/v2/stocks/{urllib.parse.quote(sym.ticker)}/bars?{q}", h)
        D = lambda x: Decimal(str(x))  # noqa: E731
        return [UnifiedBar(sym.canonical, "USD", date.fromisoformat(b["t"][:10]), D(b["o"]), D(b["h"]), D(b["l"]),
                           D(b["c"]), D(b["v"]), D(b["c"]), self.name, False) for b in d.get("bars") or []]


class PolygonProvider(BaseMarketDataProvider):
    """Polygon.io aggregates. Key: polygon_api_key. The free plan is end-of-day/delayed; real-time is
    a paid plan and needs the owner's approval before it is enabled."""
    name, markets, delayed = "polygon", frozenset({"US"}), True
    HOST = "https://api.polygon.io"

    def __init__(self, secrets=None, fetch=_get_json):
        self._s, self._fetch = secrets, fetch

    def _key(self):
        try:
            k = self._s.get("polygon_api_key")
        except Exception:  # noqa: BLE001
            k = None
        if not k:
            raise ProviderNotConfigured("polygon_api_key not set")
        return k

    def configured(self):
        try:
            self._key()
            return True
        except ProviderNotConfigured:
            return False

    def get_historical_bars(self, sym, start, end=None):
        k = self._key()
        end = end or datetime.now(timezone.utc).date()
        d = self._fetch(f"{self.HOST}/v2/aggs/ticker/{urllib.parse.quote(sym.ticker)}/range/1/day/{start}/{end}"
                        f"?adjusted=true&sort=asc&limit=50000&apiKey={k}")
        D = lambda x: Decimal(str(x))  # noqa: E731
        return [UnifiedBar(sym.canonical, "USD", datetime.fromtimestamp(b["t"] / 1000, timezone.utc).date(), D(b["o"]),
                           D(b["h"]), D(b["l"]), D(b["c"]), D(b.get("v", 0)), D(b["c"]), self.name, True)
                for b in d.get("results") or []]

    def get_quote(self, sym):
        b = self.get_historical_bars(sym, datetime.now(timezone.utc).date() - timedelta(days=10))
        if not b:
            raise ProviderError("polygon: no bars")
        x = b[-1]
        return UnifiedQuote(sym.canonical, "USD", None, None, x.close,
                            datetime(x.day.year, x.day.month, x.day.day, tzinfo=timezone.utc), self.name, True)


# ------------------------------------------------------------------ Saudi: SAHMK, Mubasher (interfaces)

class SahmkProvider(BaseMarketDataProvider):
    """SAHMK (https://sahmk.sa/developers/docs, base https://api.sahmk.sa/api/v1, X-API-Key).
    Licensed Saudi data. The interface is ready; endpoint paths and the plan's real-time
    entitlement must be verified against the owner's subscription before it answers."""
    name, markets, delayed = "sahmk", frozenset({"SA"}), False

    def __init__(self, secrets=None):
        self._s = secrets

    def configured(self):
        try:
            return bool(self._s.get("sahmk_api_key"))
        except Exception:  # noqa: BLE001
            return False

    def _need(self):
        if not self.configured():
            raise ProviderNotConfigured("sahmk_api_key not set (licensed Saudi feed; paid plan needs owner approval)")
        raise ProviderNotConfigured("sahmk: endpoints pending verification against the owner's plan")

    def get_quote(self, sym):
        self._need()

    def get_historical_bars(self, sym, start, end=None):
        self._need()


class MubasherProvider(SahmkProvider):
    """Mubasher API (REST/WebSocket) needs a commercial contract; interface only."""
    name = "mubasher"

    def configured(self):
        return False

    def _need(self):
        raise ProviderNotConfigured("mubasher: needs a commercial data contract (owner decision)")


class EdgarFundamentals(BaseMarketDataProvider):
    """US fundamentals from SEC EDGAR XBRL (free, official). Needs TITAN_SEC_UA contact string."""
    name, markets, delayed = "sec-edgar", frozenset({"US"}), True

    def __init__(self, edgar=None):
        from titan.market.feeds import EdgarFacts
        import os
        self._e = edgar or EdgarFacts(os.environ.get("TITAN_SEC_UA"))

    def get_quote(self, sym):
        raise ProviderNotConfigured("edgar: fundamentals only")

    def get_historical_bars(self, sym, start, end=None):
        raise ProviderNotConfigured("edgar: fundamentals only")

    def get_fundamentals(self, sym):
        from titan.market.feeds import FeedError
        try:
            return self._e.latest(sym.ticker)
        except FeedError as e:
            raise ProviderNotConfigured(str(e)) from None


# ------------------------------------------------------------------ router

@dataclass
class RouteResult:
    value: object
    provider: str
    delayed: bool
    skipped: list = field(default_factory=list)      # [(provider, reason)]


class MarketDataRouter:
    def __init__(self, routes: dict[str, list[BaseMarketDataProvider]]):
        self.routes = routes
        self.last: dict[str, dict] = {}

    @classmethod
    def default(cls, secrets=None, fetch=None) -> "MarketDataRouter":
        y = YahooProvider(fetch)
        return cls({"SA": [SahmkProvider(secrets), MubasherProvider(), y],
                    "US": [AlpacaDataProvider(secrets), PolygonProvider(secrets), y, EdgarFundamentals()]})

    def _route(self, symbol: str, op: str, *args) -> RouteResult:
        sym = parse(symbol)
        skipped = []
        for p in self.routes.get(sym.prefix, []):
            if sym.prefix not in p.markets:
                continue
            t0 = time.monotonic()
            try:
                v = getattr(p, op)(sym, *args)
            except (ProviderNotConfigured, ProviderError, OSError, KeyError, ValueError) as e:
                skipped.append((p.name, f"{type(e).__name__}: {e}"[:200]))
                continue
            self.last[sym.prefix] = {"provider": p.name, "op": op, "ms": int((time.monotonic() - t0) * 1000),
                                     "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            return RouteResult(v, p.name, p.delayed, skipped)
        raise ProviderError(f"no provider answered {op} for {sym}: {skipped}")

    def get_quote(self, symbol: str) -> RouteResult:
        return self._route(symbol, "get_quote")

    def get_historical_bars(self, symbol: str, start: date, end: date | None = None) -> RouteResult:
        return self._route(symbol, "get_historical_bars", start, end)

    def get_fundamentals(self, symbol: str) -> RouteResult:
        return self._route(symbol, "get_fundamentals")

    def status(self) -> dict:
        return {m: [{"provider": p.name, "configured": p.configured(), "delayed": p.delayed} for p in ps]
                for m, ps in self.routes.items()} | {"last": self.last}
