"""Free market data for monitoring and reports: Yahoo Finance via `yfinance`.

- No key, no subscription. Covers US stocks/ETFs (SPY, AAPL...), Tadawul with
  the `.SR` suffix (2222.SR...), the TASI index (^TASI.SR) and crypto (BTC-USD).
- Unofficial: yfinance reads Yahoo's public web endpoints. It is not a licensed
  feed, it can be delayed (Tadawul usually ~15 min) and it can break or be
  rate-limited without notice. Every quote here is marked delayed=True and
  source="yahoo-free", so it is used for reports and monitoring only: nothing
  in this module is passed to the risk engine or the execution gateway.
- Failures raise FeedError with the reason; the caller shows "غير متاح".
  Nothing is ever filled in or estimated when a fetch fails.
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable

from titan.adapters.base import Bar
from titan.market.feeds import FeedError

SOURCE = "yahoo-free"

# Universe used by the reports (owner's list, 2026-12-10).
US_INDEX_ETFS = ["SPY", "QQQ"]
US_STOCKS = ["AAPL", "NVDA", "MSFT", "GOOGL"]
SAUDI_STOCKS = {"2222.SR": ("أرامكو", "Saudi Aramco"), "1120.SR": ("الراجحي", "Al Rajhi Bank"),
                "2010.SR": ("سابك", "SABIC"), "7010.SR": ("STC", "STC"), "1180.SR": ("الأهلي", "Saudi National Bank")}
SAUDI_INDEX = "^TASI.SR"
CRYPTO = ["BTC-USD", "ETH-USD"]
NAMES = {"SPY": ("صندوق S&P 500", "S&P 500 ETF"), "QQQ": ("صندوق ناسداك 100", "Nasdaq-100 ETF"),
         "AAPL": ("أبل", "Apple"), "NVDA": ("إنفيديا", "NVIDIA"), "MSFT": ("مايكروسوفت", "Microsoft"),
         "GOOGL": ("ألفابت", "Alphabet"), SAUDI_INDEX: ("مؤشر تاسي", "TASI index"),
         "BTC-USD": ("بيتكوين", "Bitcoin"), "ETH-USD": ("إيثيريوم", "Ether"), **SAUDI_STOCKS}


def _num(x) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


_YF_LOCK = threading.Lock()


class _nolock:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _yf_history(symbol: str, period: str) -> list[Bar]:
    """Daily bars from yfinance. Imported lazily so the core still runs without it."""
    try:
        import yfinance as yf
    except ImportError as e:  # pragma: no cover - dependency is declared in pyproject
        raise FeedError("yfinance is not installed (pip install -e backend)") from e
    df, err = None, None
    for attempt in range(3):
        try:
            with _YF_LOCK if attempt else _nolock():   # retries run serialised (yfinance's sqlite tz cache)
                df = yf.Ticker(symbol).history(period=period, interval="1d", auto_adjust=False, actions=False,
                                               raise_errors=True, timeout=15)
            break
        except Exception as e:  # noqa: BLE001 - yfinance raises many types; report, never guess
            err = e
            if "locked" not in str(e) and "Rate" not in type(e).__name__:
                break
            time.sleep(0.5 * (attempt + 1))
    if df is None:
        raise FeedError(f"{symbol}: {type(err).__name__}: {str(err)[:160]}") from err
    if df is None or df.empty:
        raise FeedError(f"{symbol}: no data returned")
    out = []
    for ts, r in df.iterrows():
        o, h, l, c, v = (_num(r.get(k)) for k in ("Open", "High", "Low", "Close", "Volume"))
        if None in (o, h, l, c):
            continue                       # a row with missing prices is dropped, not repaired
        t = ts.to_pydatetime()
        t = t.replace(tzinfo=timezone.utc) if t.tzinfo is None else t.astimezone(timezone.utc)
        out.append(Bar(t, Decimal(str(o)), Decimal(str(h)), Decimal(str(l)), Decimal(str(c)),
                       Decimal(str(v or 0)), SOURCE))
    if not out:
        raise FeedError(f"{symbol}: only empty rows returned")
    return out


class FreeMarketDataProvider:
    """Daily history + latest quote per symbol, cached briefly to stay polite."""

    name = SOURCE
    delayed = True

    def __init__(self, history_fn: Callable[[str, str], list[Bar]] | None = None, ttl_s: float = 120.0,
                 clock: Callable[[], float] = time.time):
        self._history_fn = history_fn
        self.ttl_s, self._clock = ttl_s, clock
        self._cache: dict[tuple[str, str], tuple[float, list[Bar]]] = {}
        self._lock = threading.Lock()
        self.last_error: str | None = None
        self.last_ok: datetime | None = None

    def history(self, symbol: str, period: str = "1y") -> list[Bar]:
        key = (symbol, period)
        now = self._clock()
        with self._lock:
            hit = self._cache.get(key)
        if hit and now - hit[0] < self.ttl_s:
            return hit[1]
        try:
            bars = (self._history_fn or _yf_history)(symbol, period)
        except FeedError as e:
            self.last_error = str(e)
            raise
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{symbol}: {type(e).__name__}: {str(e)[:160]}"
            raise FeedError(self.last_error) from e
        with self._lock:
            self._cache[key] = (now, bars)
        self.last_ok = datetime.now(timezone.utc)
        return bars

    def bars(self, symbol: str) -> list[Bar]:
        """Same shape as StooqDaily.bars (used by the US/Saudi monitors)."""
        return self.history(symbol, "2y")

    def quote(self, symbol: str) -> dict:
        b = self.history(symbol, "1y")
        if len(b) < 2:
            raise FeedError(f"{symbol}: fewer than 2 daily bars")
        last, prev = b[-1], b[-2]
        return {"symbol": symbol, "price": float(last.close), "prev_close": float(prev.close),
                "change": float(last.close - prev.close), "change_pct": float(last.close / prev.close - 1),
                "volume": float(last.volume), "bar_date": last.ts.date().isoformat(), "ts": last.ts.isoformat(),
                "source": SOURCE, "delayed": True}
