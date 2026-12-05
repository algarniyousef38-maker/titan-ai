"""Point-in-time fundamentals for Saudi listed companies.

Saudi specifics handled here:
- Many issuers publish Q1-Q3 and then only the full year; Q4 is derived as
  FY - (Q1+Q2+Q3) when all three quarters are available.
- Nomu issuers may report half-years only; TTM falls back to H1+H2 or FY.
- Profits are after zakat (and income tax for foreign shareholders); the
  canonical `net_income` is profit attributable to shareholders after zakat.
- Banks, insurers, financial-services firms and REITs skip current ratio and
  debt/equity (not meaningful for those balance sheets).

Look-ahead: only periods with filed_at <= asof are used, and for a restated
period the latest filing on or before asof wins. When a provider gives no
filing date, the CMA deadline is used as a conservative availability time
(main market: Q +30 days, FY +90 days; parallel market: H +45 days, FY +90 days).
Source: CMA Rules on the Offer of Securities and Continuing Obligations
(https://cma.org.sa/en/RulesRegulations/Regulations/Documents/RULES_ON_THE_OFFER_OF_SECURITIES_AND_CONTINUING_OBLIGATIONS.PDF),
summarised by Baker McKenzie, checked 2026-12-05.
"""
from __future__ import annotations

import calendar
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

from titan.saudi.models import Board, Company, FinancialPeriod, PeriodType

RIYADH = ZoneInfo("Asia/Riyadh")
DEADLINE_DAYS = {
    (Board.MAIN, PeriodType.QUARTER): 30,
    (Board.MAIN, PeriodType.HALF): 30,
    (Board.MAIN, PeriodType.ANNUAL): 90,
    (Board.NOMU, PeriodType.QUARTER): 45,
    (Board.NOMU, PeriodType.HALF): 45,
    (Board.NOMU, PeriodType.ANNUAL): 90,
}


def estimated_filed_at(period_end: date, ptype: PeriodType, board: Board = Board.MAIN) -> datetime:
    """Latest legal publication time: end of the deadline day, Riyadh time."""
    d = period_end + timedelta(days=DEADLINE_DAYS[(board, ptype)])
    return datetime.combine(d, time(23, 59), RIYADH).astimezone(timezone.utc)


def month_end(d: date, months_back: int = 0) -> date:
    y, m = d.year, d.month - months_back
    while m <= 0:
        m += 12
        y -= 1
    return date(y, m, calendar.monthrange(y, m)[1])


def as_of(periods: Iterable[FinancialPeriod], asof: datetime) -> dict[tuple[date, PeriodType], FinancialPeriod]:
    """Latest filing per (period_end, type) that was public at `asof`."""
    if asof.tzinfo is None:
        raise ValueError("asof must be timezone-aware")
    out: dict[tuple[date, PeriodType], FinancialPeriod] = {}
    for p in periods:
        if p.filed_at > asof:
            continue
        k = (p.period_end, p.period_type)
        if k not in out or p.filed_at > out[k].filed_at:
            out[k] = p
    return out


def _quarters(avail: dict, item: str) -> dict[date, float]:
    """Discrete quarterly values, deriving Q4 = FY - (Q1+Q2+Q3) where possible."""
    q = {end: p.get(item) for (end, t), p in avail.items() if t == PeriodType.QUARTER and p.get(item) is not None}
    for (end, t), p in avail.items():
        fy = p.get(item)
        if t != PeriodType.ANNUAL or fy is None or end in q:
            continue
        prior = [month_end(end, 3 * k) for k in (1, 2, 3)]
        if all(e in q for e in prior):
            q[end] = fy - sum(q[e] for e in prior)
    return q


def ttm_at(avail: dict, item: str, end: date) -> tuple[float | None, str]:
    """Trailing-twelve-month value of a flow item for the year ending `end`."""
    q = _quarters(avail, item)
    ends = [month_end(end, 3 * k) for k in range(4)]
    if all(e in q for e in ends):
        return sum(q[e] for e in ends), "4Q"
    fy = avail.get((end, PeriodType.ANNUAL))
    if fy is not None and fy.get(item) is not None:
        return fy.get(item), "FY"
    h = {e: p.get(item) for (e, t), p in avail.items() if t == PeriodType.HALF and p.get(item) is not None}
    if end in h and month_end(end, 6) in h:
        return h[end] + h[month_end(end, 6)], "2H"
    return None, "missing"


