"""MCP ToolGroup for RFC-014 production forward-prediction ledger (ADR-018, ADR-030).

Strictly neutral English schemas and descriptions. Writes ALWAYS route through the
existing two-stage `propose_owner_note_update -> Owner confirmation -> commit_owner_note_update`
flow; never mutates `logic_claims` directly.
"""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig
from modules.forward_ledger import (
    FORWARD_CLAIM_TYPES,
    ForwardLedgerError,
    build_forward_ledger_report,
    create_prod_snapshot,
    render_forward_ledger_markdown,
    validate_and_build_claim_op,
    validate_forward_claim_draft,
)
from modules.logic_vcs import load_vocab

from .jobs import JobManager
from .owner_notes import OwnerNotesError, propose_owner_note_update
from .tools.common import ToolExecutionError, _ANNOT_LOCAL_WRITE, _ANNOT_READ_ONLY

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_forward_ledger_report",
        "propose_forward_claim",
    }
)


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    vocab = load_vocab(config)
    return [
        {
            "name": "get_forward_ledger_report",
            "description": (
                "Read-only summary of recorded forward-prediction ledger claims, verifying "
                "immutable baseline snapshot SHA-256 integrity, due/overdue status, and "
                "simple hit-rate breakdowns by scope, claim type, and probability bucket."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": list(vocab["scopes"]),
                        "description": "Optional scope filter: macro, theme, or ticker.",
                    },
                    "target_id": {
                        "type": "string",
                        "description": "Optional target identifier (ticker symbol, 'Theme:<Slug>', or 'MARKET').",
                    },
                    "status": {
                        "type": "string",
                        "enum": list(vocab["claim_statuses"]),
                        "description": "Optional lifecycle status filter.",
                    },
                },
            },
        },
        {
            "name": "propose_forward_claim",
            "description": (
                "Stage a falsifiable forward-prediction claim anchored to a newly frozen immutable "
                "production PoT snapshot. Strictly two-stage: returns a pending proposal_id requiring "
                "explicit Owner confirmation via commit_owner_note_update (never writes logic_claims "
                "directly). Requires explicit probability in [0.01, 0.99], observable_metric, "
                "falsification_rule, and forbids buy/sell/position/target-price language."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {"type": "string", "enum": list(vocab["scopes"])},
                    "target_id": {
                        "type": "string",
                        "description": "Production ticker symbol, 'Theme:<Slug>', or 'MARKET'.",
                    },
                    "short_label": {
                        "type": "string",
                        "description": "Compact neutral label (<= 40 chars).",
                    },
                    "claim_text": {
                        "type": "string",
                        "description": "Full falsifiable forward statement (no buy/sell/target-price wording).",
                    },
                    "claim_type": {"type": "string", "enum": list(FORWARD_CLAIM_TYPES)},
                    "prob_estimate": {
                        "type": "number",
                        "minimum": 0.01,
                        "maximum": 0.99,
                        "description": "Owner-supplied subjective probability in [0.01, 0.99] (mandatory; no default).",
                    },
                    "observable_metric": {
                        "type": "string",
                        "description": "Objective future metric or filing item used to score this claim.",
                    },
                    "falsification_rule": {
                        "type": "string",
                        "description": "Explicit condition that falsifies this claim.",
                    },
                    "horizon_end_date": {
                        "type": "string",
                        "description": "YYYY-MM-DD expiry date (required unless claim_type='kill_condition').",
                    },
                    "review_date": {
                        "type": "string",
                        "description": "YYYY-MM-DD review date (required when claim_type='kill_condition' and horizon_end_date omitted).",
                    },
                    "uncertainty_band": {"type": "string", "enum": list(vocab["uncertainty_bands"])},
                    "reason_summary": {
                        "type": "string",
                        "description": "Concise rationale for staging this forward prediction.",
                    },
                },
                "required": [
                    "scope",
                    "target_id",
                    "short_label",
                    "claim_text",
                    "claim_type",
                    "prob_estimate",
                    "observable_metric",
                    "falsification_rule",
                    "reason_summary",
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
    del jobs
    try:
        if name == "get_forward_ledger_report":
            report = build_forward_ledger_report(
                config,
                scope=args.get("scope"),
                target_id=args.get("target_id"),
                status=args.get("status"),
            )
            return {
                "report": report,
                "markdown": render_forward_ledger_markdown(report),
            }

        if name == "propose_forward_claim":
            scope = str(args.get("scope") or "").strip().lower()
            target_id = str(args.get("target_id") or "").strip()
            # Validate draft inputs FIRST so rejected proposals never orphan immutable snapshots!
            validate_forward_claim_draft(
                short_label=str(args.get("short_label") or ""),
                claim_text=str(args.get("claim_text") or ""),
                claim_type=str(args.get("claim_type") or ""),
                prob_estimate=args.get("prob_estimate"),
                observable_metric=args.get("observable_metric"),
                falsification_rule=args.get("falsification_rule"),
                horizon_end_date=args.get("horizon_end_date"),
                review_date=args.get("review_date"),
            )
            snap = create_prod_snapshot(config, scope, target_id)
            claim_op = validate_and_build_claim_op(
                config,
                snapshot_meta=snap,
                short_label=str(args.get("short_label") or ""),
                claim_text=str(args.get("claim_text") or ""),
                claim_type=str(args.get("claim_type") or ""),
                prob_estimate=args.get("prob_estimate"),
                observable_metric=args.get("observable_metric"),
                falsification_rule=args.get("falsification_rule"),
                horizon_end_date=args.get("horizon_end_date"),
                review_date=args.get("review_date"),
                uncertainty_band=args.get("uncertainty_band"),
            )
            ticker_arg = snap["target_id"] if snap["scope"] == "ticker" else ""
            theme_arg = snap["target_id"] if snap["scope"] == "theme" else None
            proposal = propose_owner_note_update(
                config,
                scope=snap["scope"],
                ticker=ticker_arg,
                theme_id=theme_arg,
                action_type="revise",
                reason_summary=str(args.get("reason_summary") or "").strip(),
                claims_ops=[claim_op],
            )
            return {
                "proposal_id": proposal["proposal_id"],
                "status": proposal.get("status", "pending"),
                "snapshot_id": snap["snapshot_id"],
                "snapshot_sha256": snap["payload_sha256"],
                "scope": snap["scope"],
                "target_id": snap["target_id"],
                "claims_ops_preview": proposal.get("claims_ops_preview", [claim_op]),
                "diff_preview": proposal.get("diff_preview", ""),
                "requires_confirmation": True,
                "next_step": (
                    "Present this draft and probability to the Owner; only call "
                    "commit_owner_note_update after explicit Owner confirmation."
                ),
            }
    except (ForwardLedgerError, OwnerNotesError, ValueError) as exc:
        raise ToolExecutionError(str(exc)) from exc

    raise ToolExecutionError(f"Unknown forward_ledger tool: {name}")
