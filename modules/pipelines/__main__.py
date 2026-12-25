"""CLI entrypoint for modules/pipelines (systemd daily_patrol + manual inspection)."""

from __future__ import annotations

import argparse
import json
import sys
import time
from typing import Any

from modules.core_store import load_config
from modules.mcp_server.config import apply_proxy_env_from_dotenv, load_smtp_config
from modules.mcp_server.notifier import EmailNotifier
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    summarize_llm_responses,
)
from modules.qualitative_curator.pricing import (
    calculate_usage_cost,
    record_cost_ledger_entry,
)

from .history import build_pipelines_overview
from .registry import list_pipeline_specs, spec_to_dict
from .runner import apply_pipeline_report, run_pipeline
from .scheduler import (
    build_schedule_overview,
    cancel_task,
    enqueue_task,
    pause_task,
    prioritize_task,
    reschedule_task,
    resume_task,
    seed_default_templates,
    set_template_enabled,
)
from .scheduler_tick import run_scheduler_tick


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.pipelines",
        description="Unified L2 runner for scheduled daily_patrol and packaged data pipelines",
    )
    parser.add_argument("--project-root", default=None)
    parser.add_argument("--env-file", default=None)
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List packaged pipeline definitions")
    sub.add_parser("status", help="Show live health status and recent/pending reports")

    p_run = sub.add_parser("run", help="Run a packaged pipeline serially")
    p_run.add_argument("pipeline_id")
    p_run.add_argument("--apply", action="store_true", help="Auto-apply event_bridge results after scan")
    p_run.add_argument("--tickers", nargs="*", default=None, help="Optional subset of tickers")
    p_run.add_argument("--include-eia", action="store_true", help="Attempt direct EIA pull (usually 403 on VPS)")
    p_run.add_argument("--include-existing", action="store_true", help="Re-scan existing filing_fact rules")
    p_run.add_argument("--include-forecasts", action="store_true", help="Include forecast rules in filing_backfill")
    p_run.add_argument("--skip-sec", action="store_true", help="Skip SEC filing refresh in tracking/daily_patrol")
    p_run.add_argument("--no-ai", action="store_true", help="Disable AI calls")
    p_run.add_argument("--no-notify", action="store_true", help="Disable daily_patrol SMTP report email")

    p_apply = sub.add_parser("apply", help="Apply a gated report (0 LLM cost)")
    p_apply.add_argument("pipeline_id")
    p_apply.add_argument("report_id")
    p_apply.add_argument("--ids", nargs="*", default=None, help="Optional subset of item IDs to apply")

    p_tick = sub.add_parser("tick", help="Run one single-concurrency scheduler heartbeat tick")
    p_tick.add_argument("--max-tasks", type=int, default=1)
    p_tick.add_argument("--time-budget-sec", type=float, default=1200.0)
    p_tick.add_argument("--no-notify", action="store_true")

    p_sched = sub.add_parser("schedule", help="Manage task timetable and backlog queue")
    sched_sub = p_sched.add_subparsers(dest="sched_cmd", required=True)
    sched_sub.add_parser("list", help="Show templates, queued tasks, and recent runs")
    sched_sub.add_parser("seed-defaults", help="Idempotently seed default recurring templates")
    ps_add = sched_sub.add_parser("add", help="Enqueue a scheduled or backlog task")
    ps_add.add_argument("pipeline_id")
    ps_add.add_argument("--params-json", default="{}")
    ps_add.add_argument("--title", default=None)
    ps_add.add_argument("--run-after", default=None, help="UTC ISO-8601 earliest run time")
    ps_add.add_argument("--priority", type=int, default=50)
    ps_add.add_argument("--dedup-key", default=None)
    ps_add.add_argument("--max-retries", type=int, default=5)
    for act in ("pause", "resume", "cancel", "prioritize"):
        pa = sched_sub.add_parser(act, help=f"{act} a task by task_id")
        pa.add_argument("task_id")
    ps_rs = sched_sub.add_parser("reschedule", help="Update task run_after / priority")
    ps_rs.add_argument("task_id")
    ps_rs.add_argument("run_after")
    ps_rs.add_argument("--priority", type=int, default=None)
    ps_tpl = sched_sub.add_parser("template-toggle", help="Enable or pause a recurring template")
    ps_tpl.add_argument("template_id")
    ps_tpl.add_argument("state", choices=("on", "off"))

    return parser


