"""Read-only Forward Prediction Ledger API handler for modules/web_console (RFC-014, ADR-030).

Delegates strictly to modules.forward_ledger shared L2 service.
Zero direct SQL, zero 04_owner_notes/ reads, zero absolute paths in responses.
"""

from __future__ import annotations

import re
from typing import Any

from modules.forward_ledger import ForwardLedgerError, build_forward_ledger_report
from modules.mcp_server.config import McpServerConfig

from .api import WebUiError

_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\- ]+){2,}")


def _sanitize(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _sanitize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize(x) for x in obj]
    if isinstance(obj, str):
        return _ABS_PATH_RE.sub("<path>", obj)
    return obj


def handle_get_forward_ledger_report(
    config: McpServerConfig,
    qs: dict[str, str],
) -> dict[str, Any]:
    """Handle GET /api/ui/forward-ledger/report (strictly read-only)."""
    scope = str(qs.get("scope") or "").strip().lower() or None
    target_id = str(qs.get("target_id") or "").strip() or None
    status = str(qs.get("status") or "").strip().lower() or None
    try:
        report = build_forward_ledger_report(
            config.app,
            scope=scope,
            target_id=target_id,
            status=status,
        )
    except (ForwardLedgerError, ValueError) as exc:
        raise WebUiError(_ABS_PATH_RE.sub("<path>", str(exc))[:300]) from exc
    return _sanitize(report)
