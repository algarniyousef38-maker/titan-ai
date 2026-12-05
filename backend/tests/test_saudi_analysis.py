"""Saudi analysis module. Fixtures are synthetic (fictional symbol 9990);
see tests/fixtures/saudi/README.md."""
import json
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from titan.adapters.base import AdapterNotConfigured
from titan.domain.models import Market
from titan.saudi import corporate_actions as ca
from titan.saudi import dividends as dv
from titan.saudi import disclosures as ds
from titan.saudi import fundamentals as fu
from titan.saudi import sectors as sc
from titan.saudi.models import (ActionType, Board, Company, CorporateAction, Disclosure, Dividend,
                                FinancialPeriod, PeriodType)
from titan.saudi.report import company_report
from titan.saudi.sahmk import SahmkReferenceData, SchemaError, parse_company, parse_dividends, parse_events, parse_financials
from titan.scheduling.sessions import SessionCalendar
from titan.security.secrets import SecretStore

FX = Path(__file__).parent / "fixtures" / "saudi"
UTC = timezone.utc
ASOF = datetime(2026, 12, 5, 12, tzinfo=UTC)
load = lambda name: json.loads((FX / name).read_text(encoding="utf-8"))
CO = parse_company(load("company_9990.json"))
PERIODS = parse_financials("9990", load("financials_9990.json"))
DIVS = parse_dividends("9990", load("dividends_9990.json"))


# ---------------------------------------------------------------- parsers
def test_parse_company_and_board():
    assert (CO.symbol, CO.sector, CO.board, CO.shares_outstanding) == ("9990", "Capital Goods", Board.MAIN, 100)
    assert parse_company({"symbol": "9001", "market": "NOMU"}).board == Board.NOMU
    assert not CO.is_financial and Company("1120", sector="Banks").is_financial


def test_parse_financials_merges_sections_and_estimates_missing_filing_dates():
    fy25 = next(p for p in PERIODS if p.period_end == date(2025, 12, 31) and p.period_type == PeriodType.ANNUAL)
    assert fy25.get("revenue") == 1100 and fy25.get("total_assets") == 2200 and fy25.get("capex") == -70
    q3 = next(p for p in PERIODS if p.period_end == date(2026, 9, 30) and p.period_type == PeriodType.QUARTER)
    assert q3.filed_at_estimated
    assert q3.filed_at == datetime(2026, 10, 30, 20, 59, tzinfo=UTC)  # 23:59 Riyadh, Q + 30 days


def test_parse_errors_fail_closed():
    with pytest.raises(SchemaError):
        parse_financials("x", {"unexpected": []})
    with pytest.raises(SchemaError):
        parse_financials("x", {"income_statements": [{"period_end": "2025-12-31", "period_type": "weird"}]})
    with pytest.raises(SchemaError):
        parse_dividends("x", {"dividends": [{"eligibility_date": "2025-01-01"}]})  # no amount
    with pytest.raises(SchemaError):
        parse_dividends("x", {"dividends": [{"amount": 1}]})                      # no date at all


def test_nomu_deadline_is_45_days():
    assert fu.estimated_filed_at(date(2026, 6, 30), PeriodType.HALF, Board.NOMU).date() == date(2026, 8, 14)


class Kr:
    def __init__(self, d=None): self.d = d or {}
    def get_password(self, s, n): return self.d.get((s, n))
    def set_password(self, s, n, v): self.d[(s, n)] = v


class FakeHttp:
    def __init__(self, routes): self.routes, self.calls = routes, []
    def get_json(self, base, path, params=None, headers=None):
        self.calls.append((path, params, headers))
        return self.routes[path]


def test_reference_adapter_requires_key_and_sends_header():
    with pytest.raises(AdapterNotConfigured):
        SahmkReferenceData(SecretStore(Kr()), FakeHttp({})).financials("9990")
    http = FakeHttp({"/financials/9990/": load("financials_9990.json"), "/events/": load("events_9990.json")})
    ref = SahmkReferenceData(SecretStore(Kr({("titan-ai", "sahmk_api_key"): "k"})), http)
    assert len(ref.financials("9990")) == len(PERIODS)
    ev = ref.events("9990")
    assert ev[0].source == "sahmk_events" and http.calls[0][2] == {"X-API-Key": "k"}
    with pytest.raises(ValueError):
        ref.market_summary("XYZ")


