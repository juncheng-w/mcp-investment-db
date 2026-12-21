"""Auto-discovery runner for module, scripts, and root E2E unit tests."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

from .types import CheckResult


def _discover_test_dirs(root: Path) -> list[tuple[str, Path]]:
    test_dirs: list[tuple[str, Path]] = []
    modules_dir = root / "modules"
    if modules_dir.is_dir():
        for child in sorted(modules_dir.iterdir()):
            tdir = child / "tests"
            if child.is_dir() and tdir.is_dir():
                test_dirs.append((f"modules/{child.name}", tdir))
    scripts_tests = root / "scripts/tests"
    if scripts_tests.is_dir():
        test_dirs.append(("scripts", scripts_tests))
    root_e2e = root / "tests"
    if root_e2e.is_dir():
        test_dirs.append(("tests (e2e)", root_e2e))
    return test_dirs


def run_unit_tests(root: Path) -> CheckResult:
    test_dirs = _discover_test_dirs(root)
    if not test_dirs:
        return CheckResult(
            "unit_tests", False, "FAIL (no test directories discovered)", errors=["No tests found"]
        )

    errors: list[str] = []
    suite_counts: dict[str, int] = {}
    total_tests = 0

    for label, tdir in test_dirs:
        rel_tdir = tdir.relative_to(root).as_posix()
        proc = subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", rel_tdir],
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
        )
        combined = (proc.stdout + "\n" + proc.stderr).strip()
        match = re.search(r"Ran\s+(\d+)\s+test", combined)
        count = int(match.group(1)) if match else 0
        suite_counts[label] = count
        total_tests += count
        if proc.returncode != 0:
            tail = "\n".join(combined.splitlines()[-20:])
            errors.append(f"[{label}] unittest failed (exit={proc.returncode}):\n{tail}")

    passed = not errors
    summary = (
        f"PASS ({len(test_dirs)} suites, {total_tests} tests passed)"
        if passed
        else f"FAIL ({len(errors)}/{len(test_dirs)} suite(s) failed; {total_tests} tests executed)"
    )
    return CheckResult(
        "unit_tests",
        passed,
        summary,
        errors=errors,
        details={"suites": suite_counts, "total_tests": total_tests},
    )
