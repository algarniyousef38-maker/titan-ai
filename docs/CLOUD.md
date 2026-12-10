# TITAN in the cloud (web platform)

Decision (2026-12-10): **stay on this repository**. The core (risk engine, ExecutionGateway,
20 departments, database schema, tests, CI, the /titan Actions runner and open PRs) is unchanged;
only the run layer gained a cloud mode. A new repo would split history and CI for no gain.

## What changed
| Layer | Local (Windows) | Cloud |
|---|---|---|
| Start | `scripts\start.ps1` → `python -m titan` on 127.0.0.1:8766 | `Dockerfile` → `python -m titan --cloud` on 0.0.0.0:$PORT |
| Secrets | Windows Credential Manager (keyring) | env vars `TITAN_SECRET_<NAME>` (read-only, from the host's secret settings) |
| Owner token | created on first start, printed once | `TITAN_SECRET_OWNER_TOKEN` (≥32 chars), never printed |
| Host guard | loopback + `TITAN_ALLOWED_HOSTS` | `TITAN_ALLOWED_HOSTS` **required**, no wildcards; HSTS on |
| Trading | PAPER | PAPER — `TITAN_LIVE_TRADING` set to anything truthy makes startup refuse |

Unchanged caps: 5,000 SAR planning capital, US options ≤ 100 SAR (long, limit), leverage 1x,
`LIVE_TRADING_DEFAULT=False`, no withdrawal/transfer code path, kill switch owner-only.

## Owner login (web)
- `/api/login` takes the owner token once and sets an **HttpOnly, SameSite=Strict** session cookie
  (`Secure` in cloud mode, 12 h). The token is never stored in the browser.
- Cookie-authenticated writes (`/api/kill`, `/api/cycle`, `/api/research/run`, logout) also need the
  `X-Titan-CSRF` header; cross-site pages cannot send it, and foreign `Origin`s are refused.
- 10 failed attempts per IP → 5-minute lockout (real client IP via proxy headers in cloud mode).
- Releasing the kill switch needs the owner token re-entered, even with a valid session.
- No endpoint enables live trading, changes risk caps or moves funds (asserted in tests).

## Storage: why SQLite, not PostgreSQL/Redis (yet)
The core store (`titan/store/db.py`) and its queries use SQLite features (`BEGIN IMMEDIATE`,
`rowid`, boolean sums). A PostgreSQL port means rewriting the store and migrating trade history,
which CLAUDE.md treats as owner-reviewed work, so it is a separate task. Redis has no job here yet:
the cycle runs in-process. `docker-compose.yml` keeps the SQLite file on a named volume, so data
persists across restarts on any Docker host.

## One-command deploy on any Docker host (VPS)
```
cp .env.example .env          # fill TITAN_ALLOWED_HOSTS, TITAN_DOMAIN, TITAN_SECRET_OWNER_TOKEN
docker compose --profile https up -d --build   # app + Caddy (automatic Let's Encrypt HTTPS)
```
Point the domain's DNS A record at the server first. Without `--profile https` the app listens on
127.0.0.1:8766 only, for use behind your own HTTPS proxy.

## Run the container locally
```
docker build -t titan .
docker run -p 8766:8766 -e TITAN_ALLOWED_HOSTS=localhost \
  -e TITAN_SECRET_OWNER_TOKEN=<32+ random chars> -v titan-data:/data titan
```

## Free hosting (owner action — needs the owner's account)
`render.yaml` is a Render Blueprint on the **free** plan. Limits the owner must accept first:
- the service sleeps after ~15 min without traffic, so the 60-s company cycle pauses while asleep;
- the free disk is not persistent: the SQLite paper ledger and history reset on each deploy/restart.
  A persistent disk (or managed Postgres via the existing `pg` extra) is a **paid** add-on and
  needs the owner's approval before it is enabled.

Steps: Render → New → Blueprint → this repo/branch → set `TITAN_ALLOWED_HOSTS` and
`TITAN_SECRET_OWNER_TOKEN` in the dashboard → deploy. Optional keys use the same pattern,
e.g. `TITAN_SECRET_BINANCE_TESTNET_KEY`, `TITAN_SECRET_TELEGRAM_BOT_TOKEN`.

## Brokers
See `backend/titan/adapters/registry.py`. Abyan Trading (أبيان تداول) is a paper-only adapter
(`adapters/abyan.py`): Abyan has no public server API — its client channel is an MCP connector
whose orders must be confirmed in the Abyan app — so live routing is not implemented. It is
registered behind ExecutionGateway as account `abyan-paper`; until the owner assigns it an
allocation inside the 5,000 SAR cap, the risk engine rejects its orders (`UNKNOWN_ACCOUNT`).
