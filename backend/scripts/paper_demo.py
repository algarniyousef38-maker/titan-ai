"""End-to-end paper flow: risk engine + gateway + paper broker. Simulated only, no live trading.

Run from backend/:  python scripts/paper_demo.py
"""
import sys
from pathlib import Path
_root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(_root), str(_root / "tests")]
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal as D
from conftest import AAPL, NOW, make_calendar, make_config, make_state, order, quote
from titan.adapters.notify import MemoryNotifier
from titan.adapters.paper import PaperBroker
from titan.domain.models import Intent, OrderType, Side, Position, Environment
from titan.execution.gateway import ExecutionGateway
from titan.risk.engine import RiskEngine

clock = {"t": NOW}
book = {"bid": D("100.00"), "ask": D("100.05")}
q = lambda o=None: quote(bid=book["bid"], ask=book["ask"], ts=clock["t"])
engine = RiskEngine(make_config(), make_state(), make_calendar())
broker = PaperBroker("ibkr-stk", "USD", D("500"), q, lambda: clock["t"])
notes = MemoryNotifier(); audit = []
gw = ExecutionGateway(engine, {"ibkr-stk": broker}, notes, lambda k, p: audit.append((k, p)))
st = engine.state.accounts["ibkr-stk"]
def sync():  # stand-in for the reconciler: push paper positions into risk state
    st.snapshot = replace(st.snapshot, positions=tuple(broker.positions.values()))
def tick(sec):
    clock["t"] = NOW + timedelta(seconds=sec); st.last_heartbeat = st.last_reconciled_at = st.equity_as_of = clock["t"]; return clock["t"]
def at(sec):
    t = tick(sec); return q(), t
def show(label, r):
    print(f"{label:42} approved={r.decision.approved} reasons={r.decision.reasons} "
          f"event={r.event.status.value if r.event else None}")

show("1. buy 1 AAPL limit 100.20 (marketable)", gw.submit(order(limit_price=D("100.20")), *at(0))); sync()
show("2. buy without protective stop", gw.submit(order(protective_stop=None, limit_price=D("100.20")), *at(61)))
show("3. buy 50 AAPL (too big)", gw.submit(order(quantity=D("50"), limit_price=D("100.20")), *at(130)))
r = gw.submit(order(instrument=AAPL, limit_price=D("99.50"), quantity=D("1")), *at(200))
show("4. buy limit 99.50 (rests)", r)
tick(260); book.update(bid=D("99.40"), ask=D("99.45"))
for o, ev in broker.check_resting(): gw.on_order_event(o, ev, clock["t"]); print("   resting order filled at", ev.avg_fill_price)
sync()
show("5. sell 2 reduce (close all)", gw.submit(order(side=Side.SELL, intent=Intent.REDUCE, quantity=D("2"),
     order_type=OrderType.MARKET, limit_price=None, protective_stop=None), *at(320))); sync()
show("6. live order (locked)", gw.submit(order(environment=Environment.LIVE, limit_price=D("100.20")), *at(400)))
print("positions:", {k.symbol:(v.quantity, v.avg_price) for k,v in broker.positions.items()}, "| cash:", round(broker.cash, 4), "| working:", list(st.working))
print("notifications:", [n.render().splitlines()[0] for n in notes.sent])
print("all events simulated:", all(e.simulated for e in broker.events))
