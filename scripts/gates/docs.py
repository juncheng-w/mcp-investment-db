"""Governance documentation completeness, size ceilings, and lock-list sync gate."""

from __future__ import annotations

import re
from pathlib import Path

from .locked import LOCKED_PREFIXES, parse_architecture_locked_modules
from .types import CheckResult

REQUIRED_GOVERNANCE_FILES: tuple[str, ...] = (
    "STANDARDS.md",
    "INTENT.md",
    "SPEC.md",
    "ARCHITECTURE.md",
    "DECISIONS.md",
    "ROADMAP.md",
    "AGENTS.md",
    "docs/BOARD.md",
    "docs/rfcs/TEMPLATE.md",
    "docs/adr/V1_ARCHIVE.md",
)

DECISIONS_MAX_BYTES = 25 * 1024
INTENT_MAX_BYTES = 5 * 1024
BOARD_MAX_BYTES = 12 * 1024

_BOARD_FORBIDDEN_PLACEHOLDERS: tuple[str, ...] = ("*(待提交)*", "*(本提交)*")


def check_governance_docs(root: Path) -> CheckResult:
    errors: list[str] = []
    warnings: list[str] = []

    for rel in REQUIRED_GOVERNANCE_FILES:
        if not (root / rel).is_file():
            errors.append(f"Missing required governance file: {rel}")

    size_ceilings: tuple[tuple[str, int, str], ...] = (
        ("DECISIONS.md", DECISIONS_MAX_BYTES, "archive long ADRs under docs/adr/ and keep root DECISIONS.md as an index"),
        ("INTENT.md", INTENT_MAX_BYTES, "keep top-level design axioms concise and move details into RFCs"),
        ("docs/BOARD.md", BOARD_MAX_BYTES, "archive completed slices/decisions into docs/BOARD_ARCHIVE.md"),
    )
    for rel, max_bytes, hint in size_ceilings:
        path = root / rel
        if path.is_file():
            size = path.stat().st_size
            if size > max_bytes:
                errors.append(f"{rel} size is {size} bytes (> {max_bytes} bytes ceiling); {hint}.")

    board_path = root / "docs/BOARD.md"
    if board_path.is_file():
        board_text = board_path.read_text(encoding="utf-8")
        for token in _BOARD_FORBIDDEN_PLACEHOLDERS:
            if token in board_text:
                errors.append(
                    f"docs/BOARD.md contains unresolved commit placeholder {token!r}; replace with actual commit SHA."
                )

    arch_path = root / "ARCHITECTURE.md"
    if arch_path.is_file():
        arch_text = arch_path.read_text(encoding="utf-8")
        if "核心实体影响面映射表" not in arch_text:
            warnings.append("ARCHITECTURE.md is missing the '核心实体影响面映射表' (Impact Map) section.")
        arch_locked = parse_architecture_locked_modules(root)
        missing_from_gate = sorted(
            mod_prefix
            for mod_prefix in arch_locked
            if not any(mod_prefix == lp or mod_prefix.startswith(lp) for lp in LOCKED_PREFIXES)
        )
        if missing_from_gate:
            errors.append(
                "ARCHITECTURE.md marks module(s) as `locked` missing from LOCKED_PREFIXES: "
                + ", ".join(missing_from_gate)
            )
        # Bidirectional check when ARCHITECTURE.md contains its module status table
        if re.search(r"^\|\s*\d+\s*\|\s*`[^`]+`\s*\|\s*`modules/", arch_text, re.MULTILINE):
            expected_mod_locks = {p for p in LOCKED_PREFIXES if p.startswith("modules/")}
            missing_in_arch = sorted(expected_mod_locks - arch_locked)
            if missing_in_arch:
                errors.append(
                    "LOCKED_PREFIXES module(s) missing `locked` status in ARCHITECTURE.md table: "
                    + ", ".join(missing_in_arch)
                )

    passed = not errors
    summary = (
        f"PASS ({len(REQUIRED_GOVERNANCE_FILES)} governance docs present; size ceilings & lock-list synced)"
        if passed
        else f"FAIL ({len(errors)} governance doc issue(s))"
    )
    return CheckResult("governance_docs", passed, summary, errors=errors, warnings=warnings)
