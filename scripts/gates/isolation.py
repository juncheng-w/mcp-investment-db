"""AST-based L0/L1 architectural isolation and virtual-clock purity gate."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from .l2_isolation import check_l2_dual_track_isolation
from .types import CheckResult, iter_module_py_files

L0_CORE_MODULES: frozenset[str] = frozenset(
    {
        "core_store",
        "sec_ingestor",
        "market_ingestor",
        "metrics_engine",
        "virtual_clock",
        "macro_ingestor",
        "cycle_lab",
        "causal_ontology",
    }
)
L0_NO_OWNER_NOTES_MODULES: frozenset[str] = frozenset(
    {
        "sec_ingestor",
        "market_ingestor",
        "metrics_engine",
        "virtual_clock",
        "macro_ingestor",
        "cycle_lab",
        "causal_ontology",
    }
)
L1_BLIND_MODULES: frozenset[str] = frozenset({"qualitative_curator", "delta_monitor", "intel_hub", "cycle_reasoner"})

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
        "logic_vcs",
        "modules.logic_vcs",
        "web_console",
        "modules.web_console",
        "cycle_cockpit",
        "modules.cycle_cockpit",
        "forward_ledger",
        "modules.forward_ledger",
        "live_cards",
        "modules.live_cards",
    }
)

L1_FORBIDDEN_IMPORTS: frozenset[str] = frozenset(
    {
        "owner_notes",
        "modules.mcp_server",
        "modules.mcp_server.owner_notes",
        "logic_vcs",
        "modules.logic_vcs",
        "web_console",
        "modules.web_console",
        "cycle_cockpit",
        "modules.cycle_cockpit",
        "forward_ledger",
        "modules.forward_ledger",
        "live_cards",
        "modules.live_cards",
    }
)

L1_IMPORT_ALLOWLIST: dict[str, frozenset[str]] = {
    "modules/delta_monitor/__main__.py": frozenset(
        {
            "modules.mcp_server.config",
            "modules.mcp_server.notifier",
        }
    )
}


def _collect_docstring_node_ids(tree: ast.AST) -> set[int]:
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


def _matches_forbidden_import(
    target: str, forbidden: frozenset[str], allowed: frozenset[str] = frozenset()
) -> bool:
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
    if "04_owner_notes" not in text:
        return False
    cleaned = re.sub(r"\[\[04_owner_notes/[^\]]*\]\]?", "", text)
    cleaned = cleaned.replace("[[04_owner_notes/", "")
    return "04_owner_notes" in cleaned


def check_architecture_isolation(root: Path) -> CheckResult:
    errors: list[str] = []
    scanned = 0

    all_checked = L0_CORE_MODULES | L1_BLIND_MODULES
    for mod, path in iter_module_py_files(root, all_checked):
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

    for mod, path in iter_module_py_files(root, frozenset({"virtual_clock", "logic_vcs", "forward_ledger", "live_cards"})):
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
            if (
                isinstance(fn, ast.Attribute)
                and fn.attr in {"now", "today", "utcnow", "fromtimestamp"}
                and isinstance(fn.value, ast.Name)
                and fn.value.id in {"datetime", "date"}
            ):
                errors.append(
                    f"{rel}:{node.lineno} [CLOCK-ISO] bare wall-clock call "
                    f"'{fn.value.id}.{fn.attr}()' forbidden; inject ResearchClock"
                )
            elif isinstance(fn, ast.Name) and fn.id == "utc_now_iso":
                errors.append(
                    f"{rel}:{node.lineno} [CLOCK-ISO] bare 'utc_now_iso()' forbidden; inject ResearchClock"
                )

    errors.extend(check_l2_dual_track_isolation(root))
    passed = not errors
    summary = (
        f"PASS ({scanned} L0/L1 source files verified)"
        if passed
        else f"FAIL ({len(errors)} architectural isolation violation(s))"
    )
    return CheckResult(
        "architecture_isolation", passed, summary, errors=errors, details={"scanned_files": scanned}
    )