def latest_end(avail: dict) -> date | None:
    return max((e for e, _ in avail), default=None)


def stock_value(avail: dict, item: str, end: date | None = None) -> float | None:
    """Balance-sheet value at `end` (or the latest available period)."""
    cands = sorted(((e, p) for (e, _), p in avail.items() if (end is None or e == end) and p.get(item) is not None),
                   key=lambda x: x[0], reverse=True)
    return cands[0][1].get(item) if cands else None


def _div(a: float | None, b: float | None) -> float | None:
    if a is None or b is None or b == 0:
        return None
    return a / b


@dataclass
class FundamentalSnapshot:
    symbol: str
    asof: str
    period_end: str | None
    ttm_basis: str
    price: float | None
    market_cap: float | None
    revenue_ttm: float | None = None
    net_income_ttm: float | None = None
    eps_ttm: float | None = None
    fcf_ttm: float | None = None
    pe: float | None = None
    pb: float | None = None
    ps: float | None = None
    fcf_yield: float | None = None
    gross_margin: float | None = None
    operating_margin: float | None = None
    net_margin: float | None = None
    roe: float | None = None
    roa: float | None = None
    debt_to_equity: float | None = None
    current_ratio: float | None = None
    revenue_growth_yoy: float | None = None
    net_income_growth_yoy: float | None = None
    uses_estimated_filing_dates: bool = False
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def snapshot(company: Company, periods: Iterable[FinancialPeriod], asof: datetime,
             price: float | None = None) -> FundamentalSnapshot:
    avail = as_of(periods, asof)
    end = latest_end(avail)
    snap = FundamentalSnapshot(company.symbol, asof.isoformat(), end.isoformat() if end else None, "missing", price, None)
    if end is None:
        snap.notes.append("no financial statements public as of this date")
        return snap
    snap.uses_estimated_filing_dates = any(p.filed_at_estimated for p in avail.values())
    rev, basis = ttm_at(avail, "revenue", end)
    ni, _ = ttm_at(avail, "net_income", end)
    gp, _ = ttm_at(avail, "gross_profit", end)
    op, _ = ttm_at(avail, "operating_income", end)
    cfo, _ = ttm_at(avail, "operating_cash_flow", end)
    capex, _ = ttm_at(avail, "capex", end)
    snap.ttm_basis = basis
    snap.revenue_ttm, snap.net_income_ttm = rev, ni
    if cfo is not None and capex is not None:
        snap.fcf_ttm = cfo - abs(capex)          # providers differ on capex sign
    equity = stock_value(avail, "total_equity", end)
    assets = stock_value(avail, "total_assets", end)
    shares = stock_value(avail, "shares_outstanding") or company.shares_outstanding
    if shares:
        snap.eps_ttm = _div(ni, shares)
    else:
        snap.eps_ttm, _ = ttm_at(avail, "eps", end)
        snap.notes.append("shares outstanding unknown: EPS is the sum of reported EPS")
    if price is not None and shares:
        snap.market_cap = price * shares
    mc = snap.market_cap
    snap.pe = _div(price, snap.eps_ttm) if snap.eps_ttm and snap.eps_ttm > 0 else None
    if snap.eps_ttm is not None and snap.eps_ttm <= 0:
        snap.notes.append("P/E not meaningful: TTM earnings <= 0")
    snap.pb = _div(mc, equity) if equity and equity > 0 else None
    snap.ps = _div(mc, rev)
    snap.fcf_yield = _div(snap.fcf_ttm, mc)
    snap.gross_margin = _div(gp, rev)
    snap.operating_margin = _div(op, rev)
    snap.net_margin = _div(ni, rev)
    prev_end = month_end(end, 12)
    eq_prev = stock_value(avail, "total_equity", prev_end)
    as_prev = stock_value(avail, "total_assets", prev_end)
    avg = lambda a, b: (a + b) / 2 if a is not None and b is not None else a
    snap.roe = _div(ni, avg(equity, eq_prev))
    snap.roa = _div(ni, avg(assets, as_prev))
    if company.is_financial:
        snap.notes.append("financial-sector issuer: current ratio and debt/equity omitted")
    else:
        snap.debt_to_equity = _div(stock_value(avail, "total_debt", end), equity)
        snap.current_ratio = _div(stock_value(avail, "current_assets", end), stock_value(avail, "current_liabilities", end))
    rev_prev, _ = ttm_at(avail, "revenue", prev_end)
    ni_prev, _ = ttm_at(avail, "net_income", prev_end)
    snap.revenue_growth_yoy = _div(rev - rev_prev, abs(rev_prev)) if rev is not None and rev_prev else None
    snap.net_income_growth_yoy = _div(ni - ni_prev, abs(ni_prev)) if ni is not None and ni_prev else None
    if basis in ("FY", "2H") and end != max(e for e, _ in avail):
        snap.notes.append("TTM uses an older full year")
    return snap


