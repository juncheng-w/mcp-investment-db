"""Tracking policy and market event ingestion MCP tool group."""

from __future__ import annotations

from typing import Any

from modules.briefing_engine import gather_ticker_dossier_inputs, normalize_theme_id
from modules.core_store import (
    AppConfig,
    get_db_connection,
    get_logger,
    init_workspace,
    validate_ticker,
)
from modules.delta_monitor import (
    get_ticker_policy,
    ingest_manual_event,
    load_tracking_policy,
    set_ticker_policy,
    set_tickers_policy_batch,
    sync_policy_with_db_companies,
    triage_pending_events_for_ticker,
)
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    summarize_llm_responses,
)
from modules.qualitative_curator.pricing import record_cost_ledger_entry

from ..jobs import JobManager
from ..owner_notes import find_affected_tickers_for_scope
from .common import (
    ToolExecutionError,
    _ANNOT_EVENT_INGEST,
    _ANNOT_LOCAL_IDEMPOTENT,
    _safe_tickers,
)

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "manage_tracking_policy",
        "ingest_market_event",
    }
)


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    _ = config
    return [
        {
            "name": "manage_tracking_policy",
            "description": (
                "Synchronous, 0-token management of per-ticker dynamic tracking priority and escalation "
                "budget gates (core=always auto-escalate; strike_zone=strictly unlocks escalation only when "
                "valuation percentile falls below strike_zone_val_pctile; watchlist=triage tier only by default; "
                "archived=cold-stored/dormant with RSS and scheduled tracking paused while keeping the thesis "
                "non-rejected for on-demand reads; excluded=ruled-out or falsified tickers with RSS and "
                "automated tracking disabled)."
            ),
            "annotations": dict(_ANNOT_LOCAL_IDEMPOTENT),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "action": {
                        "type": "string",
                        "enum": ["list", "sync", "set", "set_batch"],
                        "default": "list",
                    },
                    "ticker": {"type": "string", "description": "Required when action='set'."},
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Required when action='set_batch'.",
                    },
                    "tier": {
                        "type": "string",
                        "enum": ["core", "strike_zone", "watchlist", "archived", "excluded"],
                    },
                    "patrol_enabled": {
                        "type": "boolean",
                        "description": "Independent daily scheduled patrol switch (keeps tier intact when false).",
                    },
                    "auto_escalate": {"type": "boolean"},
                    "rss_enabled": {"type": "boolean"},
                    "strike_zone_val_pctile": {
                        "type": "number",
                        "description": "Optional valuation percentile threshold in (0, 1], e.g. 0.25 unlocks escalation below the 25th percentile.",
                    },
                    "clear_strike_zone_pctile": {"type": "boolean", "default": False},
                    "notes": {"type": "string"},
                },
            },
        },
        {
            "name": "ingest_market_event",
            "description": (
                "Append an objective market news item or sector signal to event_inbox.jsonl (with hash "
                "deduplication). Accepts a single ticker, a tickers array, or a theme_id (which fans out "
                "to all tracked database companies linked to that Theme). Set triage_now=true to immediately "
                "run budget-gated triage against active falsification criteria."
            ),
            "annotations": dict(_ANNOT_EVENT_INGEST),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Single ticker symbol (optional if tickers or theme_id is provided).",
                    },
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional list of ticker symbols for multi-company event fan-out.",
                    },
                    "theme_id": {
                        "type": "string",
                        "description": "Optional Theme hub ID (e.g. 'Theme:Sector_Supply_Cycle') to fan out the event across all linked database companies.",
                    },
                    "title": {"type": "string"},
                    "summary": {"type": "string"},
                    "source": {"type": "string", "default": "mcp"},
                    "url": {"type": "string"},
                    "published_at": {"type": "string"},
                    "triage_now": {"type": "boolean", "default": False},
                    "force_no_escalate": {"type": "boolean", "default": False},
                },
                "required": ["title"],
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
    if name == "manage_tracking_policy":
        init_workspace(config)
        action = str(args.get("action") or "list").strip().lower()
        if action == "list":
            return load_tracking_policy(config)
        if action == "sync":
            return sync_policy_with_db_companies(config)
        if action == "set":
            ticker_raw = str(args.get("ticker") or "").strip()
            if not ticker_raw:
                raise ToolExecutionError("manage_tracking_policy(action='set') requires ticker")
            return set_ticker_policy(
                config,
                ticker_raw,
                tier=args.get("tier"),
                patrol_enabled=args.get("patrol_enabled"),
                auto_escalate=args.get("auto_escalate"),
                rss_enabled=args.get("rss_enabled"),
                strike_zone_val_pctile=args.get("strike_zone_val_pctile"),
                clear_strike_zone_pctile=bool(args.get("clear_strike_zone_pctile", False)),
                notes=args.get("notes"),
            )
        if action == "set_batch":
            tickers_raw = _safe_tickers(args.get("tickers"))
            return set_tickers_policy_batch(
                config,
                tickers_raw,
                tier=args.get("tier"),
                patrol_enabled=args.get("patrol_enabled"),
                auto_escalate=args.get("auto_escalate"),
                rss_enabled=args.get("rss_enabled"),
                strike_zone_val_pctile=args.get("strike_zone_val_pctile"),
                clear_strike_zone_pctile=bool(args.get("clear_strike_zone_pctile", False)),
                notes=args.get("notes"),
            )
        raise ToolExecutionError(f"Unknown manage_tracking_policy action: {action!r}")

    if name == "ingest_market_event":
        init_workspace(config)
        title = str(args.get("title") or "").strip()
        if not title:
            raise ToolExecutionError("ingest_market_event requires a non-empty title")

        single_ticker_raw = str(args.get("ticker") or "").strip()
        tickers_raw = args.get("tickers")
        theme_id_raw = str(args.get("theme_id") or "").strip()
        if not single_ticker_raw and not tickers_raw and not theme_id_raw:
            raise ToolExecutionError("ingest_market_event requires ticker, tickers, or theme_id")

        summary_val = str(args.get("summary") or "")
        source_val = str(args.get("source") or "mcp")
        url_val = args.get("url")
        published_val = args.get("published_at")
        triage_now = bool(args.get("triage_now", False))
        force_no_escalate = bool(args.get("force_no_escalate", False))

        # Fast-path backward compatibility for single-ticker calls
        if single_ticker_raw and not tickers_raw and not theme_id_raw:
            norm_t = validate_ticker(single_ticker_raw)
            ing = ingest_manual_event(
                config,
                norm_t,
                title=title,
                summary=summary_val,
                source=source_val,
                url=url_val,
                published_at=published_val,
            )
            out: dict[str, Any] = {"ingest": ing}
            if triage_now:
                pol_doc = load_tracking_policy(config)
                pol = get_ticker_policy(pol_doc, norm_t)
                bundle = gather_ticker_dossier_inputs(config, norm_t, include_owner_notes=False)
                observed_tr: list[LlmResponse] = []
                try:
                    with observe_llm_responses(observed_tr.append):
                        out["triage"] = triage_pending_events_for_ticker(
                            config,
                            None,
                            ticker=norm_t,
                            bundle=bundle,
                            policy_entry=pol,
                            force_no_escalate=force_no_escalate,
                        )
                finally:
                    if observed_tr:
                        try:
                            record_cost_ledger_entry(
                                jobs._state_dir,
                                source="mcp_sync",
                                job_id=None,
                                job_type="ingest_market_event_triage",
                                tickers=[norm_t],
                                status="succeeded",
                                llm_usage=summarize_llm_responses(observed_tr),
                            )
                        except Exception as exc:
                            get_logger("mcp_server").warning("Failed to record sync triage ledger: %s", exc)
            return out

        # Multi-ticker / Theme fan-out path
        candidate_tickers: set[str] = set()
        if single_ticker_raw:
            candidate_tickers.add(validate_ticker(single_ticker_raw))
        if tickers_raw is not None:
            if not isinstance(tickers_raw, list):
                raise ToolExecutionError("tickers must be a list of ticker symbols")
            if tickers_raw:
                candidate_tickers.update(_safe_tickers(tickers_raw))

        canonical_theme_id: str | None = None
        if theme_id_raw:
            try:
                canonical_theme_id, _ = normalize_theme_id(theme_id_raw)
            except ValueError as exc:
                raise ToolExecutionError(str(exc)) from exc
            candidate_tickers.update(
                find_affected_tickers_for_scope(config, scope="theme", theme_id=canonical_theme_id)
            )

        if not candidate_tickers:
            raise ToolExecutionError(
                f"No target tickers resolved for theme_id={canonical_theme_id or theme_id_raw!r}"
            )

        conn = get_db_connection(config)
        try:
            rows = conn.execute("SELECT ticker FROM companies").fetchall()
            db_tickers = {str(r["ticker"]) for r in rows}
        finally:
            conn.close()

        sorted_candidates = sorted(candidate_tickers)
        db_targets = [t for t in sorted_candidates if t in db_tickers]
        skipped_note_only = [t for t in sorted_candidates if t not in db_tickers]
        if not db_targets:
            raise ToolExecutionError(
                "No tracked database companies matched the target(s)/theme "
                f"(note-only tickers skipped: {skipped_note_only})"
            )

        per_ticker_results: dict[str, Any] = {}
        total_added = 0
        total_dups = 0
        pol_doc = load_tracking_policy(config) if triage_now else None

        for t in db_targets:
            ing = ingest_manual_event(
                config,
                t,
                title=title,
                summary=summary_val,
                source=source_val,
                url=url_val,
                published_at=published_val,
            )
            total_added += int(ing.get("added_pending_count") or 0)
            total_dups += int(ing.get("duplicates_skipped") or 0)
            rec: dict[str, Any] = {"ingest": ing}
            if triage_now and pol_doc is not None:
                pol = get_ticker_policy(pol_doc, t)
                bundle = gather_ticker_dossier_inputs(config, t, include_owner_notes=False)
                observed_fan: list[LlmResponse] = []
                try:
                    with observe_llm_responses(observed_fan.append):
                        rec["triage"] = triage_pending_events_for_ticker(
                            config,
                            None,
                            ticker=t,
                            bundle=bundle,
                            policy_entry=pol,
                            force_no_escalate=force_no_escalate,
                        )
                finally:
                    if observed_fan:
                        try:
                            record_cost_ledger_entry(
                                jobs._state_dir,
                                source="mcp_sync",
                                job_id=None,
                                job_type="ingest_market_event_triage",
                                tickers=[t],
                                status="succeeded",
                                llm_usage=summarize_llm_responses(observed_fan),
                            )
                        except Exception as exc:
                            get_logger("mcp_server").warning("Failed to record sync fanout triage ledger: %s", exc)
            per_ticker_results[t] = rec

        return {
            "mode": "fanout",
            "theme_id": canonical_theme_id,
            "target_tickers": db_targets,
            "skipped_note_only_tickers": skipped_note_only,
            "total_added_pending": total_added,
            "total_duplicates_skipped": total_dups,
            "results": per_ticker_results,
        }

    raise ToolExecutionError(f"Unknown tool: {name}")
