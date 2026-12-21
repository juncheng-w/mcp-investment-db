"""Async pipeline dispatch and delta-monitor MCP tool group."""

from __future__ import annotations

from typing import Any, Callable

from modules.briefing_engine import validate_mandate
from modules.core_store import (
    AppConfig,
    get_db_connection,
    get_logger,
    init_workspace,
    load_archetypes,
    upsert_company,
)
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    summarize_llm_responses,
)
from modules.qualitative_curator.pricing import record_cost_ledger_entry

from ..jobs import JobManager
from .common import (
    ToolExecutionError,
    _ANNOT_EXTERNAL_OP,
    _attach_dispatch_hints,
    _merge_llm_usage_dicts,
    _safe_tickers,
)

TOOL_NAMES: frozenset[str] = frozenset(
    {
        "check_deltas",
        "dispatch_ingest_and_metrics",
        "dispatch_curate",
        "dispatch_briefing",
        "dispatch_tracking_cycle",
    }
)


def list_tool_definitions(config: AppConfig) -> list[dict[str, Any]]:
    return [
        {
            "name": "check_deltas",
            "description": (
                "Compare current metrics, filings, and Form 4 activity against saved baselines and propagate "
                "Theme alerts. Defaults to 0-token deterministic checks; set with_ai=true for AI kill-criteria "
                "evaluation, and commit_baseline=true only after reviewing deltas."
            ),
            "annotations": dict(_ANNOT_EXTERNAL_OP),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "with_ai": {"type": "boolean", "default": False},
                    "commit_baseline": {"type": "boolean", "default": False},
                },
                "required": ["tickers"],
            },
        },
        {
            "name": "dispatch_ingest_and_metrics",
            "description": (
                "Async serial job: incrementally fetch SEC EDGAR filings/Form 4/8-K/6-K and 10-year daily "
                "prices, then deterministically compute financial metrics and export CSVs. Immediately returns "
                "job_id and ETA—report to the user and end your turn without polling get_job_status (email "
                "notification is sent on completion if SMTP is configured). Provide archetype for new tickers."
            ),
            "annotations": dict(_ANNOT_EXTERNAL_OP),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "archetype": {
                        "type": "string",
                        "enum": sorted(load_archetypes(config).keys()),
                        "description": "Optional archetype assignment for newly added tickers.",
                    },
                    "force_sec": {
                        "type": "boolean",
                        "default": False,
                        "description": "Re-download all historical SEC filings. Keep false (default) for incremental updates; set true only if local files are corrupted (~4x slower).",
                    },
                },
                "required": ["tickers"],
            },
        },
        {
            "name": "dispatch_curate",
            "description": (
                "Async serial job: run blind-audited qualitative extraction and verbatim citation validation "
                "for the given tickers (never reads 04_owner_notes/). Immediately returns job_id and ETA—"
                "report to the user and end your turn without polling get_job_status."
            ),
            "annotations": dict(_ANNOT_EXTERNAL_OP),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "enable_fast_triage": {"type": "boolean", "default": True},
                },
                "required": ["tickers"],
            },
        },
        {
            "name": "dispatch_briefing",
            "description": (
                "Async serial job: generate an archived cross-company reference briefing and update Theme "
                "evidence links for a research mandate. Supports automatic Map-Reduce checkpointing for >3 "
                "tickers and active job deduplication—pass the full ticker list in one call. Report job_id "
                "and ETA immediately and end your turn without polling. For interactive Q&A, prefer 0-token get_decision_dossier."
            ),
            "annotations": dict(_ANNOT_EXTERNAL_OP),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "mandate_id": {"type": "string"},
                    "domain": {"type": "string"},
                    "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                    "holding_horizon": {"type": "string", "enum": ["short", "medium", "long"]},
                    "cycle_thesis": {"type": "string"},
                    "focus_questions": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["mandate_id", "domain", "tickers", "holding_horizon", "cycle_thesis"],
            },
        },
        {
            "name": "dispatch_tracking_cycle",
            "description": (
                "Async serial job: run a full dynamic tracking cycle (incremental market/SEC/Yahoo RSS "
                "refresh with 0-token noise filtering -> deterministic diff -> batch event triage -> "
                "budget-gated escalation -> cross-company Theme propagation -> dynamic_tracker_latest.md). "
                "Report job_id and ETA immediately and end your turn without polling."
            ),
            "annotations": dict(_ANNOT_EXTERNAL_OP),
            "inputSchema": {
                "type": "object",
                "properties": {
                    "tickers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Optional; defaults to all tracked companies when omitted.",
                    },
                    "refresh_market": {"type": "boolean", "default": True},
                    "refresh_sec": {"type": "boolean", "default": False},
                    "refresh_rss": {"type": "boolean", "default": True},
                    "with_ai": {"type": "boolean", "default": True},
                    "force_no_escalate": {"type": "boolean", "default": False},
                    "commit_baseline": {"type": "boolean", "default": False},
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
    # Resolve pipeline callables via modules.mcp_server.tools package so existing
    # mock.patch("modules.mcp_server.tools.<fn>") hooks remain 100% compatible.
    import modules.mcp_server.tools as tools_pkg

    if name == "check_deltas":
        tickers = _safe_tickers(args.get("tickers"))
        with_ai = bool(args.get("with_ai", False))
        commit_baseline = bool(args.get("commit_baseline", False))
        observed: list[LlmResponse] = []
        try:
            with observe_llm_responses(observed.append):
                return tools_pkg.run_delta_monitor(
                    config,
                    tickers,
                    with_ai=with_ai,
                    commit_baseline=commit_baseline,
                )
        finally:
            if observed:
                try:
                    record_cost_ledger_entry(
                        jobs._state_dir,
                        source="mcp_sync",
                        job_id=None,
                        job_type="check_deltas",
                        tickers=tickers,
                        status="succeeded",
                        llm_usage=summarize_llm_responses(observed),
                    )
                except Exception as exc:
                    get_logger("mcp_server").warning("Failed to record sync check_deltas ledger: %s", exc)

    if name == "dispatch_ingest_and_metrics":
        tickers = _safe_tickers(args.get("tickers"))
        archetype = args.get("archetype")
        force_sec = bool(args.get("force_sec", False))
        if archetype is not None:
            valid_arch = load_archetypes(config)
            if archetype not in valid_arch:
                raise ToolExecutionError(f"Invalid archetype: {archetype!r}")

        total_steps = len(tickers) * 3

        def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
            init_workspace(config)
            results: dict[str, Any] = {}
            failed_tickers: list[str] = []
            partial_tickers: list[str] = []
            for idx, t in enumerate(tickers):
                t_rec: dict[str, Any] = {"status": "success", "errors": []}
                try:
                    if archetype is not None:
                        conn = get_db_connection(config)
                        try:
                            upsert_company(conn, config, t, archetype=str(archetype))
                            conn.commit()
                        finally:
                            conn.close()
                    jobs.update_active_progress(
                        step_current=idx * 3 + 1,
                        step_total=total_steps,
                        current_ticker=t,
                    )
                    cb("sec_ingest", f"[{idx + 1}/{len(tickers)}] [{t}] Fetching SEC EDGAR filings")
                    sec_res = tools_pkg.ingest_ticker(config, t, force=force_sec)
                    t_rec["sec"] = sec_res.get("status")

                    jobs.update_active_progress(
                        step_current=idx * 3 + 2,
                        step_total=total_steps,
                        current_ticker=t,
                    )
                    cb("market_ingest", f"[{idx + 1}/{len(tickers)}] [{t}] Fetching 10-year daily prices")
                    try:
                        mkt_res = tools_pkg.ingest_market_ticker(config, t)
                        t_rec["market_price"] = mkt_res.get("price")
                        t_rec["market_status"] = mkt_res.get("status")
                    except Exception as mkt_exc:
                        t_rec["market_price"] = None
                        t_rec["market_status"] = "failed"
                        t_rec["status"] = "partial"
                        t_rec["errors"].append(f"market_ingestor: {type(mkt_exc).__name__}: {mkt_exc}")
                        partial_tickers.append(t)

                    jobs.update_active_progress(
                        step_current=idx * 3 + 3,
                        step_total=total_steps,
                        current_ticker=t,
                    )
                    cb("metrics_engine", f"[{idx + 1}/{len(tickers)}] [{t}] Computing deterministic metrics & CSVs")
                    met_res = tools_pkg.compute_ticker_metrics(config, t)
                    t_rec["metrics"] = {
                        "annual_periods": met_res.get("annual_periods"),
                        "quarterly_periods": met_res.get("quarterly_periods"),
                        "insider_trades": met_res.get("insider_trades"),
                        "has_valuation_snapshot": met_res.get("valuation_snapshot") is not None,
                    }
                except Exception as exc:
                    if t in partial_tickers:
                        partial_tickers.remove(t)
                    t_rec["status"] = "failed"
                    t_rec["errors"].append(f"{type(exc).__name__}: {exc}")
                    failed_tickers.append(t)
                results[t] = t_rec

            overall = (
                "failed"
                if len(failed_tickers) == len(tickers)
                else ("partial" if (failed_tickers or partial_tickers) else "success")
            )
            return {
                "overall_status": overall,
                "tickers": tickers,
                "partial_tickers": partial_tickers,
                "failed_tickers": failed_tickers,
                "results": results,
            }

        snap = jobs.submit(
            "ingest_and_metrics",
            {"tickers": tickers, "archetype": archetype, "force_sec": force_sec},
            _job,
            step_total=total_steps,
            deduplicate_active=True,
        )
        return _attach_dispatch_hints(snap, jobs)

    if name == "dispatch_curate":
        tickers = _safe_tickers(args.get("tickers"))
        fast = bool(args.get("enable_fast_triage", True))
        total_steps = len(tickers) * 4

        def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
            results: dict[str, Any] = {}
            failed_tickers: list[str] = []
            usage_chunks: list[dict[str, Any]] = []
            stage_offset_map = {
                "slice": 1,
                "triage": 2,
                "extractor": 3,
                "auditor": 3,
                "repair": 4,
                "done": 4,
            }
            for idx, t in enumerate(tickers):
                jobs.update_active_progress(
                    step_current=idx * 4 + 1,
                    step_total=total_steps,
                    current_ticker=t,
                )
                cb("curate", f"[{idx + 1}/{len(tickers)}] [{t}] Running blind-audited qualitative curation")

                def _sub_cb(st: str, msg: str, _idx: int = idx, _t: str = t) -> None:
                    off = stage_offset_map.get(st, 2)
                    jobs.update_active_progress(
                        step_current=_idx * 4 + off,
                        step_total=total_steps,
                        current_ticker=_t,
                    )
                    cb(f"{_t}:{st}", f"[{_idx + 1}/{len(tickers)}] [{_t}] {msg}")

                try:
                    res = tools_pkg.curate_ticker(
                        config,
                        t,
                        enable_fast_triage=fast,
                        progress_cb=_sub_cb,
                    )
                    if isinstance(res.get("llm_usage"), dict):
                        usage_chunks.append(res["llm_usage"])
                    results[t] = {
                        "status": res.get("status"),
                        "model": res.get("extracted_by_model"),
                        "fast_tier_model": res.get("fast_tier_model"),
                        "verified_citations": res.get("verified_citations_count"),
                        "timeline_entries": res.get("timeline_entries"),
                        "promises_tracked": res.get("promises_tracked"),
                        "repair_attempted": res.get("repair_attempted"),
                        "llm_usage": res.get("llm_usage"),
                    }
                except Exception as exc:
                    failed_tickers.append(t)
                    results[t] = {
                        "status": "failed",
                        "error": f"{type(exc).__name__}: {exc}",
                    }

            overall = (
                "failed"
                if len(failed_tickers) == len(tickers)
                else ("partial" if failed_tickers else "success")
            )
            return {
                "overall_status": overall,
                "tickers": tickers,
                "failed_tickers": failed_tickers,
                "llm_usage": _merge_llm_usage_dicts(usage_chunks),
                "results": results,
            }

        snap = jobs.submit(
            "curate",
            {"tickers": tickers, "enable_fast_triage": fast},
            _job,
            step_total=total_steps,
            deduplicate_active=True,
        )
        return _attach_dispatch_hints(snap, jobs)

    if name == "dispatch_briefing":
        mandate_in = {
            "schema_version": "1.0.0",
            "mandate_id": args.get("mandate_id"),
            "domain": args.get("domain"),
            "tickers": _safe_tickers(args.get("tickers")),
            "holding_horizon": args.get("holding_horizon"),
            "cycle_thesis": args.get("cycle_thesis"),
            "focus_questions": args.get("focus_questions") or [],
        }
        mandate = validate_mandate(mandate_in)

        n_brief_tickers = len(mandate["tickers"])
        is_mr = n_brief_tickers > 3
        map_batches_est = (n_brief_tickers + 1) // 2 if is_mr else 0
        brief_total_steps = (1 + map_batches_est + 2) if is_mr else 4

        def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
            jobs.update_active_progress(
                step_current=1,
                step_total=brief_total_steps,
                current_ticker=",".join(mandate["tickers"][:3]),
            )
            cb("briefing", f"Generating reference briefing for mandate {mandate['mandate_id']}")
            map_done_cnt = 0

            def _b_cb(st: str, msg: str) -> None:
                nonlocal map_done_cnt
                if st == "gather":
                    cur_s = 1
                elif st == "map_batch":
                    map_done_cnt += 1
                    cur_s = min(1 + map_done_cnt, brief_total_steps - 2)
                elif st in ("reduce_reasoner", "tier3_reasoner"):
                    cur_s = brief_total_steps - 1
                elif st in ("repair", "repair_links"):
                    cur_s = brief_total_steps - 1
                elif st == "done":
                    cur_s = brief_total_steps
                else:
                    cur_s = max(1, min(1 + map_done_cnt, brief_total_steps - 1))
                jobs.update_active_progress(step_current=cur_s, step_total=brief_total_steps)
                cb(st, msg)

            return tools_pkg.generate_briefing(config, mandate, progress_cb=_b_cb)

        snap = jobs.submit(
            "briefing",
            {"mandate_id": mandate["mandate_id"], "tickers": mandate["tickers"]},
            _job,
            step_total=brief_total_steps,
            deduplicate_active=True,
        )
        return _attach_dispatch_hints(snap, jobs)

    if name == "dispatch_tracking_cycle":
        raw_tickers = args.get("tickers")
        tickers_opt = _safe_tickers(raw_tickers) if raw_tickers else None
        refresh_market = bool(args.get("refresh_market", True))
        refresh_sec = bool(args.get("refresh_sec", False))
        refresh_rss = bool(args.get("refresh_rss", True))
        with_ai = bool(args.get("with_ai", True))
        force_no_escalate = bool(args.get("force_no_escalate", False))
        commit_baseline = bool(args.get("commit_baseline", False))

        def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
            return tools_pkg.run_tracking_cycle(
                config,
                tickers_opt,
                refresh_market=refresh_market,
                refresh_sec=refresh_sec,
                refresh_rss=refresh_rss,
                with_ai=with_ai,
                force_no_escalate=force_no_escalate,
                commit_baseline=commit_baseline,
                progress_cb=cb,
            )

        snap = jobs.submit(
            "tracking_cycle",
            {
                "tickers": tickers_opt or "ALL",
                "refresh_market": refresh_market,
                "refresh_sec": refresh_sec,
                "refresh_rss": refresh_rss,
                "with_ai": with_ai,
                "force_no_escalate": force_no_escalate,
                "commit_baseline": commit_baseline,
            },
            _job,
            deduplicate_active=True,
        )
        return _attach_dispatch_hints(snap, jobs)

    raise ToolExecutionError(f"Unknown tool: {name}")
