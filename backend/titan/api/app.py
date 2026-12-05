"""Read-only dashboard API.

Scope: GET endpoints only. Nothing here can place, modify or cancel an
order, change a risk setting, release the kill switch or enable live
trading; the execution gateway and adapters with account access are not
imported. Binds to 127.0.0.1 and allows CORS only from the local dashboard.

Run (Windows PowerShell, from backend/):
    pip install -e ".[api]"
    uvicorn titan.api.app:app --host 127.0.0.1 --port 8000
"""
from __future__ import annotations

import math
import os
from dataclasses import fields
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal

import pandas as pd
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from titan import config as caps
from titan.api.demo_data import INTERVAL_SECONDS, demo_bars
from titan.config import AccountRiskConfig
from titan.domain.models import Instrument, Market
from titan.research import indicators as ind
from titan.research.backtest import CostModel, run_backtest

ALLOWED_ORIGINS = [o.strip() for o in os.environ.get(
    "TITAN_DASHBOARD_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",") if o.strip()]

app = FastAPI(title="TITAN AI dashboard API (read-only)", version="0.1.0",
              docs_url="/api/docs", openapi_url="/api/openapi.json")
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["GET"],
                   allow_headers=[], allow_credentials=False)

# Watchlist. `live_data` says whether a no-key public data source exists in
# the backend today; the rest can only be viewed with demo data until their
# connectors are verified on the owner's PC.
WATCHLIST = [
    {"symbol": "BTCUSDT", "market": Market.CRYPTO_SPOT, "currency": "USDT", "name_en": "Bitcoin", "name_ar": "بيتكوين", "live_data": True},
    {"symbol": "ETHUSDT", "market": Market.CRYPTO_SPOT, "currency": "USDT", "name_en": "Ethereum", "name_ar": "إيثريوم", "live_data": True},
    {"symbol": "SOLUSDT", "market": Market.CRYPTO_SPOT, "currency": "USDT", "name_en": "Solana", "name_ar": "سولانا", "live_data": True},
    {"symbol": "BNBUSDT", "market": Market.CRYPTO_SPOT, "currency": "USDT", "name_en": "BNB", "name_ar": "بي إن بي", "live_data": True},
    {"symbol": "2222", "market": Market.SAUDI_EQUITY, "currency": "SAR", "name_en": "Saudi Aramco", "name_ar": "أرامكو السعودية", "live_data": False},
    {"symbol": "1120", "market": Market.SAUDI_EQUITY, "currency": "SAR", "name_en": "Al Rajhi Bank", "name_ar": "مصرف الراجحي", "live_data": False},
    {"symbol": "AAPL", "market": Market.US_EQUITY, "currency": "USD", "name_en": "Apple", "name_ar": "أبل", "live_data": False},
    {"symbol": "SPY", "market": Market.US_EQUITY, "currency": "USD", "name_en": "S&P 500 ETF", "name_ar": "صندوق إس آند بي 500", "live_data": False},
]
_BY_SYMBOL = {w["symbol"]: w for w in WATCHLIST}

MARKET_INFO = {
    Market.SAUDI_EQUITY: {"source": "SAHMK (last price, key required)", "connected": False},
    Market.US_EQUITY: {"source": "IBKR (not connected)", "connected": False},
    Market.US_OPTIONS: {"source": "IBKR (not connected)", "connected": False},
    Market.CRYPTO_SPOT: {"source": "Binance public market data", "connected": True},
    Market.CRYPTO_USDM_FUTURES: {"source": "Binance public market data", "connected": True},
    Market.FX: {"source": "not chosen", "connected": False},
}

Source = Literal["binance", "demo"]


def _num(x) -> float | None:
    if x is None:
        return None
    f = float(x)
    return None if math.isnan(f) or math.isinf(f) else f


def _series(s: pd.Series) -> list[dict]:
    return [{"time": int(ts.timestamp()), "value": v} for ts, v in zip(s.index, map(_num, s)) if v is not None]


def _fetch_binance(symbol: str, interval: str, limit: int) -> pd.DataFrame:
    from titan.adapters.binance_market import BinancePublicData
    from titan.net.http import UrllibClient

    adapter = BinancePublicData(UrllibClient(timeout_s=8, retries=1))
    end = datetime.now(timezone.utc)
    start = end - timedelta(seconds=INTERVAL_SECONDS[interval] * (limit + 1))
    bars = adapter.get_bars(Instrument(symbol, Market.CRYPTO_SPOT, "USDT"), interval, start, end)
    if not bars:
        raise HTTPException(502, "Binance returned no bars")
    df = pd.DataFrame([{"ts": b.ts, "open": float(b.open), "high": float(b.high), "low": float(b.low),
                        "close": float(b.close), "volume": float(b.volume)} for b in bars]).set_index("ts")
    return df.iloc[-limit:]


def load_bars(symbol: str, interval: str, limit: int, source: Source) -> pd.DataFrame:
    if symbol not in _BY_SYMBOL:
        raise HTTPException(404, f"unknown symbol {symbol}")
    if interval not in INTERVAL_SECONDS:
        raise HTTPException(400, f"unsupported interval {interval}")
    if source == "demo":
        return demo_bars(symbol, interval, limit)
    if not _BY_SYMBOL[symbol]["live_data"]:
        raise HTTPException(409, f"no live data source connected for {symbol}; use source=demo")
    try:
        return _fetch_binance(symbol, interval, limit)
    except HTTPException:
        raise
    except Exception as e:  # network/jurisdiction errors: say so, never fall back silently
        raise HTTPException(502, f"Binance unreachable: {type(e).__name__}") from None


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "read_only": True}


