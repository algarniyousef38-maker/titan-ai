"""Run the EMA-cross + ATR-stop strategy (4h bars by default) on the Binance Spot TESTNET (play money).

Every order goes through the risk engine and gateway. The bot only trades its
own position (sized from a 1,000 SAR automation allocation: 1% risk per trade,
at most 20% in one position) and keeps state in backend/data/bot_state.json.

  --loop 60          check every 60 s until Ctrl+C (default)
  --once             one check, then exit (for Windows Task Scheduler)
  --status           show position, P&L and trades, send nothing
  --flatten          sell the bot's position now and exit
  --reset-kill-switch  owner action: clear a kill switch the risk engine engaged

Run from backend/:  .venv\\Scripts\\python.exe scripts\\testnet_bot.py
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from decimal import Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from titan.adapters.binance import BASE_URLS, BinanceAdapter  # noqa: E402
from titan.domain.models import Environment, Market  # noqa: E402
from titan.execution.runner import RunnerConfig, StrategyRunner  # noqa: E402
from titan.research.strategy import EmaCrossAtr  # noqa: E402
from titan.security.keys import load_testnet_keys  # noqa: E402

STATE = BACKEND / "data" / "bot_state.json"
LOG = BACKEND / "data" / "bot_log.txt"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--once", action="store_true")
    g.add_argument("--loop", type=int, metavar="SECONDS", default=60)
    g.add_argument("--status", action="store_true")
    g.add_argument("--flatten", action="store_true")
    g.add_argument("--reset-kill-switch", action="store_true")
    ap.add_argument("--interval", choices=["1h", "4h", "1d"], default="4h",
                    help="bar size (default 4h: the only EMA setting that held up out-of-sample)")
    args = ap.parse_args()

    if args.status:
        if not STATE.exists():
            print("no state yet (bot has not run)")
            return 0
        s = json.loads(STATE.read_text(encoding="utf-8"))
        print(f"position: {s['qty']} BTC @ {s['entry_px']} stop {s['stop']}" if Decimal(s["qty"]) > 0 else "position: flat")
        print(f"realized P&L (before fees): {Decimal(s['realized_usdt']):+.4f} USDT over {len(s['trades'])} trades")
        for t in s["trades"][-10:]:
            print(f"  {t['entry_ts'][:16]} -> {t['exit_ts'][:16]}  {t['qty']} BTC  "
                  f"{t['entry_px']} -> {t['exit_px']}  {Decimal(t['pnl_usdt_before_fees']):+.4f}  ({t['reason']})")
        if s.get("kill_switch"):
            print(f"KILL SWITCH ENGAGED: {s['kill_switch']}")
        return 0
    if args.reset_kill_switch:
        s = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
        s.pop("kill_switch", None)
        STATE.write_text(json.dumps(s, indent=2), encoding="utf-8")
        print("kill switch cleared by owner")
        return 0

    key, secret, where = load_testnet_keys(BACKEND)
    bn = BinanceAdapter(Environment.PAPER, key, secret)
    assert bn.base_url == BASE_URLS[Environment.PAPER] == "https://testnet.binance.vision"
    bn.connect({Market.CRYPTO_SPOT})

    def log(line: str) -> None:
        print(line, flush=True)
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    strategy = EmaCrossAtr()
    runner = StrategyRunner(bn, strategy, STATE, RunnerConfig(interval=args.interval), log=log)
    log(f"--- testnet bot start: {strategy.version} on BTCUSDT {runner.cfg.interval}, "
        f"{bn.base_url}, keys from {where}")
    if args.flatten:
        runner.flatten()
        return 0
    if args.once:
        runner.tick()
        return 0
    try:
        while True:
            try:
                runner.tick()
            except Exception as e:  # keep running on transient errors; never print key material
                log(f"ERROR {type(e).__name__}: {e}")
            time.sleep(args.loop)
    except KeyboardInterrupt:
        log("--- stopped by owner (Ctrl+C); any open position stays with its stop checked on next start")
    return 0


if __name__ == "__main__":
    sys.exit(main())
