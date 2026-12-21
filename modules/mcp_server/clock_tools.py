"""MCP ToolGroup for RFC-002 virtual clock health tick and logic uncertainty claims.

Strictly neutral English schemas and descriptions (ADR-018) with zero references
to specific company tickers or geopolitical topics.
"""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs import (
    DEFAULT_BRANCH,
    LogicVcsError,
    build_bitemporal_horizon_view,
    list_claims,
    load_vocab,
    record_claim_impact,
    run_logic_health_tick,
    validate_iso_date,
)
from modules.virtual_clock import ResearchClock

from .jobs import JobManager
from .tools.common import ToolExecutionError, _ANNOT_LOCAL_WRITE, _ANNOT_READ_ONLY

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_logic_health_tick",
        "list_logic_claims",
        "link_event_to_claims",
    }
)


def get_propose_claims_schema_properties(config: AppConfig) -> dict[str, Any]:
    """Return optional RFC-002 claims_ops schema property derived from SSOT vocab."""
    vocab = load_vocab(config)
    return {
        "claims_ops": {
            "type": "array",
            "description": (
                "Optional list of forward-looking claim operations (create, supersede, resolve) "
                "applied atomically upon explicit confirmation via commit_owner_note_update."
            ),
            "items": {
                "type": "object",
                "properties": {
                    "op": {"type": "string", "enum": ["create", "supersede", "resolve"]},
                    "claim_id": {"type": "string", "description": "Required when op='resolve'."},
                    "supersedes_claim_id": {
                        "type": "string",
                        "description": "Required when op='supersede'.",
                    },
                    "short_label": {
                        "type": "string",
                        "description": "Compact label (<= 40 chars) for timeline rendering.",
                    },
                    "claim_text": {"type": "string", "description": "Full falsifiable forward claim statement."},
                    "claim_type": {"type": "string", "enum": list(vocab["claim_types"])},
                    "horizon_start_date": {"type": "string", "description": "Optional YYYY-MM-DD start date."},
                    "horizon_end_date": {"type": "string", "description": "Optional YYYY-MM-DD end date."},
                    "horizon_precision": {"type": "string", "enum": list(vocab["horizon_precisions"])},
                    "review_date": {"type": "string", "description": "Mandatory review date if horizon_end_date is omitted."},
                    "milestones": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "date": {"type": "string"},
                                "label": {"type": "string"},
                            },
                            "required": ["date", "label"],
                        },
                    },
                    "prob_estimate": {
                        "type": "number",
                        "minimum": 0.01,
                        "maximum": 0.99,
                        "description": "Optional subjective probability in [0.01, 0.99].",
                    },
                    "uncertainty_band": {"type": "string", "enum": list(vocab["uncertainty_bands"])},
                    "observable_metric": {"type": "string"},
                    "falsification_rule": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["confirmed", "partially_confirmed", "falsified", "expired_unresolved"],
                        "description": "Terminal outcome status required when op='resolve'.",
                    },
                    "resolution_note": {"type": "string"},
                    "impact_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional event impact IDs to bind to the resulting commit.",
                    },
                },
                "required": ["op"],
            },
        }
    }


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    vocab = load_vocab(config)
    return [
        {
            "name": "get_logic_health_tick",
            "description": (
                "Deterministic, read-only, 0-token health scan of open forward claims and scoped "
                "logic heads. Classifies items as fresh, due_for_review, stale, horizon_expired, "
                "or upstream_drifted. Pass optional simulate_as_of (YYYY-MM-DD) for a purely read-only "
                "what-if projection without altering the live process clock."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "simulate_as_of": {
                        "type": "string",
                        "description": "Optional read-only simulation date (YYYY-MM-DD). Never mutates global clock or disk state.",
                    },
                    "branch": {
                        "type": "string",
                        "default": DEFAULT_BRANCH,
                        "description": "Logic branch name (default 'main').",
                    },
                    "stale_days": {
                        "type": "integer",
                        "default": 90,
                        "description": "Age threshold in days before classifying an open item as stale.",
                    },
                    "due_soon_days": {
                        "type": "integer",
                        "default": 14,
                        "description": "Lookahead window in days for upcoming review_date flags.",
                    },
                    "include_horizon_view": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, also returns the framework-agnostic bitemporal horizon JSON view.",
                    },
                },
            },
        },
        {
            "name": "list_logic_claims",
            "description": (
                "Read-only query of structured forward-looking logic claims and their linked "
                "event impact records, optionally filtered by scope, target_id, status, or group."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": list(vocab["scopes"])},
                    "target_id": {
                        "type": "string",
                        "description": "Optional target identifier ('MARKET', 'Theme:<Slug>', or ticker symbol).",
                    },
                    "status": {"type": "string", "enum": list(vocab["claim_statuses"])},
                    "claim_group_id": {"type": "string"},
                    "include_resolved": {"type": "boolean", "default": True},
                    "branch": {"type": "string", "default": DEFAULT_BRANCH},
                    "limit": {"type": "integer", "default": 100},
                },
            },
        },
        {
            "name": "link_event_to_claims",
            "description": (
                "Idempotently record how an observed event impacts an existing forward-looking "
                "logic claim (reinforces, challenges, invalidates, or inconclusive). Does not "
                "rewrite note files or close claims; use propose_owner_note_update with claims_ops "
                "and explicit user confirmation to revise or resolve claims."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "claim_id": {"type": "string"},
                    "event_source": {"type": "string", "enum": list(vocab["event_sources"])},
                    "event_ref": {
                        "type": "string",
                        "description": "Unique event identifier (e.g. inbox event_id, filing accession, or manual ID).",
                    },
                    "event_published_at": {
                        "type": "string",
                        "description": "Event publication date or UTC ISO-8601 timestamp (must not exceed observation time).",
                    },
                    "impact_direction": {"type": "string", "enum": list(vocab["impact_directions"])},
                    "impact_weight": {
                        "type": "string",
                        "enum": list(vocab["impact_weights"]),
                        "default": "medium",
                    },
                    "summary": {"type": "string", "description": "Concise summary of the event's impact on the claim."},
                    "mark_under_review": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, moves an open claim to under_review for challenging or invalidating impacts.",
                    },
                },
                "required": [
                    "claim_id",
                    "event_source",
                    "event_ref",
                    "event_published_at",
                    "impact_direction",
                    "summary",
                ],
            },
        },
    ]


