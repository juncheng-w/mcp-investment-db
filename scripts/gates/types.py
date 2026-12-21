"""Shared types and filesystem/git helpers for scripts/gates."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class CheckResult:
    name: str
    passed: bool
    summary: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def run_git(root: Path, args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout


def iter_module_py_files(root: Path, module_names: frozenset[str]) -> list[tuple[str, Path]]:
    results: list[tuple[str, Path]] = []
    modules_dir = root / "modules"
    for mod in sorted(module_names):
        mod_dir = modules_dir / mod
        if not mod_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(mod_dir):
            dirnames[:] = [d for d in sorted(dirnames) if d not in {"tests", "__pycache__"}]
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    results.append((mod, Path(dirpath) / fn))
    return results
