"""Currency conversion for cross-market exposure.

One source of truth for rates: the SAMA USD/SAR peg in titan.config (USD_SAR_PEG = 3.75).
The RiskEngine already converts every exposure to SAR through SystemRiskConfig.fx_to_sar;
`CurrencyConverter.fx_to_sar()` produces exactly that map, so risk, sizing and reports use
the same numbers. Unknown currencies fail closed (KeyError), never default to 1.
"""
from __future__ import annotations

from decimal import Decimal

from titan.config import USD_SAR_PEG

SYMBOL = {"SAR": "ر.س", "USD": "$", "USDT": "USDT"}


class CurrencyConverter:
    def __init__(self, base: str = "SAR", usd_sar: Decimal = USD_SAR_PEG, extra_to_sar: dict | None = None):
        if base not in ("SAR", "USD"):
            raise ValueError("base currency must be SAR or USD")
        if not isinstance(usd_sar, Decimal) or usd_sar <= 0:
            raise ValueError("usd_sar must be a positive Decimal")
        self.base = base
        self._to_sar = {"SAR": Decimal("1"), "USD": usd_sar, **(extra_to_sar or {})}

    def rate(self, frm: str, to: str) -> Decimal:
        try:
            return self._to_sar[frm] / self._to_sar[to]
        except KeyError as e:
            raise KeyError(f"no FX rate for {e.args[0]} (fail closed)") from None

    def convert(self, amount: Decimal, frm: str, to: str | None = None) -> Decimal:
        return Decimal(amount) * self.rate(frm, to or self.base)

    def fx_to_sar(self) -> dict[str, Decimal]:
        return dict(self._to_sar)

    def exposure(self, positions) -> dict:
        """positions: iterable of (currency, notional). Returns per-currency and total in base."""
        per: dict[str, Decimal] = {}
        for ccy, notional in positions:
            per[ccy] = per.get(ccy, Decimal("0")) + abs(Decimal(notional))
        total = sum((self.convert(v, c) for c, v in per.items()), Decimal("0"))
        return {"base": self.base, "by_currency": per, "total": total}


def fmt(amount, ccy: str) -> str:
    """Display helper: '1,234.50 ر.س' / '$1,234.50'."""
    a = f"{Decimal(amount):,.2f}"
    return f"${a}" if ccy == "USD" else f"{a} {SYMBOL.get(ccy, ccy)}"
