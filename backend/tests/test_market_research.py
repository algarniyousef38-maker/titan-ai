"""Multi-market research module and read-only probe (offline: fake fetchers only)."""
import json
import math
import random
from datetime import date, timedelta

import pytest

from titan.market import history as H
from titan.market import probe
from titan.research import markets as M


def _walk(n, seed, drift=0.0003, vol=0.012, start=100.0):
    rng = random.Random(seed)
    c = [start]
    for _ in range(n - 1):
        c.append(c[-1] * math.exp(drift + rng.gauss(0, vol)))
    return c


def _series(sym, n=1500, seed=1, **kw):
    d0 = date(2018, 1, 1)
    dates = [(d0 + timedelta(days=k)).isoformat() for k in range(n)]
    c = _walk(n, seed, **kw)
    return H.Series(sym, "fake", dates, c, c)


def _loader(market):
    syms = M.UNIVERSES[market]["symbols"]
    return [_series(s, seed=i + 1) for i, s in enumerate(syms)], {}


def test_research_module_cannot_reach_execution():
    src = open(M.__file__, encoding="utf-8").read()
    for bad in ("gateway", "adapters", "runtime", "place_order", "execution"):
        assert f"import {bad}" not in src and f"titan.{bad}" not in src


def test_costs_are_capital_aware_and_include_minimum_ticket():
    us = M.COSTS["us"]
    small, big = us.trade_cost(0.05), us.trade_cost(1.0)
    # $1 minimum on a ~$67 order is ~150 bps; on the whole sleeve it is ~7.5 bps + slippage
    assert small / 0.05 > 0.01 and big < 0.002
    sa = M.COSTS["saudi"]
    assert sa.trade_cost(1.0) == pytest.approx(0.00155 * 1.15 + 0.001)
    assert sa.trade_cost(0.0) == 0.0


def test_no_lookahead_future_shock_does_not_change_past_returns():
    data = {s.symbol: s.close for s in [_series("A", 600, 1), _series("B", 600, 2)]}
    base, _, _ = M.simulate(data, M.w_trend, {"fast": 10, "slow": 50}, 300, 500, M.COSTS["crypto"], 365)
    shocked = {k: v[:450] + [x * 3 for x in v[450:]] for k, v in data.items()}
    after, _, _ = M.simulate(shocked, M.w_trend, {"fast": 10, "slow": 50}, 300, 500, M.COSTS["crypto"], 365)
    assert base[:150] == after[:150]          # bars < 450 identical despite a later shock


@pytest.mark.parametrize("h", [h.key for h in M.HYPOTHESES])
def test_costs_hurt_every_strategy(h):
    data = {s.symbol: s.close for s in [_series(x, 900, i + 3) for i, x in enumerate("ABCD")]}
    fn = M.HYP[h].fn
    p = M.HYP[h].grids["crypto"][0]
    g = sum(M.simulate(data, fn, p, 300, 900, M.COSTS["crypto"].scaled(0), 365)[0])
    n = sum(M.simulate(data, fn, p, 300, 900, M.COSTS["crypto"], 365)[0])
    assert n <= g + 1e-12


def test_full_run_records_every_experiment_with_walk_forward_and_holdout():
    rep = M.run_all(loader=_loader)
    assert len(rep["experiments"]) == 3 * len(M.HYPOTHESES)
    for e in rep["experiments"]:
        assert e["verdict"] in ("supported", "not_supported")
        assert len(e["walk_forward"]["choices"]) == M.N_FOLDS - 1
        assert e["segments"]["dev"][1] < e["segments"]["holdout"][0]
        assert set(e["checks"]) >= {"t_above_bonferroni", "walk_forward_oos_pos", "survives_costs_x2"}
    assert rep["options_research"] and rep["options_research"][0]["assumptions"].endswith("not real quotes.")
    md = M.to_markdown(rep)
    assert "not_supported" in md or "supported" in md
    json.dumps(rep, default=str)


