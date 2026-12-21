#!/usr/bin/env python3
"""Standardized one-command commit helper for Owner & AI Agents (scripts/auto_commit.py).

Examples:
  python3 scripts/auto_commit.py --type docs --scope governance -m "add automated git rules"
  python3 scripts/auto_commit.py --type feat --scope logic_vcs --rfc RFC-001 --slice S1 \\
      -m "add immutable blob and commit store" --files contracts/ modules/logic_vcs/
  python3 scripts/auto_commit.py --type fix --scope mcp_server -m "handle empty dossier" --dry-run
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import git_guard  # noqa: E402


def _run_git(root: Path, args: Sequence[str], *, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )


def build_commit_message(
    *,
    commit_type: str,
    summary: str,
    scope: str | None = None,
    body: str | None = None,
    rfc: str | None = None,
    slice_id: str | None = None,
    agent: str | None = None,
    breaking: bool = False,
) -> str:
    scope_part = f"({scope.strip()})" if scope and scope.strip() else ""
    bang = "!" if breaking else ""
    header = f"{commit_type.strip()}{scope_part}{bang}: {summary.strip()}"

    sections: list[str] = [header]
    if body and body.strip():
        sections.append(body.strip())

    trailers: list[str] = []
    if rfc and rfc.strip():
        trailers.append(f"RFC: {rfc.strip().upper()}")
    if slice_id and slice_id.strip():
        trailers.append(f"Slice: {slice_id.strip()}")
    if agent and agent.strip():
        trailers.append(f"Agent: {agent.strip()}")
    if trailers:
        sections.append("\n".join(trailers))

    return "\n\n".join(sections) + "\n"


def _list_safe_candidate_files(root: Path) -> list[str]:
    proc = _run_git(root, ["status", "--porcelain", "-uall"])
    if proc.returncode != 0:
        raise RuntimeError(f"git status failed: {proc.stderr.strip()}")
    candidates: list[str] = []
    for line in proc.stdout.splitlines():
        if len(line) < 4:
            continue
        path_part = line[3:].strip()
        if " -> " in path_part:
            path_part = path_part.split(" -> ", 1)[1].strip()
        if path_part.startswith('"') and path_part.endswith('"'):
            path_part = path_part[1:-1]
        if not path_part:
            continue
        if git_guard.check_forbidden_paths([path_part]):
            continue
        candidates.append(path_part)
    return candidates


def execute_auto_commit(
    root: Path,
    *,
    commit_type: str,
    summary: str,
    scope: str | None = None,
    body: str | None = None,
    rfc: str | None = None,
    slice_id: str | None = None,
    agent: str | None = None,
    breaking: bool = False,
    files: Sequence[str] = (),
    push: bool = False,
    dry_run: bool = False,
    allow_standards_edit: bool = False,
) -> int:
    msg = build_commit_message(
        commit_type=commit_type,
        summary=summary,
        scope=scope,
        body=body,
        rfc=rfc,
        slice_id=slice_id,
        agent=agent,
        breaking=breaking,
    )

    if files:
        # Refuse forbidden explicit paths immediately
        forbidden = git_guard.check_forbidden_paths(files)
        if forbidden:
            for err in forbidden:
                print(f"[auto-commit] ERROR: {err}", file=sys.stderr)
            return 1
        target_paths = list(files)
    else:
        target_paths = _list_safe_candidate_files(root)

    if not target_paths:
        print("[auto-commit] Nothing to commit (working tree clean or only ignored/private files).")
        return 0

    locked_hits = git_guard.find_locked_paths(target_paths)
    ok, msg_errors = git_guard.validate_commit_message_text(
        msg,
        root=root,
        locked_files=locked_hits,
        env_allow_rfc=rfc,
    )
    if not ok:
        print("[auto-commit] Commit message validation failed:", file=sys.stderr)
        for err in msg_errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    if dry_run:
        print("=== [auto-commit] DRY RUN ===")
        print("Files to stage:")
        for p in target_paths:
            print(f"  + {p}")
        print("\nCommit message:")
        print(msg.rstrip())
        if push:
            print("\nWould push current branch to origin after commit.")
        return 0

    stage_proc = _run_git(root, ["add", "--", *target_paths])
    if stage_proc.returncode != 0:
        print(f"[auto-commit] git add failed: {stage_proc.stderr.strip()}", file=sys.stderr)
        return 1

    env = os.environ.copy()
    if rfc and rfc.strip():
        env["ALLOW_LOCKED_RFC"] = rfc.strip().upper()
    if allow_standards_edit:
        env["ALLOW_STANDARDS_EDIT"] = "1"

    commit_proc = _run_git(root, ["commit", "-m", msg], env=env)
    if commit_proc.stdout.strip():
        print(commit_proc.stdout.strip())
    if commit_proc.stderr.strip():
        print(commit_proc.stderr.strip(), file=sys.stderr)
    if commit_proc.returncode != 0:
        return commit_proc.returncode

    if push:
        push_proc = _run_git(root, ["push"], env=env)
        if push_proc.stdout.strip():
            print(push_proc.stdout.strip())
        if push_proc.stderr.strip():
            print(push_proc.stderr.strip(), file=sys.stderr)
        if push_proc.returncode != 0:
            return push_proc.returncode

    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate, stage safe files, and create a standardized Git commit.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root path.")
    parser.add_argument("--type", dest="commit_type", required=True, choices=git_guard.ALLOWED_COMMIT_TYPES)
    parser.add_argument("--scope", default=None, help="Optional module/area scope (e.g. logic_vcs, governance).")
    parser.add_argument("-m", "--message", dest="summary", required=True, help="Short imperative summary (no trailing period).")
    parser.add_argument("--body", default=None, help="Optional concise body explaining why.")
    parser.add_argument("--rfc", default=None, help="Optional RFC ID (e.g. RFC-001). Required for locked-zone changes.")
    parser.add_argument("--slice", dest="slice_id", default=None, help="Optional slice identifier (e.g. S1).")
    parser.add_argument("--agent", default=None, help="Optional author/agent trailer (e.g. Antigravity).")
    parser.add_argument("--breaking", action="store_true", help="Mark as breaking change (!).")
    parser.add_argument("--files", nargs="*", default=(), help="Explicit paths to stage (defaults to all safe changed files).")
    parser.add_argument("--push", action="store_true", help="Push to remote after commit succeeds (triggers pre-push).")
    parser.add_argument("--dry-run", action="store_true", help="Preview staged files and commit message without committing.")
    parser.add_argument(
        "--allow-standards-edit",
        action="store_true",
        help="Explicitly allow committing Owner-approved edits to STANDARDS.md.",
    )
    args = parser.parse_args(argv)

    return execute_auto_commit(
        args.root.resolve(),
        commit_type=args.commit_type,
        summary=args.summary,
        scope=args.scope,
        body=args.body,
        rfc=args.rfc,
        slice_id=args.slice_id,
        agent=args.agent,
        breaking=args.breaking,
        files=args.files,
        push=args.push,
        dry_run=args.dry_run,
        allow_standards_edit=args.allow_standards_edit,
    )


if __name__ == "__main__":
    raise SystemExit(main())
