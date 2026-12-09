"""A database seeded by an older org chart must be re-aligned on start, so a
role added later (research_scientist) gets agents and its tasks run."""
from titan.company.departments import all_roles
from titan.company.workforce import Workforce, seed_registry
from titan.store.db import Store


def _old_registry(store: Store) -> None:
    # Simulate v0.2.0: same total, but research_scientist rows belong to another role.
    seed_registry(store)
    store.exec("UPDATE agents SET role='old_role', function='old.fn', tasks_done=5 WHERE role='research_scientist'")
    store.exec("UPDATE agents SET tasks_done=7 WHERE id=1")


def test_seed_registry_realigns_old_database(tmp_path):
    s = Store(tmp_path / "x.db")
    _old_registry(s)
    assert s.one("SELECT COUNT(*) FROM agents WHERE role='research_scientist'") == 0

    n = seed_registry(s)

    assert n == sum(r.headcount for _, r in all_roles())
    assert s.one("SELECT COUNT(*) FROM agents") == n
    assert s.one("SELECT COUNT(*) FROM agents WHERE role='old_role'") == 0
    assert s.one("SELECT COUNT(*) FROM agents WHERE role='research_scientist'") > 0
    assert s.one("SELECT tasks_done FROM agents WHERE id=1") == 7          # unchanged agent keeps counters
    assert s.one("SELECT MAX(tasks_done) FROM agents WHERE role='research_scientist'") == 0
    assert seed_registry(s) == n                                           # idempotent


def test_task_without_agent_is_logged_not_lost(tmp_path):
    s = Store(tmp_path / "x.db")
    seed_registry(s)
    s.exec("DELETE FROM agents WHERE role='research_scientist'")
    wf = Workforce(s, {"research.run": lambda **k: None})
    res = wf.submit("research.run", use_cache=False).result(timeout=10)
    assert res.status == "error"
    assert s.one("SELECT COUNT(*) FROM errors WHERE source='workforce'") == 1
