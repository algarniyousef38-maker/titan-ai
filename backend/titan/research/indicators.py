"""Indicators on closed bars. Values before an indicator has enough data are None."""
from __future__ import annotations

from decimal import Decimal
from typing import Sequence

from titan.adapters.base import Bar


def ema(values: Sequence[Decimal], n: int) -> list[Decimal | None]:
    """Exponential moving average seeded with the simple average of the first n values."""
    if n < 1:
        raise ValueError("n must be >= 1")
    out: list[Decimal | None] = [None] * len(values)
    if len(values) < n:
        return out
    k = Decimal(2) / Decimal(n + 1)
    prev = sum(values[:n], Decimal(0)) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def atr(bars: Sequence[Bar], n: int) -> list[Decimal | None]:
    """Wilder's average true range."""
    out: list[Decimal | None] = [None] * len(bars)
    if len(bars) < n + 1:
        return out
    trs = [bars[0].high - bars[0].low]
    for i in range(1, len(bars)):
        h, l, pc = bars[i].high, bars[i].low, bars[i - 1].close
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    prev = sum(trs[1:n + 1], Decimal(0)) / n
    out[n] = prev
    for i in range(n + 1, len(bars)):
        prev = (prev * (n - 1) + trs[i]) / n
        out[i] = prev
    return out
