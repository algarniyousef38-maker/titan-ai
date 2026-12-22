"""Research universe across asset classes. The full list of what the account can trade comes from
eToro at run time (EtoroService.discover); these are the liquid names we analyse and backtest.

eToro symbols are resolved against the live listing before use; one that is not found is reported,
never guessed. COSTS are set at or above what eToro's demo what-if cost endpoint quoted on 2026-12-22
for a 1x long of 10,000 USD (BTC, SOL, AAPL, AZN.L, SPY, XLE, EURUSD, USDJPY, SPX500, GOLD, OIL). Other
symbols were not quoted, and fees change: re-check before relying on them.
"""
from __future__ import annotations

from dataclasses import dataclass

from titan.domain.models import Market


@dataclass(frozen=True)
class Asset:
    etoro: str          # eToro symbol
    yahoo: str          # free historical source used when eToro candles are unavailable
    cls: str
    name_ar: str

    @property
    def market(self) -> Market | None:
        """Paper-tradable market, or None when the asset is analysed only."""
        if self.cls == "crypto":
            return Market.CRYPTO_SPOT
        return Market.US_EQUITY if self.cls in ("stock", "etf") and "." not in self.etoro else None


CLASS_AR = {"stock": "أسهم", "etf": "صناديق ETF", "crypto": "عملات رقمية", "fx": "فوركس", "index": "مؤشرات",
            "commodity": "سلع"}
# class -> (fee + spread + slippage per side in bps, financing in bps per calendar day held)
COSTS = {"stock": (17.0, 0.0), "etf": (17.0, 0.0), "crypto": (110.0, 5.5), "fx": (4.0, 1.0),
         "index": (6.0, 2.5), "commodity": (10.0, 2.5)}

UNIVERSE = (
    Asset("AAPL", "AAPL", "stock", "أبل"), Asset("MSFT", "MSFT", "stock", "مايكروسوفت"),
    Asset("NVDA", "NVDA", "stock", "إنفيديا"), Asset("SAP.DE", "SAP.DE", "stock", "ساب - ألمانيا"),
    Asset("AZN.L", "AZN.L", "stock", "أسترازينيكا - بريطانيا"), Asset("MC.PA", "MC.PA", "stock", "LVMH - فرنسا"),
    Asset("SPY", "SPY", "etf", "S&P 500 ETF"), Asset("QQQ", "QQQ", "etf", "ناسداك 100 ETF"),
    Asset("EEM", "EEM", "etf", "الأسواق الناشئة ETF"), Asset("TLT", "TLT", "etf", "سندات أمريكية طويلة ETF"),
    # Broad index, bond, metal, real-estate and all long-history SPDR sector funds: chosen by rule, not by
    # past performance. No DIA: on eToro that symbol is a crypto token, not the Dow Jones fund.
    Asset("IWM", "IWM", "etf", "الشركات الصغيرة الأمريكية ETF"), Asset("EFA", "EFA", "etf", "الأسواق المتقدمة ETF"),
    Asset("IEF", "IEF", "etf", "سندات أمريكية متوسطة ETF"), Asset("HYG", "HYG", "etf", "سندات عالية العائد ETF"),
    Asset("GLD", "GLD", "etf", "صندوق الذهب ETF"), Asset("SLV", "SLV", "etf", "صندوق الفضة ETF"),
    Asset("VNQ", "VNQ", "etf", "العقار الأمريكي ETF"), Asset("XLB", "XLB", "etf", "قطاع المواد ETF"),
    Asset("XLE", "XLE", "etf", "قطاع الطاقة ETF"), Asset("XLF", "XLF", "etf", "القطاع المالي ETF"),
    Asset("XLI", "XLI", "etf", "قطاع الصناعة ETF"), Asset("XLK", "XLK", "etf", "قطاع التقنية ETF"),
    Asset("XLP", "XLP", "etf", "السلع الأساسية ETF"), Asset("XLU", "XLU", "etf", "قطاع المرافق ETF"),
    Asset("XLV", "XLV", "etf", "قطاع الصحة ETF"), Asset("XLY", "XLY", "etf", "السلع الكمالية ETF"),
    Asset("BTC", "BTC-USD", "crypto", "بيتكوين"), Asset("ETH", "ETH-USD", "crypto", "إيثريوم"),
    Asset("SOL", "SOL-USD", "crypto", "سولانا"),
    Asset("EURUSD", "EURUSD=X", "fx", "يورو/دولار"), Asset("GBPUSD", "GBPUSD=X", "fx", "جنيه/دولار"),
    Asset("USDJPY", "USDJPY=X", "fx", "دولار/ين"),
    Asset("SPX500", "^GSPC", "index", "مؤشر S&P 500"), Asset("NSDQ100", "^NDX", "index", "مؤشر ناسداك 100"),
    Asset("GER40", "^GDAXI", "index", "مؤشر داكس الألماني"),
    Asset("GOLD", "GC=F", "commodity", "الذهب"), Asset("SILVER", "SI=F", "commodity", "الفضة"),
    Asset("OIL", "CL=F", "commodity", "النفط"),
)


BY_SYMBOL = {a.etoro: a for a in UNIVERSE}
# A strategy is judged per tradable market. The US gate uses funds only: single stocks we picked today are
# past winners, and their results would let a weak strategy through.
GATES = {Market.CRYPTO_SPOT.value: {a.etoro for a in UNIVERSE if a.cls == "crypto"},
         Market.US_EQUITY.value: {a.etoro for a in UNIVERSE if a.cls == "etf"}}


def classify(type_name: str | None) -> str:
    """Map eToro's own type description to our class keys; unknown types stay visible as 'other'."""
    t = (type_name or "").lower()
    for key, words in (("crypto", ("crypto",)), ("fx", ("forex", "currenc")), ("commodity", ("commodit",)),
                       ("etf", ("etf",)), ("index", ("indic", "index")), ("option", ("option",)),
                       ("future", ("future",)), ("stock", ("stock", "equit"))):
        if any(w in t for w in words):
            return key
    return "other"
