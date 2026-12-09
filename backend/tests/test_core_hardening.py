"""Core hardening: concurrency, fail-closed kill switch, exposure shrinking with equity,
paper cash reservation, and the Arabic UI served the same from any working directory."""
from __future__ import annotations

import threading
import time
from decimal import Decimal as D

import pytest
from conftest import AAPL, NOW, make_calendar, make_config, make_state, order, quote
from fakes import DictSecrets, FakeBinance, FakeStooq
from fastapi.testclient import TestClient

from titan.adapters.base import AdapterStatus, BrokerAdapter, Capabilities, OrderEvent, OrderStatus
from titan.adapters.notify import MemoryNotifier
from titan.adapters.paper import PaperBroker
from titan.company.runtime import CompanyRuntime
from titan.domain.models import Environment, Market, OrderType, Side
from titan.execution.gateway import ExecutionGateway
from titan.risk.engine import RiskEngine
from titan.risk.kill_store import KillState, KvKillSwitchStore, PostgresKillSwitchStore, load_fail_closed

FX_USD_SAR = D("3.75")


# ------------------------------------------------------------------ gateway concurrency
class SlowRestingBroker(BrokerAdapter):
    """Leaves every order resting (still counted in exposure) and records overlap."""
    environment = Environment.PAPER

    def __init__(self):
        self.active = 0
        self.max_active = 0
        self.guard = threading.Lock()
        self.cancelled = []

    def capabilities(self):
        return Capabilities("slow", frozenset(Market), False, True, None, "")

    def status(self):
        return AdapterStatus.PAPER_ONLY

    def heartbeat(self):
        return NOW

    def account_snapshot(self, account_id):
        raise NotImplementedError

    def _enter(self):
        with self.guard:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        time.sleep(0.01)
        with self.guard:
            self.active -= 1

    def place_order(self, o):
        self._enter()
        return OrderEvent(o.client_order_id, None, OrderStatus.SUBMITTED, D("0"), None, NOW, Environment.PAPER, True)

    def cancel_order(self, cid):
        self._enter()
        self.cancelled.append(cid)
        return OrderEvent(cid, None, OrderStatus.CANCELLED, D("0"), None, NOW, Environment.PAPER, True)