# ---------------------------------------------------------- fundamentals
def test_ttm_derives_q4_from_annual():
    avail = fu.as_of(PERIODS, ASOF)
    assert fu.ttm_at(avail, "revenue", date(2026, 9, 30)) == (290 + 300 + 310 + 320, "4Q")
    assert fu.ttm_at(avail, "revenue", date(2025, 9, 30)) == (260 + 260 + 270 + 280, "4Q")


def test_snapshot_values():
    s = fu.snapshot(CO, PERIODS, ASOF, price=30.0)
    assert s.period_end == "2026-09-30" and s.ttm_basis == "4Q"
    assert s.net_income_ttm == 188 and s.eps_ttm == pytest.approx(1.88)
    assert s.market_cap == 3000 and s.pe == pytest.approx(30 / 1.88)
    assert s.pb == pytest.approx(3000 / 1150)
    assert s.revenue_growth_yoy == pytest.approx(1220 / 1070 - 1)
    assert s.net_income_growth_yoy == pytest.approx(188 / 166 - 1)
    assert s.debt_to_equity == pytest.approx(270 / 1150) and s.current_ratio == pytest.approx(720 / 410)
    assert s.fcf_ttm is None                                # no quarterly cash flows -> no fake TTM
    assert s.uses_estimated_filing_dates


def test_snapshot_has_no_look_ahead():
    # FY2025 is filed 2026-03-18: on 2026-03-01 the latest public period is Q3 2025.
    s = fu.snapshot(CO, PERIODS, datetime(2026, 3, 1, tzinfo=UTC), price=30.0)
    assert s.period_end == "2025-09-30" and s.revenue_ttm == 1070
    # Q3 2026 has no filing date: unavailable until the CMA deadline passes.
    s2 = fu.snapshot(CO, PERIODS, datetime(2026, 10, 15, tzinfo=UTC), price=30.0)
    assert s2.period_end == "2026-06-30"


def test_restatement_latest_filing_as_of():
    end = date(2025, 12, 31)
    a = FinancialPeriod("x", end, PeriodType.ANNUAL, datetime(2026, 3, 1, tzinfo=UTC), {"net_income": 100})
    b = FinancialPeriod("x", end, PeriodType.ANNUAL, datetime(2026, 6, 1, tzinfo=UTC), {"net_income": 90})
    assert fu.as_of([a, b], datetime(2026, 4, 1, tzinfo=UTC))[(end, PeriodType.ANNUAL)].get("net_income") == 100
    assert fu.as_of([a, b], datetime(2026, 7, 1, tzinfo=UTC))[(end, PeriodType.ANNUAL)].get("net_income") == 90


def test_bank_skips_leverage_ratios_and_negative_pe():
    bank = Company("8888", sector="Banks", shares_outstanding=10)
    p = FinancialPeriod("8888", date(2025, 12, 31), PeriodType.ANNUAL, datetime(2026, 2, 1, tzinfo=UTC),
                        {"revenue": 50, "net_income": -5, "total_equity": 100, "total_debt": 900,
                         "current_assets": 1, "current_liabilities": 2})
    s = fu.snapshot(bank, [p], ASOF, price=10.0)
    assert s.debt_to_equity is None and s.current_ratio is None and s.pe is None
    assert any("financial-sector" in n for n in s.notes) and any("P/E" in n for n in s.notes)


def test_piotroski():
    f = fu.piotroski(PERIODS, ASOF)
    assert f.fiscal_year_end == "2025-12-31" and (f.score, f.available) == (7, 9)
    assert f.signals["gross_margin_improving"] is False and f.signals["leverage_falling"] is True


# -------------------------------------------------------------- dividends
def test_next_trading_day_saudi_week_and_holidays():
    assert dv.next_trading_day(date(2026, 12, 24))[0] == date(2026, 12, 27)   # Thu -> Sun
    cal = SessionCalendar(holidays={Market.SAUDI_EQUITY: {date(2026, 12, 27)}},
                          verified_years={Market.SAUDI_EQUITY: {2026}})
    assert dv.next_trading_day(date(2026, 12, 24), cal) == (date(2026, 12, 28), True)


