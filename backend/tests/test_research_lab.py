import ast
import pathlib

import pytest
from fakes import DictSecrets, FakeBinance, FakeStooq, daily

from titan.research import lab


def _ds(n=700):
    fb = daily(FakeBinance(), n)
    return lab.dataset_from_bars({s: fb.klines(s, "1d") for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")},
                                 "1d", "fake")


def test_lab_cannot_reach_execution():
    src = pathlib.Path(lab.__file__).read_text(encoding="utf-8")
    mods = {n.module for n in ast.walk(ast.parse(src)) if isinstance(n, ast.ImportFrom) and n.module} | \
           {a.name for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Import) for a in n.names}
    assert not any(m and ("execution" in m or "adapters" in m or "runtime" in m or "risk" in m) for m in mods)


def test_dataset_is_hashed_and_deterministic():
    a, b = _ds(), _ds()
    assert a["hash"] == b["hash"] and a["bars"] == 700 and a["gaps"] == 0


def test_experiment_uses_holdout_baselines_and_counts_trials():
    ds = _ds()
    r = lab.run_experiment("ts_trend", ds, seed=1)
    assert r.verdict in ("supported", "not_supported")
    assert r.trials == 3 and r.chosen in lab.HYP["ts_trend"].grid
    assert all(f["hi"] <= int(700 * 0.8) for f in r.folds)          # validation never touches holdout
    assert "buy_hold" in r.baselines and "cash" in r.baselines
    assert set(r.stress) == {"fees_x2", "fees_x3", "delay_1_bar", "missing_5pct_bars"}
    r2 = lab.run_experiment("ts_trend", ds, seed=1, prior_trials=r.trials)
    assert r2.holdout["t_needed_after_trials"] > r.holdout["t_needed_after_trials"]


def test_unavailable_and_insufficient():
    assert lab.run_experiment("value_factor", _ds()).verdict == "unavailable"
    assert lab.run_experiment("ts_trend", _ds(150)).verdict == "insufficient_data"


def test_costs_hurt():
    ds = _ds()
    p = {"fast": 5, "slow": 30}
    r0 = lab.metrics(lab.ts_trend(ds["closes"], p, 200, 700, 0.0)[0])["total"]
    r1 = lab.metrics(lab.ts_trend(ds["closes"], p, 200, 700, 0.01)[0])["total"]
    assert r1 < r0


def test_ledger_append_only_and_runtime_function(tmp_path):
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(tmp_path, binance=daily(FakeBinance()), stooq=FakeStooq(), secret_store=DictSecrets(), seed=2)
    res = rt.workforce.run("research.run", use_cache=False, seed=5)
    assert res.status == "ok" and len(res.data["verdicts"]) == len(lab.CATALOG)
    assert rt.store.one("SELECT COUNT(*) FROM lab_experiment") == len(lab.CATALOG)
    with pytest.raises(Exception):
        rt.store.exec("UPDATE lab_experiment SET verdict='supported'")
    from fastapi.testclient import TestClient
    from titan.api.server import create_app
    c = TestClient(create_app(rt, start_loop=False))
    j = c.get("/api/research", headers={"X-Titan-Token": rt.owner_token}).json()
    assert len(j["catalog"]) == len(lab.CATALOG) and j["experiments"] and j["datasets"]
    assert len(j["markets"]) == 6 and j["ranking"] and j["ranking"][0]["hypothesis"]
    rt.workforce.shutdown()


# ---- #11 review: holdout reuse and paired benchmark evidence ----------------
from titan.store.db import Store  # noqa: E402


def _store(tmp_path):
    s = Store(tmp_path / "lab.db")
    s._c.executescript(lab.LAB_SCHEMA)
    return s


def _force_pass(monkeypatch):
    """Make every criterion pass so only the holdout gate decides the verdict."""
    real = lab.run_experiment

    def fake(hkey, ds, **kw):
        r = real(hkey, ds, **kw)
        if r.verdict in ("unavailable", "insufficient_data"):
            return r
        r.holdout["criteria_met"] = True
        r.verdict = "supported" if kw.get("mode", "confirmatory") == "confirmatory" else "exploratory"
        return r
    monkeypatch.setattr(lab, "run_experiment", fake)


def _open(s, ds, batch, hyps=("ts_trend", "ts_trend_volregime", "xs_momentum", "pairs_btc_eth")):
    lab.save_dataset(s, ds)
    lab.open_batch(s, ds, list(hyps), batch)


