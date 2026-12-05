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
| Binance Spot | Adapter implemented (testnet for paper, fixed base URLs, HMAC signing, exchange filters, 4xx = rejected / 5xx = unknown). Tested against documented response shapes only; **not yet run against the real testnet** (sandbox has no route to Binance) | https://developers.binance.com/docs/binance-spot-api-docs |
| Binance USD-M futures | Not wired | — |
| FX | No provider selected | — |

### Missing dependencies

- Owner's Phase 1 output
- IBKR account with paper trading + API enabled; market-data subscriptions
- Binance testnet keys (paper) — and confirmation Binance is available in the owner's jurisdiction
- SAHMK plan and API key; data licence terms
- Decision on capital split across markets (see ADR-001)

## Phase 4 — Binance Spot testnet adapter · **code done, waiting on owner run**

- `backend/titan/adapters/binance.py`, tests in `backend/tests/test_binance_adapter.py`
- Owner check: `python scripts/binance_testnet_check.py` (add `--fill` for a market buy/sell round trip)
- Testnet has no `/sapi`, so the apiRestrictions gate applies to live keys only; testnet funds cannot be withdrawn

## Next executable step

Owner runs `scripts/inspect-windows.ps1` and pastes the JSON. Then Phase 3
(dependency audit) and Phase 4 (IBKR paper + Binance testnet + SAHMK adapters).
