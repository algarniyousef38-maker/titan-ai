"""SAHMK reference-data fetchers for the Saudi analysis module.

Endpoints and plan tiers (from the official `sahmk` SDK documentation on
PyPI, checked 2026-12-05; https://sahmk.sa/developers/docs):
  GET /companies/            Free      list (search, market, limit, offset)
  GET /company/{symbol}/     Free+     fields depend on plan
  GET /financials/{symbol}/  Starter+  income_statements, balance_sheets, cash_flows
  GET /dividends/{symbol}/   Starter+  dividend history and yield
  GET /market/sectors/       Free      sector performance
  GET /market/summary/       Free      index, index_value, index_change_percent, is_delayed
  GET /events/               Pro+      AI-generated stock events (secondary source)

PROVISIONAL PARSERS. The docs publish top-level keys only, not the field
names inside each statement or dividend row. The development sandbox cannot
reach api.sahmk.sa, so these parsers accept a small set of candidate field
names and raise SchemaError when a required field is absent, never
guessing a value. Once scripts/smoke_test_connectors.py has captured real
responses on the owner's PC, the candidate lists below must be checked
against them and trimmed. Tests use synthetic fixtures shaped to these
candidates; they are not captured SAHMK data.
"""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any, Callable

from titan.adapters.base import AdapterNotConfigured
from titan.net.http import HttpClient
from titan.saudi.fundamentals import estimated_filed_at
from titan.saudi.models import Board, Company, Dividend, Disclosure, FinancialPeriod, PeriodType
from titan.security.secrets import SecretStore


class SchemaError(ValueError):
    """A provider response is missing a field the parser needs."""


def _pick(row: dict, names: tuple[str, ...], required: bool = False, what: str = ""):
    for n in names:
        if row.get(n) not in (None, ""):
            return row[n]
    if required:
        raise SchemaError(f"SAHMK {what}: none of {names} present (keys: {sorted(row)[:20]})")
    return None


def _num(v) -> float | None:
    if v is None or v == "":
        return None
    return float(str(v).replace(",", ""))


def _date(v) -> date | None:
    if v in (None, ""):
        return None
    return date.fromisoformat(str(v)[:10])


def _dt(v) -> datetime | None:
    if v in (None, ""):
        return None
    d = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _rows(r: Any, *keys: str) -> list[dict]:
    if isinstance(r, list):
        return r
    for k in keys:
        if isinstance(r, dict) and isinstance(r.get(k), list):
            return r[k]
    raise SchemaError(f"SAHMK: expected a list under one of {keys}")


# Canonical item -> candidate provider field names.
ITEM_FIELDS: dict[str, tuple[str, ...]] = {
    "revenue": ("revenue", "total_revenue", "revenues", "sales"),
    "gross_profit": ("gross_profit",),
    "operating_income": ("operating_income", "operating_profit"),
    "net_income": ("net_income_attributable", "net_income", "net_profit"),
    "zakat_and_tax": ("zakat_and_tax", "zakat", "income_tax"),
    "eps": ("eps", "basic_eps"),
    "total_assets": ("total_assets",),
    "total_liabilities": ("total_liabilities",),
    "total_equity": ("total_equity_attributable", "shareholders_equity", "total_equity"),
    "current_assets": ("current_assets", "total_current_assets"),
    "current_liabilities": ("current_liabilities", "total_current_liabilities"),
    "total_debt": ("total_debt", "borrowings"),
    "cash": ("cash_and_equivalents", "cash"),
    "shares_outstanding": ("shares_outstanding",),
    "operating_cash_flow": ("operating_cash_flow", "cash_from_operations", "net_cash_from_operating_activities"),
    "capex": ("capital_expenditure", "capex"),
}
PERIOD_END = ("period_end", "period_end_date", "fiscal_date", "date", "end_date")
PERIOD_TYPE = ("period_type", "period", "type", "frequency")
FILED = ("published_at", "announcement_date", "filed_at", "release_date")
_PTYPE = {"q": PeriodType.QUARTER, "quarter": PeriodType.QUARTER, "quarterly": PeriodType.QUARTER,
          "h": PeriodType.HALF, "half": PeriodType.HALF, "semiannual": PeriodType.HALF, "semi-annual": PeriodType.HALF,
          "fy": PeriodType.ANNUAL, "annual": PeriodType.ANNUAL, "year": PeriodType.ANNUAL, "yearly": PeriodType.ANNUAL}