def test_repeat_runs_cannot_issue_fresh_supported(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")
    first = lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    assert first.verdict == "supported" and first.holdout["mode"] == "confirmatory"
    # same planned batch may evaluate the other manifest hypotheses on the same holdout
    assert lab.run_and_record(s, ds, "xs_momentum", seed=1, batch="b1").verdict == "supported"
    # a later batch with a changed seed is exploratory on the same period
    _open(s, ds, "b2")
    again = lab.run_and_record(s, ds, "ts_trend", seed=99, batch="b2")
    assert again.verdict == "exploratory" and again.holdout["mode"] == "exploratory"
    assert lab.run_and_record(s, ds, "ts_trend_volregime", seed=3, batch="b2").verdict == "exploratory"
    # process restart: new Store object on the same file keeps the ledger
    s2 = Store(tmp_path / "lab.db")
    _open(s2, ds, "b4")
    assert lab.run_and_record(s2, ds, "ts_trend", seed=5, batch="b4").verdict == "exploratory"
    with pytest.raises(Exception):
        s2.exec("DELETE FROM lab_holdout_access")
    with pytest.raises(Exception):
        s2.exec("UPDATE lab_batch SET hypotheses='[]'")


def test_later_unseen_period_can_confirm(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s = _store(tmp_path)
    fb = daily(FakeBinance(), 700)
    bars = {x: fb.klines(x, "1d") for x in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")}
    old = lab.dataset_from_bars({k: v[:600] for k, v in bars.items()}, "1d", "fake")
    old_t_end = old["end"]
    _open(s, old, "b1")
    lab.run_and_record(s, old, "ts_trend", seed=1, batch="b1")
    new = lab.dataset_from_bars(bars, "1d", "fake")   # same series plus 100 later, unseen bars
    _open(s, new, "b2")
    plan = lab.holdout_plan(s, new, batch="b2", hkey="ts_trend")
    assert plan["mode"] == "confirmatory" and new["t"][plan["hold_lo"]] > old_t_end
    r = lab.run_and_record(s, new, "ts_trend", seed=1, batch="b2")
    assert r.verdict == "supported" and r.holdout["holdout_bars"][0] == plan["hold_lo"]


def test_same_batch_repeat_is_exploratory(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")
    assert lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1").verdict == "supported"
    assert lab.run_and_record(s, ds, "ts_trend", seed=2, batch="b1").verdict == "exploratory"


def test_unplanned_hypothesis_added_to_existing_batch_is_exploratory(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1", hyps=("ts_trend",))
    assert lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1").verdict == "supported"
    assert lab.run_and_record(s, ds, "xs_momentum", seed=1, batch="b1").verdict == "exploratory"
    # re-opening the batch cannot widen its manifest
    assert lab.open_batch(s, ds, ["ts_trend", "xs_momentum"], "b1")["hypotheses"] == ["ts_trend"]


def test_no_manifest_is_exploratory(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    lab.save_dataset(s, ds)
    assert lab.run_and_record(s, ds, "ts_trend", seed=1, batch="adhoc").verdict == "exploratory"


def test_changed_symbol_universe_cannot_reuse_holdout(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")
    lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    fb = daily(FakeBinance(), 700)
    subset = lab.dataset_from_bars({k: fb.klines(k, "1d") for k in ("BTCUSDT", "ETHUSDT")}, "1d", "fake")
    _open(s, subset, "b2")
    assert lab.run_and_record(s, subset, "ts_trend", seed=2, batch="b2").verdict == "exploratory"


def test_failed_evaluation_reserves_holdout(tmp_path, monkeypatch):
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted evaluation")
    monkeypatch.setattr(lab, "run_experiment", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    _open(s, ds, "b2")
    assert lab.holdout_plan(s, ds, batch="b2", hkey="ts_trend")["mode"] == "exploratory"
    assert lab.holdout_plan(s, ds, batch="b1", hkey="ts_trend")["mode"] == "exploratory"


def test_two_connections_cannot_both_get_confirmatory(tmp_path, monkeypatch):
    """Race: two processes plan the same fresh holdout; the IMMEDIATE transaction serializes
    plan + reservation, so only the first can be confirmatory."""
    _force_pass(monkeypatch)
    import threading
    s0, ds = _store(tmp_path), _ds()
    _open(s0, ds, "A", hyps=("ts_trend",))
    _open(s0, ds, "B", hyps=("ts_trend",))
    a, b = Store(tmp_path / "lab.db"), Store(tmp_path / "lab.db")
    real_plan = lab.holdout_plan
    gate = threading.Barrier(2, timeout=1)

    def slow_plan(*args, **kw):
        p = real_plan(*args, **kw)
        try:
            gate.wait()          # both would have planned "fresh" without serialization
        except threading.BrokenBarrierError:
            pass
        return p
    monkeypatch.setattr(lab, "holdout_plan", slow_plan)
    out = {}
    ts = [threading.Thread(target=lambda st, bt: out.__setitem__(bt, lab.run_and_record(st, ds, "ts_trend", 1, bt).verdict),
                           args=(st, bt)) for st, bt in ((a, "A"), (b, "B"))]
    [t.start() for t in ts]
    [t.join(20) for t in ts]
    assert sorted(out.values()) == ["exploratory", "supported"], out


def test_interrupted_batch_resumes_without_duplicates(tmp_path):
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(tmp_path, binance=daily(FakeBinance()), stooq=FakeStooq(), secret_store=DictSecrets(), seed=2)
    real = lab.run_experiment
    calls = {"n": 0}

    def crash_on_second(*a, **k):          # dies after the 2nd hypothesis reserved its holdout
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("power cut")
        return real(*a, **k)
    lab.run_experiment = crash_on_second
    try:
        res = rt.workforce.run("research.run", use_cache=False, seed=5)
    finally:
        lab.run_experiment = real
    assert res.status == "error"
    rt.workforce.shutdown()
    rt2 = CompanyRuntime(tmp_path, binance=daily(FakeBinance()), stooq=FakeStooq(), secret_store=DictSecrets(), seed=2)
    res2 = rt2.workforce.run("research.run", use_cache=False, seed=6)
    assert res2.status == "ok" and "skipped" not in res2.data
    hyps = [r["hypothesis"] for r in rt2.store.q("SELECT hypothesis FROM lab_experiment")]
    assert len(hyps) == len(set(hyps)) == len(lab.CATALOG)         # every hypothesis once, no duplicates
    assert res2.data["verdicts"].get("ts_trend_volregime") == "exploratory"   # reserved before the crash
    assert rt2.workforce.run("research.run", use_cache=False, seed=7).data.get("skipped")


def test_legacy_experiments_are_backfilled_as_seen(tmp_path):
    s, ds = _store(tmp_path), _ds()
    lab.save_dataset(s, ds)
    lab.record(s, ds, lab.run_experiment("ts_trend", ds, seed=1), 1)      # pre-ledger style record
    assert lab.backfill_legacy_access(s) == 1 and lab.backfill_legacy_access(s) == 0
    assert lab.holdout_plan(s, ds, batch="new")["mode"] == "exploratory"


def test_paired_excess_ci_is_required(tmp_path):
    ds = _ds()
    r = lab.run_experiment("ts_trend", ds, seed=1)
    lo, hi = r.holdout["excess_vs_bh_ci95_ann"]
    assert lo <= hi and "disclosure" in r.holdout
    if lo <= 0:
        assert r.verdict != "supported"


def test_research_run_skips_unchanged_dataset(tmp_path):
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(tmp_path, binance=daily(FakeBinance()), stooq=FakeStooq(), secret_store=DictSecrets(), seed=2)
    rt.workforce.run("research.run", use_cache=False, seed=5)
    n = rt.store.one("SELECT COUNT(*) FROM lab_experiment")
    again = rt.workforce.run("research.run", use_cache=False, seed=6)
    assert again.data.get("skipped") and rt.store.one("SELECT COUNT(*) FROM lab_experiment") == n


def test_invalid_data_is_rejected_before_holdout_access(tmp_path):
    s, ds = _store(tmp_path), _ds()
    bad = dict(ds, closes={k: list(v) for k, v in ds["closes"].items()})
    bad["closes"]["BTCUSDT"][400] *= 3                    # bad tick
    bad["closes"]["ETHUSDT"][100:110] = [bad["closes"]["ETHUSDT"][100]] * 10   # stale feed
    probs = lab.validate_dataset(bad)
    assert any("BTCUSDT" in p for p in probs) and any("ETHUSDT" in p for p in probs)
    assert lab.validate_dataset(ds) == []
    _open(s, bad, "b1")
    assert lab.run_and_record(s, bad, "ts_trend", seed=1, batch="b1").verdict == "invalid_data"
    assert s.one("SELECT COUNT(*) FROM lab_holdout_access") == 0


def test_scorecard_and_preregistered_acceptance():
    ds = _ds()
    r = lab.run_experiment("ts_trend", ds, seed=1)
    c = r.holdout["scorecard"]
    for k in ("sharpe", "sortino", "ann_vol", "max_dd", "fold_positive_frac", "grid_median_score",
              "regime_low_vol_sharpe", "regime_high_vol_sharpe", "checks", "acceptance_version"):
        assert k in c
    assert 0 <= c["fold_positive_frac"] <= 1 and c["ann_vol"] >= 0
    assert set(c["checks"]) == {"fold_stability", "param_sensitivity", "regimes", "drawdown", "activity"}
    # eligible for paper only if supported AND every pre-registered check passes
    assert r.holdout["paper_stage_eligible"] == (r.verdict == "supported" and all(c["checks"].values()))
    ex = lab.run_experiment("ts_trend", ds, seed=1, mode="exploratory")
    assert ex.holdout["paper_stage_eligible"] is False


def test_vol_proxy_has_no_lookahead():
    ds = _ds()
    v1 = lab._vol_proxy(ds["closes"], ds["bars"])
    shocked = {k: list(x) for k, x in ds["closes"].items()}
    for k in shocked:
        shocked[k][500] *= 1.3                       # change the future
    v2 = lab._vol_proxy(shocked, ds["bars"])
    assert v1[:501] == v2[:501]                      # value at i uses bars < i only


@pytest.mark.parametrize("hk", ["vol_managed", "st_reversal", "ts_trend", "xs_momentum"])
def test_generators_have_no_lookahead_and_are_long_only(hk):
    ds = _ds()
    gen, p = lab.GENERATORS[hk], lab.HYP[hk].grid[0]
    base, _, expo = gen(ds["closes"], p, 200, 700, 0.0015)
    shocked = {k: list(v) for k, v in ds["closes"].items()}
    for k in shocked:
        shocked[k][650] *= 0.5
    after, _, _ = gen(shocked, p, 200, 700, 0.0015)
    cut = 650 - 200 - (len(base) - len(after))
    assert base[:cut - 1] == after[:cut - 1]              # returns before the shocked bar are unchanged
    assert 0.0 <= expo <= 1.0


def test_new_hypotheses_run_and_catalog_additions_only(tmp_path, monkeypatch):
    from titan.company.runtime import CompanyRuntime
    rt = CompanyRuntime(tmp_path, binance=daily(FakeBinance()), stooq=FakeStooq(), secret_store=DictSecrets(), seed=2)
    for hk in ("vol_managed", "st_reversal"):
        r = lab.run_experiment(hk, _ds(), seed=1)
        assert r.verdict in ("supported", "not_supported") and "scorecard" in r.holdout
    first = rt.workforce.run("research.run", use_cache=False, seed=5)
    assert set(first.data["verdicts"]) == {h.key for h in lab.CATALOG}
    # simulate a catalog extension on the same dataset: only the new hypothesis is evaluated
    extra = lab.Hypothesis("ts_trend_fast", "x", "x", "x", "x", "x", "x", ("crypto_daily",), True, ({"fast": 3, "slow": 15},))
    monkeypatch.setattr(lab, "CATALOG", lab.CATALOG + (extra,))
    monkeypatch.setitem(lab.HYP, "ts_trend_fast", extra)
    monkeypatch.setitem(lab.GENERATORS, "ts_trend_fast", lab.GENERATORS["ts_trend"])
    monkeypatch.setattr(lab, "CATALOG_VERSION", "v-test")
    second = rt.workforce.run("research.run", use_cache=False, seed=6)
    assert list(second.data["verdicts"]) == ["ts_trend_fast"]
    assert second.data["verdicts"]["ts_trend_fast"] == "exploratory"      # same, already exposed holdout


def test_exposure_matched_benchmark_reported():
    r = lab.run_experiment("vol_managed", _ds(), seed=1)
    lo, hi = r.holdout["excess_vs_matched_ci95_ann"]
    assert 0 < r.holdout["matched_exposure"] <= 1 and lo <= hi


# ---- ported from PR #12 (ChatGPT research-integrity): same guarantees, current batch API
def test_same_batch_repeat_is_exploratory(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")
    assert lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1").verdict == "supported"
    assert lab.run_and_record(s, ds, "ts_trend", seed=2, batch="b1").verdict == "exploratory"


def test_changed_symbol_universe_cannot_reuse_holdout(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")
    lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    fb = daily(FakeBinance(), 700)
    subset = lab.dataset_from_bars({k: fb.klines(k, "1d") for k in ("BTCUSDT", "ETHUSDT")}, "1d", "fake")
    _open(s, subset, "b2", hyps=("ts_trend",))
    assert lab.run_and_record(s, subset, "ts_trend", seed=2, batch="b2").verdict == "exploratory"


def test_failed_evaluation_reserves_holdout(tmp_path, monkeypatch):
    s, ds = _store(tmp_path), _ds()
    _open(s, ds, "b1")

    def fail(*args, **kwargs):
        raise RuntimeError("interrupted evaluation")
    monkeypatch.setattr(lab, "run_experiment", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    assert lab.holdout_plan(s, ds, batch="b2")["mode"] == "exploratory"
