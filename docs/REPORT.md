# TITAN CAPITAL AI — status report (2026-12-08, 21:51 UTC snapshot, paper mode)

Numbers below were read from the running system on the owner's PC (Windows 11, Python 3.14) via its API.
Nothing is estimated unless marked.

## What exists

- 20 departments, 100,000 registered agent identities, activated on demand by a worker pool (8 threads).
  Measured: 1,535 identities have done work, 3,657 tasks, peak 5 active at once, 0 active between cycles.
- Command center (Arabic/English) at http://127.0.0.1:8766, loopback only, owner-token login with lockout,
  emergency stop (+ flatten) and owner-only release. Runbook: `docs/RUNBOOK.md`.
- Trade path: signal → backtest → 5 anonymous parallel reviewers (risk, statistics and data-quality are vetoes)
  → deterministic risk engine (15 checks) → paper broker. Every decision/order is append-only in SQLite.
- Research lab (#11): hypothesis catalog, hashed datasets, append-only ledger, rolling folds + holdout,
  holdout-access ledger (no repeated "supported" verdicts), paired excess-vs-buy-and-hold bootstrap, stress
  tests, 6-market evidence matrix. Never routes to execution.
- Self-improvement: versioned strategies, rollback, protected settings; auto-promotion disabled.

## Measured results

| Item | Value |
|---|---|
| Paper equity | 1,999.75 SAR of 2,000 (peak 2,000.38, drawdown 0.03 %) |
| Trades | 1 entry (SOLUSDT 1.68973 @ 59.94, stop 59.12, target 61.59), 0 closed, realized P&L 0 |
| Note on that trade | opened by a review-board defect (majority outvoted the statistics reviewer); fixed in `7fd7f58`; owner chose to keep it on its stop |
| Champion strategy | trend_rsi v7: in-sample Sharpe −8.04, out-of-sample Sharpe 0.60 (14 trades) → statistics veto blocks new entries |
| Research (999 daily bars, 4 crypto majors) | no hypothesis supported; buy-and-hold holdout Sharpe −1.19; value factor and ML-vs-baseline unavailable (no data source) |
| Model use | local Ollama qwen2.5:3b: 11 calls, 3,255 tokens; Claude API: 0 (off, paid) |
| Load test (offline) | 100k registry seeded 0.4 s; ~500 tasks/s, p99 24 ms on owner PC |
| Tests | 125 pass (sandbox); 123/123 on owner PC; CI green on ubuntu + windows |
| Errors last hour | 0 |

## Markets and brokers

| Market | Data | Execution |
|---|---|---|
| Crypto spot | Binance public API: working | local paper simulator; Binance **testnet** ready, needs testnet keys |
| US equities | Stooq blocked; Alpha Vantage ready, needs free key | IBKR paper needs IB Gateway + owner login |
| Options | pricing model only (100 SAR cap) | none |
| Saudi equities | no provider | none |
| FX / macro / news | no provider (FRED key optional) | none |

## Not ready / limitations

- No strategy has passed the evidence bar; live trading stays OFF and is not reachable from the code.
- Owner-token Desktop file: the PC's permission check refused it for Claude; owner can run the one-line command in the runbook.
- Phone access (Tailscale Serve) deferred by the owner.
- Telegram notifications need bot token + chat id.

## Owner actions

None required. Optional: Binance testnet keys, Alpha Vantage key, IBKR paper login, Telegram.
