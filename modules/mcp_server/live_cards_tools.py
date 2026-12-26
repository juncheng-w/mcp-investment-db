"""MCP ToolGroup for RFC-015 declarative Live Cards & Market Pulse (ADR-018, ADR-030).

Strictly neutral English schemas and descriptions.
Writes ALWAYS follow two-stage confirmation: propose_live_card -> Owner confirmation -> commit_live_card.
"""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig
from modules.live_cards import (
    CARD_KINDS,
    CARD_STATUSES,
    LiveCardError,
    build_market_pulse,
    commit_proposal,
    evaluate_card,
    get_card,
    get_live_card_schema_doc,
    list_cards,
    list_proposals,
    load_runtime_state,
    propose_card,
    render_card_brief_markdown,
    validate_card_spec,
)

from .jobs import JobManager
from .tools.common import ToolExecutionError, _ANNOT_LOCAL_WRITE, _ANNOT_READ_ONLY

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_live_card_schema",
        "get_live_cards",
        "propose_live_card",
        "commit_live_card",
    }
)


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    del config
    return [
        {
            "name": "get_live_card_schema",
            "description": (
                "Return the declarative Live Card JSON schema, the 5 built-in widget types, "
                "safe AST expression rules, and dynamically discovered macro/ticker/intel track IDs."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {"type": "object", "properties": {}},
        },
        {
            "name": "get_live_cards",
            "description": (
                "Read declarative Live Cards together with latest evaluated runtime states "
                "(metrics, signal lights, catalyst countdowns, domino matched fact IDs, attribution, "
                "and observation log). Optionally attach the global cross-asset market pulse."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "card_id": {"type": "string", "description": "Optional single card ID filter."},
                    "status": {"type": "string", "enum": list(CARD_STATUSES)},
                    "card_kind": {"type": "string", "enum": list(CARD_KINDS)},
                    "include_market_pulse": {
                        "type": "boolean",
                        "description": "When true, include cross-asset breadth, sector rotation, and fragility board.",
                    },
                    "include_pending_proposals": {
                        "type": "boolean",
                        "description": "When true, also return pending card proposals awaiting confirmation.",
                    },
                },
            },
        },
        {
            "name": "propose_live_card",
            "description": (
                "Stage a declarative Live Card creation or update proposal after full schema, "
                "AST expression, and dry-run preview evaluation. Strictly two-stage: writes only "
                "to _proposals/ and never modifies active cards until Owner confirms via commit_live_card."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "required": ["spec"],
                "properties": {
                    "spec": {
                        "type": "object",
                        "description": "Complete declarative Live Card JSON spec (call get_live_card_schema first).",
                    },
                    "reason_summary": {
                        "type": "string",
                        "description": "Concise rationale for creating or revising this Live Card.",
                    },
                },
            },
        },
        {
            "name": "commit_live_card",
            "description": (
                "Commit a pending Live Card proposal ONLY after explicit Owner confirmation. "
                "Snapshots previous version for rollback, mounts the card, and runs immediate "
                "deterministic evaluation."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "required": ["proposal_id", "owner_confirmed"],
                "properties": {
                    "proposal_id": {"type": "string"},
                    "owner_confirmed": {
                        "type": "boolean",
                        "description": "Must be true ONLY after explicit Owner approval.",
                    },
                },
            },
        },
    ]


def handle_tool_call(
    name: str,
    args: dict[str, Any],
    *,
    config: AppConfig,
    jobs: JobManager,
) -> dict[str, Any]:
    del jobs
    try:
        if name == "get_live_card_schema":
            return get_live_card_schema_doc(config)

        if name == "get_live_cards":
            cid = str(args.get("card_id") or "").strip() or None
            if cid:
                cards = [get_card(config, cid)]
            else:
                cards = list_cards(
                    config,
                    status=args.get("status"),
                    card_kind=args.get("card_kind"),
                )
            items = []
            for card in cards:
                st = load_runtime_state(config, card["card_id"])
                items.append({
                    "card": card,
                    "state": st,
                    "brief_markdown": render_card_brief_markdown(card, st),
                })
            out: dict[str, Any] = {"cards": items, "count": len(items)}
            if args.get("include_market_pulse"):
                out["market_pulse"] = build_market_pulse(config)
            if args.get("include_pending_proposals"):
                out["pending_proposals"] = list_proposals(config, status="pending")
            return out

        if name == "propose_live_card":
            raw_spec = args.get("spec")
            if not isinstance(raw_spec, dict):
                raise ToolExecutionError("spec must be a JSON object")
            validated = validate_card_spec(raw_spec)
            preview_state = evaluate_card(
                config,
                validated["card_id"],
                persist=False,
                card_override=validated,
            )
            prop = propose_card(
                config,
                validated,
                reason_summary=str(args.get("reason_summary") or ""),
                source_channel="mcp_propose",
            )
            return {
                "proposal_id": prop["proposal_id"],
                "card_id": prop["card_id"],
                "action": prop["action"],
                "base_revision": prop["base_revision"],
                "status": "pending",
                "preview_alert_level": preview_state["alert_level"],
                "preview_widgets": preview_state["widgets_eval"],
                "requires_confirmation": True,
                "next_step": (
                    "Present this card preview to the Owner; only call commit_live_card "
                    "with owner_confirmed=true after explicit Owner approval."
                ),
            }

        if name == "commit_live_card":
            pid = str(args.get("proposal_id") or "").strip()
            confirmed = bool(args.get("owner_confirmed", False))
            spec = commit_proposal(config, pid, owner_confirmed=confirmed)
            state = evaluate_card(config, spec["card_id"], persist=True)
            return {
                "card_id": spec["card_id"],
                "revision": spec["revision"],
                "status": spec["status"],
                "alert_level": state["alert_level"],
                "brief_markdown": render_card_brief_markdown(spec, state),
            }
    except (LiveCardError, ValueError) as exc:
        raise ToolExecutionError(str(exc)) from exc

    raise ToolExecutionError(f"Unknown live_cards tool: {name}")
