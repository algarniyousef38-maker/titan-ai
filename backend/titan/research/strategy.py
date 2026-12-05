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
