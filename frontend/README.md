# TITAN AI dashboard (Next.js)

Read-only dashboard: markets, candlestick charts with indicators, portfolio and
risk limits, backtest results. Arabic (RTL, default) and English.

- **Paper only.** A banner on every page shows PAPER mode and Live trading OFF,
  read from the backend's `/api/status`.
- **No order buttons.** The backend API it talks to has GET routes only.
- **Demo data is labelled.** If you pick "Demo" as the data source, every chart
  carries a "synthetic demo data — not market prices" watermark. When Binance
  can't be reached, the page shows an error; it never switches to demo silently.
- Charts: TradingView Lightweight Charts v5 (Apache-2.0).

## Run on Windows 10 (PowerShell)

Needs Node.js 20.9+ (LTS 22 recommended) and the backend.

Terminal 1, backend:

```powershell
cd backend
.\.venv\Scripts\Activate.ps1
pip install -e ".[api]"
uvicorn titan.api.app:app --host 127.0.0.1 --port 8000
```

Terminal 2, dashboard:

```powershell
cd frontend
npm ci
npm run build
npm start
```

Open http://127.0.0.1:3000. For development with hot reload use `npm run dev`.

The dashboard proxies `/api/*` to `http://127.0.0.1:8000`. Set `TITAN_API_URL`
to change it. Both servers bind to 127.0.0.1 only. Authentication (ADR-001,
phase 7) is not built yet, so do not expose either port to the network.

## Data sources today

| Market | Source | Live data |
|---|---|---|
| Crypto spot (BTC, ETH, SOL, BNB) | Binance public market data, no key | yes, if Binance is reachable from your network |
| Saudi equities | SAHMK (key needed, not wired to the dashboard yet) | demo only |
| US equities / options | IBKR (not connected) | demo only |
| FX | not chosen | — |
