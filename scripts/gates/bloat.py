"""Anti-bloat guard for Python modules/scripts and web_console ES modules."""

from __future__ import annotations

import os
from pathlib import Path

from .types import CheckResult, run_git

DEFAULT_MAX_LINES = 800
DEFAULT_MAX_GROWTH = 30
_JS_SCAN_ROOT = "modules/web_console/static/js"


def _get_git_net_growth(root: Path, base_ref: str | None = None) -> dict[str, int]:
    growth: dict[str, int] = {}
    commands = [["-c", "core.quotePath=false", "diff", "--numstat", "--no-renames", "HEAD"]]
    if base_ref:
        commands.append(["-c", "core.quotePath=false", "diff", "--numstat", "--no-renames", f"{base_ref}...HEAD"])

    for cmd in commands:
        code, out = run_git(root, cmd)
        if code != 0:
            continue
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            added, deleted, path_str = parts
            if added == "-" or deleted == "-":
                continue
            norm = path_str.replace("\\", "/")
            growth[norm] = growth.get(norm, 0) + (int(added) - int(deleted))
    return growth


def _get_new_files(root: Path, base_ref: str | None = None) -> set[str]:
    new_files: set[str] = set()
    code, out = run_git(root, ["-c", "core.quotePath=false", "ls-files", "--others", "--exclude-standard"])
    if code == 0:
        new_files.update(line.strip().replace("\\", "/") for line in out.splitlines() if line.strip())
    code_s, out_s = run_git(
        root, ["-c", "core.quotePath=false", "diff", "--cached", "--name-only", "--no-renames", "--diff-filter=A"]
    )
    if code_s == 0:
        new_files.update(line.strip().replace("\\", "/") for line in out_s.splitlines() if line.strip())
    if base_ref:
        code_b, out_b = run_git(
            root,
            ["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", "--diff-filter=A", f"{base_ref}...HEAD"],
        )
        if code_b == 0:
            new_files.update(line.strip().replace("\\", "/") for line in out_b.splitlines() if line.strip())
    return new_files


def _iter_monitored_source_files(root: Path) -> list[Path]:
    files: list[Path] = []
    for base_dir_name in ("modules", "scripts"):
        base_dir = root / base_dir_name
        if not base_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = [d for d in sorted(dirnames) if d not in {"tests", "__pycache__"}]
            for fn in sorted(filenames):
                if fn.endswith(".py"):
                    files.append(Path(dirpath) / fn)

    js_dir = root / _JS_SCAN_ROOT
    if js_dir.is_dir():
        for dirpath, dirnames, filenames in os.walk(js_dir):
            dirnames[:] = sorted(dirnames)
            for fn in sorted(filenames):
                if fn.endswith(".js"):
                    files.append(Path(dirpath) / fn)
    return files


def check_file_bloat(
    root: Path,
    max_lines: int = DEFAULT_MAX_LINES,
    max_growth: int = DEFAULT_MAX_GROWTH,
    base_ref: str | None = None,
    strict: bool = False,
) -> CheckResult:
    monitored_oversized: list[tuple[str, int]] = []
    warnings: list[str] = []
    errors: list[str] = []

    has_git = (root / ".git").exists()
    net_growth = _get_git_net_growth(root, base_ref=base_ref) if has_git else {}
    new_files = _get_new_files(root, base_ref=base_ref) if has_git else set()

    for path in _iter_monitored_source_files(root):
        rel = path.relative_to(root).as_posix()
        line_count = len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
        if line_count <= max_lines:
            continue
        monitored_oversized.append((rel, line_count))

        if rel in new_files:
            # Hard-fail by default for newly added >max_lines files (even when strict=False)
            errors.append(
                f"New file exceeds {max_lines} lines ({line_count}): {rel} — split into focused submodules."
            )
        elif net_growth.get(rel, 0) > max_growth:
            msg = (
                f"Oversized file grew by +{net_growth[rel]} lines (now {line_count} > {max_lines}): "
                f"{rel} — avoid piling new domain logic into legacy god-files."
            )
            (errors if strict else warnings).append(msg)

    passed = not errors
    if errors:
        label = "under --strict-size" if strict else "new oversized file(s)"
        summary = f"FAIL ({len(errors)} anti-bloat violation(s) {label})"
    elif warnings:
        summary = (
            f"WARN ({len(warnings)} oversized file growth warning(s); "
            f"{len(monitored_oversized)} legacy >{max_lines}L tracked)"
        )
    else:
        summary = f"PASS (0 new bloat; {len(monitored_oversized)} legacy >{max_lines}L files monitored)"
    return CheckResult(
        "file_bloat",
        passed,
        summary,
        errors=errors,
        warnings=warnings,
        details={"oversized_baseline": [{"path": p, "lines": n} for p, n in monitored_oversized]},
    )
