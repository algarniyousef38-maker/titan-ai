# TITAN CAPITAL AI — company layer (v0.2, paper)

Builds on TITAN AI phases 1–2 (risk engine, caps, adapters) without loosening
anything. Live trading stays off; there is no endpoint or code path to turn it on.

## How the "company" works

| Piece | Module | What it really is |
|---|---|---|
| 20 departments | `titan/company/departments.py` | Manager, mission, roles, permission codes, KPIs. Every role maps to a real handler. |
| 100,000 agents | `titan/company/workforce.py` | Registered identities (SQLite rows, created once in < 1 s). An agent is **active only while it runs a task**. |
| Worker pool | `Workforce` | Fixed thread pool (default 8). Round-robin assignment inside each role. Result cache (TTL) prevents duplicate analysis. Every task is logged with agent ID, ms, status. |
| Department work | `titan/company/functions.py` | Market scan, data quality, indicators, signals, stats, forecasts, backtests, options pricing vs 100 SAR cap, mark-to-market, risk report, security audit, compliance audit, strategy variants, improvement. Departments without a configured data source report **blocked + reason**. |
| 5 anonymous reviewers | `titan/company/review.py` | Lenses: risk, statistics, data quality (all three are vetoes), costs, regime. Run in parallel, see an anonymized proposal, reviewer IDs revealed only after the verdict. Approve = ≥3/5 and no veto (a majority can never outvote missing evidence). |
| Execution | existing `ExecutionGateway` + `RiskEngine` | Unchanged trust boundary. Every order still passes all deterministic checks. |
| Paper broker | existing `PaperBroker` | Fills at far side of a **live Binance quote** + 5 bps slippage + 10 bps fee. Book persisted in SQLite. |
| Self-improvement | `titan/company/improvement.py` | Versioned strategy registry. Variants picked on in-sample data, promoted only if out-of-sample Sharpe beats the champion; full history kept; auto-rollback if a promoted version loses over its last 8 paper trades. May only change strategy parameters (`ProtectedSetting` otherwise). |
| Model routing | `titan/llm/router.py` | Algorithm (default) → local Ollama (free) → Claude (**off**: paid, needs owner approval). Token use logged per tier with daily budgets. |
| Command center | `titan/api/server.py`, `dashboard/index.html` | Bilingual AR/EN, RTL, token login, emergency stop (+ optional flatten), release needs owner token re-entry. Loopback only. |

## Paper account (declared assumptions)

- `paper-crypto`: 2,000 SAR inside the 5,000 SAR planning cap; BTC/ETH/SOL/BNB spot, long only.
- Risk/trade 0.5 %, max position 20 %, daily loss 2 %, drawdown 10 % (kill switch), max 3 positions, spread ≤ 20 bps, quote ≤ 10 s.
- USDT valued at the SAMA USD peg 3.75 (paper valuation only).
- Crypto session window set to 24/7 for the paper account.
- Protective stops/targets are simulated by the loop (checked every cycle), not resting broker orders.
- Fill model: far side of the book + 5 bps slippage + 10 bps fee; limit orders rest until marketable. With
  positions of ~100 USDT on BTC/ETH/SOL/BNB, depth/partial-fill effects are negligible and not modelled; the
  research stress lab instead re-tests every strategy with fees x2/x3, a 1-bar delay and 5 % missing bars.

## Research evidence rules (#11)

- Every persisted experiment goes through `lab.run_and_record`: an append-only `lab_holdout_access` ledger records
  which period each hypothesis family (symbol set + interval) has already evaluated.
- One run of the frozen catalog is one pre-planned batch. A later run on an already-seen period is labelled
  `exploratory` and can never be `supported`; confirmation needs a genuinely later, unseen period (>= 60 bars)
  that starts after everything already seen. Pre-ledger experiments are back-filled as seen.
- `supported` also needs a positive lower bound of the paired, block-bootstrapped (10-bar) CI of strategy minus
  buy-and-hold returns on the same bars, and a one-sided t above the Bonferroni threshold for the whole family.
