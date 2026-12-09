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


def daily(fb, n=700):
    """Helper: FakeBinance producing daily bars with symbol-specific drift."""
    import math as _m
    from datetime import datetime as _dt, timedelta as _td, timezone as _tz
    from decimal import Decimal as _D
    from titan.adapters.base import Bar as _B

    def kl(symbol, interval="1d", limit=1000):
        end = _dt.now(_tz.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        k = sum(map(ord, symbol)) % 7
        out = []
        for i in range(n):
            px = 100 * _m.exp(0.0007 * i * (1 + k / 10)) * (1 + 0.1 * _m.sin(i / (15 + k)))
            out.append(_B(end - _td(days=n - i), _D(str(px)), _D(str(px * 1.01)), _D(str(px * 0.99)), _D(str(px)), _D("1"), "fake"))
        return out
    fb.klines_daily = kl
    orig = fb.klines
    fb.klines = lambda symbol, interval="15m", limit=1000: kl(symbol) if interval == "1d" else orig(symbol, interval, limit)
    return fb
