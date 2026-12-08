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


def test_repeat_runs_cannot_issue_fresh_supported(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    lab.save_dataset(s, ds)
    first = lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    assert first.verdict == "supported" and first.holdout["mode"] == "confirmatory"
    # same batch (pre-planned catalog run) may evaluate other hypotheses on the same holdout
    assert lab.run_and_record(s, ds, "xs_momentum", seed=1, batch="b1").verdict == "supported"
    # a later batch with a changed seed is exploratory on the same period
    again = lab.run_and_record(s, ds, "ts_trend", seed=99, batch="b2")
    assert again.verdict == "exploratory" and again.holdout["mode"] == "exploratory"
    # a different (revised) hypothesis in a later batch is also blocked
    assert lab.run_and_record(s, ds, "ts_trend_volregime", seed=3, batch="b3").verdict == "exploratory"
    # process restart: new Store object on the same file keeps the ledger
    s2 = Store(tmp_path / "lab.db")
    assert lab.run_and_record(s2, ds, "ts_trend", seed=5, batch="b4").verdict == "exploratory"
    with pytest.raises(Exception):
        s2.exec("DELETE FROM lab_holdout_access")


def test_later_unseen_period_can_confirm(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s = _store(tmp_path)
    fb = daily(FakeBinance(), 700)
    bars = {x: fb.klines(x, "1d") for x in ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT")}
    old = lab.dataset_from_bars({k: v[:600] for k, v in bars.items()}, "1d", "fake")
    old_t_end = old["end"]
    lab.run_and_record(s, old, "ts_trend", seed=1, batch="b1")
    new = lab.dataset_from_bars(bars, "1d", "fake")   # same series plus 100 later, unseen bars
    plan = lab.holdout_plan(s, new, batch="b2")
    assert plan["mode"] == "confirmatory" and new["t"][plan["hold_lo"]] > old_t_end
    r = lab.run_and_record(s, new, "ts_trend", seed=1, batch="b2")
    assert r.verdict == "supported" and r.holdout["holdout_bars"][0] == plan["hold_lo"]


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


def test_same_batch_repeat_is_exploratory(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    lab.save_dataset(s, ds)
    assert lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1").verdict == "supported"
    assert lab.run_and_record(s, ds, "ts_trend", seed=2, batch="b1").verdict == "exploratory"


def test_changed_symbol_universe_cannot_reuse_holdout(tmp_path, monkeypatch):
    _force_pass(monkeypatch)
    s, ds = _store(tmp_path), _ds()
    lab.save_dataset(s, ds)
    lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    fb = daily(FakeBinance(), 700)
    subset = lab.dataset_from_bars(
        {k: fb.klines(k, "1d") for k in ("BTCUSDT", "ETHUSDT")}, "1d", "fake")
    lab.save_dataset(s, subset)
    assert lab.run_and_record(s, subset, "ts_trend", seed=2, batch="b2").verdict == "exploratory"


def test_failed_evaluation_reserves_holdout(tmp_path, monkeypatch):
    s, ds = _store(tmp_path), _ds()
    lab.save_dataset(s, ds)
    def fail(*args, **kwargs):
        raise RuntimeError("interrupted evaluation")
    monkeypatch.setattr(lab, "run_experiment", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        lab.run_and_record(s, ds, "ts_trend", seed=1, batch="b1")
    assert lab.holdout_plan(s, ds, batch="b2")["mode"] == "exploratory"