@dataclass
class FScore:
    score: int
    available: int
    signals: dict[str, bool | None]
    fiscal_year_end: str | None


def piotroski(periods: Iterable[FinancialPeriod], asof: datetime) -> FScore:
    """Piotroski F-score on the two latest public fiscal years. ROA uses
    end-of-year assets. Signals that cannot be computed are None and do
    not count toward `available`."""
    avail = as_of(periods, asof)
    fys = sorted((p for (e, t), p in avail.items() if t == PeriodType.ANNUAL), key=lambda p: p.period_end)
    sig: dict[str, bool | None] = dict.fromkeys(
        ["roa_positive", "cfo_positive", "roa_improving", "accruals", "leverage_falling",
         "liquidity_improving", "no_dilution", "gross_margin_improving", "asset_turnover_improving"])
    if not fys:
        return FScore(0, 0, sig, None)
    cur = fys[-1]
    prv = fys[-2] if len(fys) > 1 and fys[-2].period_end == month_end(cur.period_end, 12) else None
    g = lambda p, k: None if p is None else p.get(k)
    cmp = lambda a, b, op: None if a is None or b is None else op(a, b)
    roa = _div(g(cur, "net_income"), g(cur, "total_assets"))
    roa_p = _div(g(prv, "net_income"), g(prv, "total_assets"))
    sig["roa_positive"] = None if roa is None else roa > 0
    sig["cfo_positive"] = None if g(cur, "operating_cash_flow") is None else g(cur, "operating_cash_flow") > 0
    sig["roa_improving"] = cmp(roa, roa_p, lambda a, b: a > b)
    sig["accruals"] = cmp(g(cur, "operating_cash_flow"), g(cur, "net_income"), lambda a, b: a > b)
    lev = _div(g(cur, "total_debt"), g(cur, "total_assets"))
    lev_p = _div(g(prv, "total_debt"), g(prv, "total_assets"))
    sig["leverage_falling"] = cmp(lev, lev_p, lambda a, b: a <= b)
    cr = _div(g(cur, "current_assets"), g(cur, "current_liabilities"))
    cr_p = _div(g(prv, "current_assets"), g(prv, "current_liabilities"))
    sig["liquidity_improving"] = cmp(cr, cr_p, lambda a, b: a > b)
    sig["no_dilution"] = cmp(g(cur, "shares_outstanding"), g(prv, "shares_outstanding"), lambda a, b: a <= b)
    gm = _div(g(cur, "gross_profit"), g(cur, "revenue"))
    gm_p = _div(g(prv, "gross_profit"), g(prv, "revenue"))
    sig["gross_margin_improving"] = cmp(gm, gm_p, lambda a, b: a > b)
    at = _div(g(cur, "revenue"), g(cur, "total_assets"))
    at_p = _div(g(prv, "revenue"), g(prv, "total_assets"))
    sig["asset_turnover_improving"] = cmp(at, at_p, lambda a, b: a > b)
    vals = [v for v in sig.values() if v is not None]
    return FScore(sum(vals), len(vals), sig, cur.period_end.isoformat())