def _print_compact(obj: dict[str, Any]) -> None:
    slim = {k: v for k, v in obj.items() if k != "tracking_summary"}
    print(json.dumps(slim, ensure_ascii=False, indent=2))


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    apply_proxy_env_from_dotenv(project_root=args.project_root, env_file=args.env_file)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "list":
        print(json.dumps([spec_to_dict(s) for s in list_pipeline_specs()], ensure_ascii=False, indent=2))
        return 0

    if args.command == "status":
        print(json.dumps(build_pipelines_overview(config), ensure_ascii=False, indent=2))
        return 0

    if args.command == "apply":
        res = apply_pipeline_report(
            config,
            args.pipeline_id,
            args.report_id,
            selected_ids=args.ids,
        )
        _print_compact(res)
        return 0

    if args.command == "tick":
        res = run_scheduler_tick(
            config,
            max_tasks=args.max_tasks,
            time_budget_sec=args.time_budget_sec,
            notify_daily_patrol=not bool(args.no_notify),
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "schedule":
        sc = args.sched_cmd
        try:
            if sc == "list":
                print(json.dumps(build_schedule_overview(config), ensure_ascii=False, indent=2))
                return 0
            if sc == "seed-defaults":
                print(json.dumps({"inserted": seed_default_templates(config)}, ensure_ascii=False))
                return 0
            if sc == "add":
                params = json.loads(args.params_json or "{}")
                if not isinstance(params, dict):
                    raise ValueError("--params-json must be a JSON object")
                t = enqueue_task(
                    config,
                    args.pipeline_id,
                    params=params,
                    title=args.title,
                    run_after=args.run_after,
                    priority=args.priority,
                    dedup_key=args.dedup_key,
                    max_retries=args.max_retries,
                    source="cli",
                )
                print(json.dumps(t, ensure_ascii=False, indent=2))
                return 0
            if sc == "pause":
                print(json.dumps(pause_task(config, args.task_id), ensure_ascii=False, indent=2))
                return 0
            if sc == "resume":
                print(json.dumps(resume_task(config, args.task_id), ensure_ascii=False, indent=2))
                return 0
            if sc == "cancel":
                print(json.dumps(cancel_task(config, args.task_id), ensure_ascii=False, indent=2))
                return 0
            if sc == "prioritize":
                print(json.dumps(prioritize_task(config, args.task_id), ensure_ascii=False, indent=2))
                return 0
            if sc == "reschedule":
                print(json.dumps(reschedule_task(config, args.task_id, args.run_after, priority=args.priority), ensure_ascii=False, indent=2))
                return 0
            if sc == "template-toggle":
                print(json.dumps(set_template_enabled(config, args.template_id, args.state == "on"), ensure_ascii=False, indent=2))
                return 0
        except (json.JSONDecodeError, ValueError, RuntimeError) as exc:
            from .scheduler import sanitize_error_text
            print(json.dumps({"status": "error", "error": sanitize_error_text(exc)}, ensure_ascii=False))
            return 1

    if args.command == "run":
        params: dict[str, Any] = {
            "include_eia": bool(args.include_eia),
            "include_existing": bool(args.include_existing),
            "include_forecasts": bool(args.include_forecasts),
            "refresh_sec": not bool(args.skip_sec),
            "with_ai": not bool(args.no_ai),
            "use_ai": not bool(args.no_ai),
            "auto_apply": bool(args.apply),
        }
        if args.tickers:
            params["tickers"] = list(args.tickers)

        state_dir = config.data_dir / "_mcp_state"
        observed: list[LlmResponse] = []
        t0 = time.monotonic()
        result: dict[str, Any] | None = None
        run_err: str | None = None
        try:
            from .scheduler_schema import try_acquire_scheduler_lock
            with try_acquire_scheduler_lock(config) as acquired:
                if not acquired:
                    print(json.dumps({"pipeline_id": args.pipeline_id, "status": "busy_locked", "error": "Another pipeline or scheduler tick is running"}, ensure_ascii=False))
                    return 2
                with observe_llm_responses(observed.append):
                    result = run_pipeline(config, args.pipeline_id, params=params)
        except Exception as exc:
            run_err = f"{type(exc).__name__}: {exc}"
        dur_sec = time.monotonic() - t0
        final_usage = summarize_llm_responses(observed) if observed else (result or {}).get("usage")
        cost_summary = calculate_usage_cost(final_usage, state_dir=state_dir)

        tracking_summary = (result or {}).get("tracking_summary")
        tracked_tickers = [str(t) for t in ((tracking_summary or {}).get("tickers") or args.tickers or [])]
        record_cost_ledger_entry(
            state_dir,
            source="daily_patrol" if args.pipeline_id == "daily_patrol" else "cli_pipeline",
            job_id=(result or {}).get("report_id"),
            job_type=f"pipeline:{args.pipeline_id}",
            tickers=tracked_tickers,
            status="succeeded" if (result is not None and result.get("status") != "error") else "failed",
            llm_usage=final_usage,
            duration_sec=dur_sec,
        )

        if args.pipeline_id == "daily_patrol" and not args.no_notify:
            smtp_cfg = load_smtp_config(
                project_root=args.project_root,
                env_file=args.env_file,
                app=config,
            )
            notify_summary = None
            notify_error = run_err or (result or {}).get("tracking_error")
            if isinstance(tracking_summary, dict):
                step_issues = [
                    {
                        "ticker": "daily_patrol",
                        "stage": str(s.get("step") or "step"),
                        "reason": f"{s.get('status')}: {'; '.join(str(e) for e in (s.get('errors') or [])[:3])}",
                    }
                    for s in ((result or {}).get("steps") or [])
                    if s.get("step") != "tracking_cycle" and s.get("status") != "ok"
                ]
                notify_summary = dict(tracking_summary)
                if step_issues:
                    merged_issues = list(notify_summary.get("refresh_issues") or []) + step_issues
                    notify_summary["refresh_issues"] = merged_issues
                    notify_summary["refresh_issues_count"] = len(merged_issues)
            EmailNotifier(smtp_cfg, state_dir).send_daily_tracker_report(
                notify_summary,
                cost_summary=cost_summary,
                duration_sec=dur_sec,
                error=notify_error,
            )

        if run_err is not None or result is None:
            print(json.dumps({"pipeline_id": args.pipeline_id, "status": "error", "error": run_err}, ensure_ascii=False, indent=2))
            return 1
        result["cost_summary"] = cost_summary
        result["duration_sec"] = round(dur_sec, 2)
        _print_compact(result)
        return 0 if result.get("status") != "error" else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
