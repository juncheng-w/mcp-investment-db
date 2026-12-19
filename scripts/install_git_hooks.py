#!/usr/bin/env python3
"""Install versioned .githooks/ and .gitmessage template in one command."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def install(root: Path) -> int:
    hooks_dir = root / ".githooks"
    template_file = root / ".gitmessage"
    if not hooks_dir.is_dir():
        print(f"ERROR: missing {hooks_dir}", file=sys.stderr)
        return 1

    for hook in sorted(hooks_dir.iterdir()):
        if hook.is_file():
            mode = hook.stat().st_mode
            hook.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    cmds = [
        ["git", "config", "core.hooksPath", ".githooks"],
    ]
    if template_file.is_file():
        cmds.append(["git", "config", "commit.template", ".gitmessage"])

    for cmd in cmds:
        proc = subprocess.run(cmd, cwd=str(root), capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            print(f"ERROR running {' '.join(cmd)}: {proc.stderr.strip()}", file=sys.stderr)
            return 1

    print("Git governance hooks installed successfully:")
    print("  core.hooksPath  -> .githooks")
    if template_file.is_file():
        print("  commit.template -> .gitmessage")
    print(f"  hooks enabled   -> {', '.join(p.name for p in sorted(hooks_dir.iterdir()) if p.is_file())}")
    return 0


if __name__ == "__main__":
    target = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else REPO_ROOT
    raise SystemExit(install(target))
