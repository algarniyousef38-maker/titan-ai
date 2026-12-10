"""Which market-data source each market uses, in priority order.

    1. Abyan (ABYAN_* keys)        -> US only, when an Abyan data client exists
    2. paid provider (owner's key) -> US: Alpha Vantage, Saudi: SAHMK
    3. free provider (yfinance)    -> always available, delayed, reports only

A source that is configured but cannot serve data is skipped with its reason
shown in the report; it is never silently treated as working. Abyan has no
public server API today (its client channel is an MCP connector whose orders
are confirmed in the Abyan app), so ABYAN_* keys are detected and reported,
and the chain falls through to the next source until a real client is added.
"""
from __future__ import annotations

import os
from typing import Callable

from titan.adapters.base import Bar
from titan.market.feeds import FeedError
from titan.market.free import CRYPTO, SAUDI_INDEX, SAUDI_STOCKS, FreeMarketDataProvider

ABYAN_SECRET = "abyan_api_key"


def market_of(symbol: str) -> str:
    if symbol.endswith(".SR") or symbol == SAUDI_INDEX:
        return "saudi"
    if symbol in CRYPTO or symbol.endswith("-USD"):
        return "crypto"
    return "us"


def abyan_keys_present(env=None, secrets_has: Callable[[str], bool] | None = None) -> bool:
    env = os.environ if env is None else env
    if any(k.startswith("ABYAN_") and str(v).strip() for k, v in env.items()):
        return True
    return bool(secrets_has and secrets_has(ABYAN_SECRET))


class MarketData:
    """history()/quote() through the first source that works for that market."""

    def __init__(self, free: FreeMarketDataProvider | None = None, *, env=None,
                 secrets_has: Callable[[str], bool] | None = None, paid_us=None, abyan_client=None):
        self.free = free or FreeMarketDataProvider()
        self._env = os.environ if env is None else env
        self._secrets_has = secrets_has or (lambda _n: False)
        self.paid_us = paid_us                 # e.g. AlphaVantageDaily when the owner set its key
        self.abyan_client = abyan_client       # none exists yet (no public Abyan data API)
        self.used: dict[str, str] = {}         # symbol -> source actually used last time

    # ------------------------------------------------------------ chain
    def chain(self, market: str) -> list[dict]:
        out = []
        if market == "us":
            if abyan_keys_present(self._env, self._secrets_has):
                out.append({"source": "abyan", "configured": True, "usable": self.abyan_client is not None,
                            "reason": None if self.abyan_client else
                            "ABYAN_* keys found, but Abyan offers no server data API yet; skipped"})
            else:
                out.append({"source": "abyan", "configured": False, "usable": False, "reason": "ABYAN_* not set"})
            out.append({"source": "alpha_vantage", "configured": self.paid_us is not None,
                        "usable": self.paid_us is not None,
                        "reason": None if self.paid_us else "alpha_vantage_key not set"})
        elif market == "saudi":
            has = self._secrets_has("sahmk_api_key")
            out.append({"source": "sahmk", "configured": has, "usable": False,
                        "reason": "SAHMK key set, data client not implemented yet; skipped" if has
                        else "sahmk_api_key not set"})
        out.append({"source": self.free.name, "configured": True, "usable": True, "reason": None})
        return out

    def _sources(self, symbol: str):
        m = market_of(symbol)
        if m == "us" and self.abyan_client is not None and abyan_keys_present(self._env, self._secrets_has):
            yield "abyan", self.abyan_client.bars
        if m == "us" and self.paid_us is not None:
            yield "alpha_vantage", self.paid_us.bars
        yield self.free.name, lambda s: self.free.history(s, "1y")

    def history(self, symbol: str) -> list[Bar]:
        errs = []
        for name, fn in self._sources(symbol):
            try:
                bars = fn(symbol)
                if len(bars) >= 2:
                    self.used[symbol] = name
                    return bars
                errs.append(f"{name}: fewer than 2 bars")
            except FeedError as e:
                errs.append(f"{name}: {e}")
            except Exception as e:  # noqa: BLE001
                errs.append(f"{name}: {type(e).__name__}: {str(e)[:120]}")
        raise FeedError(f"{symbol}: no source returned data ({'; '.join(errs)[:300]})")

    bars = history                              # drop-in for StooqDaily.bars in the monitors

    def quote(self, symbol: str) -> dict:
        b = self.history(symbol)
        last, prev = b[-1], b[-2]
        return {"symbol": symbol, "price": float(last.close), "prev_close": float(prev.close),
                "change": float(last.close - prev.close), "change_pct": float(last.close / prev.close - 1),
                "volume": float(last.volume), "bar_date": last.ts.date().isoformat(), "ts": last.ts.isoformat(),
                "source": self.used.get(symbol), "delayed": True}

    @property
    def last_error(self) -> str | None:
        return self.free.last_error


__all__ = ["MarketData", "market_of", "abyan_keys_present", "SAUDI_STOCKS"]
