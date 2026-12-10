"""Regression guard: Claude automation must not publish failed test runs.

Static workflow invariant; this does not replace an end-to-end Actions test.
"""
from pathlib import Path
import re


WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "titan-commands.yml"


def test_claude_publish_requires_successful_pytest_exit_code():
    workflow = WORKFLOW.read_text(encoding="utf-8")
    verify = workflow.split("      - id: verify\n", 1)[1].split("      - id: publish\n", 1)[0]
    publish = workflow.split("      - id: publish\n", 1)[1].split("      - if: always()", 1)[0]
    assert 'echo "pytest_rc=$rc" >> "$GITHUB_OUTPUT"' in verify
    assert re.search(r"\brc=\$\?\b|\brc=\$\?", verify)
    condition = publish.split("        run: |", 1)[0]
    assert "steps.verify.outputs.pytest_rc == '0'" in condition
    assert "steps.claude.outcome == 'success'" in condition
    assert "steps.verify.outputs.protected_rc == '0'" in condition
    assert "steps.verify.outputs.blocked == '0'" in condition
    assert "steps.verify.outputs.changed != '0'" in condition
