"""Deterministic synthetic OHLCV for offline UI work.

Every response built from this module is flagged `demo: true` and the
dashboard watermarks it. It is NOT market data and must never feed the
risk engine, a paper account or a backtest that is reported as research.
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

INTERVAL_SECONDS = {"1m": 60, "5m": 300, "15m": 900, "1h": 3600, "4h": 14400, "1d": 86400, "1w": 604800}
_START_PRICE = {"BTCUSDT": 60000.0, "ETHUSDT": 3000.0, "SOLUSDT": 150.0, "BNBUSDT": 600.0,
                "2222": 27.0, "1120": 90.0, "AAPL": 200.0, "SPY": 550.0}


def demo_bars(symbol: str, interval: str, limit: int, now: datetime | None = None) -> pd.DataFrame:
    step = INTERVAL_SECONDS[interval]
    now = now or datetime.now(timezone.utc)
    end = datetime.fromtimestamp((int(now.timestamp()) // step) * step, tz=timezone.utc)
    idx = pd.DatetimeIndex([end - timedelta(seconds=step * i) for i in range(limit, 0, -1)])
    seed = int.from_bytes(hashlib.sha256(f"{symbol}:{interval}".encode()).digest()[:4], "big")
    rng = np.random.default_rng(seed)
    vol = 0.02 * np.sqrt(step / 86400)
    rets = rng.normal(0.0002, vol, limit)
    close = _START_PRICE.get(symbol, 100.0) * np.exp(np.cumsum(rets))
    open_ = np.concatenate([[close[0] / (1 + rets[0])], close[:-1]])
    spread = np.abs(rng.normal(0, vol / 2, limit)) * close
    high = np.maximum(open_, close) + spread
    low = np.minimum(open_, close) - spread
    volume = rng.lognormal(10, 0.5, limit)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close, "volume": volume}, index=idx)
