# TITAN Forecast Lab

Independent **research-only** module inside TITAN AI. No order placement, cancellation, withdrawals, or broker execution integration. Data may be delayed. Forecast scores are **uncalibrated heuristic outputs**, not validated predictive probabilities or investment recommendations. `verified` remains false until independent out-of-sample evaluation is implemented. ETF identifiers are user-supplied candidates, not exchange-verified listings.

## Windows PowerShell

```powershell
cd titan-forecast-lab/backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8767
```

Visit http://127.0.0.1:8767/docs and http://127.0.0.1:8767/health. Only daily candles are supported. Saudi market data needs an injected authorized provider. US equities, ETFs and gold symbols use yfinance as a best-effort fallback. Options, futures and crypto require a separate authorized OHLCV provider. No live market-open assertion is made.
