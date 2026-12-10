"""Binance Spot Test Network check: play money only, never the live exchange.

Stages (each runs only if every earlier stage passed):
  check  connection, testnet-only guard, balance, prices, open orders, and a
         risk-engine dry run of a sample order. Sends NO order.     (--check)
  order  check + a small BUY LIMIT 10% below market through the risk engine
         and gateway (rests on the book, cannot fill), then cancels it. (default)
  fill   order + buys ~15 USDT of BTC at market and sells it back.  (--fill)

Keys (testnet only), first match wins:
  1. backend/.env with BINANCE_TESTNET_API_KEY=... and BINANCE_TESTNET_API_SECRET=...
     (.env is git-ignored; see .env.example)
  2. Windows Credential Manager (asks once and stores them there if missing)

Run from backend/:
  .venv\\Scripts\\python.exe scripts\\binance_testnet_check.py --check
  python scripts/binance_testnet_check.py --public      # no keys: public market data only
"""
from __future__ import annotations

import argparse
import subprocess
import sys
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from titan.adapters.base import OrderStatus  # noqa: E402
from titan.adapters.binance import BASE_URLS, BinanceAdapter  # noqa: E402
from titan.adapters.notify import MemoryNotifier  # noqa: E402
from titan.config import AccountRiskConfig, SystemRiskConfig  # noqa: E402
from titan.domain.models import (  # noqa: E402
    Environment, Instrument, Intent, Market, OrderRequest, OrderType, Position, Side,
)
from titan.execution.gateway import ExecutionGateway  # noqa: E402
from titan.risk.engine import RiskEngine  # noqa: E402
from titan.risk.state import AccountState, RiskState  # noqa: E402
from titan.scheduling.sessions import SessionCalendar  # noqa: E402

ACCOUNT = "binance-testnet"
BTC = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
TESTNET_URL = "https://testnet.binance.vision"
# Testnet assumption: USDT counted at the USD peg. Live use needs a real USDT/SAR rate.
FX = {"SAR": Decimal("1"), "USD": Decimal("3.75"), "USDT": Decimal("3.75")}
KEY_NAME, SECRET_NAME = "binance_testnet_api_key", "binance_testnet_api_secret"
ENV_KEY, ENV_SECRET = "BINANCE_TESTNET_API_KEY", "BINANCE_TESTNET_API_SECRET"
STAGES = ("check", "order", "fill")


