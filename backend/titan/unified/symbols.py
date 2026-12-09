"""Canonical tickers: `SA:<ticker>` for Tadawul, `US:<ticker>` for NYSE/Nasdaq.

Accepts the forms seen in the codebase and from providers ("2222.SR", "^TASI.SR", "AAPL",
"SA:2222", "us:aapl") and returns one canonical form, so the database, agents and UI agree.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from titan.domain.models import Instrument, Market

PREFIX = {"SA": (Market.SAUDI_EQUITY, "SAR"), "US": (Market.US_EQUITY, "USD")}
_US_TICKER = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")


class SymbolError(ValueError):
    pass


@dataclass(frozen=True)
class UnifiedSymbol:
    prefix: str            # "SA" | "US"
    ticker: str            # "2222", "^TASI", "AAPL", "BRK-B"

    @property
    def canonical(self) -> str:
        return f"{self.prefix}:{self.ticker}"

    @property
    def market(self) -> Market:
        return PREFIX[self.prefix][0]

    @property
    def currency(self) -> str:
        return PREFIX[self.prefix][1]

    @property
    def is_index(self) -> bool:
        return self.ticker.startswith("^")

    @property
    def yahoo(self) -> str:
        return f"{self.ticker}.SR" if self.prefix == "SA" else self.ticker

    def instrument(self) -> Instrument:
        return Instrument(self.canonical, self.market, self.currency)

    def __str__(self) -> str:
        return self.canonical


def parse(s: str) -> UnifiedSymbol:
    if not isinstance(s, str) or not s.strip():
        raise SymbolError("empty symbol")
    x = s.strip().upper()
    if ":" in x:
        p, t = x.split(":", 1)
        if p not in PREFIX:
            raise SymbolError(f"unknown market prefix {p!r} (use SA: or US:)")
    elif x.endswith(".SR"):
        p, t = "SA", x[:-3]
    elif x.isdigit():
        p, t = "SA", x
    else:
        p, t = "US", x
    if p == "SA":
        if not ((t.isdigit() and len(t) == 4) or re.fullmatch(r"\^[A-Z]{2,8}", t)):
            raise SymbolError(f"invalid Tadawul symbol {s!r} (4-digit code, e.g. SA:2222, or index like SA:^TASI)")
    elif not _US_TICKER.match(t.replace(".", "-")):
        raise SymbolError(f"invalid US symbol {s!r}")
    if p == "US":
        t = t.replace(".", "-")          # BRK.B -> BRK-B (one internal form)
    return UnifiedSymbol(p, t)


def canonical(s: str) -> str:
    return parse(s).canonical
