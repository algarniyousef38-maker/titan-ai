"""Binance Spot Test Network check: play money only, never the live exchange.

What it does
1. Reads your testnet API key/secret from Windows Credential Manager (asks once
   and stores them there if missing). Keys from https://testnet.binance.vision
2. Checks the connection: server time, BTCUSDT quote, account balance.
3. Sends a small BUY LIMIT order 10% below the market through the risk engine
   and execution gateway (it rests on the book), then cancels it.
4. With --fill: buys ~15 USDT of BTC at market, then sells it back.

Run from backend/:   python scripts/binance_testnet_check.py [--public | --fill] [--forget-keys]
--public needs no keys: it only checks the testnet's public market data.
"""
from __future__ import annotations

import argparse
import sys
import uuid
from datetime import datetime, timezone
from decimal import ROUND_DOWN, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from titan.adapters.base import OrderStatus  # noqa: E402
from titan.adapters.binance import BinanceAdapter  # noqa: E402
from titan.adapters.notify import MemoryNotifier  # noqa: E402
from titan.config import AccountRiskConfig, SystemRiskConfig  # noqa: E402
from titan.domain.models import Environment, Instrument, Intent, Market, OrderRequest, OrderType, Side  # noqa: E402
from titan.execution.gateway import ExecutionGateway  # noqa: E402
from titan.risk.engine import RiskEngine  # noqa: E402
from titan.risk.state import AccountState, RiskState  # noqa: E402
from titan.scheduling.sessions import SessionCalendar  # noqa: E402

ACCOUNT = "binance-testnet"
BTC = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")
# Testnet assumption: USDT counted at the USD peg. Live use needs a real USDT/SAR rate.
FX = {"SAR": Decimal("1"), "USD": Decimal("3.75"), "USDT": Decimal("3.75")}
KEY_NAME, SECRET_NAME = "binance_testnet_api_key", "binance_testnet_api_secret"


def _down(x: Decimal, step: Decimal) -> Decimal:
    return (x / step).to_integral_value(ROUND_DOWN) * step


def _cid() -> str:
    return "titan-" + uuid.uuid4().hex[:20]


def run_public(bn: BinanceAdapter, out=print) -> bool:
    """No keys needed: checks the testnet's public endpoints against the adapter."""
    out(f"[1] testnet {bn.base_url}, server time {bn.heartbeat().isoformat()}")
    q = bn.get_quote(BTC)
    out(f"[2] BTCUSDT bid {q.bid} / ask {q.ask} (spread {q.spread_bps:.1f} bps)")
    end = datetime.now(timezone.utc)
    from datetime import timedelta
    bars = bn.get_bars(BTC, "1m", end - timedelta(minutes=10), end)
    out(f"[3] {len(bars)} one-minute bars, last close {bars[-1].close if bars else None}")
    f = bn.symbol_filters(BTC.symbol)
    out(f"[4] filters: tick {f.tick_size}, step {f.step_size}, minQty {f.min_qty}, minNotional {f.min_notional}")
    ok = q.bid > 0 and q.ask >= q.bid and len(bars) > 0
    out("RESULT: " + ("OK, public testnet endpoints work" if ok else "FAILED, see the lines above"))
    return ok


