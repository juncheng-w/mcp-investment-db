#!/usr/bin/env python3
"""V2.0 Automated Engineering Governance Gate (scripts/verify.py).

Pure Python standard library verification harness enforcing:
1. L0 / L1 architectural isolation (AST-based, zero comment/docstring false positives)
2. Cross-module contract / SSOT synchronization (archetypes & tracking tiers)
3. Locked-zone modification guard (requires an Approved / In Progress RFC)
4. Anti-bloat guard (flags new god-files or net growth on >800-line legacy files)
5. Governance docs completeness & DECISIONS.md size ceiling (<25 KB)
6. Auto-discovered unit tests across all modules/*/tests and scripts/tests
"""

from __future__ import annotations

import argparse
import ast
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
sys.path.insert(0, str(Path(__file__).resolve().parent.parent)) if str(Path(__file__).resolve().parent.parent) not in sys.path else None
from scripts.verify_l2 import check_l2_dual_track_isolation

LOCKED_PREFIXES: tuple[str, ...] = (
    "contracts/",
    "modules/core_store/",
    "modules/sec_ingestor/",
    "modules/market_ingestor/",
    "modules/metrics_engine/",
)

L0_CORE_MODULES: frozenset[str] = frozenset(
    {"core_store", "sec_ingestor", "market_ingestor", "metrics_engine", "virtual_clock"}
)
L0_NO_OWNER_NOTES_MODULES: frozenset[str] = frozenset(
    {"sec_ingestor", "market_ingestor", "metrics_engine", "virtual_clock"}
)
L1_BLIND_MODULES: frozenset[str] = frozenset({"qualitative_curator", "delta_monitor"})

L0_FORBIDDEN_IMPORTS: frozenset[str] = frozenset(
    {
        "llm_client",
        "qualitative_curator",
        "briefing_engine",
        "delta_monitor",
        "mcp_server",
        "openai",
        "anthropic",
        "litellm",
        "google.genai",
        "logic_vcs", "modules.logic_vcs", "web_console", "modules.web_console",
    }
)

L1_FORBIDDEN_IMPORTS: frozenset[str] = frozenset(
    {
        "owner_notes",
        "modules.mcp_server",
        "modules.mcp_server.owner_notes",
        "logic_vcs", "modules.logic_vcs", "web_console", "modules.web_console",
    }
)

# Explicit narrow allowlist for CLI-only infrastructure reuse (proxy & SMTP alert delivery);
# core L1 analysis/triage modules remain strictly forbidden from importing any mcp_server code.
L1_IMPORT_ALLOWLIST: dict[str, frozenset[str]] = {
    "modules/delta_monitor/__main__.py": frozenset(
        {
            "modules.mcp_server.config",
            "modules.mcp_server.notifier",
        }
    )
}

