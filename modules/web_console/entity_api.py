"""Entity Detail Workbench API handlers for modules/web_console (ADR-030).

Strictly zero direct SQL queries, zero 04_owner_notes/ reads, and zero mcp_server
business imports: delegates everything to modules.logic_vcs public APIs.
"""

from __future__ import annotations

from typing import Any

from modules.logic_vcs import (
    DEFAULT_BRANCH,
    LogicVcsError,
    create_claim_rule,
    deactivate_claim_rule,
    get_entity_workspace,
    human_apply_claim_op,
    human_save_entity_note,
    list_entities_directory,
    record_claim_impact,
    record_rule_observation,
    validate_iso_date,
)
from modules.mcp_server.config import McpServerConfig
from modules.virtual_clock import ResearchClock

from .api import WebUiError


def _parse_bool(raw: Any, *, default: bool = True) -> bool:
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return default
    if isinstance(raw, bool):
        return raw
    low = str(raw).strip().lower()
    if low in ("1", "true", "yes"):
        return True
    if low in ("0", "false", "no"):
        return False
    raise WebUiError(f"Invalid boolean value: {raw!r}")


def _parse_optional_clock(raw_as_of: str | None) -> ResearchClock | None:
    if raw_as_of is None or not str(raw_as_of).strip():
        return None
    try:
        day = validate_iso_date(str(raw_as_of).strip(), "as_of")
    except LogicVcsError as exc:
        raise WebUiError(str(exc)) from exc
    assert day is not None
    return ResearchClock.virtual(day, sandbox_id="ui-readonly-preview")


def handle_get_entities(config: McpServerConfig, qs: dict[str, str]) -> dict[str, Any]:
    clock = _parse_optional_clock(qs.get("as_of"))
    branch = str(qs.get("branch") or DEFAULT_BRANCH).strip() or DEFAULT_BRANCH
    try:
        return list_entities_directory(config.app, branch=branch, clock=clock)
    except (LogicVcsError, ValueError) as exc:
        raise WebUiError(str(exc)) from exc


def handle_get_entity_detail(
    config: McpServerConfig, scope: str, target_id: str, qs: dict[str, str]
) -> dict[str, Any]:
    clock = _parse_optional_clock(qs.get("as_of"))
    include_resolved = _parse_bool(qs.get("include_resolved"), default=True)
    branch = str(qs.get("branch") or DEFAULT_BRANCH).strip() or DEFAULT_BRANCH
    try:
        return get_entity_workspace(
            config.app,
            scope=scope,
            target_id=target_id,
            branch=branch,
            include_resolved=include_resolved,
            clock=clock,
        )
    except (LogicVcsError, ValueError) as exc:
        raise WebUiError(str(exc)) from exc


def handle_post_entity_note(config: McpServerConfig, body: dict[str, Any]) -> dict[str, Any]:
    try:
        return human_save_entity_note(
            config.app,
            scope=str(body.get("scope") or ""),
            target_id=body.get("target_id"),
            content=str(body.get("content") or ""),
            commit_message=str(body.get("commit_message") or "Web console direct edit"),
            action_type=str(body.get("action_type") or "revise"),
            stance=body.get("stance") or None,
            confidence=body.get("confidence") or None,
            holding_horizon=body.get("holding_horizon") or None,
            next_review_date=body.get("next_review_date") or None,
            display_title=body.get("display_title") or None,
            driver_category=body.get("driver_category") or None,
        )
    except (LogicVcsError, ValueError) as exc:
        raise WebUiError(str(exc)) from exc


def handle_post_entity_claim(config: McpServerConfig, body: dict[str, Any]) -> dict[str, Any]:
    claim_op = body.get("claim_op")
    if not isinstance(claim_op, dict):
        raise WebUiError("claim_op must be an object")
    initial_rule = body.get("initial_rule")
    if initial_rule is not None and not isinstance(initial_rule, dict):
        raise WebUiError("initial_rule must be an object when provided")
    try:
        return human_apply_claim_op(
            config.app,
            scope=str(body.get("scope") or ""),
            target_id=body.get("target_id"),
            claim_op=claim_op,
            commit_message=body.get("commit_message"),
            initial_rule=initial_rule,
        )
    except (LogicVcsError, ValueError) as exc:
        raise WebUiError(str(exc)) from exc