def run(bn: BinanceAdapter, fill: bool, out=print, now=lambda: datetime.now(timezone.utc)) -> bool:
    bn.connect({Market.CRYPTO_SPOT})
    out(f"[1] connected to {bn.base_url} (testnet), key verified")
    out(f"[2] server time {bn.heartbeat().isoformat()}")
    q = bn.get_quote(BTC)
    out(f"[3] BTCUSDT bid {q.bid} / ask {q.ask} (spread {q.spread_bps:.1f} bps)")
    # Testnet pre-loads balances in many coins; track only what this script trades.
    snap = bn.account_snapshot(ACCOUNT, track={BTC.symbol})
    out(f"[4] USDT cash {snap.cash}; BTC held {sum(p.quantity for p in snap.positions)}")

    cfg = SystemRiskConfig(accounts=(AccountRiskConfig(
        ACCOUNT, "binance", frozenset({Market.CRYPTO_SPOT}), Decimal("1000"),
        max_position_pct=Decimal("0.2"), max_spread_bps=Decimal("200"), max_slippage_bps=Decimal("100"),
        max_open_positions=50),), fx_to_sar=FX)
    eq = snap.cash * FX["USDT"]
    t = now()
    state = RiskState()
    # Pre-loaded testnet BTC is not the system's position: start the risk view flat.
    from dataclasses import replace
    state.accounts[ACCOUNT] = AccountState(eq, eq, eq, replace(snap, positions=()), t, t, True, t)
    cal = SessionCalendar()
    cal.owner_windows[Market.CRYPTO_SPOT] = None  # crypto trades 24/7
    engine = RiskEngine(cfg, state, cal)
    notes = MemoryNotifier()
    gw = ExecutionGateway(engine, {ACCOUNT: bn}, notes, lambda k, p: None)
    f = bn.symbol_filters(BTC.symbol)

    # Resting limit 10% below market, ~15 USDT, protective stop 5% below the limit.
    limit = _down(q.bid * Decimal("0.90"), f.tick_size)
    qty = max(_down(Decimal("15") / limit, f.step_size), f.min_qty)
    stop = _down(limit * Decimal("0.95"), f.tick_size)
    o = OrderRequest(_cid(), ACCOUNT, Environment.PAPER, BTC, Side.BUY, Intent.OPEN, qty, OrderType.LIMIT,
                     limit_price=limit, protective_stop=stop)
    r = gw.submit(o, bn.get_quote(BTC), now())
    out(f"[5] BUY LIMIT {qty} @ {limit}: risk {'approved' if r.decision.approved else 'REJECTED ' + str(r.decision.reasons)}"
        + (f", exchange status {r.event.status.value} ({r.event.message})" if r.event else ""))
    ok = r.event is not None and r.event.status == OrderStatus.SUBMITTED
    if ok:
        c = bn.cancel_order(o.client_order_id)
        engine.order_terminal(ACCOUNT, o.client_order_id)
        out(f"[6] cancel: {c.status.value}")
        ok = c.status == OrderStatus.CANCELLED

    if fill and ok:
        q = bn.get_quote(BTC)
        qty = max(_down(Decimal("15") / q.ask, f.step_size), f.min_qty)
        stop = _down(q.ask * Decimal("0.95"), f.tick_size)
        buy = OrderRequest(_cid(), ACCOUNT, Environment.PAPER, BTC, Side.BUY, Intent.OPEN, qty, OrderType.MARKET,
                           protective_stop=stop)
        r = gw.submit(buy, q, now())
        out(f"[7] BUY MARKET {qty}: " + (f"{r.event.status.value} avg {r.event.avg_fill_price}" if r.event
                                         else f"REJECTED {r.decision.reasons}"))
        if r.event and r.event.status == OrderStatus.FILLED:
            st = engine.state.accounts[ACCOUNT]
            st.snapshot = bn.account_snapshot(ACCOUNT, track={BTC.symbol})
            from titan.domain.models import Position
            st.snapshot = replace(st.snapshot, positions=(Position(BTC, r.event.filled_qty, r.event.avg_fill_price,
                                                                   r.event.avg_fill_price),))
            sell = OrderRequest(_cid(), ACCOUNT, Environment.PAPER, BTC, Side.SELL, Intent.REDUCE, r.event.filled_qty,
                                OrderType.MARKET)
            r2 = gw.submit(sell, bn.get_quote(BTC), now())
            out(f"[8] SELL MARKET {r.event.filled_qty}: " + (f"{r2.event.status.value} avg {r2.event.avg_fill_price}"
                                                             if r2.event else f"REJECTED {r2.decision.reasons}"))
            ok = r2.event is not None and r2.event.status == OrderStatus.FILLED
        else:
            ok = False
    out("RESULT: " + ("OK, everything worked (testnet, simulated money)" if ok else "FAILED, see the lines above"))
    return ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fill", action="store_true", help="also buy ~15 USDT of BTC at market and sell it back")
    ap.add_argument("--public", action="store_true", help="no keys: check public testnet endpoints only")
    ap.add_argument("--forget-keys", action="store_true", help="delete the stored testnet keys and exit")
    args = ap.parse_args()
    if args.public:
        try:
            return 0 if run_public(BinanceAdapter(Environment.PAPER)) else 1
        except Exception as e:
            print(f"ERROR: {type(e).__name__}: {e}")
            return 1
    import getpass
    import keyring
    from titan.security.secrets import SERVICE, SecretStore
    if args.forget_keys:
        for n in (KEY_NAME, SECRET_NAME):
            try:
                keyring.delete_password(SERVICE, n)
            except keyring.errors.PasswordDeleteError:
                pass
        print("testnet keys removed from the credential store")
        return 0
    ss = SecretStore()
    if not (ss.has(KEY_NAME) and ss.has(SECRET_NAME)):
        print("Testnet keys not stored yet. Create them at https://testnet.binance.vision (HMAC key).")
        ss.set(KEY_NAME, getpass.getpass("Testnet API key (hidden): ").strip())
        ss.set(SECRET_NAME, getpass.getpass("Testnet secret key (hidden): ").strip())
        print("Stored in the OS credential store.")
    bn = BinanceAdapter(Environment.PAPER, ss.get(KEY_NAME), ss.get(SECRET_NAME))
    try:
        return 0 if run(bn, args.fill) else 1
    except Exception as e:  # show the reason without any key material
        print(f"ERROR: {type(e).__name__}: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
