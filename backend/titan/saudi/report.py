"""One-call Saudi company report, point-in-time. Research output only:
it ranks nothing and proposes no orders."""
from __future__ import annotations

from datetime import datetime
from typing import Iterable

from titan.saudi import corporate_actions as ca
from titan.saudi import dividends as dv
from titan.saudi import disclosures as ds
from titan.saudi import fundamentals as fu
from titan.saudi.models import Company, CorporateAction, Disclosure, Dividend, FinancialPeriod
from titan.scheduling.sessions import SessionCalendar

DISCLAIMER = "Research data only. Not investment advice. Saudi execution is disabled in TITAN."


def company_report(company: Company, asof: datetime, price: float | None,
                   periods: Iterable[FinancialPeriod] = (), dividends: Iterable[Dividend] = (),
                   actions: Iterable[CorporateAction] = (), disclosures: Iterable[Disclosure] = (),
                   calendar: SessionCalendar | None = None, recent_disclosures: int = 10) -> dict:
    periods, dividends, actions = list(periods), list(dividends), list(actions)
    snap = fu.snapshot(company, periods, asof, price)
    fs = fu.piotroski(periods, asof)
    prof = dv.profile(company.symbol, dividends, asof, price, snap.eps_ttm, calendar)
    recent = ds.timeline(disclosures, asof, company.symbol)[:recent_disclosures]
    pending_actions = [
        {"type": a.type.value, "ex_date": a.ex_date.isoformat(), "ratio": a.ratio,
         "subscription_price": a.subscription_price, "amount": a.amount}
        for a in sorted(actions, key=lambda a: a.ex_date)
        if a.symbol == company.symbol and a.announced_at <= asof and a.ex_date > asof.date()
    ]
    notes = list(snap.notes) + list(prof.notes)
    if snap.uses_estimated_filing_dates:
        notes.append("filing dates estimated from CMA deadlines (provider gave none)")
    if fs.signals.get("no_dilution") is False and any(a.type in ca.SHARE_ACTIONS for a in actions):
        notes.append("share count rose during a bonus/split year: F-score dilution signal may be a false negative")
    return {
        "symbol": company.symbol,
        "name_en": company.name_en,
        "name_ar": company.name_ar,
        "sector": company.sector,
        "board": company.board.value,
        "asof": asof.isoformat(),
        "fundamentals": snap.to_dict(),
        "f_score": {"score": fs.score, "available": fs.available, "signals": fs.signals,
                    "fiscal_year_end": fs.fiscal_year_end},
        "dividends": prof.to_dict(),
        "pending_corporate_actions": pending_actions,
        "recent_disclosures": [
            {"published_at": d.published_at.isoformat(), "title": d.title,
             "categories": sorted(c.value for c in d.categories), "source": d.source,
             "official": d.source == "saudi_exchange", "url": d.source_url}
            for d in recent
        ],
        "notes": notes,
        "disclaimer": DISCLAIMER,
    }