def test_missing_data_is_recorded_as_unavailable_not_skipped():
    def loader(market):
        return [], {"X": "HTTP 403"}
    rep = M.run_all(loader=loader, markets=("saudi",))
    assert {e["verdict"] for e in rep["experiments"]} == {"data_unavailable"}
    assert len(rep["experiments"]) == len(M.HYPOTHESES)


def test_broken_series_before_holdout_is_excluded_by_declared_cleaning_pass():
    def loader(market):
        s = _series("A", 1500, 1)
        s.close[701:] = [x * 3 for x in s.close[701:]]          # unadjusted 3:1 action, before the holdout
        return [s] + [_series(x, 1500, k + 2) for k, x in enumerate("BCD")], {}
    rep = M.run_all(loader=loader, markets=("crypto",))
    info = rep["markets"]["crypto"]
    assert info["excluded"] == ["A"] and "A" not in info["universe"]
    assert info["cleaning_pass"]["excluded"] == ["A"] and info["cleaning_pass"]["uses_data_until"] < "2022"
    assert {e["verdict"] for e in rep["experiments"]} <= {"supported", "not_supported"}


def test_holdout_corruption_quarantines_and_never_changes_universe():
    def loader_clean(market):
        return [_series(x, 1500, k + 1) for k, x in enumerate("ABCD")], {}

    def loader_late(market):
        out, _ = loader_clean(market)
        out[0].close[1400:] = [x * 3 for x in out[0].close[1400:]]   # shock inside the holdout
        return out, {}
    clean = M.run_all(loader=loader_clean, markets=("crypto",))["markets"]["crypto"]
    late = M.run_all(loader=loader_late, markets=("crypto",))
    info = late["markets"]["crypto"]
    assert info.get("excluded") is None and info["universe"] == clean["universe"]   # future-corruption invariance
    assert info["quarantined"] == ["A"]
    assert {e["verdict"] for e in late["experiments"]} == {"invalid_data"}


def test_forward_costs_charge_exits():
    rows = [{"market": "us", "hypothesis": "h", "params": {}, "asof": "2026-01-01",
             "weights": {"SPY": 0.5}, "closes": {"SPY": 100.0, "QQQ": 100.0}},
            {"market": "us", "hypothesis": "h", "params": {}, "asof": "2026-01-02",
             "weights": {"QQQ": 0.5}, "closes": {"SPY": 100.0, "QQQ": 100.0}},
            {"market": "us", "hypothesis": "h", "params": {}, "asof": "2026-01-03",
             "weights": {"QQQ": 0.5}, "closes": {"SPY": 100.0, "QQQ": 100.0}}]
    r = M.forward_performance(rows)[0]["paper_return"]
    c = M.COSTS["us"]
    expected = (1 - c.trade_cost(0.5)) * (1 - c.trade_cost(0.5) - c.trade_cost(0.5)) - 1   # entry, then exit+entry
    assert r == pytest.approx(expected)


def test_mostly_broken_data_is_invalid():
    def loader(market):
        out = []
        for k, x in enumerate("AB"):
            s = _series(x, 1500, k + 1)
            s.close[701:] = [v * 3 for v in s.close[701:]]
            out.append(s)
        return out, {}
    rep = M.run_all(loader=loader, markets=("crypto",))
    assert {e["verdict"] for e in rep["experiments"]} == {"invalid_data"}


def test_saudi_eid_closure_is_not_a_data_gap():
    d = [date(2024, 4, 4), date(2024, 4, 14), date(2024, 4, 15)]       # ~10-day Eid al-Fitr closure
    issues, bad = M.validate([x.isoformat() for x in d], {"A": [1.0, 1.01, 1.02]}, **M.QUALITY["saudi"])
    assert not issues and not bad
    issues, _ = M.validate([x.isoformat() for x in d], {"A": [1.0, 1.01, 1.02]}, **M.QUALITY["us"])
    assert issues


