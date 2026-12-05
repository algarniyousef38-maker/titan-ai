"""Trading strategies. A strategy only reads closed bars and returns a signal;
it never sizes or sends orders (the risk engine and gateway do that)."""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum
from typing import Sequence

from titan.adapters.base import Bar
from titan.research.indicators import atr, ema


class Action(str, Enum):
    ENTER_LONG = "enter_long"
    EXIT = "exit"
    HOLD = "hold"


@dataclass(frozen=True)
class Signal:
    action: Action
    stop: Decimal | None = None      # protective stop for ENTER_LONG
    reason: str = ""


@dataclass(frozen=True)
class EmaCrossAtr:
    """Long-only trend following, spot (no shorting, no leverage).

    Enter when the fast EMA crosses above the slow EMA on the last closed bar.
    Protective stop = close - atr_mult * ATR. Exit when the fast EMA crosses
    back below the slow EMA (the stop itself is enforced by the caller).
    """
    fast: int = 20
    slow: int = 50
    atr_n: int = 14
    atr_mult: Decimal = Decimal("2")
    name: str = "ema_cross_atr"

    def __post_init__(self):
        if not (0 < self.fast < self.slow):
            raise ValueError("need 0 < fast < slow")

    @property
    def warmup(self) -> int:
        return max(self.slow, self.atr_n + 1) + 1

    @property
    def version(self) -> str:
        return f"{self.name}:{self.fast}/{self.slow}/atr{self.atr_n}x{self.atr_mult}"

    def signal(self, bars: Sequence[Bar], in_position: bool) -> Signal:
        if len(bars) < self.warmup:
            return Signal(Action.HOLD, reason="warming up")
        # A window of 6x the slow period: EMA seeding error is negligible after
        # that, and it keeps a bar-by-bar backtest linear in the data length.
        bars = bars[-max(self.slow * 6, self.warmup):]
        closes = [b.close for b in bars]
        f, s = ema(closes, self.fast), ema(closes, self.slow)
        f0, f1, s0, s1 = f[-2], f[-1], s[-2], s[-1]
        if None in (f0, f1, s0, s1):
            return Signal(Action.HOLD, reason="warming up")
        crossed_up = f0 <= s0 and f1 > s1
        crossed_down = f0 >= s0 and f1 < s1
        if not in_position and crossed_up:
            a = atr(bars, self.atr_n)[-1]
            stop = bars[-1].close - self.atr_mult * a
            if stop <= 0:
                return Signal(Action.HOLD, reason="stop would be <= 0")
            return Signal(Action.ENTER_LONG, stop, f"EMA{self.fast} crossed above EMA{self.slow}")
        if in_position and crossed_down:
            return Signal(Action.EXIT, reason=f"EMA{self.fast} crossed below EMA{self.slow}")
        return Signal(Action.HOLD)


def _sma(values, n):
    return sum(values[-n:], Decimal(0)) / n if len(values) >= n else None


def _rsi(closes, n):
    if len(closes) < n + 1:
        return None
    gains = losses = Decimal(0)
    for a, b in zip(closes[-n - 1:-1], closes[-n:]):
        d = b - a
        gains += max(d, Decimal(0))
        losses += max(-d, Decimal(0))
    if losses == 0:
        return Decimal(100)
    rs = gains / losses
    return 100 - 100 / (1 + rs)


@dataclass(frozen=True)
class DonchianBreakout:
    """Long-only channel breakout: enter when the close breaks the highest high
    of the previous `entry_n` bars; exit when it breaks the lowest low of the
    previous `exit_n` bars. Stop = close - atr_mult * ATR."""
    entry_n: int = 20
    exit_n: int = 10
    atr_n: int = 14
    atr_mult: Decimal = Decimal("2")
    name: str = "donchian"

    @property
    def warmup(self) -> int:
        return max(self.entry_n, self.exit_n, self.atr_n + 1) + 1

    @property
    def version(self) -> str:
        return f"{self.name}:{self.entry_n}/{self.exit_n}/atr{self.atr_n}x{self.atr_mult}"

    def signal(self, bars: Sequence[Bar], in_position: bool) -> Signal:
        if len(bars) < self.warmup:
            return Signal(Action.HOLD, reason="warming up")
        last, prev = bars[-1], bars[:-1]
        if not in_position and last.close > max(b.high for b in prev[-self.entry_n:]):
            a = atr(bars[-(self.atr_n * 3):], self.atr_n)[-1]
            if a is None:
                return Signal(Action.HOLD)
            stop = last.close - self.atr_mult * a
            return Signal(Action.ENTER_LONG, stop, f"close above {self.entry_n}-bar high") if stop > 0 else Signal(Action.HOLD)
        if in_position and last.close < min(b.low for b in prev[-self.exit_n:]):
            return Signal(Action.EXIT, reason=f"close below {self.exit_n}-bar low")
        return Signal(Action.HOLD)


@dataclass(frozen=True)
class TrendFilteredEma(EmaCrossAtr):
    """EmaCrossAtr that only enters while the close is above the `trend_n` SMA."""
    trend_n: int = 200
    name: str = "ema_cross_trend"

    @property
    def warmup(self) -> int:
        return max(super().warmup, self.trend_n + 1)

    @property
    def version(self) -> str:
        return f"{super().version}/sma{self.trend_n}"

    def signal(self, bars: Sequence[Bar], in_position: bool) -> Signal:
        sig = super().signal(bars, in_position)
        if sig.action == Action.ENTER_LONG:
            m = _sma([b.close for b in bars], self.trend_n)
            if m is None or bars[-1].close <= m:
                return Signal(Action.HOLD, reason="below trend filter")
        return sig


@dataclass(frozen=True)
class Rsi2MeanReversion:
    """Long-only pullback buying in an uptrend: enter when RSI(rsi_n) < entry
    and close > SMA(trend_n); exit when close > SMA(exit_n) or after max_bars.
    Stop = close - atr_mult * ATR."""
    rsi_n: int = 2
    entry: Decimal = Decimal("10")
    trend_n: int = 200
    exit_n: int = 5
    atr_n: int = 14
    atr_mult: Decimal = Decimal("3")
    name: str = "rsi2_mr"

    @property
    def warmup(self) -> int:
        return max(self.trend_n, self.atr_n + 1, self.rsi_n + 1) + 1

    @property
    def version(self) -> str:
        return f"{self.name}:rsi{self.rsi_n}<{self.entry}/sma{self.trend_n}/exit sma{self.exit_n}/atr x{self.atr_mult}"

    def signal(self, bars: Sequence[Bar], in_position: bool) -> Signal:
        if len(bars) < self.warmup:
            return Signal(Action.HOLD, reason="warming up")
        closes = [b.close for b in bars[-(self.trend_n + 5):]]
        c = closes[-1]
        if in_position:
            m = _sma(closes, self.exit_n)
            return Signal(Action.EXIT, reason=f"close above SMA{self.exit_n}") if c > m else Signal(Action.HOLD)
        trend, r = _sma(closes, self.trend_n), _rsi(closes, self.rsi_n)
        if r is not None and r < self.entry and c > trend:
            a = atr(bars[-(self.atr_n * 3):], self.atr_n)[-1]
            if a is None:
                return Signal(Action.HOLD)
            stop = c - self.atr_mult * a
            return Signal(Action.ENTER_LONG, stop, f"RSI{self.rsi_n} {r:.1f} in uptrend") if stop > 0 else Signal(Action.HOLD)
        return Signal(Action.HOLD)
