"""Locked-zone enforcement and strict RFC approval/unlock-path validation."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Sequence

from .types import CheckResult, run_git

LOCKED_PREFIXES: tuple[str, ...] = (
    "contracts/",
    "modules/core_store/",
    "modules/sec_ingestor/",
    "modules/market_ingestor/",
    "modules/metrics_engine/",
    "modules/virtual_clock/",
)

_STATUS_LINE_RE = re.compile(r"^\s*-\s*\*\*(?:状态|Status)\*\*\s*[：:]\s*(.+)$", re.IGNORECASE)
_UNLOCK_PATHS_LINE_RE = re.compile(
    r"^\s*-\s*\*\*(?:允许解锁路径|Allowed\s+Unlock\s+Paths)\*\*\s*[：:]\s*(.+)$",
    re.IGNORECASE,
)
_LOCK_INVOLVED_LINE_RE = re.compile(r"^\s*-\s*\*\*是否涉及[^*]*锁区[^*]*\*\*\s*[：:]\s*(.+)$")
_ARCH_LOCKED_ROW_RE = re.compile(
    r"^\|\s*\d+\s*\|\s*`[^`]+`\s*\|\s*`(modules/[^`]+/)`\s*\|.*\|\s*`locked`\s*\|\s*$"
)
_ACTIVE_STATUSES: frozenset[str] = frozenset({"approved", "in progress"})
_EMPTY_TOKENS: frozenset[str] = frozenset({"无", "none", "n/a", "否", "no"})


def parse_architecture_locked_modules(root: Path) -> set[str]:
    """Extract `modules/<name>/` paths marked as `locked` in ARCHITECTURE.md Section 2."""
    arch_path = root / "ARCHITECTURE.md"
    if not arch_path.is_file():
        return set()
    locked: set[str] = set()
    for line in arch_path.read_text(encoding="utf-8").splitlines():
        m = _ARCH_LOCKED_ROW_RE.match(line.strip())
        if m:
            locked.add(m.group(1))
    return locked


def _get_changed_files(root: Path, base_ref: str | None = None) -> set[str]:
    changed: set[str] = set()
    code, out = run_git(root, ["-c", "core.quotePath=false", "status", "--porcelain"])
    if code == 0:
        for line in out.splitlines():
            if len(line) < 4:
                continue
            path_part = line[3:].strip()
            parts = path_part.split(" -> ", 1) if " -> " in path_part else [path_part]
            for raw in parts:
                cleaned = raw.strip().strip('"')
                if cleaned:
                    changed.add(cleaned.replace("\\", "/"))
    if base_ref:
        code2, out2 = run_git(
            root, ["-c", "core.quotePath=false", "diff", "--name-only", "--no-renames", f"{base_ref}...HEAD"]
        )
        if code2 == 0:
            for line in out2.splitlines():
                cleaned = line.strip()
                if cleaned:
                    changed.add(cleaned.replace("\\", "/"))
    return changed


def _extract_leading_token(raw: str) -> str:
    """Extract the first backtick token, or leading text before comments/parens."""
    cleaned = re.sub(r"<!--.*?-->", "", raw).strip()
    bt = re.match(r"^`([^`]+)`", cleaned)
    if bt:
        return bt.group(1).strip()
    lead = re.split(r"[（(]", cleaned, maxsplit=1)[0].strip()
    return lead.strip("`* ")


def _normalize_unlock_pattern(raw_pat: str) -> str | None:
    pat = raw_pat.strip().replace("\\", "/")
    while pat.startswith("./"):
        pat = pat[2:]
    if not pat or pat.startswith("/") or ".." in pat.split("/"):
        return None
    if pat.rstrip("/") in {"", ".", "modules"}:
        return None
    return pat


def _check_unlock_paths(head_lines: list[str], rel_rfc: str, locked_hits: Sequence[str]) -> tuple[bool, str]:
    """Validate that locked_hits are authorized by the RFC header when declared."""
    for line in head_lines:
        m_unlock = _UNLOCK_PATHS_LINE_RE.match(line)
        if m_unlock:
            raw_no_comments = re.sub(r"<!--.*?-->", "", m_unlock.group(1))
            # Strip trailing parenthetical notes BEFORE extracting backticks so negated examples
            # like `无（严禁修改 \`modules/metrics_engine/\`）` can never authorize a path.
            raw_val = re.split(r"[（(]", raw_no_comments, maxsplit=1)[0]
            tokens = [t.strip() for t in re.findall(r"`([^`]+)`", raw_val) if t.strip()]
            raw_non_empty = [t for t in tokens if t.lower() not in _EMPTY_TOKENS]
            normalized_tokens = [
                norm for norm in (_normalize_unlock_pattern(t) for t in raw_non_empty) if norm is not None
            ]
            if not normalized_tokens:
                return (
                    False,
                    f"{rel_rfc} declares no valid allowed unlock paths for locked file(s): {', '.join(locked_hits)}",
                )
            unauthorized: list[str] = []
            for hit in locked_hits:
                hit_norm = hit.replace("\\", "/")
                if not any(
                    hit_norm.startswith(pat)
                    if pat.endswith("/")
                    else (hit_norm == pat or hit_norm.startswith(pat + "/"))
                    for pat in normalized_tokens
                ):
                    unauthorized.append(hit_norm)
            if unauthorized:
                return (
                    False,
                    f"{rel_rfc} does not authorize locked path(s): {', '.join(unauthorized)} "
                    f"(allowed: {', '.join(normalized_tokens)})",
                )
            return True, rel_rfc

    for line in head_lines:
        m_inv = _LOCK_INVOLVED_LINE_RE.match(line)
        if m_inv:
            lead = _extract_leading_token(m_inv.group(1)).lower()
            if lead in _EMPTY_TOKENS:
                return (
                    False,
                    f"{rel_rfc} states no locked-zone changes are involved, cannot authorize: {', '.join(locked_hits)}",
                )
            return (
                False,
                f"{rel_rfc} mentions locked-zone changes but is missing an explicit '允许解锁路径' line "
                f"for: {', '.join(locked_hits)}",
            )

    return True, rel_rfc


def _validate_rfc_approval(
    root: Path, rfc_id: str, locked_hits: Sequence[str] = ()
) -> tuple[bool, str]:
    rfcs_dir = root / "docs/rfcs"
    if not rfcs_dir.is_dir():
        return False, "docs/rfcs directory does not exist"
    normalized = rfc_id.strip().upper()
    if not re.fullmatch(r"RFC-\d{3,4}", normalized):
        return False, f"invalid RFC id format '{rfc_id}' (expected RFC-001)"
    name_re = re.compile(rf"^{re.escape(normalized)}(?:[-._].*)?\.md$", re.IGNORECASE)
    matches = sorted(p for p in rfcs_dir.iterdir() if p.is_file() and name_re.fullmatch(p.name))
    if not matches:
        return False, f"no RFC document matching docs/rfcs/{normalized}*.md"
    rfc_file = matches[0]
    rel_rfc = rfc_file.relative_to(root).as_posix()
    head_lines = rfc_file.read_text(encoding="utf-8").splitlines()[:30]

    status_token: str | None = None
    for line in head_lines:
        m = _STATUS_LINE_RE.match(line)
        if m:
            status_token = _extract_leading_token(m.group(1))
            break

    if not status_token or status_token.lower() not in _ACTIVE_STATUSES:
        found = repr(status_token) if status_token is not None else "missing status line"
        return (
            False,
            f"{rel_rfc} status ({found}) is not 'Approved' or 'In Progress'",
        )

    if locked_hits:
        return _check_unlock_paths(head_lines, rel_rfc, locked_hits)
    return True, rel_rfc


def check_locked_zones(
    root: Path,
    allow_locked_rfc: str | None = None,
    base_ref: str | None = None,
) -> CheckResult:
    if not (root / ".git").exists():
        return CheckResult("locked_zones", True, "SKIP (not a git repository)")

    changed = _get_changed_files(root, base_ref=base_ref)
    locked_hits = sorted(
        p for p in changed if any(p.startswith(prefix) for prefix in LOCKED_PREFIXES)
    )
    if not locked_hits:
        return CheckResult("locked_zones", True, "PASS (0 locked-zone files touched)")

    if not allow_locked_rfc:
        errors = [
            f"Locked file modified without RFC unlock authorization: {p}" for p in locked_hits
        ]
        errors.append(
            "Action required: obtain Owner RFC approval, set RFC status to Approved/In Progress, "
            "and re-run with --allow-locked-rfc RFC-00X."
        )
        return CheckResult(
            "locked_zones",
            False,
            f"FAIL ({len(locked_hits)} locked-zone file(s) modified without --allow-locked-rfc)",
            errors=errors,
            details={"locked_hits": locked_hits},
        )

    ok, detail = _validate_rfc_approval(root, allow_locked_rfc, locked_hits=locked_hits)
    if not ok:
        return CheckResult(
            "locked_zones",
            False,
            f"FAIL (invalid locked-zone RFC override: {detail})",
            errors=[detail, *[f"Locked file: {p}" for p in locked_hits]],
            details={"locked_hits": locked_hits},
        )

    return CheckResult(
        "locked_zones",
        True,
        f"PASS ({len(locked_hits)} locked-zone file(s) explicitly authorized via {detail})",
        warnings=[f"Audit note: locked-zone edit authorized by {detail}: {', '.join(locked_hits)}"],
        details={"locked_hits": locked_hits, "rfc": detail},
    )
