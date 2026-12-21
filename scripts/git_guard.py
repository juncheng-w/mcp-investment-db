#!/usr/bin/env python3
"""Git governance & automation guard (scripts/git_guard.py).

Pure Python standard library implementation backing versioned .githooks/:
  - pre-commit : blocks private files, secret leaks, and runs static verify gates
  - commit-msg : enforces Conventional Commits & Approved RFC ref for locked-zone edits
  - pre-push   : verifies outgoing commits and runs full scripts/verify.py test suite
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts import verify  # noqa: E402

ALLOWED_COMMIT_TYPES: tuple[str, ...] = (
    "feat",
    "fix",
    "docs",
    "refactor",
    "test",
    "chore",
    "perf",
    "ci",
    "build",
    "revert",
)

_TYPE_ALT = "|".join(ALLOWED_COMMIT_TYPES)
CONVENTIONAL_HEADER_RE = re.compile(
    rf"^(?:{_TYPE_ALT})(?:\([a-z0-9_.,/\-]+\))?!?: \S.+$"
)
AUTO_BYPASS_HEADERS = ("Merge ", "Revert ", "fixup! ", "squash! ")
RFC_REF_RE = re.compile(r"\b(RFC-\d{3,4})\b", re.IGNORECASE)
MAX_SUBJECT_LEN = 88

# Paths that must NEVER be committed to Git
FORBIDDEN_PATH_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?:^|/)\.env$"), "real .env file (use .env.example instead)"),
    (re.compile(r"(?:^|/)\.env\.(?!example$).+$"), "environment secret file"),
    (re.compile(r"^data/"), "private data directory (data/)"),
    (re.compile(r"^runs/"), "runtime output directory (runs/)"),
    (re.compile(r"^\.backups/"), "local backup directory (.backups/)"),
    (re.compile(r"(?:^|/)AGENTS\.local\.md$"), "private local host rules (AGENTS.local.md)"),
    (re.compile(r"\.(?:sqlite|sqlite3|db)(?:-(?:wal|shm))?$"), "SQLite database binary"),
    (re.compile(r"\.(?:pem|key|p12|pfx)$"), "private key/certificate file"),
)

# High-confidence secret patterns scanned on staged added lines
SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), "API key matching sk-*"),
    (re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), "Google API key matching AIza*"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{25,}\b"), "GitHub token matching gh*_*"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "private key header"),
)

# Paths that are Owner-only constitutional docs (require explicit ALLOW_STANDARDS_EDIT=1)
PROTECTED_OWNER_FILES: frozenset[str] = frozenset({"STANDARDS.md"})

# Files allowed to contain documentation examples of placeholders
SECRET_SCAN_EXEMPT_FILES: frozenset[str] = frozenset({".env.example"})


def check_protected_owner_files(
    paths: Sequence[str], *, allow_standards_edit: bool = False
) -> list[str]:
    if allow_standards_edit:
        return []
    errors: list[str] = []
    for raw in paths:
        norm = raw.replace("\\", "/")
        if norm in PROTECTED_OWNER_FILES:
            errors.append(
                f"Protected Owner-only file staged '{norm}': only the human Owner may amend "
                "STANDARDS.md. Re-run with ALLOW_STANDARDS_EDIT=1 (or auto_commit.py --allow-standards-edit) "
                "after explicit Owner approval."
            )
    return errors


def _run_git(root: Path, args: Sequence[str]) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout


def get_staged_files(root: Path) -> list[str]:
    # --no-renames ensures deletions (D) and both old/new paths of renames (R) are checked
    code, out = _run_git(root, ["-c", "core.quotePath=false", "diff", "--cached", "--name-only", "--no-renames"])
    if code != 0:
        return []
    return sorted(line.strip().replace("\\", "/") for line in out.splitlines() if line.strip())


def check_forbidden_paths(paths: Sequence[str]) -> list[str]:
    errors: list[str] = []
    for raw in paths:
        norm = raw.replace("\\", "/")
        for pat, desc in FORBIDDEN_PATH_PATTERNS:
            if pat.search(norm):
                errors.append(f"Forbidden staged path '{norm}': {desc}")
                break
    return errors


def check_staged_secrets(root: Path, staged_files: Sequence[str]) -> list[str]:
    errors: list[str] = []
    for rel in staged_files:
        if rel in SECRET_SCAN_EXEMPT_FILES or rel.startswith("scripts/tests/"):
            continue
        code, diff_out = _run_git(root, ["diff", "--cached", "-U0", "--", rel])
        if code != 0:
            continue
        for line in diff_out.splitlines():
            if not line.startswith("+") or line.startswith("+++"):
                continue
            added = line[1:]
            lower = added.lower()
            if "placeholder" in lower or "your_" in lower or "example" in lower:
                continue
            for pat, desc in SECRET_PATTERNS:
                if pat.search(added):
                    errors.append(f"Potential secret detected in staged file '{rel}': {desc}")
                    break
    return errors


def find_locked_paths(paths: Sequence[str]) -> list[str]:
    return sorted(
        p for p in paths if any(p.startswith(prefix) for prefix in verify.LOCKED_PREFIXES)
    )


def validate_commit_message_text(
    message: str,
    *,
    root: Path | None = None,
    locked_files: Sequence[str] = (),
    env_allow_rfc: str | None = None,
) -> tuple[bool, list[str]]:
    errors: list[str] = []
    # Strip git comment lines starting with '#'
    lines = [ln.rstrip("\r") for ln in message.splitlines() if not ln.lstrip().startswith("#")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return False, ["Commit message is empty."]

    header = lines[0].strip()
    if any(header.startswith(prefix) for prefix in AUTO_BYPASS_HEADERS):
        return True, []

    if len(header) > MAX_SUBJECT_LEN:
        errors.append(
            f"Header too long ({len(header)} > {MAX_SUBJECT_LEN} chars): '{header}'"
        )

    if not CONVENTIONAL_HEADER_RE.fullmatch(header):
        allowed = ", ".join(ALLOWED_COMMIT_TYPES)
        errors.append(
            f"Header does not follow Conventional Commits: '{header}'\n"
            f"  Expected: <type>(<optional-scope>): <summary>\n"
            f"  Allowed types: {allowed}\n"
            f"  Example: feat(logic_vcs): add immutable blob and commit store"
        )
    else:
        subject = header.split(": ", 1)[1].strip()
        if subject.endswith((".", "。")):
            errors.append(f"Header summary must not end with a period: '{header}'")
        if len(subject) < 4:
            errors.append(f"Header summary is too vague/short (<4 chars): '{subject}'")

    if len(lines) >= 2 and lines[1].strip() != "":
        errors.append("Line 2 of commit message must be blank (separate header from body).")

    if locked_files:
        full_text = "\n".join(lines)
        rfc_candidates: list[str] = []
        if env_allow_rfc:
            rfc_candidates.append(env_allow_rfc.strip().upper())
        for match in RFC_REF_RE.findall(full_text):
            norm = match.upper()
            if norm not in rfc_candidates:
                rfc_candidates.append(norm)

        if not rfc_candidates:
            errors.append(
                "Locked-zone files modified without an RFC reference in commit message "
                "(e.g. 'RFC: RFC-001' or 'Refs: RFC-001').\n"
                f"  Locked files: {', '.join(locked_files)}"
            )
        elif root is not None:
            valid = False
            reasons: list[str] = []
            for rfc_id in rfc_candidates:
                ok, detail = verify._validate_rfc_approval(root, rfc_id, locked_hits=locked_files)
                if ok:
                    valid = True
                    break
                reasons.append(f"{rfc_id}: {detail}")
            if not valid:
                errors.append(
                    "Locked-zone commit requires an Approved or In Progress RFC.\n"
                    f"  Checked: {'; '.join(reasons)}\n"
                    f"  Locked files: {', '.join(locked_files)}"
                )

    return not errors, errors


def cmd_pre_commit(root: Path) -> int:
    staged = get_staged_files(root)
    if not staged:
        return 0

    errors: list[str] = []
    errors.extend(check_forbidden_paths(staged))
    errors.extend(
        check_protected_owner_files(
            staged,
            allow_standards_edit=(os.environ.get("ALLOW_STANDARDS_EDIT") == "1"),
        )
    )
    errors.extend(check_staged_secrets(root, staged))

    # Run static governance checks (excluding locked_zones here; commit-msg validates RFC ref!)
    checks = [
        verify.check_architecture_isolation(root),
        verify.check_contract_sync(root),
        verify.check_file_bloat(root),
        verify.check_governance_docs(root),
    ]
    warnings: list[str] = []
    for res in checks:
        warnings.extend(res.warnings)
        if not res.passed:
            errors.extend(f"[{res.name}] {e}" for e in res.errors)

    locked_staged = find_locked_paths(staged)
    if locked_staged:
        print(
            "[git-guard] INFO: Locked-zone file(s) staged: "
            + ", ".join(locked_staged)
            + " (commit-msg will verify an Approved/In Progress RFC reference)."
        )

    for w in warnings:
        print(f"[git-guard] WARN: {w}")

    if errors:
        print("[git-guard] pre-commit BLOCKED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print(f"[git-guard] pre-commit PASS ({len(staged)} staged file(s) verified)")
    return 0


def cmd_commit_msg(root: Path, msg_file: Path) -> int:
    message = msg_file.read_text(encoding="utf-8", errors="replace")
    staged = get_staged_files(root)
    locked_staged = find_locked_paths(staged)
    env_rfc = os.environ.get("ALLOW_LOCKED_RFC")

    ok, errors = validate_commit_message_text(
        message,
        root=root,
        locked_files=locked_staged,
        env_allow_rfc=env_rfc,
    )
    if not ok:
        print("[git-guard] commit-msg BLOCKED:", file=sys.stderr)
        for err in errors:
            for line in err.splitlines():
                print(f"  - {line}", file=sys.stderr)
        return 1

    print("[git-guard] commit-msg PASS")
    return 0


def cmd_pre_push(root: Path) -> int:
    print("[git-guard] pre-push: running full verification gate (scripts/verify.py)...")
    code, branch_out = _run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    branch = branch_out.strip() if code == 0 else ""
    base_ref: str | None = None
    if branch and branch != "main":
        chk_code, _ = _run_git(root, ["rev-parse", "--verify", "main"])
        if chk_code == 0:
            base_ref = "main"
            print(f"[git-guard] INFO: checking cumulative diff against base '{base_ref}'.")

    if base_ref and os.environ.get("ALLOW_STANDARDS_EDIT") != "1":
        d_code, d_out = _run_git(
            root, ["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{base_ref}...HEAD"]
        )
        if d_code == 0:
            branch_paths = [ln.strip().replace("\\", "/") for ln in d_out.splitlines() if ln.strip()]
            owner_errs = check_protected_owner_files(branch_paths, allow_standards_edit=False)
            if owner_errs:
                print("[git-guard] pre-push BLOCKED:", file=sys.stderr)
                for err in owner_errs:
                    print(f"  - {err}", file=sys.stderr)
                return 1

    # Pass through ALLOW_LOCKED_RFC if explicitly set; clean trees have 0 locked edits anyway.
    results = verify.run_all_checks(
        root,
        fast=False,
        allow_locked_rfc=os.environ.get("ALLOW_LOCKED_RFC"),
        base_ref=base_ref,
    )
    failed = [r for r in results if not r.passed]
    if failed:
        print("[git-guard] pre-push BLOCKED:", file=sys.stderr)
        for r in failed:
            print(f"  - [{r.name}] {r.summary}", file=sys.stderr)
            for e in r.errors:
                for line in e.splitlines():
                    print(f"      {line}", file=sys.stderr)
        return 1

    # Advisory branch reminder
    if branch == "main":
        print("[git-guard] INFO: Pushing directly to 'main' (OK for approved merges & governance updates).")
    print("[git-guard] pre-push PASS")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Repository Git governance guard.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root path.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("pre-commit", help="Validate staged paths, secrets, and static gates.")
    cm = sub.add_parser("commit-msg", help="Validate Conventional Commit format and RFC refs.")
    cm.add_argument("msg_file", type=Path, help="Path to commit message file.")
    sub.add_parser("pre-push", help="Run full verification gate before push.")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    if args.command == "pre-commit":
        return cmd_pre_commit(root)
    if args.command == "commit-msg":
        return cmd_commit_msg(root, args.msg_file)
    if args.command == "pre-push":
        return cmd_pre_push(root)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
