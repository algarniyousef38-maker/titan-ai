# TITAN AI — System Architecture (v1, Phase 2)

Status: draft for review · Live trading: **disabled** · Last updated 2026-12-05

## 1. Design goals

1. Research quality first: every datum and thesis is sourced and timestamped.
2. Safety is code, not prompts: a deterministic risk engine sits between every
   decision and every broker, and no agent can override it.
3. Local-first on Windows 10/11; each component replaceable behind an interface.
4. Honest status: unverified connectors are shown as *not configured* or
   *unavailable*, never faked. Paper results are always labelled simulated.

## 2. Components

```
                ┌───────────────────────── Next.js dashboard (EN/AR, RTL) ─────────────────────────┐
                │ 23 pages · auth required · reads FastAPI only · no direct DB/broker access        │
                └───────────────────────────────────────┬──────────────────────────────────────────┘
                                                        │ HTTPS (localhost) + WebSocket
┌───────────────────────────────────────────── FastAPI service ──────────────────────────────────────────────┐
│  Agent layer (Claude orchestrator + specialist agents)                                                    │
│    Supervisor · Saudi · US · Options · Crypto · FX · Quant · News · Data Quality · Portfolio · Auditor     │
│    → outputs: research theses, ranked ideas, *order proposals* (never orders)                              │
│                                                                                                            │
│  Research engines: indicators · statistics/GARCH/regimes · fundamentals/DCF · options pricing/Greeks       │
│  Backtester: point-in-time data, walk-forward, cost model, out-of-sample, stress                           │
│                                                                                                            │
│  ┌──────────────── Trust boundary: deterministic, no LLM calls ────────────────┐                          │
│  │ ExecutionGateway ──► RiskEngine (hard caps, limits, kill switch)            │                          │
│  │        │ approved only                                                       │                          │
│  │        ▼                                                                     │                          │
│  │ BrokerAdapter (paper | IBKR | Binance | SaudiBroker[disabled])               │                          │
│  │ Reconciler · Session calendar · Notifier                                     │                          │
│  └──────────────────────────────────────────────────────────────────────────────┘                          │
└──────────────┬───────────────────────────────────┬──────────────────────────────────┬────────────────────┘
               │                                   │                                  │
         PostgreSQL 16                        Redis 7 (or Memurai on Windows)   Windows Credential Manager
   (research, orders, audit, journal)     (quotes cache, pub/sub, job queue)      (all secrets via keyring)
```

### 2.1 Trust boundary

Inside the boundary: `titan.risk`, `titan.execution`, the broker adapters
(`ibkr`, `binance`, `paper`, `saudi.SaudiBrokerAdapter`), `titan.scheduling`.
Data adapters (SAHMK, news) and the notifier live in `titan.adapters` but sit
outside the boundary. Rules:

- No imports from the agent layer; the boundary's only network peers are brokers.
- `ExecutionGateway.submit` is the only route to `BrokerAdapter.place_order`.
- Agents receive booleans about secrets (`has()`), never values.
- Hard caps live in `titan/config.py` *and* in database constraints, so a
  config file or a bad migration alone cannot loosen them.

### 2.2 Hard caps (owner-defined)

| Cap | Value | Enforced in |
|---|---|---|
| Planning capital | 5,000 SAR total across all automated accounts | `config.validate`, DB trigger |
| IBKR options bucket | ≤ 100 SAR premium at risk, long options only, limit orders only | `config.validate`, `RiskEngine`, DB CHECK |
| Withdrawals / transfers | none; no adapter method exists; Binance keys with withdraw or transfer rights are refused | adapter contract, tests |
| Leverage | 1× everywhere; >1× only on USD-M futures with an explicit configured cap | `config.validate`, `RiskEngine` |
| Live trading | off globally and per account by default | `RiskEngine`, DB CHECK |

### 2.3 Risk checks (every order)

Kill switch · environment (paper/live) · market enabled · session (opening
orders only) · broker heartbeat · reconciliation freshness · duplicate id and
duplicate intent within 60 s · field validity · quote present, real-time,
fresh, sane, spread limit · slippage limit · FX to SAR known (USD uses the
SAMA 3.75 peg; USDT and others need an explicit rate) · protective stop
required and on the correct side · risk-per-trade · per-instrument exposure ·
account exposure · max open positions · options premium cap · leverage ·
short-selling switch · daily loss limit · max drawdown (engages kill switch)
· no averaging down into a losing position.

Reduce/close orders bypass the session, quote, slippage, reconciliation,
duplicate-window, loss-limit and kill-switch checks so existing positions can
always be managed. They may never exceed or flip the position, counting other
working reduce orders. Approved orders stay "working" until terminal and count
toward every exposure cap. A timer-driven `monitor()` engages the kill switch on
drawdown even when no orders arrive. Soft limits have code ceilings (daily loss
≤5%, drawdown ≤20%, risk/trade ≤2%, futures leverage ≤3×).

Review history: see `docs/decisions/ADR-001-architecture-review.md`.

## 3. Markets and connectors (verified status)

| Market | Data | Execution | Status |
|---|---|---|---|
| Saudi equities (TASI/Nomu) | SAHMK API (data only; plan-gated realtime/depth) | No verified authorized broker API. IBKR advertises Saudi Exchange access as a trading permission; eligibility for the owner's account not yet confirmed | Data: not configured · Execution: **disabled** |
| US equities | IBKR TWS API (needs market-data subscriptions) | IBKR | Not configured |
| US options | IBKR | IBKR, ≤100 SAR bucket | Not configured |
| Crypto spot | Binance official API | Binance (Spot Test Network for paper) | Adapter implemented; awaiting first testnet run |
| Crypto USD-M futures | Binance official API | Binance | Not wired |
| FX | TBD verified provider | TBD verified broker | Not selected |
| News / disclosures / macro | Saudi Exchange disclosures, SEC EDGAR, central-bank sites, licensed news | — | Phase 4 |

## 4. Data integrity rules

- Bars and quotes keep provider timestamp and ingest timestamp
  (point-in-time research; prevents look-ahead).
- Instruments keep delisted names (survivorship bias).
- Backtests store their cost model; fills use the far side of the quote plus
  slippage, never mid.
- Strategy versions are frozen once beyond `research` (DB trigger).
- Order events, risk decisions and audit log are append-only (DB triggers).

## 5. Deployment (Windows-first)

Native first: Python 3.12 venv, PostgreSQL 16 Windows installer, Redis via
Memurai (or Redis in WSL2), Node 20 LTS for the dashboard, IB Gateway local.
Docker Desktop is optional and only if the Phase 1 report shows WSL2 /
virtualization enabled. All services bind to 127.0.0.1.

## 6. Phase plan and gates

| Phase | Output | Gate to next |
|---|---|---|
| 1 | `scripts/inspect-windows.ps1` report | Owner pastes output; compatibility report written |
| 2 | This doc, `db/schema.sql`, adapter contracts, risk engine | Tests pass; schema applies on PG16 |
| 3 | Dependency/skill audit (`pip-audit`, `npm audit`, licence review) | No high-severity findings |
| 4 | Connectors: IBKR paper, Binance testnet, SAHMK | Each adapter passes its contract tests against the real sandbox |
| 5 | Research engines + backtester with cost model | Walk-forward, out-of-sample, costs included |
| 6 | Agents (typed proposals only) | Reproducible outputs with sources |
| 7 | Dashboard | Auth, RTL, no fabricated data |
| 8–9 | Execution hardening, paper trading | Crash-safe submit, reconciliation, paper results logged |
| 10–12 | Per-market tests, integrated paper run, readiness report | Owner explicitly activates live, per market |
