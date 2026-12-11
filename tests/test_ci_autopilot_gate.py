"""Regression tests for the fail-closed TITAN autopilot publish gate."""
from pathlib import Path

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/titan-autopilot.yml"


def test_autopilot_publish_requires_claude_and_pytest_success():
    source = WORKFLOW.read_text(encoding="utf-8")
    verify = source.split("      - id: verify", 1)[1].split("      - id: publish", 1)[0]
    publish = source.split("      - id: publish", 1)[1].split("        env:", 1)[0]
    assert "continue-on-error: true" in source.split("      - id: claude", 1)[1].split("      - id: verify", 1)[0]
    assert 'echo "pytest_rc=$RC"' in verify
    assert "steps.verify.outputs.pytest_rc == '0'" in publish
    assert "steps.claude.outcome == 'success'" in publish
    assert "steps.verify.outputs.safe == '1'" in publish
    assert "steps.verify.outputs.protected == ''" in publish
    assert "steps.verify.outputs.blocked == ''" in publish
