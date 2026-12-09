"""Regression tests for the verified items of the Gemini review triage (issue #9).
Each test failed (or could not be written) on 24dd433 and passes with the fix."""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq

from titan.adapters.base import OrderStatus
from titan.adapters.paper import PaperBroker
from titan.company.runtime import ACCOUNT, CompanyRuntime
from titan.domain.models import Environment, Instrument, Intent, Market, OrderRequest, OrderType, Quote, Side
from titan.execution.gateway import ExecutionGateway

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
BTC = Instrument("BTCUSDT", Market.CRYPTO_SPOT, "USDT")


def q(bid="100", ask="100.02", ts=NOW):
    return Quote(BTC, Decimal(bid), Decimal(ask), None, ts, "test", False)


def order(cid="o1", qty="1", limit="101", side=Side.BUY, created=NOW):
    return OrderRequest(cid, ACCOUNT, Environment.PAPER, BTC, side, Intent.OPEN, Decimal(qty), OrderType.LIMIT,
                        limit_price=Decimal(limit), protective_stop=Decimal("95"), created_at=created)


# --- PaperBroker: cash sufficiency (Gemini 6) --------------------------------------------
def test_paper_buy_beyond_cash_is_rejected_without_state_change():
    b = PaperBroker(ACCOUNT, "USDT", Decimal("50"), lambda o: q(), lambda: NOW)
    ev = b.place_order(order(qty="1"))
    assert ev.status == OrderStatus.REJECTED and "insufficient" in ev.message
    assert b.cash == Decimal("50") and not b.positions


def test_paper_buy_within_cash_fills():
    b = PaperBroker(ACCOUNT, "USDT", Decimal("1000"), lambda o: q(), lambda: NOW)
    assert b.place_order(order(qty="1")).status == OrderStatus.FILLED
    assert b.cash < Decimal("1000") - Decimal("100")


# --- Gateway: cancel path + atomic submit (Gemini 2, 3) ---------------------------------
class Engine:
    def __init__(self):
        self.terminal, self.inside, self.max_inside = [], 0, 0
        self._m = threading.Lock()

    def evaluate(self, o, quote, now):
        from titan.domain.models import RiskDecision
        with self._m:
            self.inside += 1
            self.max_inside = max(self.max_inside, self.inside)
        threading.Event().wait(0.01)
        with self._m:
            self.inside -= 1
        return RiskDecision(approved=True)

    def order_terminal(self, acct, cid):
        self.terminal.append(cid)


class Notifier:
    def send(self, n):
        pass


def test_gateway_cancel_releases_only_on_confirmed_cancel():
    eng, audit = Engine(), []
    b = PaperBroker(ACCOUNT, "USDT", Decimal("1000"), lambda o: q(ask="200", bid="199.9"), lambda: NOW)
    g = ExecutionGateway(eng, {ACCOUNT: b}, Notifier(), lambda k, p: audit.append(k))
    o = order(limit="101")
    assert g.submit(o, None, NOW).event.status == OrderStatus.SUBMITTED  # rests: not marketable
    assert eng.terminal == []
    assert g.cancel(o, NOW).status == OrderStatus.CANCELLED
    assert eng.terminal == ["o1"]
    # a second cancel is refused by the broker and must not release anything again
    assert g.cancel(o, NOW).status == OrderStatus.REJECTED
    assert eng.terminal == ["o1"] and "cancel_refused" in audit


def test_gateway_serialises_evaluate_and_place():
    eng = Engine()
    b = PaperBroker(ACCOUNT, "USDT", Decimal("100000"), lambda o: q(), lambda: NOW)
    g = ExecutionGateway(eng, {ACCOUNT: b}, Notifier(), lambda k, p: None)
    ts = [threading.Thread(target=g.submit, args=(order(cid=f"c{i}"), None, NOW)) for i in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert eng.max_inside == 1


# --- Runtime: kill switch persistence, honest marks, resting persistence (Gemini 5, 7, 8) -
@pytest.fixture
def rt(tmp_path):
    r = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    yield r
    r.workforce.shutdown()


def test_engine_engaged_kill_switch_is_persisted(rt):
    rt.state.engage_kill_switch("max drawdown breached on paper-crypto")  # as RiskEngine does internally
    rt._sync_kill()
    assert rt.store.get("kill_switch")["on"] is True


def test_kill_switch_survives_restart(tmp_path):
    a = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    a.state.engage_kill_switch("drawdown")
    a._sync_kill()
    a.workforce.shutdown()
    b = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    assert b.state.kill_switch
    b.workforce.shutdown()


def test_stale_quote_does_not_refresh_equity_time(rt):
    rt.broker.positions[BTC] = __import__("titan.domain.models", fromlist=["Position"]).Position(
        BTC, Decimal("0.001"), Decimal("100"), Decimal("100"))
    old = datetime.now(timezone.utc) - timedelta(hours=2)
    rt.quotes["BTCUSDT"] = Quote(BTC, Decimal("90"), Decimal("90.1"), None, old, "test", False)
    st = rt.state.accounts[ACCOUNT]
    st.equity_as_of = old
    rt.mark_to_market()
    assert st.equity_as_of == old                       # not claimed current
    assert rt.broker.positions[BTC].mark_price == Decimal("100")  # stale price not used


def test_resting_order_survives_restart_and_counts_as_working(tmp_path):
    a = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    o = order(cid="rest-1", qty="0.0001", limit="1")
    a.broker.resting[o.client_order_id] = o
    a._persist_resting()
    a.workforce.shutdown()
    b = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)
    assert "rest-1" in b.broker.resting
    assert "rest-1" in b.state.accounts[ACCOUNT].working
    assert "rest-1" in b.state.seen_client_ids
    b.workforce.shutdown()


def test_expired_resting_order_is_cancelled_and_recorded(rt):
    o = order(cid="rest-2", qty="0.0001", limit="1", created=datetime.now(timezone.utc) - timedelta(hours=1))
    rt.broker.resting[o.client_order_id] = o
    rt.state.accounts[ACCOUNT].working[o.client_order_id] = o
    out = rt._expire_resting(datetime.now(timezone.utc))
    assert out == [{"cid": "rest-2", "symbol": "BTCUSDT", "status": "cancelled"}]
    assert "rest-2" not in rt.broker.resting and "rest-2" not in rt.state.accounts[ACCOUNT].working
    assert rt.store.one("SELECT status FROM orders WHERE client_order_id='rest-2'") == "cancelled"
    assert rt.store.get(rt.k("resting")) == {}
