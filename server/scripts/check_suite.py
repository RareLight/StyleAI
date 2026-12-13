"""Run isolated StyleAI checks from the locked server environment."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import xml.etree.ElementTree as ET

SERVER = Path(__file__).resolve().parents[1]
ROOT = SERVER.parent
FLOORS = {"statements": 75, "branches": 65}


def check_results(totals, skips):
    passed = skips == 0
    for label, key in (("statements", "lines"), ("branches", "branches")):
        total = totals["num_" + label]
        covered = totals["covered_" + key]
        floor = FLOORS[label]
        if not total or 100 * covered < floor * total:
            passed = False
        print(
            f"{label}: {covered}/{total} ({100 * covered / max(1, total):.2f}%, minimum {floor}%)"
        )
    if skips:
        print(f"Unexpected skipped tests: {skips}", file=sys.stderr)
    return passed


def changed_gaps(files, diff):
    """Intersect zero-context Git hunks with missed executable statements."""
    missing = set()
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[4:].removeprefix("b/")
            missing = set(files.get(path, {}).get("missing_lines", []))
        elif missing and (
            match := re.match(r"@@ -[0-9,]+ \+(\d+)(?:,(\d+))? @@", line)
        ):
            start, count = match.groups()
            gaps = missing.intersection(range(int(start), int(start) + int(count or 1)))
            if gaps:
                yield path, sorted(gaps)


def require_lua(strict):
    for command in ("lua", "luac"):
        try:
            version = subprocess.check_output(
                [command, "-v"], stderr=subprocess.STDOUT, text=True
            ).strip()
        except FileNotFoundError:
            raise SystemExit(
                f"Missing {command} on PATH. Install Lua 5.1 to run this gate."
            ) from None
        if strict and not version.startswith("Lua 5.1"):
            raise SystemExit(f"Expected {command} 5.1, found {version}")
        print(f"{command}: {version}", flush=True)


def run_gate(mode, reports, base, strict):
    require_lua(strict)
    python = sys.executable
    subprocess.run([python, "scripts/validate_lrc_plugin.py"], cwd=ROOT, check=True)
    coverage = reports / "coverage.json"
    junit = reports / "tests.xml"
    args = [
        python,
        "-m",
        "pytest",
        "-n",
        str(min(3, os.cpu_count() or 1)),
        "-q",
        "-ra",
        "--durations=15",
        "--cov=src",
        "--cov-branch",
        f"--cov-report=json:{coverage}",
        f"--junitxml={junit}",
        "test/",
    ]
    if mode == "regression":
        args.extend(["-m", "not extended"])
    result = subprocess.run(args, cwd=SERVER)
    if not coverage.is_file() or not junit.is_file():
        print("Missing coverage or test report", file=sys.stderr)
        return result.returncode or 1
    report = json.loads(coverage.read_text())
    suite = ET.parse(junit)
    skips = len(suite.findall(".//skipped"))
    passed = check_results(report["totals"], skips)
    if base:
        diff = subprocess.check_output(
            [
                "git",
                "diff",
                "--relative",
                "--no-color",
                "--no-ext-diff",
                "-U0",
                "--end-of-options",
                base,
                "--",
                "src",
            ],
            cwd=SERVER,
            text=True,
        )
        gaps = list(changed_gaps(report["files"], diff))
        print(
            f"Uncovered statements in changed lines: {sum(len(lines) for _, lines in gaps)}"
        )
        for path, lines in gaps:
            print(f"{path}: {', '.join(map(str, lines))}")
    if result.returncode:
        return result.returncode
    if not passed:
        return 1
    if mode in ("extended", "release"):
        for script in ("evaluate_editing_policies.py", "benchmark_policy_scaling.py"):
            subprocess.run([python, f"scripts/{script}"], cwd=SERVER, check=True)
    if mode == "release":
        package = reports / "StyleAI.lrplugin"
        subprocess.run(
            [
                python,
                "scripts/package_lrc_plugin.py",
                "release",
                "--output",
                str(package),
            ],
            cwd=ROOT,
            check=True,
        )
        subprocess.run(
            [python, "scripts/validate_lrc_plugin.py", str(package)],
            cwd=ROOT,
            check=True,
        )
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "mode", choices=["focused", "regression", "extended", "release"]
    )
    parser.add_argument(
        "--base", help="Git revision for reporting changed-line coverage"
    )
    parser.add_argument(
        "--lua51", action="store_true", help="Require Lua 5.1 and luac 5.1"
    )
    args, extra = parser.parse_known_args()
    if args.mode == "focused":
        return subprocess.call(
            [sys.executable, "-m", "pytest", "-n", "0", "--no-cov", "-q", *extra],
            cwd=SERVER,
        )
    if extra:
        parser.error("Only focused accepts pytest arguments")
    with TemporaryDirectory(prefix="styleai-suite-") as directory:
        return run_gate(args.mode, Path(directory), args.base, args.lua51)


if __name__ == "__main__":
    sys.exit(main())