@app.get("/api/status")
def status() -> dict:
    return {
        "environment": "paper",
        "live_trading_enabled": caps.LIVE_TRADING_DEFAULT,
        "kill_switch": {"engaged": False, "note": "risk process not running; state shown is the safe default"},
        "hard_caps": {
            "planning_capital_sar": float(caps.PLANNING_CAPITAL_SAR),
            "ibkr_options_max_sar": float(caps.IBKR_OPTIONS_MAX_SAR),
            "withdrawals_allowed": caps.WITHDRAWALS_ALLOWED,
            "auto_transfers_allowed": caps.AUTO_TRANSFERS_ALLOWED,
            "max_futures_leverage": float(caps.MAX_FUTURES_LEVERAGE),
        },
        "server_time": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/markets")
def markets() -> dict:
    return {
        "markets": [{"id": m.value, **MARKET_INFO[m], "live_trading": False} for m in Market],
        "watchlist": [{**{k: v for k, v in w.items() if k != "market"}, "market": w["market"].value} for w in WATCHLIST],
    }


@app.get("/api/bars")
def bars(symbol: str = Query(..., max_length=20), interval: str = "1d",
         limit: int = Query(300, ge=50, le=1000), source: Source = "binance") -> dict:
    df = load_bars(symbol, interval, limit, source)
    close = df["close"]
    bb = ind.bollinger(close, 20, 2.0)
    m = ind.macd(close)
    return {
        "symbol": symbol, "interval": interval, "source": source, "demo": source == "demo",
        "bars": [{"time": int(ts.timestamp()), "open": _num(r.open), "high": _num(r.high), "low": _num(r.low),
                  "close": _num(r.close), "volume": _num(r.volume)} for ts, r in df.iterrows()],
        "indicators": {
            "sma20": _series(ind.sma(close, 20)), "ema50": _series(ind.ema(close, 50)),
            "bb_upper": _series(bb["upper"]), "bb_mid": _series(bb["mid"]), "bb_lower": _series(bb["lower"]),
            "rsi14": _series(ind.rsi(close, 14)),
            "macd": _series(m["macd"]), "macd_signal": _series(m["signal"]), "macd_hist": _series(m["hist"]),
        },
    }


def _defaults() -> dict:
    out = {}
    for f in fields(AccountRiskConfig):
        if f.name in ("account_id", "broker", "markets", "allocation_sar"):
            continue
        v = f.default
        out[f.name] = float(v) if isinstance(v, Decimal) else v
    return out


@app.get("/api/portfolio")
def portfolio() -> dict:
    return {
        "environment": "paper",
        "connected_accounts": [],
        "positions": [],
        "equity_sar": None,
        "allocation": {"planning_capital_sar": float(caps.PLANNING_CAPITAL_SAR),
                       "allocated_sar": 0.0, "split_decided": False,
                       "options_bucket_max_sar": float(caps.IBKR_OPTIONS_MAX_SAR)},
        "risk_limits": {"default_per_account": _defaults(),
                        "ceilings": {k: float(v) for k, v in caps.CEILINGS.items()},
                        "max_age_s": dict(caps.MAX_AGE_S)},
        "note": "No broker or paper account is connected yet; no balances or positions exist.",
    }


Strategy = Literal["sma_cross", "rsi_reversion", "buy_hold"]


@app.get("/api/backtest")
def backtest(symbol: str = Query(..., max_length=20), interval: str = "1d",
             limit: int = Query(500, ge=100, le=1000), source: Source = "binance",
             strategy: Strategy = "sma_cross", fast: int = Query(20, ge=2, le=200),
             slow: int = Query(50, ge=3, le=400), fee_bps: float = Query(10.0, ge=0, le=100),
             capital_sar: float = Query(1000.0, gt=0, le=float(caps.PLANNING_CAPITAL_SAR))) -> dict:
    if strategy == "sma_cross" and fast >= slow:
        raise HTTPException(400, "fast must be < slow")
    df = load_bars(symbol, interval, limit, source)

    def signal(b: pd.DataFrame) -> pd.Series:
        c = b["close"]
        if strategy == "sma_cross":
            return (ind.sma(c, fast) > ind.sma(c, slow)).astype(float)
        if strategy == "rsi_reversion":
            r = ind.rsi(c, 14)
            pos, out = 0.0, []
            for v in r:
                if v == v and v < 30:
                    pos = 1.0
                elif v == v and v > 55:
                    pos = 0.0
                out.append(pos)
            return pd.Series(out, index=b.index)
        return pd.Series(1.0, index=b.index)

    step = INTERVAL_SECONDS[interval]
    if _BY_SYMBOL[symbol]["market"] in (Market.CRYPTO_SPOT, Market.CRYPTO_USDM_FUTURES):
        ppy = int(round(365 * 86400 / step))  # crypto trades 24/7
    else:
        ppy = {"1d": 252, "1w": 52}.get(interval, 252 * max(1, 23400 // step))  # ~6.5h equity session
    res = run_backtest(df, signal, initial_capital=capital_sar, costs=CostModel(fee_bps=fee_bps), periods_per_year=ppy)
    bh = capital_sar * df["close"] / df["close"].iloc[0]
    return {
        "symbol": symbol, "interval": interval, "source": source, "demo": source == "demo",
        "strategy": {"name": strategy, "fast": fast, "slow": slow},
        "equity": _series(res.equity), "benchmark": _series(bh),
        "metrics": {k: _num(v) for k, v in res.metrics.items()},
        "benchmark_metrics": {k: _num(v) for k, v in res.benchmark_metrics.items()},
        "cost_model": {k: _num(v) for k, v in res.cost_model.items()},
        "trades": [{"time": int(pd.Timestamp(t.ts).timestamp()), "from": _num(t["from"]), "to": _num(t.to),
                    "price": _num(t.exec_open)} for _, t in res.trades.iterrows()],
        "notes": res.notes + ["research output only, not evidence of a validated strategy",
                              "single in-sample run: no walk-forward, no multiple-testing correction"],
    }
