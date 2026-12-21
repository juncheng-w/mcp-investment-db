"""MCP tool definitions and dispatcher for RFC-001 Logic Version Control.

Strictly neutral English schemas and descriptions (ADR-018) with zero references
to specific company tickers or geopolitical topics.
"""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs import (
    LogicVcsError,
    create_tag,
    diff_commits,
    get_commit_log,
    load_vocab,
    time_travel,
)
from modules.logic_vcs.genesis import sync_manual_edits

VCS_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "get_logic_history",
        "diff_logic_commits",
        "time_travel_logic",
        "tag_logic_state",
        "sync_manual_logic_notes",
    }
)

_ANNOT_READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_ANNOT_LOCAL_WRITE = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}


def get_propose_vcs_schema_properties(config: AppConfig) -> dict[str, Any]:
    """Return optional RFC-001 attribution/stance metadata schema properties from SSOT vocab."""
    vocab = load_vocab(config)
    return {
        "driver_category": {
            "type": "string",
            "enum": list(vocab["driver_categories"]),
            "description": "Optional controlled attribution category explaining what drove this update.",
        },
        "stance": {
            "type": "string",
            "enum": list(vocab["stances"]),
            "description": "Optional qualitative stance signal recorded in the immutable commit header.",
        },
        "confidence": {
            "type": "string",
            "enum": list(vocab["confidence_levels"]),
            "description": "Optional conviction confidence level.",
        },
        "holding_horizon": {
            "type": "string",
            "enum": list(vocab["holding_horizons"]),
            "description": "Optional expected holding horizon.",
        },
        "next_review_date": {
            "type": "string",
            "description": "Optional next review date in YYYY-MM-DD format.",
        },
        "display_title": {
            "type": "string",
            "description": "Optional short label (up to 40 characters) for timeline visualization.",
        },
    }


def get_vcs_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    """Return the 5 MCP tool definitions for Logic VCS inspection, tagging, and sync."""
    vocab = load_vocab(config)
    scopes = list(vocab["scopes"])
    return [
        {
            "name": "get_logic_history",
            "description": (
                "Read-only query of immutable logic commit history with frozen Point-in-Time objective "
                "context summaries (price, valuation percentiles, latest disclosed filing, tracking tier) "
                "and upstream dependency drift flags."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": scopes,
                        "description": "Optional scope filter: macro, theme, or ticker.",
                    },
                    "target_id": {
                        "type": "string",
                        "description": "Optional target identifier (e.g. 'MARKET', 'Theme:<Slug>', or ticker symbol).",
                    },
                    "limit": {
                        "type": "integer",
                        "default": 20,
                        "description": "Maximum number of commits to return (default 20, max 200).",
                    },
                    "include_backfilled": {
                        "type": "boolean",
                        "default": True,
                        "description": "Whether to include genesis-imported historical backfill commits.",
                    },
                },
            },
        },
        {
            "name": "diff_logic_commits",
            "description": (
                "Read-only comparison of any two logic commit IDs, returning a unified Markdown diff, "
                "structured metadata changes, and objective Point-in-Time context anchor differences."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "commit_a": {"type": "string", "description": "Base (older) commit ID."},
                    "commit_b": {"type": "string", "description": "Target (newer) commit ID."},
                },
                "required": ["commit_a", "commit_b"],
            },
        },
        {
            "name": "time_travel_logic",
            "description": (
                "Read-only Point-in-Time reconstruction of macro, theme, and ticker logic states as of "
                "a given YYYY-MM-DD date, with zero lookahead beyond effective_date <= as_of."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "as_of": {"type": "string", "description": "Cutoff date in YYYY-MM-DD format."},
                    "scope": {"type": "string", "enum": scopes},
                    "target_id": {"type": "string"},
                    "include_content": {
                        "type": "boolean",
                        "default": False,
                        "description": "Set true to include full Markdown note bodies for matched commits.",
                    },
                },
                "required": ["as_of"],
            },
        },
        {
            "name": "tag_logic_state",
            "description": (
                "Create a named immutable tag pointing either to a single target commit (when scope is "
                "provided) or to a global milestone snapshot of all active branch HEADs (when scope is omitted)."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tag_name": {"type": "string", "description": "Unique tag name."},
                    "scope": {"type": "string", "enum": scopes},
                    "target_id": {"type": "string"},
                    "commit_id": {
                        "type": "string",
                        "description": "Optional specific commit ID for single-target tags (defaults to HEAD).",
                    },
                    "note": {"type": "string", "description": "Optional milestone or annotation note."},
                },
                "required": ["tag_name"],
            },
        },
        {
            "name": "sync_manual_logic_notes",
            "description": (
                "Detect and optionally commit out-of-band manual edits under 04_owner_notes/. Defaults to "
                "dry_run=true (returns status and diff previews only); set dry_run=false to record manual_sync commits."
            ),
            "annotations": dict(_ANNOT_LOCAL_WRITE),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "dry_run": {
                        "type": "boolean",
                        "default": True,
                        "description": "true=preview only (default); false=commit detected manual edits.",
                    },
                    "scope": {"type": "string", "enum": scopes},
                    "target_id": {"type": "string"},
                    "commit_message": {"type": "string"},
                },
            },
        },
    ]


def dispatch_vcs_tool(
    config: AppConfig, name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """Dispatch one of the 5 Logic VCS MCP tools with explicit error propagation."""
    try:
        if name == "get_logic_history":
            commits = get_commit_log(
                config,
                scope=arguments.get("scope"),
                target_id=arguments.get("target_id"),
                limit=int(arguments.get("limit") or 20),
                include_backfilled=bool(arguments.get("include_backfilled", True)),
            )
            return {"count": len(commits), "commits": commits}

        if name == "diff_logic_commits":
            return diff_commits(
                config,
                commit_a=str(arguments.get("commit_a") or ""),
                commit_b=str(arguments.get("commit_b") or ""),
            )

        if name == "time_travel_logic":
            return time_travel(
                config,
                as_of=str(arguments.get("as_of") or ""),
                scope=arguments.get("scope"),
                target_id=arguments.get("target_id"),
                include_content=bool(arguments.get("include_content", False)),
            )

        if name == "tag_logic_state":
            return create_tag(
                config,
                tag_name=str(arguments.get("tag_name") or ""),
                scope=arguments.get("scope"),
                target_id=arguments.get("target_id"),
                commit_id=arguments.get("commit_id"),
                note=arguments.get("note"),
            )

        if name == "sync_manual_logic_notes":
            return sync_manual_edits(
                config,
                dry_run=bool(arguments.get("dry_run", True)),
                commit_message=arguments.get("commit_message"),
                scope=arguments.get("scope"),
                target_id=arguments.get("target_id"),
            )
    except LogicVcsError as exc:
        raise ValueError(str(exc)) from exc

    raise ValueError(f"Unknown VCS tool: {name!r}")


# Unified ToolGroup protocol interface (RFC-005)
TOOL_NAMES: frozenset[str] = VCS_TOOL_NAMES


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    return get_vcs_tool_definitions(config)


def dispatch_tool(
    name: str,
    args: dict[str, Any],
    *,
    config: AppConfig,
    jobs: Any = None,
) -> dict[str, Any]:
    _ = jobs
    return dispatch_vcs_tool(config, name, args)
