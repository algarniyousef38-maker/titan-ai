# TITAN AI

Multi-market research and risk-controlled trading system (Saudi, US equities
and options, crypto, FX). Local-first on Windows. **Live trading is disabled.**

Nothing in this repository shows real market data, real balances or real
executions yet. Connectors are interfaces until credentials and entitlements
are verified on the owner's machine.

## Layout

| Path | What |
|---|---|
| `scripts/inspect-windows.ps1` | Phase 1: read-only Windows environment inspection |
| `scripts/smoke_test_connectors.py` | Read-only live check of Binance public data and SAHMK |
| `docs/SECURITY_AUDIT.md` | Phase 3 dependency and security audit |
| `docs/ARCHITECTURE.md` | System design, trust boundary, hard caps, phase gates |
| `docs/decisions/` | Architecture decision records (five-reviewer process) |
| `docs/PHASE_REPORT.md` | What each phase delivered, test results, next step |
| `db/schema.sql` | PostgreSQL 16 schema with DB-level cap and append-only guards |
| `db/tests/test_constraints.sql` | Constraint checks to run on a scratch DB |
| `backend/titan/` | Python core: domain, config caps, risk engine, sessions, adapters, gateway, research (indicators, backtester) |
| `backend/tests/` | pytest suite |
| `backend/titan/api/` | Read-only FastAPI for the dashboard (GET only) |
| `frontend/` | Next.js dashboard, Arabic/English, paper-only (see `frontend/README.md`) |

## Run the tests (Windows PowerShell)

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
pip install -e .
pytest -q
```

## Hard caps (code + database)

- 5,000 SAR total planning capital across automated accounts
- IBKR options: at most 100 SAR premium at risk, long options, limit orders only
- No withdrawals, no transfers (no code path exists; unsafe API keys refused)
- No leverage except USD-M futures with an explicit cap (ceiling 3×)
- Live trading off globally and per account until the owner enables it