def _down(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(ROUND_DOWN) * step


def _cid() -> str:
    return "titan-" + uuid.uuid4().hex[:20]


# ------------------------------------------------------------------ keys
def read_env_file(path: Path) -> dict[str, str]:
    """Minimal KEY=VALUE parser (no extra dependency). Ignores comments and blanks."""
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def env_file_is_git_tracked(path: Path) -> bool:
    try:
        r = subprocess.run(["git", "ls-files", "--error-unmatch", path.name], cwd=path.parent,
                           capture_output=True, text=True, timeout=10)
        return r.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


# ---------------------------------------------------------------- checks
def run_public(bn: BinanceAdapter, out=print) -> bool:
    """No keys needed: checks the testnet's public endpoints against the adapter."""
    out(f"[1] testnet {bn.base_url}, server time {bn.heartbeat().isoformat()}")
    q = bn.get_quote(BTC)
    out(f"[2] BTCUSDT bid {q.bid} / ask {q.ask} (spread {q.spread_bps:.1f} bps)")
    end = datetime.now(timezone.utc)
    bars = bn.get_bars(BTC, "1m", end - timedelta(minutes=10), end)
    out(f"[3] {len(bars)} one-minute bars, last close {bars[-1].close if bars else None}")
    f = bn.symbol_filters(BTC.symbol)
    out(f"[4] filters: tick {f.tick_size}, step {f.step_size}, minQty {f.min_qty}, minNotional {f.min_notional}")
    ok = q.bid > 0 and q.ask >= q.bid and len(bars) > 0
    out("RESULT: " + ("OK, public testnet endpoints work" if ok else "FAILED, see the lines above"))
    return ok


def _risk_setup(bn: BinanceAdapter, snap, t):
    cfg = SystemRiskConfig(accounts=(AccountRiskConfig(
        ACCOUNT, "binance", frozenset({Market.CRYPTO_SPOT}), Decimal("1000"),
        max_position_pct=Decimal("0.2"), max_spread_bps=Decimal("200"), max_slippage_bps=Decimal("100"),
        max_open_positions=50),), fx_to_sar=FX)
    eq = snap.cash * FX["USDT"]
    state = RiskState()
    # Pre-loaded testnet BTC is not the system's position: start the risk view flat.
    state.accounts[ACCOUNT] = AccountState(eq, eq, eq, replace(snap, positions=()), t, t, True, t)
    cal = SessionCalendar()
    cal.owner_windows[Market.CRYPTO_SPOT] = None  # crypto trades 24/7
    return RiskEngine(cfg, state, cal)


def run(bn: BinanceAdapter, stage: str = "order", out=print, now=lambda: datetime.now(timezone.utc)) -> bool:
    """stage: 'check' (no orders), 'order' (rest + cancel), 'fill' (also a market round trip)."""
    if stage not in STAGES:
        raise ValueError(stage)
    fails: list[str] = []

    def step(label: str, ok: bool, detail: str = "") -> bool:
        out(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f": {detail}" if detail else ""))
        if not ok:
            fails.append(label)
        return ok

    def finish(msg_ok: str) -> bool:
        out("RESULT: " + (msg_ok if not fails else "FAILED at: " + ", ".join(fails) + ". Nothing further was sent."))
        return not fails

    # ---- stage 1: checks, no orders
    out("== Stage 1: connection, balance, prices, risk (no orders) ==")
    step("testnet only", bn.environment == Environment.PAPER and bn.base_url == TESTNET_URL == BASE_URLS[Environment.PAPER],
         f"environment={bn.environment.value}, base_url={bn.base_url}")
    if fails:
        return finish("")
    bn.connect({Market.CRYPTO_SPOT})
    step("API key accepted by testnet", bn.status().value == "ready")
    server = bn.heartbeat()
    skew = abs((server - now()).total_seconds())
    step("server time", skew < 5, f"{server.isoformat()} (clock difference {skew:.1f}s, signing corrected)")
    snap = bn.account_snapshot(ACCOUNT, track={BTC.symbol})
    step("testnet balance", snap.cash > 0, f"USDT {snap.cash}; BTC {sum(p.quantity for p in snap.positions)}")
    q = bn.get_quote(BTC)
    step("BTCUSDT price", q.bid > 0 and q.ask >= q.bid, f"bid {q.bid} / ask {q.ask}, spread {q.spread_bps:.1f} bps")
    end = now()
    bars = bn.get_bars(BTC, "1m", end - timedelta(minutes=10), end)
    step("price history", len(bars) > 0, f"{len(bars)} one-minute bars")
    oo = bn.open_orders(BTC)
    step("open orders read", isinstance(oo, list), f"{len(oo)} open BTCUSDT order(s)")
    f = bn.symbol_filters(BTC.symbol)
    step("order-size rules", f.min_notional >= 0, f"tick {f.tick_size}, step {f.step_size}, minNotional {f.min_notional}")
    if fails:
        return finish("")

    limit = _down(q.bid * Decimal("0.90"), f.tick_size)
    qty = max(_down(Decimal("15") / limit, f.step_size), f.min_qty)
    stop = _down(limit * Decimal("0.95"), f.tick_size)
    sample = lambda **kw: OrderRequest(**{**dict(client_order_id=_cid(), account_id=ACCOUNT,  # noqa: E731
                                                 environment=Environment.PAPER, instrument=BTC, side=Side.BUY,
                                                 intent=Intent.OPEN, quantity=qty, order_type=OrderType.LIMIT,
                                                 limit_price=limit, protective_stop=stop), **kw})
    # Dry runs: each on a fresh engine, evaluated only, never sent.
    d = _risk_setup(bn, snap, now()).evaluate(sample(), q, now())
    step("risk engine approves a sound order", d.approved,
         f"BUY {qty} @ {limit}, stop {stop}" + ("" if d.approved else f" {d.reasons}"))
    blocked = {
        "no stop-loss": (sample(protective_stop=None), {"PROTECTIVE_STOP_REQUIRED"}),
        "too large": (sample(quantity=_down(Decimal("2000") / limit, f.step_size)),
                      {"RISK_PER_TRADE_LIMIT", "MAX_POSITION_EXPOSURE", "ACCOUNT_EXPOSURE_LIMIT"}),
        "live order": (sample(environment=Environment.LIVE), {"LIVE_TRADING_DISABLED"}),
    }
    for name, (o, expect) in blocked.items():
        d = _risk_setup(bn, snap, now()).evaluate(o, q, now())
        step(f"risk engine blocks {name}", not d.approved and bool(expect & set(d.reasons)), ", ".join(d.reasons))
    engine = _risk_setup(bn, snap, now())  # clean engine for the real orders
    if fails or stage == "check":
        return finish("OK, connection and risk checks passed. No order was sent.")

    # ---- stage 2: resting order + cancel (cannot fill: 10% below market)
    out("== Stage 2: order placement and cancel (no fill) ==")
    gw = ExecutionGateway(engine, {ACCOUNT: bn}, MemoryNotifier(), lambda k, p: None)
    o = sample()
    r = gw.submit(o, bn.get_quote(BTC), now())
    placed = r.event is not None and r.event.status == OrderStatus.SUBMITTED
    step("limit order accepted by testnet", placed,
         f"BUY {qty} @ {limit}, exchange order id {r.event.broker_order_id}" if r.event else str(r.decision.reasons))
    if placed:
        step("order visible in open orders", any(x.get("clientOrderId") == o.client_order_id for x in bn.open_orders(BTC)))
        c = bn.cancel_order(o.client_order_id)
        engine.order_terminal(ACCOUNT, o.client_order_id)
        step("order cancelled", c.status == OrderStatus.CANCELLED, c.message)
    if fails or stage == "order":
        return finish("OK, connection, risk and order/cancel tests passed. Nothing was bought or sold.")

    # ---- stage 3: small market round trip
    out("== Stage 3: small buy and sell at market (testnet money) ==")
    q = bn.get_quote(BTC)
    qty = max(_down(Decimal("15") / q.ask, f.step_size), f.min_qty)
    buy = sample(quantity=qty, order_type=OrderType.MARKET, limit_price=None,
                 protective_stop=_down(q.ask * Decimal("0.95"), f.tick_size))
    r = gw.submit(buy, q, now())
    bought = r.event is not None and r.event.status == OrderStatus.FILLED
    step("market buy filled", bought, f"{r.event.filled_qty} BTC avg {r.event.avg_fill_price}" if r.event else str(r.decision.reasons))
    if bought:
        st = engine.state.accounts[ACCOUNT]
        st.snapshot = replace(st.snapshot, positions=(Position(BTC, r.event.filled_qty, r.event.avg_fill_price,
                                                               r.event.avg_fill_price),))
        sell = sample(side=Side.SELL, intent=Intent.REDUCE, quantity=r.event.filled_qty, order_type=OrderType.MARKET,
                      limit_price=None, protective_stop=None)
        r2 = gw.submit(sell, bn.get_quote(BTC), now())
        sold = r2.event is not None and r2.event.status == OrderStatus.FILLED
        step("market sell filled", sold, f"{r2.event.filled_qty} BTC avg {r2.event.avg_fill_price}" if r2.event
             else str(r2.decision.reasons))
        if sold:
            cost = r.event.filled_qty * r.event.avg_fill_price - r2.event.filled_qty * r2.event.avg_fill_price
            out(f"      round-trip cost before fees: {cost:.4f} USDT (spread)")
    return finish("OK, all stages passed (testnet, play money).")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--public", action="store_true", help="no keys: check public testnet endpoints only")
    g.add_argument("--check", action="store_true", help="connection, balance, prices and risk checks; sends no order")
    g.add_argument("--fill", action="store_true", help="also buy ~15 USDT of BTC at market and sell it back")
    g.add_argument("--forget-keys", action="store_true", help="delete testnet keys from the credential store and exit")
    args = ap.parse_args()
    try:
        if args.public:
            return 0 if run_public(BinanceAdapter(Environment.PAPER)) else 1
        if args.forget_keys:
            import keyring
            from titan.security.secrets import SERVICE
            for n in (KEY_NAME, SECRET_NAME):
                try:
                    keyring.delete_password(SERVICE, n)
                except keyring.errors.PasswordDeleteError:
                    pass
            print("testnet keys removed from the credential store (.env, if any, is untouched)")
            return 0
        env_path = BACKEND / ".env"
        env = read_env_file(env_path)
        key, secret = env.get(ENV_KEY, ""), env.get(ENV_SECRET, "")
        if key and secret:
            if env_file_is_git_tracked(env_path):
                print("ERROR: backend/.env is tracked by git. Remove it from git before using it for keys.")
                return 1
            print(f"keys: loaded from {env_path} (key {len(key)} chars, secret {len(secret)} chars; values not shown)")
        else:
            import getpass
            from titan.security.secrets import SecretStore
            ss = SecretStore()
            if not (ss.has(KEY_NAME) and ss.has(SECRET_NAME)):
                print("No keys in backend/.env or the credential store. Create them at https://testnet.binance.vision")
                ss.set(KEY_NAME, getpass.getpass("Testnet API key (hidden): ").strip())
                ss.set(SECRET_NAME, getpass.getpass("Testnet secret key (hidden): ").strip())
                print("Stored in the OS credential store.")
            key, secret = ss.get(KEY_NAME), ss.get(SECRET_NAME)
            print("keys: loaded from the OS credential store (values not shown)")
        bn = BinanceAdapter(Environment.PAPER, key, secret)
        stage = "check" if args.check else "fill" if args.fill else "order"
        return 0 if run(bn, stage) else 1
    except Exception as e:  # show the reason without any key material
        print(f"ERROR: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
