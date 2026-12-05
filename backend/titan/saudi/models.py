"""Plain data types for the Saudi analysis module. Amounts are SAR floats
(research math); order-path code keeps using Decimal elsewhere."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from typing import Mapping


class Board(str, Enum):
    MAIN = "main"      # Main market, TASI constituents
    NOMU = "nomu"      # Parallel market


# Sectors where working-capital and leverage ratios are not meaningful
# (deposits / policy liabilities / REIT structure). Matched case-insensitively
# as substrings so provider spellings ("Banks", "Insurance", "REITs") all work.
FINANCIAL_SECTOR_KEYS = ("bank", "insurance", "financial", "reit", "مصارف", "بنوك", "تأمين", "مالية", "صناديق")


@dataclass(frozen=True)
class Company:
    symbol: str                  # Tadawul code, e.g. "2222"
    name_en: str = ""
    name_ar: str = ""
    sector: str = ""
    board: Board = Board.MAIN
    shares_outstanding: float | None = None
    fiscal_year_end_month: int = 12

    @property
    def is_financial(self) -> bool:
        s = self.sector.lower()
        return any(k in s for k in FINANCIAL_SECTOR_KEYS)


class PeriodType(str, Enum):
    QUARTER = "Q"
    HALF = "H"
    ANNUAL = "FY"


# Canonical line items. Flow items are summed for TTM; stock items are point values.
FLOW_ITEMS = ("revenue", "gross_profit", "operating_income", "net_income", "zakat_and_tax",
              "operating_cash_flow", "capex", "eps")
STOCK_ITEMS = ("total_assets", "total_liabilities", "total_equity", "current_assets", "current_liabilities",
               "total_debt", "cash", "shares_outstanding")


@dataclass(frozen=True)
class FinancialPeriod:
    """One reported period. `filed_at` is when it became public; when the
    provider gives no date it is a conservative estimate from the CMA
    deadline and `filed_at_estimated` is True. A restatement is a second
    object for the same (period_end, period_type) with a later filed_at."""
    symbol: str
    period_end: date
    period_type: PeriodType
    filed_at: datetime
    items: Mapping[str, float]
    filed_at_estimated: bool = False
    currency: str = "SAR"
    source: str = ""

    def get(self, key: str) -> float | None:
        v = self.items.get(key)
        return None if v is None else float(v)


@dataclass(frozen=True)
class Dividend:
    symbol: str
    amount_per_share: float          # SAR, cash
    announced_at: datetime
    due_date: date | None = None     # eligibility ("تاريخ الأحقية"): last day a buyer is entitled
    ex_date: date | None = None      # first trading day without the entitlement
    pay_date: date | None = None
    period_label: str = ""           # e.g. "H1 2026"
    ex_date_estimated: bool = False
    source: str = ""


class ActionType(str, Enum):
    # Values match db/schema.sql corporate_action.type
    SPLIT = "split"
    REVERSE_SPLIT = "reverse_split"          # includes capital reduction by share cancellation
    CASH_DIVIDEND = "cash_dividend"
    STOCK_DIVIDEND = "stock_dividend"        # bonus shares ("أسهم منحة")
    RIGHTS_ISSUE = "rights_issue"            # "أسهم حقوق أولوية"
    MERGER = "merger"
    SPINOFF = "spinoff"
    DELISTING = "delisting"
    SYMBOL_CHANGE = "symbol_change"


@dataclass(frozen=True)
class CorporateAction:
    """`ratio` meaning depends on type:
    - split / stock_dividend / reverse_split: shares held after / before (1 bonus per 4 -> 1.25; 10:7 reduction -> 0.7)
    - rights_issue: new shares offered per existing share (e.g. 0.5), with `subscription_price`
    `amount`: cash per share for cash_dividend."""
    symbol: str
    type: ActionType
    ex_date: date
    announced_at: datetime
    ratio: float | None = None
    amount: float | None = None
    subscription_price: float | None = None
    source: str = ""


@dataclass(frozen=True)
class Disclosure:
    symbol: str
    published_at: datetime
    title: str
    body: str = ""
    source_url: str = ""
    source: str = ""                 # "saudi_exchange" (official) or e.g. "sahmk_events" (secondary)
    categories: frozenset = field(default_factory=frozenset)
