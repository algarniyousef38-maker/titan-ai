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