def test_dividend_profile():
    p = dv.profile("9990", DIVS, ASOF, price=30.0, eps_ttm=1.88)
    assert p.dps_ttm == pytest.approx(1.4) and p.yield_ttm == pytest.approx(1.4 / 30)
    assert p.payout_ratio == pytest.approx(1.4 / 1.88)
    assert (p.years_paid, p.consecutive_years, p.cuts_last_5y, p.payments_per_year) == (3, 2, 0, 2)
    assert p.upcoming == [{"amount": 0.75, "ex_date": "2026-12-23", "pay_date": "2027-01-06", "estimated": True}]


def test_dividend_not_counted_before_announcement():
    p = dv.profile("9990", DIVS, datetime(2026, 11, 30, tzinfo=UTC))
    assert p.upcoming == []


# ------------------------------------------------------ corporate actions
def _bars():
    idx = pd.date_range("2026-01-04", periods=6, freq="D")
    return pd.DataFrame({"open": 100.0, "high": 100.0, "low": 100.0, "close": [100.0, 100, 100, 80, 80, 80],
                         "volume": 1000.0}, index=idx)


def test_bonus_shares_adjustment():
    a = CorporateAction("9990", ActionType.STOCK_DIVIDEND, date(2026, 1, 7), datetime(2025, 12, 1, tzinfo=UTC), ratio=1.25)
    out = ca.adjust_bars(_bars(), [a], ASOF)
    assert out["close"].tolist() == pytest.approx([80.0] * 6)
    assert out["volume"].iloc[0] == 1250 and out["volume"].iloc[-1] == 1000
    # Not yet announced -> unadjusted
    early = ca.adjust_bars(_bars(), [a], datetime(2025, 11, 1, tzinfo=UTC))
    assert early["close"].iloc[0] == 100


def test_rights_issue_terp_and_dividend_factor():
    r = CorporateAction("9990", ActionType.RIGHTS_ISSUE, date(2026, 1, 7), datetime(2025, 12, 1, tzinfo=UTC),
                        ratio=0.5, subscription_price=40.0)
    f = ca.action_factors(_bars()["close"], [r], ASOF)
    assert f[0][1] == pytest.approx(((100 + 0.5 * 40) / 1.5) / 100)
    d = CorporateAction("9990", ActionType.CASH_DIVIDEND, date(2026, 1, 7), datetime(2025, 12, 1, tzinfo=UTC), amount=2.0)
    assert ca.action_factors(_bars()["close"], [d], ASOF) == []
    assert ca.action_factors(_bars()["close"], [d], ASOF, include_dividends=True)[0][1] == pytest.approx(0.98)
    with pytest.raises(ValueError):
        ca.action_factors(_bars()["close"], [CorporateAction("x", ActionType.SPLIT, date(2026, 1, 7),
                                                             datetime(2025, 1, 1, tzinfo=UTC))], ASOF)


def test_adjust_share_count():
    a = CorporateAction("9990", ActionType.STOCK_DIVIDEND, date(2026, 5, 1), datetime(2026, 3, 1, tzinfo=UTC), ratio=1.25)
    assert ca.adjust_share_count(100, datetime(2025, 12, 31, tzinfo=UTC), [a], ASOF) == 125


# ---------------------------------------------------------------- sectors
def _market():
    idx = pd.date_range("2026-01-01", periods=130, freq="D")
    t = np.arange(130)
    closes = pd.DataFrame({"A": 10 * 1.002 ** t, "B": 20 * 1.001 ** t, "C": 50 * 0.999 ** t}, index=idx)
    cos = [Company("A", sector="Banks", shares_outstanding=100), Company("B", sector="Banks", shares_outstanding=300),
           Company("C", sector="Energy", shares_outstanding=1000)]
    return closes, cos, pd.Series(1000 * 1.0005 ** t, index=idx)


def test_sector_returns_cap_weighted_uses_prior_caps():
    closes, cos, _ = _market()
    r = sc.sector_returns(closes, cos)
    assert np.isnan(r["Banks"].iloc[0])
    capA, capB = closes["A"].iloc[4] * 100, closes["B"].iloc[4] * 300
    expected = (0.002 * capA + 0.001 * capB) / (capA + capB)
    assert r["Banks"].iloc[5] == pytest.approx(expected)
    assert r["Energy"].iloc[5] == pytest.approx(-0.001)
    with pytest.raises(ValueError):
        sc.sector_returns(closes, [Company("A", sector="Banks")])