def dispatch_tool(
    name: str,
    args: dict[str, Any],
    *,
    config: AppConfig,
    jobs: JobManager,
) -> dict[str, Any]:
    _ = jobs
    try:
        if name == "get_logic_health_tick":
            sim_raw = args.get("simulate_as_of")
            clock: ResearchClock | None = None
            if sim_raw is not None and str(sim_raw).strip():
                validated_date = validate_iso_date(str(sim_raw), "simulate_as_of")
                assert validated_date is not None
                clock = ResearchClock.virtual(validated_date, sandbox_id="readonly-preview")
            branch = str(args.get("branch") or DEFAULT_BRANCH)
            stale_days = max(1, int(args.get("stale_days", 90)))
            due_soon_days = max(0, int(args.get("due_soon_days", 14)))
            res = run_logic_health_tick(
                config,
                clock=clock,
                branch=branch,
                stale_days=stale_days,
                due_soon_days=due_soon_days,
            )
            if bool(args.get("include_horizon_view", False)):
                res["horizon_view"] = build_bitemporal_horizon_view(
                    config,
                    clock=clock,
                    branch=branch,
                    stale_days=stale_days,
                    due_soon_days=due_soon_days,
                )
            return res

        if name == "list_logic_claims":
            items = list_claims(
                config,
                scope=args.get("scope"),
                target_id=args.get("target_id"),
                status=args.get("status"),
                claim_group_id=args.get("claim_group_id"),
                include_resolved=bool(args.get("include_resolved", True)),
                branch=str(args.get("branch") or DEFAULT_BRANCH),
                limit=int(args.get("limit", 100)),
            )
            return {"count": len(items), "claims": items}

        if name == "link_event_to_claims":
            return record_claim_impact(
                config,
                claim_id=str(args.get("claim_id") or ""),
                event_source=str(args.get("event_source") or ""),
                event_ref=str(args.get("event_ref") or ""),
                event_published_at=str(args.get("event_published_at") or ""),
                impact_direction=str(args.get("impact_direction") or ""),
                impact_weight=str(args.get("impact_weight") or "medium"),
                summary=str(args.get("summary") or ""),
                mark_under_review=bool(args.get("mark_under_review", False)),
            )
    except (LogicVcsError, ValueError) as exc:
        raise ToolExecutionError(str(exc)) from exc

    raise ToolExecutionError(f"Unknown tool: {name}")
