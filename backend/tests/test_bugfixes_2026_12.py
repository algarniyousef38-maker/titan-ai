"""Regression tests for bugs found in the 2026-12-05 code review."""
from decimal import Decimal as D
from pathlib import Path

from conftest import AAPL, NOW, make_calendar, make_config, make_state, order, quote
from titan.adapters.base import OrderStatus
from titan.adapters.notify import MemoryNotifier
from titan.adapters.paper import PaperBroker
from titan.domain.models import Environment, Intent, OrderType, Side
from titan.execution.gateway import ExecutionGateway
from titan.risk.engine import RiskEngine


def _gateway(brokers, engine=None):
    engine = engine or RiskEngine(make_config(), make_state(), make_calendar())
    return engine, ExecutionGateway(engine, brokers, MemoryNotifier(), lambda k, p: None)


def test_order_without_broker_is_not_left_working():
    engine, gw = _gateway({})
    r = gw.submit(order(limit_price=D("100.20")), quote(), NOW)
    assert "NO_BROKER_FOR_ACCOUNT_ENVIRONMENT" in r.decision.reasons
    assert engine.state.accounts["ibkr-stk"].working == {}


def test_paper_position_flip_uses_fill_price_as_new_average():
    px = {"bid": D("100"), "ask": D("100")}
    broker = PaperBroker("a", "USD", D("10000"), lambda o: quote(bid=px["bid"], ask=px["ask"]), lambda: NOW,
                         slippage_bps=D("0"), fee_bps=D("0"))
    mk = lambda side, qty: order(side=side, quantity=D(qty), order_type=OrderType.MARKET, limit_price=None)
    broker.place_order(mk(Side.BUY, "5"))
    px.update(bid=D("110"), ask=D("110"))
    broker.place_order(mk(Side.SELL, "8"))
    pos = broker.positions[AAPL]
    assert pos.quantity == D("-3") and pos.avg_price == D("110")


def test_paper_partial_reduce_keeps_entry_price():
    px = {"v": D("100")}
    broker = PaperBroker("a", "USD", D("10000"), lambda o: quote(bid=px["v"], ask=px["v"]), lambda: NOW,
                         slippage_bps=D("0"), fee_bps=D("0"))
    mk = lambda side, qty: order(side=side, quantity=D(qty), order_type=OrderType.MARKET, limit_price=None)
    broker.place_order(mk(Side.BUY, "5"))
    px["v"] = D("110")
    broker.place_order(mk(Side.SELL, "2"))
    assert broker.positions[AAPL].quantity == D("3") and broker.positions[AAPL].avg_price == D("100")


def test_resting_limit_fills_later_and_leaves_working_set():
    q = {"ask": D("101")}
    broker = PaperBroker("ibkr-stk", "USD", D("500"), lambda o: quote(bid=q["ask"] - D("0.05"), ask=q["ask"]),
                         lambda: NOW)
    engine, gw = _gateway({"ibkr-stk": broker})
    o = order(limit_price=D("100.20"))
    r = gw.submit(o, quote(), NOW)          # risk sees 100.05 ask; paper book has moved to 101
    assert r.event.status == OrderStatus.SUBMITTED
    assert o.client_order_id in engine.state.accounts["ibkr-stk"].working
    assert broker.check_resting() == []    # still not marketable
    q["ask"] = D("100.05")
    fills = broker.check_resting()
    assert len(fills) == 1 and fills[0][1].status == OrderStatus.FILLED
    for order_, ev in fills:
        gw.on_order_event(order_, ev, NOW)
    assert broker.positions[AAPL].quantity == D("1")
    assert engine.state.accounts["ibkr-stk"].working == {}
    assert broker.resting == {}


def test_cancel_resting_order_and_unknown_id():
    broker = PaperBroker("ibkr-stk", "USD", D("500"), lambda o: quote(ask=D("200"), bid=D("199")), lambda: NOW)
    o = order(limit_price=D("100"))
    broker.place_order(o)
    assert broker.cancel_order(o.client_order_id).status == OrderStatus.CANCELLED
    assert broker.resting == {}
    assert broker.cancel_order("nope").status == OrderStatus.REJECTED


def test_config_docstring_references_existing_docs():
    import titan.config as cfg
    root = Path(__file__).resolve().parents[2]
    for ref in ("docs/ARCHITECTURE.md", "docs/decisions/ADR-001-architecture-review.md"):
        assert ref in cfg.__doc__ and (root / ref).exists()


def test_live_order_with_live_enabled_but_no_live_broker_is_released():
    from dataclasses import replace
    cfg = replace(make_config(), live_trading_enabled=True)
    cfg = replace(cfg, accounts=tuple(replace(a, live_enabled=True) for a in cfg.accounts))
    engine = RiskEngine(cfg, make_state(), make_calendar())
    broker = PaperBroker("ibkr-stk", "USD", D("500"), lambda o: quote(), lambda: NOW)
    _, gw = _gateway({"ibkr-stk": broker}, engine)
    r = gw.submit(order(environment=Environment.LIVE, limit_price=D("100.20")), quote(), NOW)
    assert r.decision.reasons == ["NO_BROKER_FOR_ACCOUNT_ENVIRONMENT"]
    assert engine.state.accounts["ibkr-stk"].working == {}
