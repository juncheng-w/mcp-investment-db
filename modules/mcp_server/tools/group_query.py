"""Read-only query & operational inspection MCP tool group."""

from __future__ import annotations

from typing import Any

from modules.briefing_engine import (
    build_theme_hub_catalog,
    load_evidence_links,
    load_layered_owner_notes,
    query_links_for_ticker,
)
from modules.core_store import AppConfig, validate_ticker
from modules.qualitative_curator import summarize_cost_ledger

from ..jobs import JobManager
from .common import ToolExecutionError, _ANNOT_READ_ONLY, _safe_tickers
from .dossier import (
    _deduplicate_ticker_links,
    _get_latest_briefing,
    _list_companies,
    _read_decision_dossier,
)
from .filing_search import _search_raw_filings

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "list_companies",
        "get_decision_dossier",
        "search_raw_filings",
        "get_evidence_links",
        "get_latest_briefing",
        "get_job_status",
        "get_api_cost_summary",
    }
)


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    _ = config
    return [
        {
            "name": "list_companies",
            "description": (
                "Synchronous, 0-token read of all tracked US equities: archetype, latest price/market cap/"
                "valuation percentiles, tracking_tier (core/strike_zone/watchlist/archived/excluded), "
                "source coverage status, and upcoming 30-day earnings calendar. "
                "Also reports owner_context_summary including note_only_tickers present in 04_owner_notes/ "
                "without a database record yet."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
        },
        {
            "name": "get_decision_dossier",
            "description": (
                "Synchronous, 0-token primary research lookup. Returns deterministic TTM/FY/Latest-Q metrics "
                "(EBITDA, operating income, ROIC, Net Debt/EBITDA, interest coverage, FCF), 10-year valuation "
                "percentiles, source coverage audit (including post-period equity issuance alerts), "
                "citation-verified qualitative dossiers, layered research notes (macro, theme, ticker), and "
                "deduplicated evidence links. Use detail_level='compact' (default), 'standard' (adds aggregated "
                "open-market Form 4 insider trades with exercises/tax-withholding folded), or 'full'."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "detail_level": {
                        "type": "string",
                        "enum": ["compact", "standard", "full"],
                        "default": "compact",
                        "description": "compact=deduplicated links & trimmed quarterlies (default); standard=adds aggregated Form 4 market trades; full=complete raw fields.",
                    },
                },
                "required": ["tickers"],
            },
        },
        {
            "name": "search_raw_filings",
            "description": (
                "Synchronous full-text search across local raw filings (10-K/20-F/40-F/10-Q/8-K/6-K/DEF 14A/"
                "transcripts). Supports word boundaries, automatic case-sensitivity for uppercase acronyms, "
                "front-matter glossary skipping, co-occurrence filtering (match_mode='all' e.g. ['covenant', 'repurchase']), "
                "relevance ranking, section filtering, and pagination."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ticker": {"type": "string"},
                    "keywords": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "doc_types": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional filing filter; accepts canonical IDs or aliases (10-K/20-F/40-F/sec_10k, 10-Q/sec_10q, 8-K/6-K/sec_8k, DEF 14A/sec_def14a, transcript/manual_transcript).",
                    },
                    "max_hits_per_doc": {"type": "integer", "default": 3},
                    "window_chars": {
                        "type": "integer",
                        "default": 600,
                        "description": "Character window around each match (200-2400; use ~1500 for full footnote tables).",
                    },
                    "whole_word": {"type": "boolean", "default": True},
                    "match_inflections": {
                        "type": "boolean",
                        "default": True,
                        "description": "When true (default), matches common plural/tense inflections for lowercase words.",
                    },
                    "case_sensitive": {
                        "type": "boolean",
                        "description": "Omit to auto-apply case sensitivity to all-caps acronyms while matching normal words case-insensitively.",
                    },
                    "skip_glossary": {"type": "boolean", "default": True},
                    "section_filter": {
                        "type": "string",
                        "description": "Optional heading/section filter such as 'Note', 'Geographic', 'Item 1A', or 'MD&A'.",
                    },
                    "match_mode": {
                        "type": "string",
                        "enum": ["any", "all"],
                        "default": "any",
                        "description": "any=match any keyword (default, ranked by co-occurrence); all=require all keywords within the same snippet window.",
                    },
                    "sort_by": {
                        "type": "string",
                        "enum": ["relevance", "position"],
                        "default": "relevance",
                        "description": "relevance=rank by multi-term co-occurrence and prose density (default); position=filing order.",
                    },
                    "offset": {
                        "type": "integer",
                        "default": 0,
                        "description": "Number of filtered hits per document to skip for pagination.",
                    },
                },
                "required": ["ticker", "keywords"],
            },
        },
        {
            "name": "get_evidence_links",
            "description": (
                "Synchronous query returning the Theme hub catalog and bi-directional evidence links "
                "(supports/contradicts/depends_on/falsifies), optionally filtered by ticker. Prefer passing "
                "ticker for single-company checks; avoid calling unfiltered during macro/theme framework "
                "reviews or out-of-database company evaluations (use get_owner_notes(scope='macro'/'theme') instead)."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "ticker": {
                        "type": "string",
                        "description": "Optional ticker filter returning links for that company and its connected themes.",
                    },
                },
            },
        },
        {
            "name": "get_latest_briefing",
            "description": (
                "Synchronous read listing and returning archived Markdown briefings and delta/tracker "
                "reports from data/05_briefings/."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "report_name": {
                        "type": "string",
                        "description": "Optional report filename, e.g. sector_review.md or delta_monitor_latest.md.",
                    },
                },
            },
        },
        {
            "name": "get_job_status",
            "description": (
                "Operational tool—call ONLY when the user explicitly asks about background jobs; do not "
                "invoke during general portfolio or research reviews. Synchronous lookup of background job "
                "status, progress percentage, ETA, and LLM cost summary (omit job_id to list recent jobs). "
                "If status is queued or running, report progress to the user and end your turn immediately—"
                "never poll in a loop."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "job_id": {"type": "string"},
                },
            },
        },
        {
            "name": "get_api_cost_summary",
            "description": (
                "Operational tool—call ONLY when the user explicitly asks about API costs; do not invoke "
                "during general portfolio or research reviews. Synchronous, 0-token query of the LLM API "
                "cost ledger: returns today, 7-day, month-to-date, and cumulative token usage, per-model "
                "breakdown, estimated cost, and recent run records."
            ),
            "annotations": dict(_ANNOT_READ_ONLY),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "days": {
                        "type": "integer",
                        "default": 30,
                        "description": "Lookback window in days (default 30).",
                    },
                    "limit": {
                        "type": "integer",
                        "default": 10,
                        "description": "Maximum number of recent ledger entries to return (default 10).",
                    },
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
    if name == "list_companies":
        return _list_companies(config)

    if name == "get_decision_dossier":
        return _read_decision_dossier(
            config,
            _safe_tickers(args.get("tickers")),
            detail_level=str(args.get("detail_level") or "compact"),
        )

    if name == "search_raw_filings":
        cs_raw = args.get("case_sensitive")
        cs_val = bool(cs_raw) if cs_raw is not None else None
        return _search_raw_filings(
            config,
            ticker=str(args.get("ticker") or ""),
            keywords=list(args.get("keywords") or []),
            doc_types=args.get("doc_types"),
            max_hits_per_doc=int(args.get("max_hits_per_doc") or 3),
            window_chars=int(args.get("window_chars") or 600),
            whole_word=bool(args.get("whole_word", True)),
            match_inflections=bool(args.get("match_inflections", True)),
            case_sensitive=cs_val,
            skip_glossary=bool(args.get("skip_glossary", True)),
            section_filter=args.get("section_filter"),
            match_mode=str(args.get("match_mode") or "any"),
            sort_by=str(args.get("sort_by") or "relevance"),
            offset=int(args.get("offset") or 0),
        )

    if name == "get_evidence_links":
        doc = load_evidence_links(config)
        ticker_opt = args.get("ticker")
        if ticker_opt:
            norm_t = validate_ticker(str(ticker_opt))
            links = _deduplicate_ticker_links(query_links_for_ticker(doc, norm_t), norm_t)
            return {"ticker": norm_t, "count": len(links), "links": links}
        layered_notes = load_layered_owner_notes(config)
        return {
            "updated_at": doc.get("updated_at"),
            "count": len(doc.get("links") or []),
            "theme_hub_catalog": build_theme_hub_catalog(config),
            "owner_macro_exists": layered_notes["has_market_macro"],
            "owner_theme_notes_available": layered_notes["all_theme_ids_with_notes"],
            "links": doc.get("links") or [],
        }

    if name == "get_latest_briefing":
        return _get_latest_briefing(config, report_name=args.get("report_name"))

    if name == "get_job_status":
        jid = args.get("job_id")
        if jid:
            job = jobs.get_job(str(jid))
            if job is None:
                raise ToolExecutionError(f"Job not found: {jid}")
            if job.get("status") in ("queued", "running"):
                finish_est = job.get("estimated_finish_at") or job.get("estimated_finish_at_cst") or "-"
                job["assistant_action"] = "STOP_POLLING_AND_REPLY_TO_OWNER"
                job["assistant_hint"] = (
                    f"Job {job.get('job_id')} is still running ({job.get('progress_summary')}, "
                    f"estimated completion {finish_est}). "
                    "Report this status and ETA to the user and end your turn immediately. "
                    "Do not poll get_job_status in a loop or run downstream check_deltas prematurely."
                )
            return job
        return {"recent_jobs": jobs.list_jobs()}

    if name == "get_api_cost_summary":
        days = max(1, min(365, int(args.get("days") or 30)))
        limit = max(1, min(100, int(args.get("limit") or 10)))
        return summarize_cost_ledger(jobs._state_dir, days=days, limit=limit)

    raise ToolExecutionError(f"Unknown tool: {name}")