def test_gateway_serializes_submit_and_cancel_and_never_overshoots_exposure():
    engine = RiskEngine(make_config(), make_state(), make_calendar())
    broker = SlowRestingBroker()
    gw = ExecutionGateway(engine, {"ibkr-stk": broker}, MemoryNotifier(), lambda k, p: None)
    # Distinct quantities: identical orders would trip the duplicate-window rule instead.
    orders = [order(quantity=D("1") + D(i) / 100, protective_stop=D("99.5")) for i in range(24)]
    results = [None] * len(orders)

    def go(i):
        results[i] = gw.submit(orders[i], quote(), NOW)

    threads = [threading.Thread(target=go, args=(i,)) for i in range(len(orders))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    approved = [o for o, r in zip(orders, results) if r.decision.approved]
    assert approved and len(approved) < len(orders)      # the cap was actually reached
    st = engine.state.accounts["ibkr-stk"]
    working_sar = sum(w.limit_price * w.quantity * FX_USD_SAR for w in st.working.values())
    assert working_sar <= engine.config.account("ibkr-stk").allocation_sar
    assert set(st.working) == {o.client_order_id for o in approved}

    cancels = [threading.Thread(target=gw.cancel, args=(o, NOW)) for o in approved]
    for t in cancels:
        t.start()
    for t in cancels:
        t.join()
    assert broker.max_active == 1                       # no two broker calls ever overlapped
    assert st.working == {} and sorted(broker.cancelled) == sorted(o.client_order_id for o in approved)


# ------------------------------------------------------------------ exposure shrinks with equity
def test_account_exposure_cap_uses_min_of_allocation_and_equity():
    def engine_with(equity):
        eng = RiskEngine(make_config(), make_state(equity), make_calendar())
        st = eng.state.accounts["ibkr-stk"]
        for cid in ("w1", "w2"):        # two resting 1-share buys already count as exposure
            st.working[cid] = order(client_order_id=cid, quantity=D("1"))
        return eng

    new = dict(quantity=D("1"), protective_stop=D("99.5"))   # small stop: per-trade risk passes
    full = engine_with(D("2000")).evaluate(order(**new), quote(), NOW)
    assert full.approved, full.reasons                       # 3 x 375 SAR <= 2000
    lost = engine_with(D("800")).evaluate(order(**new), quote(), NOW)
    assert not lost.approved and "ACCOUNT_EXPOSURE_LIMIT" in lost.reasons   # 1125 > min(2000, 800)


# ------------------------------------------------------------------ paper broker cash + resting orders
def _broker(cash="1000", ask="100"):
    px = {"bid": D(ask), "ask": D(ask)}
    b = PaperBroker("a", "USD", D(cash), lambda o: quote(bid=px["bid"], ask=px["ask"]), lambda: NOW,
                    slippage_bps=D("0"), fee_bps=D("0"))
    return b, px


def test_resting_buys_reserve_cash():
    b, px = _broker()
    first = b.place_order(order(quantity=D("9"), limit_price=D("90")))     # not marketable: rests
    assert first.status == OrderStatus.SUBMITTED and first.client_order_id in b.resting_orders
    assert b.reserved_cash() == D("810") and b.available_cash() == D("190")
    assert b.place_order(order(quantity=D("3"), limit_price=D("90"))).status == OrderStatus.REJECTED
    market = order(quantity=D("3"), order_type=OrderType.MARKET, limit_price=None)
    assert b.place_order(market).status == OrderStatus.REJECTED              # 300 > 190 available
    assert b.cancel_order(first.client_order_id).status == OrderStatus.CANCELLED
    assert b.reserved_cash() == 0
    assert b.place_order(order(quantity=D("3"), order_type=OrderType.MARKET, limit_price=None)).status \
        == OrderStatus.FILLED


def test_resting_order_fills_against_its_own_reservation():
    b, px = _broker()
    o = order(quantity=D("10"), limit_price=D("99"))                          # reserves all 990
    assert b.place_order(o).status == OrderStatus.SUBMITTED
    px.update(bid=D("98"), ask=D("98"))
    [(filled, ev)] = b.check_resting()
    assert ev.status == OrderStatus.FILLED and b.cash == D("20") and b.resting_orders == {}


def test_paper_broker_never_overspends_under_concurrency():
    import sys
    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)          # switch threads constantly to expose check-then-spend races
    try:
        b, _ = _broker(cash="1000", ask="100")
        mk = lambda: order(quantity=D("1"), order_type=OrderType.MARKET, limit_price=None)
        evs = []
        barrier = threading.Barrier(30)

        def go():
            o = mk()
            barrier.wait()
            evs.append(b.place_order(o))
        threads = [threading.Thread(target=go) for _ in range(30)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(old)
    assert sum(1 for e in evs if e.status == OrderStatus.FILLED) == 10
    assert b.cash == 0 and b.positions[AAPL].quantity == D("10")


# ------------------------------------------------------------------ kill switch: fail-closed reads
class _Kv(dict):
    def get(self, k, default=None):
        return super().get(k, default)

    def put(self, k, v):
        self[k] = v


def test_load_fail_closed_on_missing_unreadable_or_malformed_state():
    class Raises:
        def load(self):
            raise OSError("disk")

    assert load_fail_closed(KvKillSwitchStore(_Kv())).engaged                        # never written
    assert load_fail_closed(Raises()).engaged
    assert load_fail_closed(KvKillSwitchStore(_Kv(kill_switch={"on": "no"}))).engaged
    assert load_fail_closed(KvKillSwitchStore(_Kv(kill_switch=["x"]))).engaged
    assert load_fail_closed(KvKillSwitchStore(_Kv(kill_switch={"on": False}))) == KillState(False, None)


def test_kv_initialize_fresh_and_legacy_then_missing_means_engaged():
    fresh = _Kv()
    KvKillSwitchStore(fresh).initialize(fresh_install=True)
    assert not load_fail_closed(KvKillSwitchStore(fresh)).engaged
    legacy_engaged = _Kv(kill_switch={"on": True, "reason": "old"})
    KvKillSwitchStore(legacy_engaged).initialize(fresh_install=False)
    assert load_fail_closed(KvKillSwitchStore(legacy_engaged)) == KillState(True, "old")   # kept
    del fresh["kill_switch"]                       # record vanished after initialization
    KvKillSwitchStore(fresh).initialize(fresh_install=False)
    assert load_fail_closed(KvKillSwitchStore(fresh)).engaged


class _FakePg:
    """Minimal DB-API connection for titan.kill_switch_state."""

    def __init__(self, row=None, fail=False):
        self.row, self.fail, self.sql = row, fail, []

    def __call__(self):
        if self.fail:
            raise ConnectionError("db down")
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def cursor(self):
        return self

    def execute(self, sql, args=()):
        self.sql.append((sql, args))
        if sql.startswith("INSERT"):
            self.row = (args[0], args[1])

    def fetchone(self):
        return self.row

    def commit(self):
        pass


def test_postgres_kill_store_reads_titan_table_fail_closed():
    assert load_fail_closed(PostgresKillSwitchStore(_FakePg(row=None))).engaged       # no row = engaged
    assert load_fail_closed(PostgresKillSwitchStore(_FakePg(fail=True))).engaged      # DB down = engaged
    pg = _FakePg(row=(True, "drawdown"))
    store = PostgresKillSwitchStore(pg)
    assert load_fail_closed(store) == KillState(True, "drawdown")
    store.save(False, None, "owner")
    assert "titan.kill_switch_state" in pg.sql[-1][0] and pg.sql[-1][1] == (False, None, "owner")
    assert load_fail_closed(store) == KillState(False, None)


# ------------------------------------------------------------------ kill switch: runtime restarts
def _rt(path):
    return CompanyRuntime(path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=7)


def test_runtime_kill_switch_survives_restart_and_fails_closed(tmp_path):
    rt = _rt(tmp_path)
    try:
        assert not rt.state.kill_switch                              # fresh install starts released
        assert rt.store.get("kill_switch")["on"] is False            # ...with an explicit record
        rt.store.exec("DELETE FROM kv WHERE k='kill_switch'")        # record lost / tampered
    finally:
        rt.workforce.shutdown()
    rt2 = _rt(tmp_path)
    try:
        assert rt2.state.kill_switch and "missing" in rt2.state.kill_reason
        rt2.release_kill(rt2.owner_token)
        rt2.store.put("kill_switch", "garbage")                      # corrupt record
    finally:
        rt2.workforce.shutdown()
    rt3 = _rt(tmp_path)
    try:
        assert rt3.state.kill_switch and "unreadable" in rt3.state.kill_reason
    finally:
        rt3.workforce.shutdown()


def test_release_keeps_kill_engaged_when_state_cannot_be_saved(tmp_path, monkeypatch):
    rt = _rt(tmp_path)
    try:
        rt.engage_kill("test")

        def broken(*a, **k):
            raise OSError("disk full")
        monkeypatch.setattr(rt.kill_store, "save", broken)
        with pytest.raises(RuntimeError):
            rt.release_kill(rt.owner_token)
        assert rt.state.kill_switch
    finally:
        rt.workforce.shutdown()


def test_unreachable_postgres_starts_engaged(tmp_path, monkeypatch):
    monkeypatch.setenv("TITAN_DATABASE_URL", "postgresql://titan@127.0.0.1:1/titan")
    rt = _rt(tmp_path)
    try:
        assert rt.state.kill_switch
        with pytest.raises(RuntimeError):            # cannot clear a state it cannot write
            rt.release_kill(rt.owner_token)
    finally:
        rt.workforce.shutdown()


# ------------------------------------------------------------------ Arabic UI on Windows
def test_arabic_ui_served_utf8_rtl_no_store_from_any_cwd(tmp_path, monkeypatch):
    from titan.api.server import create_app
    rt = _rt(tmp_path / "data")
    try:
        monkeypatch.chdir(tmp_path)                  # not the repo: paths must not depend on cwd
        c = TestClient(create_app(rt, start_loop=False))
        for path in ("/", "/commands"):
            r = c.get(path)
            assert r.status_code == 200, path
            assert r.headers["content-type"] == "text/html; charset=utf-8"
            assert r.headers["cache-control"] == "no-store"
            html = r.content.decode("utf-8")         # strict: fails on mis-encoded bytes
            assert '<html lang="ar" dir="rtl">' in html
            assert any("؀" <= ch <= "ۿ" for ch in html)   # Arabic text intact
        js = c.get("/static/hq3d/hq3d.js")
        assert js.headers["content-type"] == "text/javascript; charset=utf-8"
    finally:
        rt.workforce.shutdown()


def test_paper_broker_rejects_duplicate_filled_order_id():
    b, _ = _broker(cash="1000", ask="100")
    req = order(quantity=D("1"), order_type=OrderType.MARKET, limit_price=None)
    first = b.place_order(req)
    assert first.status == OrderStatus.FILLED
    cash_after = b.cash
    duplicate = b.place_order(req)
    assert duplicate.status == OrderStatus.REJECTED
    assert b.cash == cash_after
    assert b.positions[AAPL].quantity == D("1")


def test_legacy_missing_kill_record_migrates_engaged(tmp_path):
    from titan.store.db import Store
    store = Store(tmp_path / "legacy.db")
    try:
        store.exec("INSERT INTO decisions(ts, kind, subject, outcome, detail) VALUES(?,?,?,?,?)",
                   ("2026-01-01T00:00:00+00:00", "startup", "", "ok", "{}"))
        kv = KvKillSwitchStore(store)
        kv.initialize(fresh_install=False)
        state = load_fail_closed(kv)
        assert state.engaged
        assert "legacy" in (state.reason or "")
        assert store.get(kv.MARKER) is True
        # Repeated initialization must never silently release a migrated stop.
        kv.initialize(fresh_install=False)
        assert load_fail_closed(kv).engaged
    finally:
        store._c.close()
