# ADR-001 — Architecture v1: five-reviewer assessment

Date: 2026-12-05 · Status: accepted with changes · Subject: `docs/ARCHITECTURE.md`, `db/schema.sql`, `backend/titan/risk`, adapters

## Method

Five reviewers assessed the design independently, each through one lens, without
seeing each other's work. Their identities are not recorded (slots A–E). The
decision below weighs the evidence each finding cites, not the vote count.
Reviewers were AI model instances, not human experts.

| Slot | Lens | Verdict |
|---|---|---|
| A | Risk controls and failure modes | Sound with changes |
| B | Data model and research integrity | Unsound for research as written |
| C | Security | Sound with changes |
| D | Operations on one Windows PC | Unsound for live; sound with changes for paper |
| E | Fit to capital constraints and scope | Sound with changes |

## Findings and resolution

### Fixed in this phase (code + tests)

| # | Finding | Slot | Resolution |
|---|---|---|---|
| 1 | Exit (REDUCE) orders could be blocked by quote, slippage, reconciliation, session and duplicate-window checks | A | REDUCE now skips them; only client-id, connectivity and position-bound checks apply. Tests: `test_reduce_allowed_without_quote_...`, `test_retried_exit_not_blocked_...` |
| 2 | In-flight orders ignored, so two orders could jointly breach caps or oversell | A | Approved orders are tracked as `working` until terminal; counted in exposure, options premium, open-position count and reduce bounds. Broker exceptions leave the order working (fail closed) |
| 3 | Fail-open paths: missing FX counted as 0 for options; zero equity skipped loss limits; no equity timestamp | A | All fail closed now (`FX_RATE_MISSING`, `EQUITY_UNKNOWN`, `EQUITY_STALE`) |
| 4 | Kill switch only triggered by new orders; not persisted | A, D | `RiskEngine.monitor()` checks drawdown independently; `kill_switch_state` table added; startup must be fail-closed (Phase 8 wiring) |
| 5 | Soft limits uncapped (loss 100%, leverage unbounded, ages unbounded, mutable FX table) | A | Ceilings: daily loss ≤5%, drawdown ≤20%, risk/trade ≤2% (options bucket exempt), futures leverage ≤3×, age limits; FX table immutable |
| 6 | Options STOP orders allowed | A | Options accept LIMIT only |
| 7 | Binance key check was never called | C | `BinanceAdapter.verify_key()` gates `_verified`; also requires read, refuses margin and unconfigured futures |
| 8 | Bars not point-in-time; no corporate actions, fundamentals, macro vintages, option quotes; non-reproducible backtests; NULL-distinct duplicates | B | Schema v1.1: `ingested_at` in bar PK, raw prices only, `corporate_action`, `symbol_history`, `fundamental_fact` (filed_at, restatements), `macro_release` (vintage), `option_quote` (IV, Greeks, OI), backtest `data_asof/dataset_hash/code_hash/seed/trial_count`, `backtest_trade`, `backtest_equity`, `UNIQUE NULLS NOT DISTINCT`, monotonic strategy status |

### Accepted, scheduled for a later phase

| Finding | Slot | Phase |
|---|---|---|
| Crash-safe submit: write `pending_submit` before calling broker, mark `unknown` on exception, block new orders until reconciler resolves | D | 8 (status values already in schema) |
| Startup in read-only mode until broker positions/orders match DB; broker-side protective stops (bracket/OCA) | D | 8 |
| IB Gateway daily restart / weekly 2FA handling; reconcile after every reconnect | D | 4 |
| Run services under NSSM/Task Scheduler with restart; NTP drift check (fail closed >1 s); Redis cache-only | D | 8 |
| Non-forgeable approval token (HMAC) verified inside `place_order`; import-linter banning agents → adapters | C | 8 |
| Typed order-proposal schema; news/web agents get no proposal ability; provenance on every proposal | C | 6 |
| Logging filter applying `redact()`; dedicated low-privilege Windows account; Telegram token separate | C | 3–4 |
| Dashboard auth: httpOnly SameSite=Strict cookie, WebSocket Origin/Host checks, re-auth for kill switch and live enable, DB role without DDL | C | 7 |
| Fixed costs (IBKR data subscriptions, per-order minimums, FX conversion) in cost model; live gated on net edge after costs | E | 9 |
| Explicit capital split decision and per-market minimum-notional checks | E | owner decision, then 8 |
| Move backtester ahead of agents | E | Accepted: plan reordered (see below) |

### Disputed / not adopted

- *"Require human confirmation for every live order"* (C). The owner asked for
  autonomous execution under deterministic limits. Not adopted as a blanket rule;
  instead live is off until the owner enables it per market, and the readiness
  report (Phase 12) will offer a per-market "confirm each order" mode.

## Material facts surfaced for the owner

- **Options bucket is very small.** 100 SAR ≈ 26.67 USD. One US equity option
  contract covers 100 shares, so the bucket allows a premium of at most about
  0.26 USD per share, i.e. mostly far out-of-the-money contracts. IBKR
  commissions (published as roughly 0.65 USD per contract, ~1 USD minimum —
  to be re-verified on IBKR's pricing page) make a round trip about 7–8% of the
  bucket. Recommendation: keep options paper-only until a backtest shows a net
  edge after costs.
- **Saudi execution:** no verified authorized retail broker API. IBKR lists
  Saudi Exchange access as an account trading permission; whether the owner's
  account qualifies is unconfirmed.
- **FX:** no provider or broker selected yet.

## Revised phase order

1 Inspect · 2 Architecture/DB · 3 Dependency audit · 4 Connectors (paper/testnet) ·
**5 Research engines + backtester with cost model** · 6 Agents · 7 Dashboard ·
8 Execution hardening · 9 Paper trading · 10 Per-adapter tests · 11 Integrated paper run · 12 Readiness report
