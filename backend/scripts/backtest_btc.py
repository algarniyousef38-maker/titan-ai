"""Backtest the EMA-cross + ATR-stop strategy on BTCUSDT history.

Data: Binance public klines (no keys, read-only market data). By default the
real exchange's public history (testnet history is short and synthetic);
--source testnet uses the testnet instead. Bars are cached in backend/data/.

Reports in-sample (first 70%) and out-of-sample (last 30%) separately, plus a
few nearby parameter sets, so one lucky setting is easy to spot.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\backtest_btc.py [--days 730] [--interval 1h]
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from titan.adapters.base import Bar  # noqa: E402
from titan.adapters.binance import BinanceAdapter  # noqa: E402
from titan.domain.models import Environment, Instrument, Market  # noqa: E402
from titan.research.backtest import CostModel, run_backtest  # noqa: E402
from titan.research.strategy import EmaCrossAtr  # noqa: E402

BTC = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
STEP = {"15m": timedelta(minutes=15), "1h": timedelta(hours=1), "4h": timedelta(hours=4), "1d": timedelta(days=1)}


def fetch(bn: BinanceAdapter, interval: str, start: datetime, end: datetime) -> list[Bar]:
    out: list[Bar] = []
    t = start
    while t < end:
        chunk = bn.get_bars(BTC, interval, t, end)
        if not chunk:
            break
        out.extend(b for b in chunk if not out or b.ts > out[-1].ts)
        t = chunk[-1].ts + STEP[interval]
    return [b for b in out if b.ts + STEP[interval] <= end]  # closed bars only


def load_or_fetch(source: str, interval: str, days: int) -> list[Bar]:
    cache = BACKEND / "data" / f"btcusdt_{source}_{interval}_{days}d.csv"
    if cache.exists() and datetime.now(timezone.utc).timestamp() - cache.stat().st_mtime < 6 * 3600:
        with cache.open() as f:
            return [Bar(datetime.fromisoformat(r[0]), *(Decimal(x) for x in r[1:6]), r[6]) for r in csv.reader(f)]
    env = Environment.LIVE if source == "binance" else Environment.PAPER
    bn = BinanceAdapter(env)  # no keys: only public market-data endpoints are called
    end = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0)
    bars = fetch(bn, interval, end - timedelta(days=days), end)
    cache.parent.mkdir(exist_ok=True)
    with cache.open("w", newline="") as f:
        w = csv.writer(f)
        for b in bars:
            w.writerow([b.ts.isoformat(), b.open, b.high, b.low, b.close, b.volume, b.source])
    return bars


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--source", choices=["binance", "testnet"], default="binance")
    ap.add_argument("--interval", choices=sorted(STEP), default="1h")
    ap.add_argument("--days", type=int, default=730)
    ap.add_argument("--risk", type=Decimal, default=Decimal("0.01"), help="risk per trade, fraction of equity")
    args = ap.parse_args()
    bars = load_or_fetch(args.source, args.interval, args.days)
    if len(bars) < 300:
        print(f"ERROR: only {len(bars)} bars")
        return 1
    print(f"data: {len(bars)} closed {args.interval} bars from {args.source}, "
          f"{bars[0].ts:%Y-%m-%d} .. {bars[-1].ts:%Y-%m-%d}")
    cut = int(len(bars) * 0.7)
    costs = CostModel()
    base = EmaCrossAtr()
    variants = [base, EmaCrossAtr(fast=10, slow=30), EmaCrossAtr(fast=30, slow=80),
                EmaCrossAtr(atr_mult=Decimal("3")), EmaCrossAtr(atr_mult=Decimal("1.5"))]
    for s in variants:
        tag = "BASE" if s is base else "alt "
        for label, part in (("in-sample ", bars[:cut]), ("out-sample", bars[cut - s.warmup:])):
            # Same sizing as the testnet bot: 1% risk per trade, at most 20% of capital in the position.
            r = run_backtest(part, s, Decimal("1000"), risk_per_trade_pct=args.risk,
                             max_position_pct=Decimal("0.20"), costs=costs)
            print(f"{tag} {label} {r.summary()}")
    print("Sizing as the bot: 1% risk per trade, max 20% of capital in BTC, so returns are muted vs buy&hold.")
    print("Notes: long-only spot, fills at next bar open, fee+slippage both sides, stops gap-aware. "
          "Past results do not predict future returns.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
