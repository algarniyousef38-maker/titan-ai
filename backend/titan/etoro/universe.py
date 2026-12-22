"""Research universe across asset classes. The full list of what the account can trade comes from
eToro at run time (EtoroService.discover); these are the liquid names we analyse and backtest.

eToro symbols are resolved against the live listing before use; one that is not found is reported,
never guessed. `cost_bps` (per side) and `carry_bps_day` are OUR conservative modelling assumptions,
not eToro quotes: replace them with the demo cost endpoint once a valid key is configured.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Asset:
    etoro: str          # eToro symbol
    yahoo: str          # free historical source used when eToro candles are unavailable
    cls: str
    name_ar: str


CLASS_AR = {"stock": "أسهم", "etf": "صناديق ETF", "crypto": "عملات رقمية", "fx": "فوركس", "index": "مؤشرات",
            "commodity": "سلع"}
# class -> (fee + spread + slippage per side in bps, financing in bps per calendar day held)
COSTS = {"stock": (15.0, 0.0), "etf": (12.0, 0.0), "crypto": (110.0, 0.0), "fx": (4.0, 1.0),
         "index": (6.0, 2.0), "commodity": (10.0, 2.0)}

UNIVERSE = (
    Asset("AAPL", "AAPL", "stock", "أبل"), Asset("MSFT", "MSFT", "stock", "مايكروسوفت"),
    Asset("NVDA", "NVDA", "stock", "إنفيديا"), Asset("SAP.DE", "SAP.DE", "stock", "ساب - ألمانيا"),
    Asset("AZN.L", "AZN.L", "stock", "أسترازينيكا - بريطانيا"), Asset("MC.PA", "MC.PA", "stock", "LVMH - فرنسا"),
    Asset("SPY", "SPY", "etf", "S&P 500 ETF"), Asset("QQQ", "QQQ", "etf", "ناسداك 100 ETF"),
    Asset("EEM", "EEM", "etf", "الأسواق الناشئة ETF"), Asset("TLT", "TLT", "etf", "سندات أمريكية طويلة ETF"),
    Asset("BTC", "BTC-USD", "crypto", "بيتكوين"), Asset("ETH", "ETH-USD", "crypto", "إيثريوم"),
    Asset("SOL", "SOL-USD", "crypto", "سولانا"),
    Asset("EURUSD", "EURUSD=X", "fx", "يورو/دولار"), Asset("GBPUSD", "GBPUSD=X", "fx", "جنيه/دولار"),
    Asset("USDJPY", "USDJPY=X", "fx", "دولار/ين"),
    Asset("SPX500", "^GSPC", "index", "مؤشر S&P 500"), Asset("NSDQ100", "^NDX", "index", "مؤشر ناسداك 100"),
    Asset("GER40", "^GDAXI", "index", "مؤشر داكس الألماني"),
    Asset("GOLD", "GC=F", "commodity", "الذهب"), Asset("SILVER", "SI=F", "commodity", "الفضة"),
    Asset("OIL", "CL=F", "commodity", "النفط"),
)


def classify(type_name: str | None) -> str:
    """Map eToro's own type description to our class keys; unknown types stay visible as 'other'."""
    t = (type_name or "").lower()
    for key, words in (("crypto", ("crypto",)), ("fx", ("forex", "currenc")), ("commodity", ("commodit",)),
                       ("etf", ("etf",)), ("index", ("indic", "index")), ("option", ("option",)),
                       ("future", ("future",)), ("stock", ("stock", "equit"))):
        if any(w in t for w in words):
            return key
    return "other"
