"""Deterministic TEST-ONLY market data. Never used by the runtime."""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from titan.adapters.base import Bar
from titan.domain.models import Instrument, Market, Quote


class FakeBinance:
    host_used = "fake"
    last_error = None

    def __init__(self, n=1000, step_s=900, trend=0.0004, wave=0.02, spread_bps=2):
        self.n, self.step, self.trend, self.wave, self.spread = n, step_s, trend, wave, spread_bps
        self.price_shift = 1.0

    def _px(self, i, base):
        return base * math.exp(self.trend * i) * (1 + self.wave * math.sin(i / 37)) * self.price_shift

    def klines(self, symbol, interval="15m", limit=1000):
        base = 100.0 + len(symbol)
        end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        end -= timedelta(seconds=end.timestamp() % self.step)
        out = []
        for i in range(self.n):
            ts = end - timedelta(seconds=self.step * (self.n - i))
            o, c = self._px(i, base), self._px(i + 1, base)
            out.append(Bar(ts, Decimal(str(o)), Decimal(str(max(o, c) * 1.002)), Decimal(str(min(o, c) * 0.998)),
                           Decimal(str(c)), Decimal("10"), "fake"))
        return out

    def quote(self, symbol):
        mid = Decimal(str(self._px(self.n, 100.0 + len(symbol))))
        half = mid * Decimal(self.spread) / Decimal(20000)
        return Quote(Instrument(symbol, Market.CRYPTO_SPOT, "USDT"), mid - half, mid + half, None,
                     datetime.now(timezone.utc), "fake", False)


class FakeStooq:
    last_error = None

    def bars(self, symbol):
        now = datetime.now(timezone.utc)
        return [Bar(now - timedelta(days=200 - i), Decimal("100"), Decimal("101"), Decimal("99"),
                    Decimal(str(100 + i * 0.1)), Decimal("1"), "fake") for i in range(200)]


class DictSecrets:
    def __init__(self):
        self.d = {}

    def has(self, k):
        return k in self.d

    def get(self, k):
        return self.d[k]

    def set(self, k, v):
        self.d[k] = v
