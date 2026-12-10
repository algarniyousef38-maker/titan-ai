# TITAN AI Research — multi-asset coverage plan (2026-12-10)

Status: proposed research architecture; NOT a claim of live data coverage.
Live execution remains disabled. Existing trading and risk code is preserved.

## Asset universe
1. Saudi: Tadawul Main Market, Nomu, Saudi-listed ETFs, REITs, sukuk/bonds, mutual funds where disclosures/data rights allow.
2. US: NYSE/Nasdaq equities, ETFs, closed-end funds, mutual funds (NAV-based), REITs, listed equity/index options, futures.
3. Crypto: spot, derivatives, funding and on-chain indicators where legally and technically accessible.
4. FX, commodities, fixed income, global equities, indexes and derivatives: progressively, by licensed source.

## Unified data contract
Every record requires source, venue, symbol + instrument identifier, asset class, currency, exchange timezone, observation timestamp, ingestion timestamp, adjustment methodology, delay flag, entitlement, corporate actions, and quality flags.
Missing timestamps or entitlement => research unavailable; never silently substitute synthetic data.

## Research pipeline
Ingest -> normalize -> validate -> immutable point-in-time snapshots -> hypothesis registry ->
walk-forward training/validation -> untouched holdout -> costs, borrow/funding and market hours ->
stress + sensitivity -> baseline comparison -> experiment ledger -> Arabic/English report.

## Asset-specific controls
- Saudi: T+ settlement and local sessions, splits, dividends, rights, liquidity, foreign ownership where relevant.
- US: splits/dividends/delistings, survivorship bias, corporate filings publication timestamps.
- Options: contract multiplier, OCC symbology, expiry, exercise style, early assignment, greeks, IV surface, bid/ask and liquidity. Stock Shariah screening does not certify options.
- ETFs/funds: holdings look-through when available, NAV versus market price, tracking error, fees, distributions.
- Crypto: venue fragmentation, 24/7 candles, funding, liquidation and exchange outages.
- FX/futures: rollover, contract specs, margin, currency conversion, session calendars.

## Phases
P0 audit existing modules and CI; preserve all live-off risk constraints.
P1 source inventory + provenance and coverage dashboard, explicitly label unavailable markets.
P2 adapters and datasets by asset class, no broker credentials needed for public feeds.
P3 reusable research engine and asset-specific benchmarks with transaction costs.
P4 agent research workspaces, citations, reports, simulated portfolios.
P5 optional broker interfaces, separately reviewed and explicitly approved; no live trading in this roadmap.

## Evidence standard
No claims of profitable strategy until reproducible net-of-cost holdout evidence and
multiple-testing correction. Never label demo/fake data as real. No execution from research modules.