REQUIRED_GOVERNANCE_FILES: tuple[str, ...] = (
    "STANDARDS.md",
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
DEFAULT_MAX_LINES = 800
DEFAULT_MAX_GROWTH = 30


@dataclass
class CheckResult:
    name: str
    passed: bool
    summary: str
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    details: dict[str, Any] = field(default_factory=dict)


def _iter_module_py_files(root: Path, module_names: frozenset[str]) -> list[tuple[str, Path]]:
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


def _collect_docstring_node_ids(tree: ast.AST) -> set[int]:
    """Return AST node ids of module/class/function docstring Constant nodes."""
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_ids.add(id(node.body[0].value))
    return doc_ids


def _extract_import_targets(node: ast.AST) -> list[str]:
    targets: list[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            targets.append(alias.name)
    elif isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        if mod:
            targets.append(mod)
        for alias in node.names:
            targets.append(f"{mod}.{alias.name}" if mod else alias.name)
    return targets


def _matches_forbidden_import(target: str, forbidden: frozenset[str], allowed: frozenset[str] = frozenset()) -> bool:
    for ok in allowed:
        if target == ok or target.startswith(ok + "."):
            return False
    for item in forbidden:
        if (
            target == item
            or target.startswith(item + ".")
            or target.endswith("." + item)
            or f".{item}." in target
        ):
            return True
    return False


def _is_forbidden_owner_notes_literal(text: str) -> bool:
    """Allow Obsidian display wikilinks like '[[04_owner_notes/...]]', forbid path access."""
    if "04_owner_notes" not in text:
        return False
    cleaned = re.sub(r"\[\[04_owner_notes/[^\]]*\]\]?", "", text)
    # Also handle f-string literal chunk immediately before interpolated ticker: '[[04_owner_notes/'
    cleaned = cleaned.replace("[[04_owner_notes/", "")
    return "04_owner_notes" in cleaned


def check_architecture_isolation(root: Path) -> CheckResult:
    errors: list[str] = []
    scanned = 0

    all_checked = L0_CORE_MODULES | L1_BLIND_MODULES
    for mod, path in _iter_module_py_files(root, all_checked):
        scanned += 1
        rel = path.relative_to(root).as_posix()
        try:
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source, filename=rel)
        except SyntaxError as exc:
            errors.append(f"{rel}: SyntaxError at line {exc.lineno}: {exc.msg}")
            continue

        doc_ids = _collect_docstring_node_ids(tree)
        is_l0 = mod in L0_CORE_MODULES
        is_l0_no_notes = mod in L0_NO_OWNER_NOTES_MODULES
        is_l1 = mod in L1_BLIND_MODULES

        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for target in _extract_import_targets(node):
                    if is_l0 and _matches_forbidden_import(target, L0_FORBIDDEN_IMPORTS):
                        errors.append(
                            f"{rel}:{node.lineno} [L0-NO-LLM] forbidden import '{target}' in L0 module '{mod}'"
                        )
                    if is_l1 and _matches_forbidden_import(
                        target,
                        L1_FORBIDDEN_IMPORTS,
                        allowed=L1_IMPORT_ALLOWLIST.get(rel, frozenset()),
                    ):
                        errors.append(
                            f"{rel}:{node.lineno} [L1-BLIND] forbidden import '{target}' in L1 module '{mod}'"
                        )

            elif isinstance(node, ast.Attribute):
                if (is_l1 or is_l0_no_notes) and node.attr == "owner_notes_dir":
                    tag = "L1-BLIND" if is_l1 else "L0-ISOLATION"
                    errors.append(
                        f"{rel}:{node.lineno} [{tag}] forbidden attribute '.owner_notes_dir' in '{mod}'"
                    )

            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if id(node) in doc_ids:
                    continue
                if (is_l1 or is_l0_no_notes) and _is_forbidden_owner_notes_literal(node.value):
                    tag = "L1-BLIND" if is_l1 else "L0-ISOLATION"
                    errors.append(
                        f"{rel}:{node.lineno} [{tag}] forbidden '04_owner_notes' literal in '{mod}'"
                    )

    # RFC-002: forbid bare wall-clock calls in virtual_clock (except clock.py) and all of logic_vcs
    for mod, path in _iter_module_py_files(root, frozenset({"virtual_clock", "logic_vcs"})):
        if mod == "virtual_clock" and path.name == "clock.py":
            continue
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = node.func
            if isinstance(fn, ast.Attribute) and fn.attr in {"now", "today", "utcnow", "fromtimestamp"} and isinstance(fn.value, ast.Name) and fn.value.id in {"datetime", "date"}:
                errors.append(f"{rel}:{node.lineno} [CLOCK-ISO] bare wall-clock call '{fn.value.id}.{fn.attr}()' forbidden; inject ResearchClock")
            elif isinstance(fn, ast.Name) and fn.id == "utc_now_iso":
                errors.append(f"{rel}:{node.lineno} [CLOCK-ISO] bare 'utc_now_iso()' forbidden; inject ResearchClock")
    errors.extend(check_l2_dual_track_isolation(root))
    passed = not errors
    summary = (
        f"PASS ({scanned} L0/L1 source files verified)"
        if passed
        else f"FAIL ({len(errors)} architectural isolation violation(s))"
    )
    return CheckResult("architecture_isolation", passed, summary, errors=errors, details={"scanned_files": scanned})


def _extract_assigned_string_set(py_path: Path, var_name: str) -> set[str] | None:
    """Extract string keys/elements from a top-level constant set/frozenset/dict."""
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))
    for node in tree.body:
        value = None
        if isinstance(node, ast.Assign):
            if any(isinstance(t, ast.Name) and t.id == var_name for t in node.targets):
                value = node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == var_name:
                value = node.value
        if value is None:
            continue

        # Handle frozenset({...}) or set({...})
        if (
            isinstance(value, ast.Call)
            and isinstance(value.func, ast.Name)
            and value.func.id in {"frozenset", "set"}
            and len(value.args) == 1
        ):
            value = value.args[0]

        if isinstance(value, (ast.Set, ast.List, ast.Tuple)):
            items: set[str] = set()
            for elt in value.elts:
                if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                    items.add(elt.value)
            return items
        if isinstance(value, ast.Dict):
            keys: set[str] = set()
            for k in value.keys:
                if isinstance(k, ast.Constant) and isinstance(k.value, str):
                    keys.add(k.value)
            return keys
    return None


