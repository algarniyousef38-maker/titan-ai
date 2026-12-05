# Phase 3 — Dependency and security audit (2026-12-05)

## Dependencies

Pinned in `backend/requirements.txt`. `pip-audit -r requirements.txt`
(PyPI advisory DB, 2026-12-05): **No known vulnerabilities found**.

| Package | Version | Licence | Purpose |
|---|---|---|---|
| tzdata | 2026.6 | Apache-2.0 | IANA zones on Windows |
| keyring | 25.7.0 | MIT | Windows Credential Manager |
| numpy / pandas / scipy | 2.5.5 / 3.1.2 / 1.18.1 | BSD-3 | analytics |
| statsmodels | 0.15.0 | BSD-3 | GARCH-adjacent, regressions, cointegration |
| scikit-learn | 1.9.1 | BSD-3 | ML |
| fastapi / uvicorn / pydantic | 0.165.2 / 0.55.0 / 2.14.4 | MIT / BSD-3 / MIT | API (Phase 7) |
| psycopg[binary] | 3.3.9 | LGPL-3.0 | PostgreSQL driver (dynamic linking; fine for private use) |
| redis | 8.2.0 | MIT | cache client |
| pytest | 9.2.0 | MIT | tests |

No third-party trading SDKs are used. Broker/data access goes through small
in-repo clients against official REST docs, so every request is auditable.
PyTorch is deferred until a model needs it (large dependency surface).

## "Skills" review

The Claude skills available in this workspace (e.g. position-sizing, backtest
guidance, indicator definitions) are reference material only. None is
executed by the trading system, and none has access to keys or brokers.

## Code-level controls added

- `RedactingFilter` logging filter: scrubs registered secret values and
  `signature=`, `apiKey=`, `X-API-Key`, `X-MBX-APIKEY`, `Authorization` patterns.
- `HttpError` messages carry the path only, never the query string.
- Binance key gate (`verify_key`) refuses withdraw, transfer, margin, unconfigured futures, no IP restriction.

## Outstanding (scheduled)

See ADR-001: HMAC approval token in `place_order`, import-linter boundary,
dedicated Windows account, dashboard auth spec, Node `npm audit` in Phase 7.
