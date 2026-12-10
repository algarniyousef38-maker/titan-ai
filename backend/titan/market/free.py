"""FreeMarketDataProvider: free, keyless market data through yfinance.

Covers US equities/ETFs (AAPL, SPY ...), Saudi equities on Tadawul with the
Yahoo ".SR" suffix (2222.SR Aramco, 1120.SR Al Rajhi ...) and crypto pairs
(BTC-USD ...). Yahoo data is unofficial and may lag; every quote built here
is marked is_delayed=True, so the risk engine never opens a position on it.
Use it for monitoring, reports, quant statistics and backtests only.

Priority: a paid/licensed source (ABYAN_* keys, SAHMK, Alpha Vantage) wins
whenever it is configured; this provider is the automatic fallback.

Nothing here can place orders.
"""
from __future__ import annotations

import math
import os
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal

from titan.adapters.base import Bar
from titan.domain.models import Instrument, Market, Quote
from titan.market.feeds import FeedError

SOURCE = "yfinance-delayed"

US_WATCH = ["SPY", "QQQ", "AAPL", "NVDA", "MSFT", "GOOGL"]
SAUDI_WATCH = {"2222.SR": "أرامكو", "1120.SR": "الراجحي", "2010.SR": "سابك", "7010.SR": "STC",
               "1180.SR": "الأهلي"}
CRYPTO_WATCH = ["BTC-USD", "ETH-USD"]


def market_of(symbol: str) -> Market:
    s = symbol.upper()
    if s.endswith(".SR"):
        return Market.SAUDI_EQUITY
    if s.endswith("-USD") or s.endswith("-USDT"):
        return Market.CRYPTO_SPOT
    return Market.US_EQUITY


def currency_of(symbol: str) -> str:
    return {Market.SAUDI_EQUITY: "SAR"}.get(market_of(symbol), "USD")


def yahoo_available() -> bool:
    try:
        import yfinance  # noqa: F401
        return True
    except Exception:  # noqa: BLE001
        return False


def paid_sources(secrets=None, environ=None) -> list[str]:
    """Names of paid/licensed market-data sources that are configured. Empty
    values in .env do not count. Secret values are never read, only presence."""
    env = os.environ if environ is None else environ
    out = []
    if any(k.startswith("ABYAN_") and str(v).strip() for k, v in env.items()):
        out.append("abyan")

    def has(name):
        try:
            return bool(secrets and secrets.has(name))
        except Exception:  # noqa: BLE001
            return False
    if has("abyan_api_key") and "abyan" not in out:
        out.append("abyan")
    if has("sahmk_api_key") or str(env.get("SAHMK_API_KEY", "")).strip():
        out.append("sahmk")
    if has("alpha_vantage_key") or str(env.get("ALPHA_VANTAGE_KEY", "")).strip():
        out.append("alpha_vantage")
    return out


def _f(x) -> float | None:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(v) else v


class FreeMarketDataProvider:
    """yfinance wrapper. `history_fn(symbol, period, interval)` and
    `info_fn(symbol)` are injectable for tests; defaults call yfinance."""

    def __init__(self, history_fn=None, info_fn=None, cache_ttl_s: int = 60):
        self._history = history_fn or self._yf_history
        self._info = info_fn or self._yf_info
        self.cache_ttl_s = cache_ttl_s
        self._cache: dict[tuple, tuple[float, object]] = {}
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self.last_ok: datetime | None = None
        self.name = SOURCE

    # ------------------------------------------------------------ yfinance
    @staticmethod
    def _yf_history(symbol: str, period: str, interval: str):
        import yfinance as yf
        df = yf.Ticker(symbol).history(period=period, interval=interval, auto_adjust=False, actions=False)
        rows = []
        for ts, r in df.iterrows():
            rows.append((ts.to_pydatetime(), r["Open"], r["High"], r["Low"], r["Close"], r.get("Volume", 0)))
        return rows

    @staticmethod
    def _yf_info(symbol: str) -> dict:
        import yfinance as yf
        fi = yf.Ticker(symbol).fast_info
        return {"last": fi.last_price, "prev_close": fi.previous_close, "volume": fi.last_volume,
                "currency": fi.currency}

    def _cached(self, key, fn):
        now = time.time()
        with self._lock:
            hit = self._cache.get(key)
            if hit and now - hit[0] < self.cache_ttl_s:
                return hit[1]
        val = fn()
        with self._lock:
            self._cache[key] = (now, val)
        return val

    # ------------------------------------------------------------------ api
    def bars(self, symbol: str, period: str = "2y", interval: str = "1d") -> list[Bar]:
        """Completed + current daily bars, oldest first. Rows with a missing
        price are dropped (Yahoo returns NaN on holidays for some symbols)."""
        def load():
            try:
                rows = self._history(symbol, period, interval)
            except Exception as e:  # noqa: BLE001 - network/provider errors become FeedError
                self.last_error = f"{symbol}: {type(e).__name__} {str(e)[:120]}"
                raise FeedError(self.last_error) from e
            out = []
            for ts, o, h, l, c, v in rows:
                vals = [_f(o), _f(h), _f(l), _f(c)]
                if any(x is None or x <= 0 for x in vals):
                    continue
                if interval.endswith(("d", "wk", "mo")):
                    # daily bars are stamped at exchange-local midnight (Riyadh = UTC+3): keep the
                    # exchange's trading date, else Tadawul bars land on the previous UTC day
                    ts = datetime(ts.year, ts.month, ts.day, tzinfo=timezone.utc)
                elif ts.tzinfo is None:
                    ts = ts.replace(tzinfo=timezone.utc)
                out.append(Bar(ts.astimezone(timezone.utc), *(Decimal(str(round(x, 6))) for x in vals),
                               Decimal(str(int(_f(v) or 0))), SOURCE))
            if not out:
                self.last_error = f"{symbol}: no data (unknown symbol or provider limit)"
                raise FeedError(self.last_error)
            self.last_ok, self.last_error = datetime.now(timezone.utc), None
            return out
        return self._cached(("bars", symbol, period, interval), load)

    def snapshot(self, symbol: str) -> dict:
        """Last price, daily change and volume. Falls back to the last two
        daily bars when the live fields are missing."""
        def load():
            info = {}
            try:
                info = self._info(symbol) or {}
            except Exception as e:  # noqa: BLE001
                self.last_error = f"{symbol}: {type(e).__name__}"
            last, prev, vol = _f(info.get("last")), _f(info.get("prev_close")), _f(info.get("volume"))
            if last is None or prev is None:
                b = self.bars(symbol)
                last = last if last is not None else float(b[-1].close)
                prev = prev if prev is not None else (float(b[-2].close) if len(b) > 1 else last)
                vol = vol if vol is not None else float(b[-1].volume)
            if not last or last <= 0:
                raise FeedError(f"{symbol}: no price")
            return {"symbol": symbol, "market": market_of(symbol).value,
                    "currency": info.get("currency") or currency_of(symbol), "price": last, "prev_close": prev,
                    "chg_1d": (last / prev - 1) if prev else None, "volume": vol,
                    "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": SOURCE,
                    "delayed": True}
        return self._cached(("snap", symbol), load)

    def quote(self, symbol: str) -> Quote:
        """Quote for monitoring / paper fills. No bid/ask on the free feed: bid=ask=last.
        is_delayed=True keeps the risk engine from opening positions on it."""
        s = self.snapshot(symbol)
        px = Decimal(str(round(s["price"], 6)))
        inst = Instrument(symbol, market_of(symbol), s["currency"])
        return Quote(inst, px, px, px, datetime.now(timezone.utc), SOURCE, True)
