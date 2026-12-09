"""Compare several long-only strategy families on BTCUSDT history, fixed
parameters chosen in advance (no optimisation), in-sample vs out-of-sample.

Uses the 1h bars cached by backtest_btc.py (run that first) and resamples them
to 4h and 1d, so no extra downloads. Read-only; sends nothing to any exchange.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\research_strategies.py [--days 730]
"""
from __future__ import annotations

import argparse
import sys
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from backtest_btc import load_or_fetch  # noqa: E402
from titan.adapters.base import Bar  # noqa: E402
from titan.research.backtest import CostModel, run_backtest  # noqa: E402
from titan.research.strategy import (  # noqa: E402
    DonchianBreakout, EmaCrossAtr, Rsi2MeanReversion, TrendFilteredEma,
)


def resample(bars: list[Bar], hours: int) -> list[Bar]:
    out, group = [], []
    for b in bars:
        if group and (b.ts - group[0].ts) >= timedelta(hours=hours):
            out.append(Bar(group[0].ts, group[0].open, max(x.high for x in group), min(x.low for x in group),
                           group[-1].close, sum((x.volume for x in group), Decimal(0)), group[0].source))
            group = []
        if not group and (b.ts.hour % hours if hours < 24 else b.ts.hour) != 0:
            continue  # align groups to UTC boundaries
        group.append(b)
    if group and (group[-1].ts - group[0].ts) >= timedelta(hours=hours - 1):
        out.append(Bar(group[0].ts, group[0].open, max(x.high for x in group), min(x.low for x in group),
                       group[-1].close, sum((x.volume for x in group), Decimal(0)), group[0].source))
    return out


CANDIDATES = {
    "1h": [EmaCrossAtr(), TrendFilteredEma(), DonchianBreakout(), Rsi2MeanReversion()],
    "4h": [EmaCrossAtr(), TrendFilteredEma(), DonchianBreakout(), DonchianBreakout(entry_n=55, exit_n=20),
           Rsi2MeanReversion()],
    "1d": [EmaCrossAtr(fast=10, slow=30), DonchianBreakout(), Rsi2MeanReversion(trend_n=100)],
}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=730)
    args = ap.parse_args()
    h1 = load_or_fetch("binance", "1h", args.days)
    series = {"1h": h1, "4h": resample(h1, 4), "1d": resample(h1, 24)}
    costs = CostModel()
    print(f"data: {len(h1)} 1h bars {h1[0].ts:%Y-%m-%d}..{h1[-1].ts:%Y-%m-%d}; 4h {len(series['4h'])}; 1d {len(series['1d'])}")
    print("sizing: 1% risk/trade, max 20% of capital; fee 10 bps + slippage 5 bps per side; next-open fills")
    print(f"{'tf':3} {'strategy':55} {'IS ret':>8} {'IS PF':>6} {'OOS ret':>8} {'OOS PF':>6} {'OOS DD':>7} {'OOS n':>5}  verdict")
    for tf, strats in CANDIDATES.items():
        bars = series[tf]
        cut = int(len(bars) * 0.7)
        for s in strats:
            r_is = run_backtest(bars[:cut], s, Decimal("1000"), max_position_pct=Decimal("0.2"), costs=costs)
            r_os = run_backtest(bars[max(0, cut - s.warmup):], s, Decimal("1000"), max_position_pct=Decimal("0.2"),
                                costs=costs)
            pf = lambda r: "n/a" if r.profit_factor is None else f"{r.profit_factor:.2f}"  # noqa: E731
            ok = (r_is.profit_factor or 0) > 1 and (r_os.profit_factor or 0) > 1 and len(r_os.trades) >= 10
            print(f"{tf:3} {s.version:55} {r_is.total_return:>+8.2%} {pf(r_is):>6} {r_os.total_return:>+8.2%} "
                  f"{pf(r_os):>6} {r_os.max_drawdown:>7.2%} {len(r_os.trades):>5}  {'candidate' if ok else 'reject'}")
    print("'candidate' = profit factor > 1 both in- and out-of-sample with >= 10 OOS trades. "
          "Still needs testnet forward-testing before any real use. Past results do not predict future returns.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
