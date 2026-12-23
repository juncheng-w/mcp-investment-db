"""Owner research notes (04_owner_notes/) MCP tool group."""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig, load_archetypes
from modules.qualitative_curator import ALLOWED_RISK_TRAITS

from ..jobs import JobManager
from ..owner_notes import (
    commit_owner_note_update,
    propose_owner_note_update,
    read_owner_notes,
    rollback_owner_note,
)
from ..clock_tools import get_propose_claims_schema_properties
from ..vcs_tools import get_propose_vcs_schema_properties
from .common import ToolExecutionError, _ANNOT_LOCAL_WRITE, _ANNOT_READ_ONLY

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_owner_notes",
        "propose_owner_note_update",
        "commit_owner_note_update",
        "rollback_owner_note",
    }
)


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    return [
        {
            "name": "get_owner_notes",
            "description": (
                "Synchronous, 0-token direct reader for scoped research notes (04_owner_notes/). "
                "Use this directly before proposing note edits instead of chaining list_companies, "
                "get_evidence_links, and get_decision_dossier. Call scope='all' ONCE for full macro "
                "context, all full theme texts (theme_contents), theme summaries, and tracked/note-only "
                "ticker summaries—no need to follow up with scope='macro' or scope='theme'. Also supports "
                "'macro', 'theme', and 'ticker' (reads disk markdown directly, including note-only tickers). "
                "Single-target reads additionally return `entity_view` (three-mode lifecycle claims grouped "
                "into `standing`, `guardrail`, and `forecast`, plus upstream drift and recent commits) and "
                "`rendered_markdown` (a high-SNR Markdown projection)."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["all", "macro", "theme", "ticker"],
                        "default": "all",
                        "description": "Note scope to inspect: all (default), macro, theme, or ticker.",
                    },
                    "ticker": {
                        "type": "string",
                        "description": "Optional when scope='ticker'; omit to list all ticker note summaries.",
                    },
                    "theme_id": {
                        "type": "string",
                        "description": "Optional when scope='theme', e.g. 'Theme:Sector_Supply_Cycle'; omit to read all theme notes.",
                    },
                    "include_pending_proposals": {
                        "type": "boolean",
                        "default": False,
                        "description": "When true, includes unconfirmed pending proposals for the requested scope.",
                    },
                },
            },
        },
        {
            "name": "propose_owner_note_update",
            "description": (
                "Phase 1 dry-run preview for updating scoped research notes (04_owner_notes/). Keep scopes "
                "strictly separated: scope='macro' for global market context (04_owner_notes/_macro/MARKET.md); "
                "scope='theme' for sector/theme cycles (04_owner_notes/_themes/<Slug>.md); scope='ticker' "
                "(default) for company-specific thesis, horizon, linked themes, and valuation anchors "
                "(04_owner_notes/<TICKER>.md). Keep the Markdown body concise (slow-moving core thesis only; "
                "avoid dumping stale metric snapshots or duplicating kill-criteria essays). Route falsification "
                "rules (`kill_condition` guardrail, typically open-ended with `review_date`), time-bounded "
                "forecasts (`fundamental_metric` / `catalyst_event`), and evolving qualitative judgments "
                "(`competitive_moat` / `industry_cycle` / `macro_regime`) into `claims_ops`. Pure `claims_ops` "
                "updates on an existing note leave the Markdown body untouched. Prefer patch_mode='append' or "
                "section_edits for incremental body edits, and present the returned diff_preview to the user. "
                "Generates a preview only; never modifies live notes until confirmed via commit_owner_note_update."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["ticker", "macro", "theme"],
                        "default": "ticker",
                        "description": "Target scope: ticker (default), macro (global market), or theme (sector/theme).",
                    },
                    "ticker": {
                        "type": "string",
                        "description": "Required when scope='ticker'.",
                    },
                    "theme_id": {
                        "type": "string",
                        "description": "Required when scope='theme', e.g. 'Theme:Sector_Supply_Cycle'.",
                    },
                    "action_type": {"type": "string", "enum": ["add", "revise", "overturn"]},
                    "patch_mode": {
                        "type": "string",
                        "enum": ["replace", "append"],
                        "default": "replace",
                        "description": "replace=overwrite provided sections (default); append=append provided text onto existing sections and union linked_themes.",
                    },
                    "section_edits": {
                        "type": "array",
                        "description": "Optional exact in-place text replacements applied within editable sections of an existing note.",
                        "items": {
                            "type": "object",
                            "properties": {
                                "target": {
                                    "type": "string",
                                    "description": "Exact unique substring in an editable section to replace.",
                                },
                                "replacement": {
                                    "type": "string",
                                    "description": "Replacement text for the matched substring.",
                                },
                            },
                            "required": ["target", "replacement"],
                        },
                    },
                    "reason_summary": {
                        "type": "string",
                        "description": "Concise summary of why the thesis is being added, revised, or overturned.",
                    },
                    "investment_thesis_and_horizon": {
                        "type": "string",
                        "description": "Primary thesis text: company thesis/horizon (ticker), macro & liquidity view (macro), or sector cycle view (theme).",
                    },
                    "cycle_horizon_judgment": {
                        "type": "string",
                        "description": "Backward-compatible alias for investment_thesis_and_horizon.",
                    },
                    "valuation_anchor_and_kill_criteria": {
                        "type": "string",
                        "description": "Falsification text: valuation anchor & kill criteria (ticker), pricing constraints (macro), or leading indicators (theme).",
                    },
                    "core_positioning": {
                        "type": "string",
                        "description": "Optional core positioning label (ticker) or theme definition (theme).",
                    },
                    "linked_themes": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional (scope='ticker' only): list of Theme IDs linked to this company.",
                    },
                    "risk_traits": {
                        "type": "array",
                        "items": {
                            "type": "string",
                            "enum": sorted(ALLOWED_RISK_TRAITS),
                        },
                        "description": "Optional (scope='ticker' only): secondary risk-trait tags augmenting archetype audit focus.",
                    },
                    "archetype": {
                        "type": "string",
                        "enum": sorted(load_archetypes(config).keys()),
                        "description": (
                            "Optional (scope='ticker' only): confirm or switch the primary research archetype "
                            "(updates companies.archetype upon commit)."
                        ),
                    },
                    **get_propose_vcs_schema_properties(config),
                    **get_propose_claims_schema_properties(config),
                },
                "required": ["action_type", "reason_summary"],
            },
        },
        {
            "name": "commit_owner_note_update",
            "description": (
                "Phase 2 commit for research notes. Never call without explicit user approval of the proposal "
                "preview. Pass proposal_id from propose_owner_note_update with confirmed=true to snapshot the "
                "previous version under _history/, update the note, and return affected tickers for macro/theme edits."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "proposal_id": {"type": "string"},
                    "confirmed": {"type": "boolean", "description": "Must be true after explicit user approval."},
                },
                "required": ["proposal_id", "confirmed"],
            },
        },
        {
            "name": "rollback_owner_note",
            "description": (
                "List _history/ snapshots or roll back a scoped note (ticker, macro, or theme) to a prior "
                "version. Defaults to confirmed=false (list snapshots only); set confirmed=true to restore."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["ticker", "macro", "theme"],
                        "default": "ticker",
                    },
                    "ticker": {"type": "string", "description": "Required when scope='ticker'."},
                    "theme_id": {"type": "string", "description": "Required when scope='theme'."},
                    "snapshot_filename": {"type": "string"},
                    "commit_id": {"type": "string", "description": "Optional logic commit ID to revert to (non-destructive)."},
                    "confirmed": {"type": "boolean", "default": False},
                },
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
    if name == "get_owner_notes":
        return read_owner_notes(
            config,
            scope=str(args.get("scope") or "all"),
            ticker=args.get("ticker"),
            theme_id=args.get("theme_id"),
            include_pending_proposals=bool(args.get("include_pending_proposals", False)),
        )

    if name == "propose_owner_note_update":
        lt_raw = args.get("linked_themes")
        lt_val = list(lt_raw) if isinstance(lt_raw, list) else None
        rt_raw = args.get("risk_traits")
        rt_val = list(rt_raw) if isinstance(rt_raw, list) else None
        se_raw = args.get("section_edits")
        se_val = list(se_raw) if isinstance(se_raw, list) else None
        return propose_owner_note_update(
            config,
            scope=str(args.get("scope") or "ticker"),
            ticker=str(args.get("ticker") or ""),
            theme_id=args.get("theme_id"),
            action_type=str(args.get("action_type") or ""),
            reason_summary=str(args.get("reason_summary") or ""),
            investment_thesis_and_horizon=args.get("investment_thesis_and_horizon"),
            cycle_horizon_judgment=args.get("cycle_horizon_judgment"),
            valuation_anchor_and_kill_criteria=args.get("valuation_anchor_and_kill_criteria"),
            core_positioning=args.get("core_positioning"),
            linked_themes=lt_val,
            risk_traits=rt_val,
            archetype=args.get("archetype"),
            patch_mode=str(args.get("patch_mode") or "replace"),
            section_edits=se_val,
            driver_category=args.get("driver_category"),
            stance=args.get("stance"),
            confidence=args.get("confidence"),
            holding_horizon=args.get("holding_horizon"),
            next_review_date=args.get("next_review_date"),
            display_title=args.get("display_title"),
            claims_ops=args.get("claims_ops"),
        )

    if name == "commit_owner_note_update":
        return commit_owner_note_update(
            config,
            proposal_id=str(args.get("proposal_id") or ""),
            confirmed=bool(args.get("confirmed", False)),
        )

    if name == "rollback_owner_note":
        return rollback_owner_note(
            config,
            scope=str(args.get("scope") or "ticker"),
            ticker=str(args.get("ticker") or ""),
            theme_id=args.get("theme_id"),
            snapshot_filename=args.get("snapshot_filename"),
            commit_id=args.get("commit_id"),
            confirmed=bool(args.get("confirmed", False)),
        )

    raise ToolExecutionError(f"Unknown tool: {name}")