- Datasets are validated before any holdout access (gaps, non-positive/NaN closes, >60 % bar moves, stale runs); failures are recorded as `invalid_data` with no exposure.
- Every experiment carries a unified scorecard (Sharpe, Sortino, annual volatility, max drawdown, turnover,
  fold stability, parameter sensitivity, low/high-volatility regime split). Paper-stage eligibility requires
  `supported` plus all pre-registered checks in `lab.ACCEPTANCE` (version `paper-v1`); thresholds change only
  by a new version, never after seeing results.
- Research results never route to execution; auto-promotion stays disabled.

## Operations

- Rotate the owner token: stop TITAN, run `python -m titan --rotate-token` in `backend`, then start again.
  The new token is printed once; the old one stops working immediately.
- Load test (offline, throwaway DB): `python -m titan.loadtest --tasks 20000 --workers 8`. Sandbox result
  2026-12-08: 100k registry seeded in 0.3 s, 20,000 tasks at ~1,240 tasks/s with 5 ms simulated I/O,
  p99 11 ms, peak 8 concurrent agents (pool size), 19,366 distinct agents used, DB 15 MB.
  Owner PC (Win 11, Py 3.14): seed 0.4 s, ~500 tasks/s, p50 16 ms, p99 24 ms, peak 8.

## Data sources (all free)

| Market | Source | Notes |
|---|---|---|
| Crypto | Binance public REST (no key) | Real-time book ticker + closed klines |
| US equities | Stooq daily CSV | Delayed EOD → risk engine refuses to open trades on it |
| US fundamentals | SEC EDGAR company facts | Needs `TITAN_SEC_UA="Name email"` |
| Saudi | — | Needs a licensed provider (e.g. SAHMK key) |
| Macro | — | Needs free FRED key |
| News | — | No licensed source yet |

## Open-source review (initial, 2026-12-08)

Assessment of the repositories the owner listed. "Adopted" means used now.

| Project | Decision | Why |
|---|---|---|
| ollama | **Adopted** (optional tier) | Free local models; already installed on the PC (`~/.ollama`). |
| obra/superpowers | Used in the build workflow | Planning/TDD/verification skills used while building; not a runtime dependency. |
| freqtrade | Reference, not embedded | Mature crypto bot; GPL-3 licence would bind this codebase if embedded. Its testnet/dry-run patterns informed the paper design. |
| QuantConnect Lean | Later candidate | Strong multi-asset backtester but a .NET stack; heavy for one PC. Revisit for US equities/options backtests. |
| microsoft/qlib | Later candidate | ML research platform for equities; useful once a licensed US/Saudi dataset exists. |
| ray | Not needed yet | A thread pool covers one PC; Ray is the scale-out path if workloads outgrow it. |
| langgraph / agent-framework | Not needed yet | Agents here are deterministic functions; adopt when LLM agents get multi-step tools. |
| mem0 | Candidate for LLM memory | Present on the PC (`~/.mem0`); would back the local-LLM tier's long-term memory. |
| OpenHands, open_deep_research, scientific-agent-skills | Development/research aids | Not runtime components of a trading system. |
| rtk, paperclip | Not evaluated in depth yet | To review before any install. |

Nothing was installed on the owner's PC without review; runtime dependencies are
only FastAPI, Uvicorn, Pydantic, keyring and tzdata.

## What is NOT done

- Binance Spot **testnet** execution is implemented (`adapters/binance_testnet.py`, LIMIT IOC, signed, host hard-wired to testnet). It activates when the owner stores keys with `scripts\set-secret.ps1 binance_testnet_key` / `binance_testnet_secret`; otherwise the local simulator is used.
- IBKR paper (IB Gateway) — needs owner login on the PC.
- Saudi data/execution, macro, news sources.
- Telegram notifications (code ready; needs bot token + chat id in Credential Manager).
- Live trading: requires the owner's explicit approval per market after reviewing paper results.