def parse_financials(symbol: str, r: dict, board: Board = Board.MAIN) -> list[FinancialPeriod]:
    """Merge income statement, balance sheet and cash-flow rows by period."""
    if not isinstance(r, dict) or not any(k in r for k in ("income_statements", "balance_sheets", "cash_flows")):
        raise SchemaError("SAHMK financials: expected income_statements / balance_sheets / cash_flows")
    merged: dict[tuple[date, PeriodType], dict] = {}
    filed: dict[tuple[date, PeriodType], datetime] = {}
    for section in ("income_statements", "balance_sheets", "cash_flows"):
        for row in r.get(section) or []:
            end = _date(_pick(row, PERIOD_END, True, section))
            raw_t = str(_pick(row, PERIOD_TYPE, True, section)).strip().lower()
            if raw_t not in _PTYPE:
                raise SchemaError(f"SAHMK {section}: unknown period type {raw_t!r}")
            k = (end, _PTYPE[raw_t])
            items = merged.setdefault(k, {})
            for canon, names in ITEM_FIELDS.items():
                v = _num(_pick(row, names))
                if v is not None:
                    items.setdefault(canon, v)
            f = _dt(_pick(row, FILED))
            if f is not None:
                filed[k] = max(filed.get(k, f), f)
    out = []
    for (end, t), items in merged.items():
        f = filed.get((end, t))
        out.append(FinancialPeriod(symbol, end, t, f or estimated_filed_at(end, t, board), items,
                                   filed_at_estimated=f is None, source="sahmk"))
    return sorted(out, key=lambda p: (p.period_end, p.period_type.value))


def parse_dividends(symbol: str, r: Any) -> list[Dividend]:
    out = []
    for row in _rows(r, "dividends", "results", "history"):
        amt = _num(_pick(row, ("amount", "dividend_per_share", "dps", "value"), True, "dividends"))
        ann = _dt(_pick(row, ("announcement_date", "announced_at", "declared_date")))
        due = _date(_pick(row, ("eligibility_date", "due_date", "record_date")))
        ex = _date(_pick(row, ("ex_date", "ex_dividend_date")))
        if ann is None:
            # Without an announcement time the row cannot be used point-in-time;
            # treat it as public only from its eligibility/ex date (conservative).
            base = due or ex
            if base is None:
                raise SchemaError("SAHMK dividends: no announcement, eligibility or ex date")
            ann = datetime(base.year, base.month, base.day, tzinfo=timezone.utc)
        out.append(Dividend(symbol, amt, ann, due, ex, _date(_pick(row, ("payment_date", "pay_date", "distribution_date"))),
                            str(_pick(row, ("period", "period_label")) or ""), source="sahmk"))
    return out


def parse_company(r: dict) -> Company:
    if not isinstance(r, dict):
        raise SchemaError("SAHMK company: expected an object")
    market = str(_pick(r, ("market", "board", "exchange")) or "").lower()
    return Company(
        symbol=str(_pick(r, ("symbol", "resolved_symbol"), True, "company")),
        name_en=str(_pick(r, ("name_en",)) or ""),
        name_ar=str(_pick(r, ("name_ar", "name")) or ""),
        sector=str(_pick(r, ("sector", "sector_en", "sector_name")) or ""),
        board=Board.NOMU if "nomu" in market or "parallel" in market else Board.MAIN,
        shares_outstanding=_num(_pick(r, ("shares_outstanding", "issued_shares"))),
    )


def parse_events(r: Any) -> list[Disclosure]:
    out = []
    for row in _rows(r, "events", "results"):
        out.append(Disclosure(
            symbol=str(_pick(row, ("symbol",), True, "events")),
            published_at=_dt(_pick(row, ("published_at", "event_time", "date", "created_at"), True, "events")),
            title=str(_pick(row, ("title", "headline", "summary"), True, "events")),
            body=str(_pick(row, ("description", "body", "details")) or ""),
            source_url=str(_pick(row, ("source_url", "url")) or ""),
            source="sahmk_events",
        ))
    return out


class SahmkReferenceData:
    BASE_URL = "https://api.sahmk.sa/api/v1"
    SECRET_NAME = "sahmk_api_key"

    def __init__(self, secrets: SecretStore, http: HttpClient | None):
        self._secrets, self._http = secrets, http

    def _get(self, path: str, params: dict | None = None) -> Any:
        if self._http is None or not self._secrets.has(self.SECRET_NAME):
            raise AdapterNotConfigured("SAHMK API key not set in the credential store")
        return self._http.get_json(self.BASE_URL, path, params=params,
                                   headers={"X-API-Key": self._secrets.get(self.SECRET_NAME)})

    def companies(self, market: str | None = None, limit: int = 500, offset: int = 0) -> list[dict]:
        p = {"limit": limit, "offset": offset, **({"market": market} if market else {})}
        return _rows(self._get("/companies/", p), "results")

    def company(self, symbol: str) -> Company:
        return parse_company(self._get(f"/company/{symbol}/"))

    def financials(self, symbol: str, board: Board = Board.MAIN) -> list[FinancialPeriod]:
        return parse_financials(symbol, self._get(f"/financials/{symbol}/"), board)

    def dividends(self, symbol: str) -> list[Dividend]:
        return parse_dividends(symbol, self._get(f"/dividends/{symbol}/"))

    def sectors(self) -> Any:
        return self._get("/market/sectors/")       # raw until a sample is captured

    def market_summary(self, index: str = "TASI") -> dict:
        if index not in ("TASI", "NOMU", "NOMUC"):
            raise ValueError("index must be TASI, NOMU or NOMUC")
        return self._get("/market/summary/", {"index": index})

    def events(self, symbol: str | None = None, limit: int = 50) -> list[Disclosure]:
        return parse_events(self._get("/events/", {"limit": limit, **({"symbol": symbol} if symbol else {})}))