def check_contract_sync(root: Path) -> CheckResult:
    errors: list[str] = []

    archetypes_path = root / "contracts/archetypes.json"
    schema_path = root / "contracts/curated_knowledge.schema.json"
    sql_path = root / "contracts/metrics_tables.sql"
    gate_path = root / "modules/qualitative_curator/gate.py"
    locale_path = root / "modules/qualitative_curator/locale.py"
    policy_path = root / "modules/delta_monitor/policy.py"

    try:
        ssot_archetypes = set(json.loads(archetypes_path.read_text(encoding="utf-8"))["archetypes"].keys())
    except Exception as exc:
        return CheckResult(
            "contract_sync",
            False,
            f"FAIL (cannot read SSOT contracts/archetypes.json: {exc})",
            errors=[str(exc)],
        )

    # 1. curated_knowledge.schema.json
    try:
        schema_data = json.loads(schema_path.read_text(encoding="utf-8"))
        schema_enum = set(schema_data["properties"]["archetype"]["enum"])
        if schema_enum != ssot_archetypes:
            errors.append(
                f"contracts/curated_knowledge.schema.json archetype enum mismatch: "
                f"missing={sorted(ssot_archetypes - schema_enum)}, extra={sorted(schema_enum - ssot_archetypes)}"
            )
    except Exception as exc:
        errors.append(f"failed to validate curated_knowledge.schema.json: {exc}")

    # 2. contracts/metrics_tables.sql CHECK constraint
    try:
        sql_text = sql_path.read_text(encoding="utf-8")
        match = re.search(r"CHECK\s*\(\s*archetype\s+IN\s*\(([^)]+)\)", sql_text, re.IGNORECASE)
        if not match:
            errors.append("contracts/metrics_tables.sql missing CHECK (archetype IN (...)) constraint")
        else:
            sql_enum = set(re.findall(r"'([^']+)'", match.group(1)))
            if sql_enum != ssot_archetypes:
                errors.append(
                    f"contracts/metrics_tables.sql archetype CHECK mismatch: "
                    f"missing={sorted(ssot_archetypes - sql_enum)}, extra={sorted(sql_enum - ssot_archetypes)}"
                )
    except Exception as exc:
        errors.append(f"failed to validate metrics_tables.sql: {exc}")

    # 3. qualitative_curator/gate.py ALLOWED_ARCHETYPES
    if gate_path.is_file():
        gate_set = _extract_assigned_string_set(gate_path, "ALLOWED_ARCHETYPES")
        if gate_set is None:
            errors.append("modules/qualitative_curator/gate.py: cannot parse ALLOWED_ARCHETYPES")
        elif gate_set != ssot_archetypes:
            errors.append(
                f"modules/qualitative_curator/gate.py ALLOWED_ARCHETYPES mismatch: "
                f"missing={sorted(ssot_archetypes - gate_set)}, extra={sorted(gate_set - ssot_archetypes)}"
            )

    # 4. qualitative_curator/locale.py ARCHETYPE_GUIDANCE_EN
    if locale_path.is_file():
        locale_keys = _extract_assigned_string_set(locale_path, "ARCHETYPE_GUIDANCE_EN")
        if locale_keys is None:
            errors.append("modules/qualitative_curator/locale.py: cannot parse ARCHETYPE_GUIDANCE_EN")
        elif locale_keys != ssot_archetypes:
            errors.append(
                f"modules/qualitative_curator/locale.py ARCHETYPE_GUIDANCE_EN mismatch: "
                f"missing={sorted(ssot_archetypes - locale_keys)}, extra={sorted(locale_keys - ssot_archetypes)}"
            )

    # 5. delta_monitor/policy.py tracking tier invariants
    if policy_path.is_file():
        allowed_tiers = _extract_assigned_string_set(policy_path, "ALLOWED_TRACKING_TIERS")
        inactive_tiers = _extract_assigned_string_set(policy_path, "INACTIVE_TRACKING_TIERS")
        if not allowed_tiers:
            errors.append("modules/delta_monitor/policy.py: cannot parse ALLOWED_TRACKING_TIERS")
        elif not inactive_tiers or not inactive_tiers.issubset(allowed_tiers):
            errors.append(
                f"modules/delta_monitor/policy.py: INACTIVE_TRACKING_TIERS ({inactive_tiers}) "
                f"must be a non-empty subset of ALLOWED_TRACKING_TIERS ({allowed_tiers})"
            )

    # 6. logic_vcs vocab SSOT <-> SQL CHECK sync (when logic_vcs exists in repo)
    vcs_vocab_path = root / "contracts/logic_vcs_vocab.json"
    vcs_sql_path = root / "contracts/logic_vcs_tables.sql"
    vcs_mod_dir = root / "modules/logic_vcs"
    vcs_summary = ""
    if vcs_vocab_path.is_file() or vcs_sql_path.is_file() or vcs_mod_dir.is_dir():
        vcs_col_map = (
            ("scope", "scopes"),
            ("action_type", "action_types"),
            ("driver_category", "driver_categories"),
            ("stance", "stances"),
            ("confidence", "confidence_levels"),
            ("holding_horizon", "holding_horizons"),
            ("source_channel", "source_channels"),
        )
        if not vcs_vocab_path.is_file() or not vcs_sql_path.is_file():
            errors.append(
                "logic_vcs contract incomplete: both contracts/logic_vcs_vocab.json and "
                "contracts/logic_vcs_tables.sql are required"
            )
        else:
            try:
                vcs_vocab = json.loads(vcs_vocab_path.read_text(encoding="utf-8"))
                vcs_sql = vcs_sql_path.read_text(encoding="utf-8")
                for col, vkey in vcs_col_map:
                    expected_vals = set(vcs_vocab.get(vkey) or [])
                    if not expected_vals:
                        errors.append(f"contracts/logic_vcs_vocab.json missing or empty '{vkey}'")
                        continue
                    m = re.search(rf"CHECK\s*\(\s*{col}\s+IN\s*\(([^)]+)\)", vcs_sql, re.IGNORECASE)
                    if not m:
                        errors.append(f"contracts/logic_vcs_tables.sql missing CHECK ({col} IN (...))")
                        continue
                    sql_vals = set(re.findall(r"'([^']+)'", m.group(1)))
                    if sql_vals != expected_vals:
                        errors.append(
                            f"logic_vcs_tables.sql CHECK({col}) drift vs vocab.{vkey}: "
                            f"missing={sorted(expected_vals - sql_vals)}, extra={sorted(sql_vals - expected_vals)}"
                        )
                vcs_summary = " + logic_vcs vocab synced"
            except Exception as exc:
                errors.append(f"failed to validate logic_vcs contracts: {exc}")

        claims_sql_path = root / "contracts/logic_claims_tables.sql"
        if claims_sql_path.is_file() and vcs_vocab_path.is_file():
            claims_col_map = (
                ("scope", "scopes"), ("claim_type", "claim_types"),
                ("uncertainty_band", "uncertainty_bands"), ("status", "claim_statuses"),
                ("horizon_precision", "horizon_precisions"), ("impact_direction", "impact_directions"),
                ("impact_weight", "impact_weights"), ("event_source", "event_sources"),
            )
            try:
                vcs_vocab = json.loads(vcs_vocab_path.read_text(encoding="utf-8"))
                claims_sql = claims_sql_path.read_text(encoding="utf-8")
                for col, vkey in claims_col_map:
                    expected_vals = set(vcs_vocab.get(vkey) or [])
                    m = re.search(rf"CHECK\s*\([^)]*\b{col}\s+IN\s*\(([^)]+)\)", claims_sql, re.IGNORECASE)
                    if not expected_vals or not m:
                        errors.append(f"logic_claims_tables.sql CHECK({col}) / vocab.{vkey} missing")
                        continue
                    sql_vals = set(re.findall(r"'([^']+)'", m.group(1)))
                    if sql_vals != expected_vals:
                        errors.append(f"logic_claims_tables.sql CHECK({col}) drift vs vocab.{vkey}: missing={sorted(expected_vals - sql_vals)}, extra={sorted(sql_vals - expected_vals)}")
                vcs_summary = " + logic_vcs/claims vocab synced"
            except Exception as exc:
                errors.append(f"failed to validate logic_claims contracts: {exc}")

    passed = not errors
    summary = (
        f"PASS ({len(ssot_archetypes)} archetypes synced across 5 definitions + tracking tiers valid{vcs_summary})"
        if passed
        else f"FAIL ({len(errors)} contract drift error(s))"
    )
    return CheckResult("contract_sync", passed, summary, errors=errors, details={"archetypes": sorted(ssot_archetypes)})


