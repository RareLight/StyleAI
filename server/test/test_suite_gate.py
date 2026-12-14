"""Gate behavior independent of how much coverage this test suite has today."""

import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_required_gate_refuses_missing_lua(tmp_path):
    script = Path(__file__).resolve().parents[1] / "scripts" / "check_suite.py"
    run = subprocess.run(
        [sys.executable, str(script), "regression"],
        env={**os.environ, "PATH": str(tmp_path)},
        capture_output=True,
        text=True,
    )
    assert run.returncode != 0
    assert "missing lua" in run.stderr.lower()


@pytest.mark.parametrize(
    "compiler, message",
    [(FileNotFoundError(), "Missing luac"), ("Lua 5.4.0", "Expected luac 5.1")],
)
def test_strict_gate_checks_compiler_separately(mocker, compiler, message):
    from scripts.check_suite import require_lua

    mocker.patch("subprocess.check_output", side_effect=["Lua 5.1.5", compiler])
    with pytest.raises(SystemExit, match=message):
        require_lua(strict=True)


@pytest.mark.parametrize(
    "lines,branches,skips,passes",
    [(75, 65, 0, True), (74, 100, 0, False), (100, 64, 0, False), (100, 100, 1, False)],
)
def test_gate_enforces_independent_floors_and_no_skips(lines, branches, skips, passes):
    from scripts.check_suite import check_results

    totals = dict(
        covered_lines=lines,
        num_statements=100,
        covered_branches=branches,
        num_branches=100,
    )
    assert check_results(totals, skips) is passes


def test_changed_line_gaps_exclude_context_and_removed_lines():
    from scripts.check_suite import changed_gaps

    diff = """diff --git a/src/a.py b/src/a.py
--- a/src/a.py
+++ b/src/a.py
@@ -1,2 +1,0 @@
@@ -8 +6,2 @@ def add():
@@ -20 +19 @@
"""
    files = {
        "src/a.py": {"missing_lines": [1, 5, 6, 8, 19, 20]},
        "src/b.py": {"missing_lines": [6]},
    }
    assert list(changed_gaps(files, diff)) == [("src/a.py", [6]), ("src/a.py", [19])]
