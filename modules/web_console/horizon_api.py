"""Read-only Horizon & Logic VCS API handlers for modules/web_console (RFC-003 Slice 2).

Strictly zero direct SQL queries and zero 04_owner_notes/ file reads:
all data comes from modules.logic_vcs public read-only APIs.
"""

from __future__ import annotations

import re
from typing import Any

from modules.core_store import validate_ticker
from modules.logic_vcs import (
    DEFAULT_BRANCH,
    TERMINAL_CLAIM_STATUSES,
    LogicVcsError,
    build_bitemporal_horizon_view,
    get_claim,
    get_commit_detail,
    list_claims,
    validate_iso_date,
)
from modules.mcp_server.config import McpServerConfig
from modules.virtual_clock import ResearchClock

from .api import WebUiError, WebUiNotFoundError

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._\-]{4,80}$")


def _parse_bool_qs(raw: str | None, *, default: bool = True) -> bool:
    if raw is None or raw.strip() == "":
        return default
    low = raw.strip().lower()
    if low in ("1", "true", "yes"):
        return True
    if low in ("0", "false", "no"):
        return False
    raise WebUiError(f"Invalid boolean query parameter: {raw!r}")


def _parse_optional_as_of(raw: str | None) -> str | None:
    if raw is None or raw.strip() == "":
        return None
    try:
        return validate_iso_date(raw.strip(), "as_of")
    except LogicVcsError as exc:
        raise WebUiError(str(exc)) from exc


def _parse_tickers_qs(raw: str | None) -> list[str] | None:
    if raw is None or raw.strip() == "":
        return None
    out: list[str] = []
    for part in raw.split(","):
        s = part.strip()
        if not s:
            continue
        try:
            out.append(validate_ticker(s))
        except ValueError as exc:
            raise WebUiError(str(exc)) from exc
    return out or None


def handle_get_logic_horizon(config: McpServerConfig, qs: dict[str, str]) -> dict[str, Any]:
    """Read-only bitemporal logic horizon JSON view (never mutates global clock or disk)."""
    norm_as_of = _parse_optional_as_of(qs.get("as_of"))
    tickers_list = _parse_tickers_qs(qs.get("tickers"))
    include_resolved = _parse_bool_qs(qs.get("include_resolved"), default=True)
    branch = str(qs.get("branch") or DEFAULT_BRANCH).strip() or DEFAULT_BRANCH

    clock = (
        ResearchClock.virtual(norm_as_of, sandbox_id="ui-readonly-preview")
        if norm_as_of is not None
        else None
    )
    try:
        view = build_bitemporal_horizon_view(
            config.app,
            clock=clock,
            tickers=tickers_list,
            include_resolved=include_resolved,
            branch=branch,
        )
    except LogicVcsError as exc:
        raise WebUiError(str(exc)) from exc
    return {**view, "overlays": []}


def handle_get_logic_commit(config: McpServerConfig, commit_id: str) -> dict[str, Any]:
    """Read-only commit detail with frozen context snapshot, diff, and linked claims."""
    clean_cid = str(commit_id or "").strip()
    if not _SAFE_ID_RE.fullmatch(clean_cid):
        raise WebUiError(f"Invalid commit_id: {commit_id!r}")
    detail = get_commit_detail(config.app, clean_cid)
    if detail is None:
        raise WebUiNotFoundError(f"Commit not found: {clean_cid}")
    scope_claims = list_claims(
        config.app,
        scope=detail["scope"],
        target_id=detail["target_id"],
        include_resolved=True,
        branch=detail["branch"],
    )
    created_claims = [c for c in scope_claims if c.get("created_commit_id") == clean_cid]
    resolved_claims = [c for c in scope_claims if c.get("resolved_by_commit_id") == clean_cid]
    return {
        **detail,
        "created_claims": created_claims,
        "resolved_claims": resolved_claims,
    }


def handle_get_logic_claim(
    config: McpServerConfig, claim_id: str, qs: dict[str, str]
) -> dict[str, Any]:
    """Read-only claim detail with optional strict Point-in-Time as_of projection."""
    clean_id = str(claim_id or "").strip()
    if not _SAFE_ID_RE.fullmatch(clean_id):
        raise WebUiError(f"Invalid claim_id: {claim_id!r}")
    norm_as_of = _parse_optional_as_of(qs.get("as_of"))
    claim = get_claim(config.app, clean_id)
    if claim is None:
        raise WebUiNotFoundError(f"Claim not found: {clean_id}")

    if norm_as_of is None:
        return claim

    if str(claim.get("as_of_date") or "")[:10] > norm_as_of:
        raise WebUiNotFoundError(f"Claim not found as of {norm_as_of}: {clean_id}")

    projected = dict(claim)
    resolved_at = projected.get("resolved_at")
    if (
        resolved_at
        and str(resolved_at)[:10] > norm_as_of
        and projected.get("status") in TERMINAL_CLAIM_STATUSES
    ):
        projected["status"] = "open"
        projected["resolved_at"] = None
        projected["resolved_by_commit_id"] = None
        projected["resolution_note"] = None

    commit_eff_cache: dict[str, str | None] = {}
    filtered_impacts: list[dict[str, Any]] = []
    for imp in projected.get("impacts") or []:
        pub_day = str(imp.get("event_published_at") or "")[:10]
        obs_day = str(imp.get("observed_at") or "")[:10]
        if pub_day > norm_as_of or obs_day > norm_as_of:
            continue
        imp_copy = dict(imp)
        res_cid = imp_copy.get("resulting_commit_id")
        if res_cid:
            res_key = str(res_cid)
            if res_key not in commit_eff_cache:
                det = get_commit_detail(config.app, res_key)
                commit_eff_cache[res_key] = str(det["effective_date"])[:10] if det else None
            eff_date = commit_eff_cache[res_key]
            if eff_date is None or eff_date > norm_as_of:
                imp_copy["resulting_commit_id"] = None
        filtered_impacts.append(imp_copy)
    projected["impacts"] = filtered_impacts
    return projected
