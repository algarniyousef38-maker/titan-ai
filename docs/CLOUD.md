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
- 10 failed attempts per client IP, and 100 across all clients, → 5-minute lockout.
- The client IP is the socket peer. `X-Forwarded-For` is honoured **only** from proxies listed in
  `TITAN_TRUSTED_PROXIES` (IPs/CIDRs; `*` and catch-all networks are refused at startup), so a client
  cannot rotate a forged header to dodge the lockout. docker-compose pins Caddy to 172.30.0.10 and
  trusts only that address. On Render it is left unset: every request then comes from Render's proxy,
  so the per-IP limit acts as one shared limit (safe, but an attacker can lock the owner out for 5 min).
- Releasing the kill switch needs the owner token re-entered, even with a valid session.
- No endpoint enables live trading, changes risk caps or moves funds (asserted in tests).

## Storage: PostgreSQL + Redis (cloud), SQLite (local)
- `DATABASE_URL` set → `titan.store.pg.PgStore`: paper trades, orders, audit/decision log, equity curve,
  research ledgers and the **kill switch** are stored in PostgreSQL and survive restarts and redeploys.
  The same SQL runs on both engines; append-only tables keep their UPDATE/DELETE-refusing triggers.
- `REDIS_URL` set → owner login sessions (hashed ids) and the failed-login lockout live in Redis, shared by
  instances and kept across app restarts. If Redis is down, login **fails closed** (503).
- Neither set → SQLite under `--data` (the local Windows app, unchanged).
- **Kill switch, fail-closed:** engaged in memory first, then persisted; re-read from the database right
  before every new entry (so a stop pressed on another instance is honoured); an unreadable database
  counts as ENGAGED. Release (owner token re-entered) writes "off" to the database first; if that write
  fails, the switch stays on. `/api/health` reports `ok:false` while the database is unreachable.
- **Moving local history to the cloud (copy only):**
  `python -m titan.store.migrate --sqlite backend/data/titan.db --to "$DATABASE_URL"`, run once before the
  first cloud start. The SQLite file is opened read-only; the command refuses a target that already has
  orders/decisions.
- Verified 2026-12-10: whole pytest suite on PostgreSQL 16 + Redis 7 (CI job `pytest-postgres`), and a
  `docker compose up` where a kill switch, an owner session and the audit trail survived restarting every
  container.

## Fresh Ubuntu/Debian VPS: one line
```
curl -fsSL https://raw.githubusercontent.com/algarniyousef38-maker/titan-ai/main/scripts/install-vps.sh | sudo bash -s -- your-domain.com
```
Installs Docker (official get.docker.com script) and git if missing, opens 80/443 when ufw is active,
clones/updates `/opt/titan-ai`, warns if the domain's DNS does not point at the server, then runs
`scripts/deploy.sh` (prints the owner token once). Re-run the same line to update (fast-forward only).

## Windows (local, Docker Desktop): one click
Double-click `scripts\start-titan.cmd` (or run `scripts\start-titan.ps1`). It installs Git/Docker Desktop
with winget if missing (Docker Desktop then needs one Windows restart), clones/updates
`%USERPROFILE%\titan-platform` (never the native `C:\Users\USER\titan-ai` install), writes `.env` with
random secrets readable only by your account, starts app + PostgreSQL + Redis on
`http://localhost:8780/` (8765/8766 untouched), copies the owner token to the clipboard and opens the browser.

## One-command deploy on any Docker host (VPS)
Easiest: `./scripts/deploy.sh your-domain.com` — writes `.env` (mode 600) with random PostgreSQL/Redis
passwords and an owner token (printed once), then runs the command below and waits for `/api/health`.
Re-running keeps `.env` and all data. Manual equivalent:
```
cp .env.example .env          # fill TITAN_ALLOWED_HOSTS, TITAN_DOMAIN, TITAN_SECRET_OWNER_TOKEN,
                              #      POSTGRES_PASSWORD, REDIS_PASSWORD
docker compose --profile https up -d --build   # app + PostgreSQL + Redis + Caddy (automatic HTTPS)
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
`render.yaml` is a Render Blueprint: web service + PostgreSQL (`titan-db`) + Key Value (`titan-sessions`),
all on **free** plans, wired through `DATABASE_URL` / `REDIS_URL` automatically. Limits to accept first:
- the free web service sleeps after ~15 min without traffic, so the 60-s company cycle pauses while asleep;
- the free Key Value has no persistence (a restart only logs the owner out; trading state is in PostgreSQL);
- check Render's current terms for the free database (size, expiry) — upgrading any of them is **paid**
  and needs the owner's approval.

Steps: Render → New → Blueprint → this repo/branch → set `TITAN_ALLOWED_HOSTS` and
`TITAN_SECRET_OWNER_TOKEN` in the dashboard → deploy. Optional keys use the same pattern,
e.g. `TITAN_SECRET_BINANCE_TESTNET_KEY`, `TITAN_SECRET_TELEGRAM_BOT_TOKEN`.

## Brokers
See `backend/titan/adapters/registry.py`. Abyan Trading (أبيان تداول) is a paper-only adapter
(`adapters/abyan.py`): Abyan has no public server API — its client channel is an MCP connector
whose orders must be confirmed in the Abyan app — so live routing is not implemented. It is
registered behind ExecutionGateway as account `abyan-paper`; until the owner assigns it an
allocation inside the 5,000 SAR cap, the risk engine rejects its orders (`UNKNOWN_ACCOUNT`).

## Unit reports with live numbers (free data)

Seven report units (Abyan integration, US markets, quant/statistics, Saudi desk, Saudi market data,
US desk, data quality) are produced from daily bars fetched on request:

- Source priority per market: Abyan (`ABYAN_*` keys, US only, once an Abyan data client exists) →
  paid key (`TITAN_SECRET_ALPHA_VANTAGE_KEY` for US; SAHMK for Saudi once its client exists) →
  free `yfinance` (Yahoo, no key). A configured source that cannot serve data is shown with its reason.
- The free source is unofficial and delayed (Tadawul usually ~15 min). Its prices are for reports and
  monitoring only and never reach the risk engine or the order path. A symbol that fails is listed as
  غير متاح; nothing is estimated.
- Dashboard: tab "تقارير الأقسام". API: `GET /api/reports`, `GET /api/reports/{unit}?fresh=true` (owner auth).
- CLI: `cd backend && python -m titan.company.reports --all` (or `--json`).
- Live check on GitHub runners: workflow `live-reports` (runs on PRs touching the market code, or manually).