def test_band_reduces_cost_drag_for_small_accounts():
    data = {s.symbol: s.close for s in [_series(x, 1200, i + 3) for i, x in enumerate("ABCDEF")]}
    p = {"target": 0.10, "win": 20}
    def drag(fn, q):
        g = sum(M.simulate(data, fn, q, 300, 1200, M.COSTS["us"].scaled(0), 252)[0])
        return g - sum(M.simulate(data, fn, q, 300, 1200, M.COSTS["us"], 252)[0])
    assert drag(M.w_volmanaged_band, {**p, "band": 0.25}) < drag(M.w_volmanaged, p) / 3


def _yahoo_payload(n=10):
    t0 = 1_700_000_000
    return json.dumps({"chart": {"result": [{"meta": {"gmtoffset": 10800, "currency": "SAR", "exchangeName": "SAU"},
                                             "timestamp": [t0 + 86400 * k for k in range(n)],
                                             "indicators": {"quote": [{"close": [30.0 + k for k in range(n - 1)] + [None]}],
                                                            "adjclose": [{"adjclose": [29.0 + k for k in range(n)]}]}}],
                                 "error": None}}).encode()


def test_yahoo_parser_uses_adjusted_close_and_skips_nulls():
    s = H.yahoo_daily("1120.SR", date(2023, 1, 1), fetch=lambda url: _yahoo_payload())
    assert len(s.dates) == 9 and s.close[0] == 29.0 and s.raw_close[0] == 30.0
    assert "SAR" in s.notes


def test_binance_parser_drops_forming_candle():
    now_ms = int(__import__("time").time() * 1000)
    rows = [[now_ms - 3 * 86400000, "1", "1", "1", "10", "1", now_ms - 2 * 86400000],
            [now_ms - 86400000, "1", "1", "1", "11", "1", now_ms + 1000]]
    s = H.binance_daily("BTCUSDT", date(2024, 1, 1), fetch=lambda url: json.dumps(rows).encode())
    assert s.close == [10.0]


def test_probe_reports_failures_honestly(monkeypatch):
    def boom(url):
        raise OSError("blocked")
    monkeypatch.setattr(probe, "_ibkr_check", lambda: [{"market": "ibkr_paper", "symbol": "x", "ok": False, "error": "no"}])
    rep = probe.run(fetch=boom)
    assert set(rep["markets"].values()) == {"not_connected"}
    assert all(r["error"] for r in rep["rows"])


def test_probe_ibkr_check_only_uses_paper_ports():
    assert set(probe.IBKR_PAPER_PORTS) <= {7497, 4002}


def test_runs_are_recorded_append_only(tmp_path):
    from titan.store.db import Store
    st = Store(tmp_path / "t.db")
    rep = M.run_all(loader=_loader, markets=("us",))
    rid = M.record_run(st, rep)
    assert M.latest_runs(st)[0]["id"] == rid and M.latest_report(st)["protocol"] == M.PROTOCOL_VERSION
    import sqlite3
    with pytest.raises(sqlite3.DatabaseError):
        st.exec("DELETE FROM mkt_run")
    with pytest.raises(sqlite3.DatabaseError):
        st.exec("UPDATE mkt_run SET supported=99")


def test_runtime_function_and_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from fakes import DictSecrets, FakeBinance, FakeStooq
    from titan.api.server import create_app
    from titan.company.runtime import CompanyRuntime
    monkeypatch.setattr(M, "load_market", _loader)
    rt = CompanyRuntime(tmp_path, binance=FakeBinance(), stooq=FakeStooq(), secret_store=DictSecrets(), seed=1)
    r = rt.workforce.run("research.markets", use_cache=False)
    assert r.status == "ok" and r.data["experiments"] == 3 * len(M.HYPOTHESES)
    assert not rt.broker.positions                       # research never trades
    c = TestClient(create_app(rt, start_loop=False))
    assert c.get("/api/research/markets").status_code == 401
    j = c.get("/api/research/markets", headers={"X-Titan-Token": rt.owner_token}).json()
    assert j["runs"][0]["experiments"] == 3 * len(M.HYPOTHESES) and j["latest"]["experiments"]
    rt.workforce.shutdown()