def _run_git(root: Path, args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout


def _get_changed_files(root: Path, base_ref: str | None = None) -> set[str]:
    changed: set[str] = set()
    code, out = _run_git(root, ["status", "--porcelain"])
    if code == 0:
        for line in out.splitlines():
            if len(line) < 4:
                continue
            path_part = line[3:].strip()
            if " -> " in path_part:
                path_part = path_part.split(" -> ", 1)[1].strip()
            if path_part.startswith('"') and path_part.endswith('"'):
                path_part = path_part[1:-1]
            if path_part:
                changed.add(path_part)
    if base_ref:
        code2, out2 = _run_git(root, ["diff", "--name-only", f"{base_ref}...HEAD"])
        if code2 == 0:
            for line in out2.splitlines():
                if line.strip():
                    changed.add(line.strip())
    return changed


def _validate_rfc_approval(root: Path, rfc_id: str) -> tuple[bool, str]:
    rfcs_dir = root / "docs/rfcs"
    if not rfcs_dir.is_dir():
        return False, "docs/rfcs directory does not exist"
    normalized = rfc_id.strip().upper()
    if not re.fullmatch(r"RFC-\d{3,4}", normalized):
        return False, f"invalid RFC id format '{rfc_id}' (expected RFC-001)"
    matches = sorted(rfcs_dir.glob(f"{normalized}*.md"))
    if not matches:
        return False, f"no RFC document matching docs/rfcs/{normalized}*.md"
    rfc_file = matches[0]
    head = "\n".join(rfc_file.read_text(encoding="utf-8").splitlines()[:25])
    if not re.search(r"\b(Approved|In Progress)\b", head, re.IGNORECASE):
        return (
            False,
            f"{rfc_file.relative_to(root).as_posix()} status is not 'Approved' or 'In Progress'",
        )
    return True, rfc_file.relative_to(root).as_posix()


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

    ok, detail = _validate_rfc_approval(root, allow_locked_rfc)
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


def _get_git_net_growth(root: Path, base_ref: str | None = None) -> dict[str, int]:
    """Return net added lines per changed file from working tree (and optional base_ref..HEAD)."""
    growth: dict[str, int] = {}
    commands = [["diff", "--numstat", "HEAD"]]
    if base_ref:
        commands.append(["diff", "--numstat", f"{base_ref}...HEAD"])

    for cmd in commands:
        code, out = _run_git(root, cmd)
        if code != 0:
            continue
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            added, deleted, path_str = parts
            if added == "-" or deleted == "-":
                continue
            growth[path_str] = growth.get(path_str, 0) + (int(added) - int(deleted))
    return growth


def _get_untracked_files(root: Path) -> set[str]:
    code, out = _run_git(root, ["ls-files", "--others", "--exclude-standard"])
    if code != 0:
        return set()
    return {line.strip() for line in out.splitlines() if line.strip()}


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

    net_growth = _get_git_net_growth(root, base_ref=base_ref) if (root / ".git").exists() else {}
    untracked = _get_untracked_files(root) if (root / ".git").exists() else set()

    for base_dir_name in ("modules", "scripts"):
        base_dir = root / base_dir_name
        if not base_dir.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base_dir):
            dirnames[:] = [d for d in sorted(dirnames) if d not in {"tests", "__pycache__"}]
            for fn in sorted(filenames):
                if not fn.endswith(".py"):
                    continue
                path = Path(dirpath) / fn
                rel = path.relative_to(root).as_posix()
                line_count = len(path.read_text(encoding="utf-8", errors="ignore").splitlines())
                if line_count <= max_lines:
                    continue
                monitored_oversized.append((rel, line_count))

                if rel in untracked:
                    msg = f"New file exceeds {max_lines} lines ({line_count}): {rel} — split into focused submodules."
                    (errors if strict else warnings).append(msg)
                elif net_growth.get(rel, 0) > max_growth:
                    msg = (
                        f"Oversized file grew by +{net_growth[rel]} lines (now {line_count} > {max_lines}): "
                        f"{rel} — avoid piling new domain logic into legacy god-files."
                    )
                    (errors if strict else warnings).append(msg)

    passed = not errors
    if errors:
        summary = f"FAIL ({len(errors)} anti-bloat violation(s) under --strict-size)"
    elif warnings:
        summary = f"WARN ({len(warnings)} oversized file growth warning(s); {len(monitored_oversized)} legacy >{max_lines}L tracked)"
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


