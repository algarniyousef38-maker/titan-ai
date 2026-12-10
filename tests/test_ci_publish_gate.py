"""Regression checks for fail-closed Claude command publication gate."""
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/titan-commands.yml"


def test_publish_requires_successful_pytest_and_claude():
    source = WORKFLOW.read_text(encoding="utf-8")
    verify = source.split("      - id: verify", 1)[1].split("      - id: publish", 1)[0]
    publish = source.split("      - id: publish", 1)[1].split("        run: |", 1)[0]
    assert 'echo "pytest_rc=$rc" >> "$GITHUB_OUTPUT"' in verify
    assert "steps.verify.outputs.pytest_rc == '0'" in publish
    assert "steps.claude.outcome == 'success'" in publish
    assert "steps.verify.outputs.protected_rc == '0'" in publish
    assert "steps.verify.outputs.blocked == '0'" in publish


def test_verify_captures_exit_code_after_pytest():
    source = WORKFLOW.read_text(encoding="utf-8")
    verify = source.split("      - id: verify", 1)[1].split("      - id: publish", 1)[0]
    pytest_pos = verify.index("timeout 600 python -m pytest")
    rc_pos = verify.index("          rc=$?", pytest_pos)
    output_pos = verify.index('echo "pytest_rc=$rc" >> "$GITHUB_OUTPUT"', rc_pos)
    assert pytest_pos < rc_pos < output_pos
