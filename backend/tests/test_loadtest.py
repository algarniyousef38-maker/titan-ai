from titan.loadtest import run


def test_loadtest_small(tmp_path):
    r = run(tasks=400, workers=4, data=str(tmp_path), io_ms=1)
    assert r["registered"] == 100_000 and r["ok"] == 400
    assert 1 <= r["peak_active"] <= 4 and r["distinct_agents_used"] > 1