def test_sector_report_ranks_by_relative_strength():
    closes, cos, bench = _market()
    snaps = [{"symbol": "A", "pe": 12.0, "pb": 1.5}, {"symbol": "B", "pe": -3.0, "pb": 1.1},
             {"symbol": "C", "pe": 20.0, "pb": 2.0}]
    rep = sc.sector_report(closes, cos, bench, snaps)
    assert list(rep.index) == ["Banks", "Energy"]
    assert rep.loc["Banks", "rs_60d"] > 0 > rep.loc["Energy", "rs_60d"]
    assert rep.loc["Banks", "pe"] == 12.0                 # negative P/E excluded from median
    assert rep.loc["Banks", "pct_above_50d"] == 1.0 and rep.loc["Energy", "pct_above_50d"] == 0.0


# ------------------------------------------------------------ disclosures
@pytest.mark.parametrize("text,cat", [
    ("تعلن الشركة عن النتائج المالية الأولية للفترة المنتهية في 2026-09-30", ds.Category.FINANCIAL_RESULTS),
    ("توصية مجلس الإدارة بتوزيع أرباح نقدية", ds.Category.CASH_DIVIDEND),
    ("زيادة رأس المال عن طريق منح أسهم مجانية", ds.Category.BONUS_SHARES),
    ("طرح أسهم حقوق أولوية", ds.Category.RIGHTS_ISSUE),
    ("تخفيض رأس المال", ds.Category.CAPITAL_REDUCTION),
    ("استقالة الرئيس التنفيذي", ds.Category.BOARD_CHANGE),
    ("دعوة المساهمين لحضور اجتماع الجمعية العامة العادية", ds.Category.GENERAL_ASSEMBLY),
    ("ترسية مشروع", ds.Category.MATERIAL_CONTRACT),
    ("Signing of a contract with a government entity", ds.Category.MATERIAL_CONTRACT),
    ("صدور حكم ابتدائي", ds.Category.LITIGATION_PENALTY),
])
def test_classify(text, cat):
    assert cat in ds.classify(text)


def test_board_mention_alone_is_not_board_change():
    assert ds.Category.BOARD_CHANGE not in ds.classify("توصية مجلس الإدارة بتوزيع أرباح نقدية")


def test_extract_amounts_handles_arabic_digits():
    assert ds.extract_cash_dividend("توزيع أرباح نقدية بواقع ١٫٢٥ ريال للسهم") == 1.25
    assert ds.extract_cash_dividend("cash dividend of SAR 0.80 per share") == 0.8
    assert ds.extract_bonus_ratio("منح سهم واحد لكل 4 أسهم") == 1.25
    assert ds.extract_bonus_ratio("1 bonus share for every 10 shares") == pytest.approx(1.1)
    assert ds.extract_cash_dividend("لا يوجد مبلغ") is None


def test_timeline_point_in_time_and_filter():
    evs = parse_events(load("events_9990.json"))
    assert len(ds.timeline(evs, ASOF, "9990")) == 2
    assert len(ds.timeline(evs, datetime(2026, 11, 20, tzinfo=UTC), "9990")) == 1
    only = ds.timeline(evs, ASOF, categories=[ds.Category.CASH_DIVIDEND])
    assert len(only) == 1 and ds.extract_cash_dividend(only[0].title) == 0.75


# ----------------------------------------------------------------- report
def test_company_report_end_to_end():
    acts = [CorporateAction("9990", ActionType.STOCK_DIVIDEND, date(2027, 1, 10), datetime(2026, 12, 1, tzinfo=UTC), ratio=1.1)]
    rep = company_report(CO, ASOF, 30.0, PERIODS, DIVS, acts, parse_events(load("events_9990.json")))
    assert rep["fundamentals"]["pe"] == pytest.approx(30 / 1.88)
    assert rep["f_score"]["score"] == 7
    assert rep["dividends"]["dps_ttm"] == pytest.approx(1.4)
    assert rep["pending_corporate_actions"][0]["ratio"] == 1.1
    assert rep["recent_disclosures"][0]["official"] is False
    assert any("CMA deadlines" in n for n in rep["notes"])
    json.dumps(rep)  # serialisable for the API layer
