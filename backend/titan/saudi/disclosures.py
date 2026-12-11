"""Classify Saudi Exchange company announcements (Arabic or English).

Source: the official announcements are published on saudiexchange.sa. No
documented API for them has been verified, and the site's terms on
automated collection are not confirmed, so this module does NOT fetch them.
It classifies Disclosure records supplied by an approved feed, by manual
import, or by SAHMK's /events/ endpoint (Pro plan). SAHMK describes those
events as AI-generated, so they are tagged secondary and must not be
treated as the issuer's official text.

Classification is keyword-based and deliberately transparent: every
category records the phrase that matched, so a reader can check it.
It is a triage aid, not a trading signal.
"""
from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime
from enum import Enum
from typing import Iterable

from titan.saudi.models import Disclosure


class Category(str, Enum):
    FINANCIAL_RESULTS = "financial_results"
    CASH_DIVIDEND = "cash_dividend"
    BONUS_SHARES = "bonus_shares"
    RIGHTS_ISSUE = "rights_issue"
    CAPITAL_REDUCTION = "capital_reduction"
    SHARE_BUYBACK = "share_buyback"
    BOARD_CHANGE = "board_change"
    GENERAL_ASSEMBLY = "general_assembly"
    MATERIAL_CONTRACT = "material_contract"
    MERGER_ACQUISITION = "merger_acquisition"
    LITIGATION_PENALTY = "litigation_penalty"
    FINANCING = "financing"
    TRADING_SUSPENSION = "trading_suspension"


_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")
_ARABIC_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩٫٬", "0123456789.,")


def normalize(text: str) -> str:
    """Lower-case, strip Arabic diacritics/tatweel, unify alef/ya/ta-marbuta
    forms and convert Arabic-Indic digits."""
    t = _DIACRITICS.sub("", text or "").translate(_ARABIC_DIGITS).lower()
    t = re.sub("[إأآٱ]", "ا", t)
    t = t.replace("ى", "ي").replace("ة", "ه")
    return re.sub(r"\s+", " ", t)


# Keyword phrases (written in normalized form). Order does not matter;
# an announcement can carry several categories.
_RULES: dict[Category, tuple[str, ...]] = {
    Category.FINANCIAL_RESULTS: ("النتائج الماليه", "القوائم الماليه", "financial results", "interim financial",
                                 "annual financial statements"),
    Category.CASH_DIVIDEND: ("توزيع ارباح نقديه", "توزيع الارباح النقديه", "ارباح نقديه", "cash dividend"),
    Category.BONUS_SHARES: ("منح اسهم", "اسهم منحه", "اسهم مجانيه", "bonus share"),
    Category.RIGHTS_ISSUE: ("حقوق اولويه", "rights issue"),
    Category.CAPITAL_REDUCTION: ("تخفيض راس المال", "تخفيض رأس المال", "capital reduction", "reduce its capital",
                                 "reduction of capital"),
    Category.SHARE_BUYBACK: ("شراء اسهمها", "شراء عدد من اسهمها", "اسهم الخزينه", "buy-back", "buyback",
                             "treasury shares"),
    # Board/management changes only; "مجلس الاداره" alone appears in most announcements.
    Category.BOARD_CHANGE: ("استقاله", "تعيين", "انتخاب اعضاء مجلس", "تشكيل مجلس", "resignation", "appointment",
                            "election of board"),
    Category.GENERAL_ASSEMBLY: ("الجمعيه العامه", "general assembly", "general meeting"),
    Category.MATERIAL_CONTRACT: ("توقيع عقد", "توقيع اتفاقيه", "ترسيه", "مذكره تفاهم", "signing of a contract",
                                 "signs a contract", "award of", "memorandum of understanding"),
    Category.MERGER_ACQUISITION: ("استحواذ", "اندماج", "acquisition", "merger"),
    Category.LITIGATION_PENALTY: ("دعوي", "حكم", "غرامه", "مخالفه", "lawsuit", "court", "penalty", "violation"),
    Category.FINANCING: ("تمويل", "تسهيلات ائتمانيه", "صكوك", "financing", "facility", "sukuk"),
    Category.TRADING_SUSPENSION: ("تعليق تداول", "ايقاف تداول", "suspension of trading", "trading suspension"),
}
_RULES = {k: tuple(normalize(p) for p in v) for k, v in _RULES.items()}


def classify(title: str, body: str = "") -> dict[Category, str]:
    """Category -> first matching phrase."""
    text = normalize(f"{title} {body}")
    out: dict[Category, str] = {}
    for cat, phrases in _RULES.items():
        for p in phrases:
            if p in text:
                out[cat] = p
                break
    return out


def tag(d: Disclosure) -> Disclosure:
    return replace(d, categories=frozenset(classify(d.title, d.body)))


_NUM = r"(\d+(?:[.,]\d+)?)"
_DPS_PATTERNS = (
    re.compile(r"بواقع\s*" + _NUM + r"\s*(?:ريال|ر\.?\s*س)"),
    re.compile(_NUM + r"\s*(?:ريال|ر\.?\s*س)\s*(?:سعودي\s*)?(?:لكل|للسهم)"),
    re.compile(r"sar\s*" + _NUM + r"\s*per share"),
    re.compile(_NUM + r"\s*(?:sar|riyals?)\s*per share"),
)
_BONUS = (
    re.compile(r"(?:سهم|اسهم)\s*(?:واحد\s*)?لكل\s*" + _NUM + r"\s*(?:سهم|اسهم)"),
    re.compile(r"(\d+)\s*(?:bonus\s*)?shares?\s*for\s*(?:every|each)\s*(\d+)"),
)


def _f(s: str) -> float:
    return float(s.replace(",", "."))


def extract_cash_dividend(title: str, body: str = "") -> float | None:
    """Cash dividend per share in SAR, if the text states one."""
    text = normalize(f"{title} {body}")
    for p in _DPS_PATTERNS:
        m = p.search(text)
        if m:
            return _f(m.group(1))
    return None


def extract_bonus_ratio(title: str, body: str = "") -> float | None:
    """Shares after / shares before for a bonus issue: '1 share for every 4' -> 1.25."""
    text = normalize(f"{title} {body}")
    m = _BONUS[1].search(text)
    if m:
        return 1 + int(m.group(1)) / int(m.group(2))
    m = _BONUS[0].search(text)
    if m:
        return 1 + 1 / _f(m.group(1))
    return None


def timeline(disclosures: Iterable[Disclosure], asof: datetime, symbol: str | None = None,
             categories: Iterable[Category] | None = None) -> list[Disclosure]:
    """Tagged disclosures public at `asof`, newest first."""
    if asof.tzinfo is None:
        raise ValueError("asof must be timezone-aware")
    want = set(categories) if categories else None
    out = []
    for d in disclosures:
        if d.published_at > asof or (symbol and d.symbol != symbol):
            continue
        d = d if d.categories else tag(d)
        if want is None or want & set(d.categories):
            out.append(d)
    return sorted(out, key=lambda d: d.published_at, reverse=True)