def handle_post_entity_rule(config: McpServerConfig, body: dict[str, Any]) -> dict[str, Any]:
    action = str(body.get("action") or "").strip().lower()
    try:
        if action == "create":
            return {
                "status": "created",
                "rule": create_claim_rule(
                    config.app,
                    claim_id=str(body.get("claim_id") or ""),
                    rule_kind=str(body.get("rule_kind") or ""),
                    label=str(body.get("label") or ""),
                    rule_spec=body.get("rule_spec") if isinstance(body.get("rule_spec"), dict) else {},
                    severity=str(body.get("severity") or "kill"),
                    last_observed_value=body.get("observed_value"),
                    last_observed_text=body.get("observed_text"),
                    last_observed_period=body.get("observed_period"),
                    last_observed_source=body.get("observed_source"),
                    last_observed_at=body.get("observed_at"),
                ),
            }
        if action == "record_observation":
            return {
                "status": "updated",
                "rule": record_rule_observation(
                    config.app,
                    rule_id=str(body.get("rule_id") or ""),
                    observed_value=body.get("observed_value"),
                    observed_text=body.get("observed_text"),
                    observed_period=body.get("observed_period"),
                    observed_source=body.get("observed_source"),
                    observed_at=body.get("observed_at"),
                ),
            }
        if action == "deactivate":
            return {
                "status": "deactivated",
                "rule": deactivate_claim_rule(
                    config.app,
                    rule_id=str(body.get("rule_id") or ""),
                ),
            }
    except (LogicVcsError, ValueError) as exc:
        raise WebUiError(str(exc)) from exc
    raise WebUiError(f"Unsupported rule action: {action!r}")


def handle_post_entity_impact(config: McpServerConfig, body: dict[str, Any]) -> dict[str, Any]:
    try:
        return record_claim_impact(
            config.app,
            claim_id=str(body.get("claim_id") or ""),
            event_source=str(body.get("event_source") or "manual"),
            event_ref=str(body.get("event_ref") or ""),
            event_published_at=str(body.get("event_published_at") or ""),
            impact_direction=str(body.get("impact_direction") or ""),
            impact_weight=str(body.get("impact_weight") or "medium"),
            summary=str(body.get("summary") or ""),
        )
    except (LogicVcsError, ValueError) as exc:
        raise WebUiError(str(exc)) from exc


def dispatch_entity_get(
    path: str, qs: dict[str, str], config: McpServerConfig
) -> dict[str, Any] | None:
    """Dispatch GET /api/ui/entities and /api/ui/entity/<scope>/<target_id>, or return None."""
    from urllib.parse import unquote

    from .api import WebUiNotFoundError

    if path == "/api/ui/entities":
        return handle_get_entities(config, qs)
    if path.startswith("/api/ui/entity/"):
        parts = path[len("/api/ui/entity/"):].split("/", 1)
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            raise WebUiNotFoundError("Expected /api/ui/entity/<scope>/<target_id>")
        return handle_get_entity_detail(
            config, unquote(parts[0]).strip(), unquote(parts[1]).strip(), qs
        )
    return None


def dispatch_entity_post(
    path: str, body: dict[str, Any], config: McpServerConfig
) -> dict[str, Any] | None:
    """Dispatch POST /api/ui/entity/{note,claim,rule,impact}, or return None."""
    handlers = {
        "/api/ui/entity/note": handle_post_entity_note,
        "/api/ui/entity/claim": handle_post_entity_claim,
        "/api/ui/entity/rule": handle_post_entity_rule,
        "/api/ui/entity/impact": handle_post_entity_impact,
    }
    fn = handlers.get(path)
    return fn(config, body) if fn is not None else None
