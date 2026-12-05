"""StrategyRunner against the fake Binance transport."""
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from test_binance_adapter import NOW, adapter
from titan.adapters.binance import BinanceAdapter
from titan.domain.models import Environment
from titan.execution.runner import StrategyRunner
from titan.research.strategy import Action, Signal


class Scripted:
    name, version, warmup = "scripted", "scripted:1", 3

    def __init__(self):
        self.next = Signal(Action.HOLD)

    def signal(self, bars, in_position):
        return self.next


def kline(ts, c):
    ms = int(ts.timestamp() * 1000)
    return [ms, str(c), str(c + 10), str(c - 10), str(c), "1", ms + 3599999, "1", 1, "1", "1", "0"]


def setup(tmp_path, bid="90000.00", ask="90000.10"):
    a, f = adapter()
    clock = {"t": NOW}
    one = {"symbol": "BTCUSDT", "bidPrice": bid, "bidQty": "1", "askPrice": ask, "askQty": "1"}
    f.on("GET", "/api/v3/ticker/bookTicker", lambda q: (200, one))
    f.on("GET", "/api/v3/time", lambda q: (200, {"serverTime": int(clock["t"].timestamp() * 1000)}))
    f.on("GET", "/api/v3/klines", lambda q: (200, [kline(clock["t"] - timedelta(hours=h), 90000) for h in range(5, 0, -1)]))
    orders = []

    def post(q):
        orders.append(q)
        px = D(one["askPrice"]) if q["side"] == "BUY" else D(one["bidPrice"])
        return 200, {"orderId": len(orders), "status": "FILLED", "executedQty": q["quantity"],
                     "cummulativeQuoteQty": str(D(q["quantity"]) * px)}
    f.on("POST", "/api/v3/order", post)
    a.connect({__import__("titan.domain.models", fromlist=["Market"]).Market.CRYPTO_SPOT})
    s = Scripted()
    lines = []
    r = StrategyRunner(a, s, tmp_path / "state.json", clock=lambda: clock["t"], log=lines.append)
    return r, s, one, clock, orders, lines


def test_entry_is_sized_from_allocation_and_goes_through_risk(tmp_path):
    r, s, one, clock, orders, _ = setup(tmp_path)
    s.next = Signal(Action.ENTER_LONG, D("88000"), "test cross")
    out = r.tick()
    assert out.startswith("BOUGHT"), out
    q = D(orders[0]["quantity"])
    # 1000 SAR / 3.75 = 266.67 USDT; 1% risk = 2.67 USDT over a 2000 stop distance, cap 20% = 53.3 USDT
    assert q * D("90000.10") <= D("53.34") and q > 0
    assert orders[0]["type"] == "MARKET" and orders[0]["side"] == "BUY"
    assert r.qty == q and D(r.state["stop"]) == D("88000")


def test_same_bar_does_not_signal_twice_and_stop_exits(tmp_path):
    r, s, one, clock, orders, _ = setup(tmp_path)
    s.next = Signal(Action.ENTER_LONG, D("88000"))
    r.tick()
    r.tick()                      # same closed bar: no second entry
    assert len(orders) == 1
    one["bidPrice"], one["askPrice"] = "87999.00", "87999.10"
    out = r.tick()
    assert out.startswith("SOLD") and "stop" in out and r.qty == 0
    assert D(r.state["realized_usdt"]) < 0 and len(r.state["trades"]) == 1


def test_exit_signal_on_new_bar(tmp_path):
    r, s, one, clock, orders, _ = setup(tmp_path)
    s.next = Signal(Action.ENTER_LONG, D("88000"))
    r.tick()
    s.next = Signal(Action.EXIT, reason="cross down")
    r.tick()                       # same bar: ignored
    assert r.qty > 0
    clock["t"] += timedelta(hours=1)
    assert r.tick().startswith("SOLD") and orders[-1]["side"] == "SELL"


def test_state_survives_restart_and_flatten(tmp_path):
    r, s, one, clock, orders, lines = setup(tmp_path)
    s.next = Signal(Action.ENTER_LONG, D("88000"))
    r.tick()
    r2 = StrategyRunner(r.bn, Scripted(), tmp_path / "state.json", clock=lambda: clock["t"], log=lines.append)
    assert r2.qty == r.qty
    assert r2.flatten().startswith("SOLD") and r2.qty == 0
    assert r2.flatten() == "flat already"


def test_kill_switch_persists_and_blocks_entries(tmp_path):
    r, s, one, clock, orders, lines = setup(tmp_path)
    r.state["kill_switch"] = "test drawdown"
    r._save()
    r2 = StrategyRunner(r.bn, s, tmp_path / "state.json", clock=lambda: clock["t"], log=lines.append)
    s.next = Signal(Action.ENTER_LONG, D("88000"))
    out = r2.tick()
    assert "BUY not done" in out and "KILL_SWITCH" in out and orders == []


def test_live_broker_refused(tmp_path):
    with pytest.raises(ValueError):
        StrategyRunner(BinanceAdapter(Environment.LIVE), Scripted(), tmp_path / "s.json")