def check_governance_docs(root: Path) -> CheckResult:
    errors: list[str] = []
    warnings: list[str] = []

    for rel in REQUIRED_GOVERNANCE_FILES:
        if not (root / rel).is_file():
            errors.append(f"Missing required governance file: {rel}")

    decisions_path = root / "DECISIONS.md"
    if decisions_path.is_file():
        size = decisions_path.stat().st_size
        if size > DECISIONS_MAX_BYTES:
            errors.append(
                f"DECISIONS.md size is {size} bytes (> {DECISIONS_MAX_BYTES} bytes ceiling); "
                "archive long ADRs under docs/adr/ and keep root DECISIONS.md as an index."
            )

    arch_path = root / "ARCHITECTURE.md"
    if arch_path.is_file():
        arch_text = arch_path.read_text(encoding="utf-8")
        if "核心实体影响面映射表" not in arch_text:
            warnings.append("ARCHITECTURE.md is missing the '核心实体影响面映射表' (Impact Map) section.")

    passed = not errors
    summary = (
        f"PASS ({len(REQUIRED_GOVERNANCE_FILES)} governance docs present; DECISIONS.md within size ceiling)"
        if passed
        else f"FAIL ({len(errors)} governance doc issue(s))"
    )
    return CheckResult("governance_docs", passed, summary, errors=errors, warnings=warnings)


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
    return test_dirs