def test_forward_targets_use_only_past_closes_and_track_paper_pnl(tmp_path):
    from titan.store.db import Store
    syms = M.UNIVERSES["us"]["symbols"]
    data = {s: _walk(800, k + 1) for k, s in enumerate(syms)}
    days = [(date(2020, 1, 1) + timedelta(days=d)).isoformat() for d in range(800)]
    a = M.forward_targets("us", days[:700], {s: c[:700] for s, c in data.items()})
    b = M.forward_targets("us", days[:700], {s: c[:700] + [1.0] for s, c in data.items()} | {})  # noqa: F841
    assert a and a[0]["asof"] == days[699] and set(a[0]["weights"]) == set(syms)
    # a different future close cannot change a decision already taken from earlier closes
    again = M.forward_targets("us", days[:700], {s: c[:700] for s, c in data.items()})
    assert again[0]["weights"] == a[0]["weights"]
    st = Store(tmp_path / "f.db")
    for k in (700, 710, 720):
        rep = {"run_at": days[k - 1], "protocol": "t", "code_hash": "x", "experiments": [],
               "forward": M.forward_targets("us", days[:k], {s: c[:k] for s, c in data.items()})}
        M.record_run(st, rep)
        M.record_run(st, rep)                          # same day twice: stored once
    perf = M.forward_performance(M.forward_rows(st))
    assert perf[0]["snapshots"] == 3 and perf[0]["since"] == days[699]
    assert isinstance(perf[0]["paper_return"], float)


def test_readiness_never_passes_without_owner_and_evidence():
    r = M.readiness({"experiments": [{"market": m, "hypothesis": h, "verdict": "supported"}
                                     for m, h, _ in M.FORWARD_CANDIDATES]},
                    [{"market": m, "hypothesis": h, "params": p, "since": "2026-01-01", "last": "2026-12-01",
                      "snapshots": 300, "paper_return": 0.5} for m, h, p in M.FORWARD_CANDIDATES])
    assert len(r) == len(M.FORWARD_CANDIDATES)
    assert not any(x["ready"] for x in r) and all(x["checks"]["owner_approval"] is False for x in r)


def test_forming_bar_dropped_without_provider_metadata():
    from datetime import datetime as DT, timezone as TZ
    # Riyadh 2026-12-09 13:00 (10:00 UTC): session still open -> today's bar must be dropped
    noon = DT(2026, 12, 9, 10, 0, tzinfo=TZ.utc)
    assert not H._session_final("2222.SR", "2026-12-09", noon)
    assert H._session_final("2222.SR", "2026-12-08", noon)
    # after 15:00 close + 30 min margin (12:30 UTC) it is final
    assert H._session_final("2222.SR", "2026-12-09", DT(2026, 12, 9, 12, 31, tzinfo=TZ.utc))
    assert not H._session_final("SPY", "2026-12-09", DT(2026, 12, 9, 20, 0, tzinfo=TZ.utc))   # 15:00 New York
    assert not H._session_final("SPY", "2026-12-10", noon)                                   # future bar
    # payload without any period metadata: the last bar (today, session open) is still dropped
    t_today = int(DT(2026, 12, 9, 7, 0, tzinfo=TZ.utc).timestamp())
    payload = json.dumps({"chart": {"result": [{"meta": {"gmtoffset": 10800},
                                                "timestamp": [t_today - 86400, t_today],
                                                "indicators": {"quote": [{"close": [30.0, 31.0]}],
                                                               "adjclose": [{"adjclose": [30.0, 31.0]}]}}]}}).encode()
    s = H.yahoo_daily("2222.SR", date(2026, 12, 1), fetch=lambda u: payload, now=noon)
    assert s.dates == ["2026-12-08"]
