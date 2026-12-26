"""Read-only Cycle Cockpit API handlers for modules/web_console (RFC-012, ADR-030).

Delegates strictly to modules.cycle_cockpit L2 shared projection service.
Zero direct SQL, zero 04_owner_notes/ reads, zero absolute paths in responses.
"""

from __future__ import annotations

import re
import sqlite3
from json import JSONDecodeError
from typing import Any

from modules.cycle_cockpit import (
    CockpitError,
    CockpitNotFoundError,
    build_cockpit_catalog,
    build_cockpit_series,
)
from modules.mcp_server.config import McpServerConfig

from .api import WebUiError, WebUiNotFoundError

_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\- ]+){2,}")


def _clean_err(exc: Exception) -> str:
    return _ABS_PATH_RE.sub("<path>", str(exc))[:300]


def dispatch_cockpit_get(
    path: str,
    qs: dict[str, str],
    config: McpServerConfig,
) -> dict[str, Any] | None:
    """Handle GET /api/ui/cockpit/* endpoints; return None if route does not match."""
    if path == "/api/ui/cockpit/catalog":
        mode = str(qs.get("mode") or "lab").strip().lower()
        try:
            return build_cockpit_catalog(config.app, mode=mode)
        except (CockpitError, sqlite3.Error, JSONDecodeError, ValueError) as exc:
            raise WebUiError(_clean_err(exc)) from exc

    if path == "/api/ui/cockpit/series":
        mode = str(qs.get("mode") or "lab").strip().lower()
        instrument_type = str(qs.get("instrument_type") or "equity").strip().lower()
        symbol = str(qs.get("symbol") or ("NVDA" if instrument_type == "equity" else "index.ndx")).strip()
        granularity = str(qs.get("granularity") or "weekly").strip().lower()
        fundamental_metric = str(qs.get("fundamental_metric") or "revenue_yoy").strip().lower()
        as_of = str(qs.get("as_of") or "").strip() or None
        eval_run_id = str(qs.get("eval_run_id") or "").strip() or None
        try:
            return build_cockpit_series(
                config.app,
                mode=mode,
                instrument_type=instrument_type,
                symbol=symbol,
                granularity=granularity,
                fundamental_metric=fundamental_metric,
                as_of=as_of,
                eval_run_id=eval_run_id,
            )
        except CockpitNotFoundError as exc:
            raise WebUiNotFoundError(_clean_err(exc)) from exc
        except (CockpitError, sqlite3.Error, JSONDecodeError, ValueError) as exc:
            raise WebUiError(_clean_err(exc)) from exc

    return None
