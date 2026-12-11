# Saudi market analysis module (`backend/titan/saudi`)

Research only. Saudi execution stays disabled: no verified authorized broker
API exists for the owner's account. No hard cap is changed by this module.

| Area | Module | What it does |
|---|---|---|
| Financial statements | `fundamentals.py` | Point-in-time TTM (derives Q4 = FY − Q1..Q3), P/E, P/B, P/S, FCF yield, margins, ROE/ROA, D/E, current ratio, YoY growth, Piotroski F-score. Banks/insurers/REITs skip leverage and liquidity ratios |
| Dividends | `dividends.py` | Ex-date from eligibility date (next Sun–Thu trading day, holiday-aware), trailing DPS, yield, payout, consecutive years, 3-year CAGR, cuts, upcoming payments |
| Corporate actions | `corporate_actions.py` | Bonus shares, splits, capital reduction, rights issues (TERP), optional dividend adjustment; back-adjusts raw bars as of a date |
| Sectors | `sectors.py` | Cap- or equal-weighted sector indices (TITAN reconstruction, not the official indices), breadth above 50-day average, relative strength vs TASI, valuation medians |
| Disclosures | `disclosures.py` | Arabic/English keyword classification with the matched phrase, Arabic normalisation, cash-dividend and bonus-ratio extraction |
| Data | `sahmk.py` | SAHMK fetchers: companies, company, financials, dividends, sectors, market summary, events |
| Report | `report.py` | One JSON-serialisable company report combining the above |

## Look-ahead controls

- Statements count only after `filed_at`. If SAHMK gives no publication date,
  the CMA deadline is used (main market Q +30 days, FY +90 days; parallel
  market H +45 days, FY +90 days) and the report says so.
- Restated periods: the latest filing on or before the as-of date wins.
- Dividends and corporate actions count only after their announcement.

## Open items (need the owner's PC)

1. SAHMK publishes top-level keys only. Parsers in `sahmk.py` accept a short
   list of candidate field names and raise `SchemaError` when none match.
   Run `scripts/smoke_test_connectors.py` with a SAHMK key; it now saves raw
   samples of every endpoint above to `backend/tests/fixtures/captured/`.
   The candidate lists must then be trimmed to the real names.
2. Plan tiers: financials and dividends need Starter+, events need Pro+.
3. Official disclosures live on saudiexchange.sa. No API is verified and
   automated collection terms are unconfirmed, so nothing fetches them yet.
   SAHMK events are AI-generated and are tagged as a secondary source.
4. Data licensing: confirm with SAHMK before showing data beyond the owner's screen.