def run_unit_tests(root: Path) -> CheckResult:
    test_dirs = _discover_test_dirs(root)
    if not test_dirs:
        return CheckResult("unit_tests", False, "FAIL (no test directories discovered)", errors=["No tests found"])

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


def run_all_checks(
    root: Path,
    *,
    fast: bool = False,
    allow_locked_rfc: str | None = None,
    base_ref: str | None = None,
    strict_size: bool = False,
) -> list[CheckResult]:
    results = [
        check_architecture_isolation(root),
        check_contract_sync(root),
        check_locked_zones(root, allow_locked_rfc=allow_locked_rfc, base_ref=base_ref),
        check_file_bloat(root, base_ref=base_ref, strict=strict_size),
        check_governance_docs(root),
    ]
    if not fast:
        results.append(run_unit_tests(root))
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run V2.0 automated engineering governance gates.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parent.parent, help="Repository root path.")
    parser.add_argument("--fast", action="store_true", help="Run static gates only (skip unit tests).")
    parser.add_argument("--allow-locked-rfc", default=None, help="Approved/In Progress RFC ID authorizing locked-zone edits (e.g. RFC-001).")
    parser.add_argument("--base", default=None, help="Optional git base ref for diff checks (e.g. main).")
    parser.add_argument("--strict-size", action="store_true", help="Fail on oversized new files or >30L growth on >800L files.")
    parser.add_argument("--json", action="store_true", help="Emit structured JSON report.")
    args = parser.parse_args(argv)

    root = args.root.resolve()
    results = run_all_checks(
        root,
        fast=args.fast,
        allow_locked_rfc=args.allow_locked_rfc,
        base_ref=args.base,
        strict_size=args.strict_size,
    )
    overall_ok = all(r.passed for r in results)

    if args.json:
        payload = {
            "passed": overall_ok,
            "checks": [
                {
                    "name": r.name,
                    "passed": r.passed,
                    "summary": r.summary,
                    "errors": r.errors,
                    "warnings": r.warnings,
                    "details": r.details,
                }
                for r in results
            ],
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print("=== V2.0 Engineering Governance Gate (scripts/verify.py) ===")
        for r in results:
            badge = "OK  " if r.passed else "FAIL"
            print(f"[{badge}] {r.name}: {r.summary}")
            for w in r.warnings:
                print(f"       WARN: {w}")
            for e in r.errors:
                for line in e.splitlines():
                    print(f"       ERR : {line}")
        print(f"=== Overall: {'PASS' if overall_ok else 'FAIL'} ===")

    return 0 if overall_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
