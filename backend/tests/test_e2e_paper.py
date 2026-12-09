"""End-to-end paper workflow under failure: outages, stale/wide quotes, missing bars,
restart with an open position, kill switch + flatten + restart. Paper only."""
from __future__ import annotations

import threading
from dataclasses import asdict
from datetime import timedelta

import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq

import titan.company.runtime as R
from titan.company.runtime import CompanyRuntime
from titan.company.workforce import TaskResult

GOOD_BT = {"out_of_sample": {"trades": 12, "profit_factor": 1.4, "max_drawdown": 0.04},
           "in_sample": {"sharpe": 1.0, "trades": 30}}


def _rt(path, fb=None, secrets=None):
    return CompanyRuntime(path, binance=fb or FakeBinance(), stooq=FakeStooq(), secret_store=secrets or DictSecrets(), seed=4)


@pytest.fixture
def approve(monkeypatch):
    """Board says yes and backtest looks healthy, so only deterministic gates decide."""
    monkeypatch.setattr(R, "run_board", lambda *a, **k: {"approved": True, "yes": 5})

    def patch(rt):
        orig = rt.workforce.run

        def run(fn, use_cache=True, **kw):
            if fn == "quant.backtest":
                return TaskResult(fn, "BKT-1", "ok", GOOD_BT)
            return orig(fn, use_cache, **kw)
        monkeypatch.setattr(rt.workforce, "run", run)
        return rt
    return patch


def _sig(rt, sym="BTCUSDT", bar="b1"):
    px = float(rt.quotes[sym].ask)
    return {"action": "buy", "stop": px * 0.98, "take": px * 1.05, "bar_ts": bar}


def _enter(rt, sym="BTCUSDT", bar="b1"):
    sid, params, _ = rt.registry.champion()
    return rt._try_entry(sym, _sig(rt, sym, bar), asdict(params), sid)


def test_feed_outage_never_crashes_and_recovers(tmp_path):
    fb = FakeBinance()
    rt = _rt(tmp_path, fb)
    good_q, good_k = fb.quote, fb.klines

    def down(*a, **k):
        raise ConnectionError("simulated outage")
    fb.quote = fb.klines = down
    stop = threading.Event()
    th = threading.Thread(target=rt.run_forever, kwargs={"every_s": 0, "stop": stop}, daemon=True)
    th.start()
    th.join(1.0)
    stop.set(); th.join(5)
    assert not rt.positions() and not rt.store.q("SELECT * FROM orders")
    assert rt.store.one("SELECT COUNT(*) FROM errors") > 0          # outage recorded, not hidden
    fb.quote, fb.klines = good_q, good_k
    log = rt.cycle()                                                   # recovers on the next cycle
    assert log["quotes_ok"] == len(R.WATCHLIST)
    rt.workforce.shutdown()


def test_stale_quote_is_refused_by_risk(tmp_path, approve):
    rt = approve(_rt(tmp_path))
    rt.cycle()
    q = rt.quotes["BTCUSDT"]
    rt.quotes["BTCUSDT"] = type(q)(q.instrument, q.bid, q.ask, q.last, q.ts - timedelta(seconds=120), q.source,
                                   q.is_delayed)
    out = _enter(rt)
    assert out.get("status") != "filled" and not rt.positions(), out
    rt.workforce.shutdown()


def test_wide_spread_is_refused_by_risk(tmp_path, approve):
    rt = approve(_rt(tmp_path, FakeBinance(spread_bps=80)))
    rt.cycle()
    out = _enter(rt)
    assert out.get("status") != "filled" and not rt.positions(), out
    rt.workforce.shutdown()


def test_missing_bars_are_flagged(tmp_path):
    fb = FakeBinance()
    good = fb.klines
    fb.klines = lambda s, interval="15m", limit=1000: [b for i, b in enumerate(good(s, interval, limit)) if i % 50 != 7]
    rt = _rt(tmp_path, fb)
    rt.cycle()
    ok, issue = rt.bars_ok["BTCUSDT"]
    assert not ok and "gaps" in issue
    rt.workforce.shutdown()


def test_restart_with_open_position_recovers_book(tmp_path, approve):
    sec = DictSecrets()
    rt = approve(_rt(tmp_path, secrets=sec))
    rt.cycle()
    out = _enter(rt)
    assert out.get("status") == "filled", out
    pos_before = rt.positions()
    rt.workforce.shutdown()
    rt2 = approve(_rt(tmp_path, secrets=sec))                 # process restart
    assert [p["symbol"] for p in rt2.positions()] == [p["symbol"] for p in pos_before]
    assert abs(rt2.positions()[0]["qty"] - pos_before[0]["qty"]) < 1e-12
    rt2.workforce.run("market.scan", use_cache=False, symbol="BTCUSDT")
    # same bar is not re-entered after restart
    assert _enter(rt2).get("skipped")
    rt2.workforce.shutdown()


def test_kill_flatten_restart(tmp_path, approve):
    sec = DictSecrets()
    rt = approve(_rt(tmp_path, secrets=sec))
    rt.cycle()
    assert _enter(rt).get("status") == "filled"
    rt.engage_kill("e2e test")
    closed = rt.flatten_all("e2e test")
    assert closed and all(c["approved"] for c in closed) and not rt.positions()
    rt.workforce.shutdown()
    rt2 = approve(_rt(tmp_path, secrets=sec))
    assert rt2.state.kill_switch and not rt2.positions()
    rt2.cycle()
    assert _enter(rt2, bar="b2").get("skipped") == "kill switch engaged"
    assert len(rt2.store.get(rt2.k("closed_trades"), [])) == 1
    rt2.workforce.shutdown()
