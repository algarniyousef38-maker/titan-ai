"""Watchable demo: a few small trades on YOUR Binance Spot TESTNET account
(play money), one step at a time, every order through the risk engine.

Each round: read the price, buy ~15 USDT of BTC at market (with a protective
stop 3% below), hold for --hold seconds while showing the live P&L, then sell.
At the end it prints your balance before/after and the last fills exactly as
Binance's /api/v3/myTrades reports them for your account.

This is a demonstration of the plumbing, not a strategy: entries are not signals.

Run from backend/:  .venv\\Scripts\\python.exe scripts\\testnet_live_demo.py [--rounds 3] [--hold 20]
"""
from __future__ import annotations

import argparse
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from titan.adapters.base import OrderStatus  # noqa: E402
from titan.adapters.binance import BASE_URLS, BinanceAdapter  # noqa: E402
from titan.domain.models import Environment, Intent, Market, OrderRequest, OrderType, Side  # noqa: E402
from titan.execution.runner import RunnerConfig, StrategyRunner  # noqa: E402
from titan.research.strategy import EmaCrossAtr  # noqa: E402
from titan.security.keys import load_testnet_keys  # noqa: E402

LOG = BACKEND / "data" / "demo_log.txt"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _down(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(ROUND_DOWN) * step


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--rounds", type=int, default=3, choices=range(1, 6))
    ap.add_argument("--hold", type=int, default=20, help="seconds to hold each position (5-120)")
    ap.add_argument("--usdt", type=Decimal, default=Decimal("15"), help="size per trade in USDT (10-50)")
    args = ap.parse_args()
    hold = max(5, min(120, args.hold))
    usdt = max(Decimal("10"), min(Decimal("50"), args.usdt))
    LOG.parent.mkdir(parents=True, exist_ok=True)

    def say(line: str = "") -> None:
        stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        text = f"[{stamp}] {line}" if line else ""
        print(text, flush=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(text + "\n")

    key, secret, where = load_testnet_keys(BACKEND)
    bn = BinanceAdapter(Environment.PAPER, key, secret)
    if bn.base_url != BASE_URLS[Environment.PAPER] or bn.base_url != "https://testnet.binance.vision":
        print("refusing: not the testnet")
        return 1
    bn.connect({Market.CRYPTO_SPOT})
    runner = StrategyRunner(bn, EmaCrossAtr(), BACKEND / "data" / "demo_state.json", RunnerConfig(), log=lambda s: None)
    inst = runner.cfg.instrument
    f = bn.symbol_filters(inst.symbol)

    say("=" * 70)
    say(f"TITAN live demo on Binance SPOT TESTNET ({bn.base_url}) - play money")
    say(f"keys from {where}")
    before = bn.account_snapshot("demo", track={inst.symbol})
    say(f"balance before: {before.cash:.2f} USDT, {sum(p.quantity for p in before.positions)} BTC")
    say("=" * 70)

    from titan.execution.gateway import ExecutionGateway
    from titan.adapters.notify import MemoryNotifier
    total = Decimal(0)
    last_buy = None
    for i in range(1, args.rounds + 1):
        say()
        say(f"--- round {i}/{args.rounds} ---")
        if last_buy is not None and time.time() - last_buy < 62:
            say("waiting for the risk engine's 60-second duplicate-order window to pass...")
            while time.time() - last_buy < 62:
                time.sleep(2)
        now = _now()
        q = bn.get_quote(inst)
        say(f"price: bid {q.bid} / ask {q.ask}")
        engine = runner._engine(now, q.bid)
        gw = ExecutionGateway(engine, {runner.cfg.account_id: bn}, MemoryNotifier(), lambda k, p: None)
        qty = max(_down(usdt / q.ask, f.step_size), f.min_qty)
        stop = _down(q.ask * Decimal("0.97"), f.tick_size)
        buy = OrderRequest("demo-" + uuid.uuid4().hex[:20], runner.cfg.account_id, Environment.PAPER, inst, Side.BUY,
                           Intent.OPEN, qty, OrderType.MARKET, protective_stop=stop, strategy_id="demo")
        say(f"risk engine: checking BUY {qty} BTC (~{qty * q.ask:.2f} USDT), stop {stop} ...")
        r = gw.submit(buy, q, now)
        if not (r.event and r.event.status == OrderStatus.FILLED):
            say(f"BUY not done: {r.decision.reasons or (r.event.message if r.event else '')}")
            break
        last_buy = time.time()
        say(f"risk engine: APPROVED ({len(r.decision.checks_passed)} checks passed)")
        entry = r.event.avg_fill_price
        say(f"BOUGHT {r.event.filled_qty} BTC @ {entry:.2f}  (Binance order #{r.event.broker_order_id}, "
            f"fee {r.event.raw.get('commission')})")
        runner.state.update(qty=str(r.event.filled_qty), entry_px=str(entry), stop=str(stop),
                            entry_ts=now.isoformat())
        t_end = time.time() + hold
        while time.time() < t_end:
            time.sleep(5)
            b = bn.get_quote(inst).bid
            pnl = (b - entry) * r.event.filled_qty
            say(f"   holding... bid {b:.2f}  unrealized {pnl:+.4f} USDT" + ("  STOP HIT" if b <= stop else ""))
            if b <= stop:
                break
        now = _now()
        q = bn.get_quote(inst)
        engine = runner._engine(now, q.bid)
        gw = ExecutionGateway(engine, {runner.cfg.account_id: bn}, MemoryNotifier(), lambda k, p: None)
        sell = OrderRequest("demo-" + uuid.uuid4().hex[:20], runner.cfg.account_id, Environment.PAPER, inst, Side.SELL,
                            Intent.REDUCE, r.event.filled_qty, OrderType.MARKET, strategy_id="demo")
        r2 = gw.submit(sell, q, now)
        if not (r2.event and r2.event.status == OrderStatus.FILLED):
            say(f"SELL not done: {r2.decision.reasons or (r2.event.message if r2.event else '')} - run again with --rounds 1")
            break
        pnl = (r2.event.avg_fill_price - entry) * r2.event.filled_qty
        total += pnl
        say(f"SOLD {r2.event.filled_qty} BTC @ {r2.event.avg_fill_price:.2f}  (Binance order #{r2.event.broker_order_id})"
            f"  result {pnl:+.4f} USDT before fees")
        runner.state.update(qty="0", entry_px=None, stop=None, entry_ts=None)

    say()
    after = bn.account_snapshot("demo", track={inst.symbol})
    say("=" * 70)
    say(f"balance after: {after.cash:.2f} USDT, {sum(p.quantity for p in after.positions)} BTC")
    say(f"demo result: {total:+.4f} USDT before fees (testnet fees are in the fills below)")
    say("your last fills, straight from Binance testnet /api/v3/myTrades:")
    for t in bn.my_trades(inst, limit=2 * args.rounds):
        ts = datetime.fromtimestamp(t["time"] / 1000, tz=timezone.utc).strftime("%H:%M:%S")
        say(f"   {ts}  {'BUY ' if t['isBuyer'] else 'SELL'}  {t['qty']} BTC @ {Decimal(t['price']):.2f}  "
            f"order #{t['orderId']}  fee {t['commission']} {t['commissionAsset']}")
    say("=" * 70)
    (BACKEND / "data" / "demo_state.json").unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("stopped by owner. If a BTC buy was open, run: scripts\\testnet_bot.py --status / check the balance.")
    except Exception as e:  # never print key material
        print(f"ERROR: {type(e).__name__}: {e}")
        sys.exit(1)
