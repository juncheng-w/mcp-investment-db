"""ADR-030 L2 Dual-Track Isolation AST Guard (scripts/verify_l2.py).

Enforces separation between the two L2 interaction tracks:
  - Track A: modules/web_console/  (human UI track)
  - Track B: modules/mcp_server/   (external AI MCP assistant track)

Both tracks share underlying databases & domain services, but must NOT
cross-import each other's business/interaction layers:
  1. web_console may only import process/server plumbing from mcp_server
     (config, jobs, oauth); importing tools/prompts/owner_notes/vcs_tools/clock_tools is forbidden.
  2. mcp_server may only import web_console from server.py (HTTP mount) and
     web_ui.py (backward-compatible thin shim); tools/owner_notes/prompts must not import web_console.
"""

from __future__ import annotations

import ast
import os
from pathlib import Path

WEB_CONSOLE_ALLOWED_MCP_IMPORTS: frozenset[str] = frozenset(
    {
        "modules.mcp_server.config",
        "modules.mcp_server.jobs",
        "modules.mcp_server.oauth",
    }
)

MCP_ALLOWED_WEB_CONSOLE_IMPORTERS: frozenset[str] = frozenset(
    {
        "modules/mcp_server/server.py",
        "modules/mcp_server/web_ui.py",
    }
)


def _iter_py(root: Path, mod: str) -> list[Path]:
    mod_dir = root / "modules" / mod
    if not mod_dir.is_dir():
        return []
    out: list[Path] = []
    for dp, dns, fns in os.walk(mod_dir):
        dns[:] = [d for d in sorted(dns) if d not in {"tests", "__pycache__"}]
        for fn in sorted(fns):
            if fn.endswith(".py"):
                out.append(Path(dp) / fn)
    return out


def _extract_targets(node: ast.AST, rel_path: str) -> list[str]:
    targets: list[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            targets.append(alias.name)
    elif isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        if node.level > 0:
            # Resolve relative import against package path
            parts = list(Path(rel_path).with_suffix("").parts)
            if parts and parts[-1] == "__init__":
                parts.pop()
            base = parts[: max(0, len(parts) - node.level)]
            full_mod = ".".join([*base, *([mod] if mod else [])])
        else:
            full_mod = mod
        if full_mod:
            targets.append(full_mod)
        for alias in node.names:
            targets.append(f"{full_mod}.{alias.name}" if full_mod else alias.name)
    return targets


def _is_allowed(target: str, allowlist: frozenset[str]) -> bool:
    return any(target == ok or target.startswith(ok + ".") for ok in allowlist)


def check_l2_dual_track_isolation(root: Path) -> list[str]:
    errors: list[str] = []

    # 1. Track A (web_console) must not import Track B (mcp_server) business layers
    for path in _iter_py(root, "web_console"):
        rel = path.relative_to(root).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            for target in _extract_targets(node, rel):
                is_mcp = target == "modules.mcp_server" or target.startswith("modules.mcp_server.")
                if is_mcp and not _is_allowed(target, WEB_CONSOLE_ALLOWED_MCP_IMPORTS):
                    errors.append(
                        f"{rel}:{node.lineno} [L2-DUAL-TRACK] web_console forbidden import '{target}' "
                        "(ADR-030: share domain services instead of importing mcp_server business layer)"
                    )

    # 2. Track B (mcp_server) business layers must not import Track A (web_console)
    for path in _iter_py(root, "mcp_server"):
        rel = path.relative_to(root).as_posix()
        if rel in MCP_ALLOWED_WEB_CONSOLE_IMPORTERS:
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            for target in _extract_targets(node, rel):
                if target == "modules.web_console" or target.startswith("modules.web_console.") or target == "web_console" or target.startswith("web_console."):
                    errors.append(
                        f"{rel}:{node.lineno} [L2-DUAL-TRACK] mcp_server forbidden import '{target}' "
                        "(ADR-030: only server.py/web_ui.py shim may mount web_console)"
                    )

    return errors
