# Phase report

## Phase 1 — Windows environment inspection · **waiting on owner**

Delivered `scripts/inspect-windows.ps1` (read-only; probes only 127.0.0.1
ports; never reads stored credentials). The development sandbox is Linux and
has no PowerShell, so the script has **not been executed yet**. The
compatibility report will be written from the owner's output, not assumed.

Checks: Windows build (≥17763 = 1809), edition, timezone, CPU/RAM/disk,
virtualization firmware + SLAT + hypervisor, WSL / VirtualMachinePlatform /
Hyper-V / Containers features, Python, pip, Node, npm, git, PostgreSQL,
Redis/Memurai, Docker + compose, related services, ports 5432/6379/4001/4002/7496/7497,
IBKR install folder, Credential Manager reachability and Python `keyring`,
Defender and firewall state.

## Phase 2 — Architecture and database · **done**

- `docs/ARCHITECTURE.md`, `docs/decisions/ADR-001-architecture-review.md`
- Five independent reviews run; 8 findings fixed now, the rest scheduled (see ADR-001)
- `db/schema.sql` (PostgreSQL 16) — applied cleanly on PG 16
- Risk engine, config caps, sessions, adapter contracts, paper broker, execution gateway

### Test results (2026-12-05, Linux sandbox, Python 3.13)

- `pytest`: **57 passed, 0 failed**
- `db/tests/test_constraints.sql` on PostgreSQL 16: all 15 guarded cases behaved
  as labelled (caps, duplicate ids, paper ⇒ simulated, append-only tables,
  frozen strategy versions, NULLS NOT DISTINCT, single kill-switch row)
- Not yet run on Windows (needs Phase 1 output first)

### Connector status (verified facts only)

| Connector | Status | Evidence |
|---|---|---|
| SAHMK (Saudi data) | Interface only; data-only provider, no execution | SDK docs: https://pypi.org/project/sahmk/ · https://sahmk.sa/developers/docs |
| Saudi broker execution | **Disabled** — no verified authorized API | — |
| IBKR Saudi access | To check on owner's account (trading permission "Stocks › Saudi Arabia") | https://www.interactivebrokers.com/en/trading/saudi-exchange.php |
| IBKR (US, options) | Interface; paper/live ports separated | TWS API docs |
| Binance | Interface; key-restriction gate implemented | Binance developer docs |
| FX | No provider selected | — |

### Missing dependencies

- Owner's Phase 1 output
- IBKR account with paper trading + API enabled; market-data subscriptions
- Binance testnet keys (paper) — and confirmation Binance is available in the owner's jurisdiction
- SAHMK plan and API key; data licence terms
- Decision on capital split across markets (see ADR-001)

## Phase 3 — Dependency and security audit · **done**

See `docs/SECURITY_AUDIT.md`. Dependencies pinned in `backend/requirements.txt`;
`pip-audit`: no known vulnerabilities. Logging redaction filter added.

## Phase 4 — Connectors · **partial**

| Connector | Built | Verified against live service? |
|---|---|---|
| Binance public data (spot quotes/bars, futures funding/OI) | Yes — `adapters/binance_market.py` | **No.** The sandbox's network blocks Binance hosts. Parsers follow the official docs and are contract-tested; run `scripts/smoke_test_connectors.py` on your PC to verify |
| SAHMK last price | Yes — `SahmkDataAdapter.last_price` | **No** (host blocked, no key). Historical bars wait for a captured real response because the docs don't publish field names |
| IBKR TWS socket client | Not yet | Needs IB Gateway on your PC |
| Binance account / testnet orders | Key gate only | Needs testnet keys |
| Saudi execution | Disabled | No authorized API |

The forming (incomplete) kline is dropped so research never sees partial bars.
Binance bookTicker has no exchange timestamp; quotes carry local receive time
and are tagged `binance:recv_ts`.

## Phase 5 — Research engine + backtester · **first slice done**

- `research/indicators.py`: SMA, EMA, RSI (Wilder), MACD, ATR (Wilder), Bollinger
  (bandwidth, %b), VWAP with session reset, realized vol, z-score, relative strength.
  Look-ahead test: values before a cut never change when future rows are added.
- `research/backtest.py`: signals at close t, fills at open t+1; fee + half-spread
  + slippage per unit turnover; fixed per-order and monthly costs; long-only and
  1× gross by default; buy-and-hold benchmark; walk-forward splits with embargo.
- Not yet: GARCH, regimes, cointegration, options pricing/Greeks, Monte Carlo,
  fundamentals/DCF.

### Test results (2026-12-05)

`pytest`: **90 passed, 0 failed** (Linux, Python 3.13). Not yet run on Windows.

## Next executable steps

1. Owner: run `scripts/inspect-windows.ps1` (Phase 1) and
   `scripts/smoke_test_connectors.py` (verifies Binance/SAHMK on the real network).
2. Build: options pricing (Black-Scholes, Greeks, IV solver), GARCH/regime/
   cointegration modules, IBKR socket client (needs IB Gateway paper on owner PC).
