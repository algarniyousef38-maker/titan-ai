"""Binance public market data (no API key).

Endpoints per https://developers.binance.com/docs/binance-spot-api-docs/rest-api/market-data-endpoints
- Spot:    GET /api/v3/klines, /api/v3/ticker/bookTicker, /api/v3/depth, /api/v3/time
- Futures: GET /fapi/v1/klines, /fapi/v1/ticker/bookTicker, /fapi/v1/premiumIndex,
           /fapi/v1/openInterest, /fapi/v1/time  (https://developers.binance.com/docs/derivatives/usds-margined-futures)
Market-data-only host: https://data-api.binance.vision (spot, no auth).

bookTicker carries no exchange timestamp, so quotes are stamped with the
local receive time and the source is tagged "binance:recv_ts". The risk
engine's quote-age limit therefore measures our receive latency, not the
exchange's; this is documented, not hidden.
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Callable

from titan.adapters.base import AdapterStatus, Bar, Capabilities, MarketDataAdapter
from titan.domain.models import Instrument, Market, Quote
from titan.net.http import HttpClient

SPOT_BASE = "https://data-api.binance.vision"
FUTURES_BASE = "https://fapi.binance.com"

SPOT_INTERVALS = {"1s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M"}
MAX_KLINES = 1000


def _ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        raise ValueError("timezone-aware datetime required")
    return int(dt.timestamp() * 1000)


def _from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


class BinancePublicData(MarketDataAdapter):
    def __init__(self, http: HttpClient, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
                 spot_base: str = SPOT_BASE, futures_base: str = FUTURES_BASE):
        self.http, self.clock = http, clock
        self.spot_base, self.futures_base = spot_base, futures_base

    def capabilities(self) -> Capabilities:
        return Capabilities("binance_public", frozenset({Market.CRYPTO_SPOT, Market.CRYPTO_USDM_FUTURES}),
                            True, False, True, "https://developers.binance.com/",
                            "Public data only; no account access. Availability depends on jurisdiction.")

    def status(self) -> AdapterStatus:
        return AdapterStatus.READY

    def _base_prefix(self, inst: Instrument) -> tuple[str, str]:
        if inst.market == Market.CRYPTO_SPOT:
            return self.spot_base, "/api/v3"
        if inst.market == Market.CRYPTO_USDM_FUTURES:
            return self.futures_base, "/fapi/v1"
        raise ValueError(f"not a Binance market: {inst.market}")

    def server_time(self, market: Market = Market.CRYPTO_SPOT) -> datetime:
        base, pre = self._base_prefix(Instrument("X", market, "USDT"))
        return _from_ms(int(self.http.get_json(base, f"{pre}/time")["serverTime"]))

    def get_quote(self, instrument: Instrument) -> Quote:
        base, pre = self._base_prefix(instrument)
        r = self.http.get_json(base, f"{pre}/ticker/bookTicker", {"symbol": instrument.symbol})
        if r.get("symbol") != instrument.symbol:
            raise ValueError("bookTicker symbol mismatch")
        return Quote(instrument, Decimal(r["bidPrice"]), Decimal(r["askPrice"]), None, self.clock(),
                     "binance:recv_ts", False)

    def get_bars(self, instrument: Instrument, interval: str, start: datetime, end: datetime) -> list[Bar]:
        if interval not in SPOT_INTERVALS:
            raise ValueError(f"unsupported interval {interval}")
        base, pre = self._base_prefix(instrument)
        out: list[Bar] = []
        cursor, end_ms = _ms(start), _ms(end)
        now_ms = _ms(self.clock())
        while cursor <= end_ms:
            rows = self.http.get_json(base, f"{pre}/klines", {"symbol": instrument.symbol, "interval": interval,
                                                               "startTime": cursor, "endTime": end_ms,
                                                               "limit": MAX_KLINES})
            if not rows:
                break
            for k in rows:
                # k = [openTime, open, high, low, close, volume, closeTime, quoteVol, trades, takerBase, takerQuote, ignore]
                if int(k[6]) >= now_ms:
                    continue  # drop the still-forming bar: avoids look-ahead on partial data
                out.append(Bar(_from_ms(int(k[0])), Decimal(k[1]), Decimal(k[2]), Decimal(k[3]), Decimal(k[4]),
                               Decimal(k[5]), "binance"))
            nxt = int(rows[-1][0]) + 1
            if nxt <= cursor or len(rows) < MAX_KLINES:
                break
            cursor = nxt
        return out

    def funding(self, symbol: str) -> dict:
        r = self.http.get_json(self.futures_base, "/fapi/v1/premiumIndex", {"symbol": symbol})
        return {"symbol": r["symbol"], "mark_price": Decimal(r["markPrice"]), "index_price": Decimal(r["indexPrice"]),
                "last_funding_rate": Decimal(r["lastFundingRate"]), "next_funding_time": _from_ms(int(r["nextFundingTime"])),
                "ts": _from_ms(int(r["time"])), "source": "binance"}

    def open_interest(self, symbol: str) -> dict:
        r = self.http.get_json(self.futures_base, "/fapi/v1/openInterest", {"symbol": symbol})
        return {"symbol": r["symbol"], "open_interest": Decimal(r["openInterest"]), "ts": _from_ms(int(r["time"])),
                "source": "binance"}
