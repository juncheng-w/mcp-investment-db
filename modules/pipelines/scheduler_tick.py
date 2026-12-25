"""Single-concurrency flock executor & CLI tick loop for the L2 task scheduler (RFC-011)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs import ClockProtocol
from modules.mcp_server.config import load_smtp_config
from modules.mcp_server.notifier import EmailNotifier
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    summarize_llm_responses,
)
from modules.qualitative_curator.pricing import calculate_usage_cost, record_cost_ledger_entry

from .runner import run_pipeline
from .scheduler import (
    _wall_now_str,
    assert_scheduler_write_allowed,
    classify_error_for_retry,
    compute_backoff_run_after,
    materialize_due_templates,
    recover_stale_leases,
    sanitize_error_text,
    seed_default_templates,
)
from .scheduler_schema import (
    BACKOFF_POLICIES,
    connect_scheduler_db,
    init_scheduler_db,
    scheduler_db_path,
    try_acquire_scheduler_lock,
)


def _touch_heartbeat(db_path, task_id: str, clock: ClockProtocol | None) -> None:
    conn = connect_scheduler_db(db_path)
    try:
        now_str = _wall_now_str(clock)
        conn.execute(
            "UPDATE scheduled_tasks SET heartbeat_at = ?, updated_at = ? WHERE task_id = ? AND status = 'running'",
            (now_str, now_str, task_id),
        )
        conn.commit()
    finally:
        conn.close()


def _claim_next_due_task(db_path, now_str: str) -> dict[str, Any] | None:
    conn = connect_scheduler_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            """
            SELECT * FROM scheduled_tasks
             WHERE status IN ('pending', 'waiting_retry')
               AND run_after <= ?
             ORDER BY priority DESC, run_after ASC, created_at ASC
             LIMIT 1
            """,
            (now_str,),
        ).fetchone()
        if row is None:
            conn.commit()
            return None
        tid = row["task_id"]
        owner = f"pid:{os.getpid()}"
        conn.execute(
            """
            UPDATE scheduled_tasks
               SET status = 'running',
                   lease_owner = ?,
                   heartbeat_at = ?,
                   started_at = ?,
                   updated_at = ?
             WHERE task_id = ?
            """,
            (owner, now_str, now_str, now_str, tid),
        )
        conn.commit()
        d = dict(row)
        d["lease_owner"] = owner
        return d
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _finish_task(
    db_path,
    task: dict[str, Any],
    *,
    attempt: int,
    started_at: str,
    finished_at: str,
    duration_sec: float,
    outcome: str,
    error_kind: str | None = None,
    error_summary: str | None = None,
    lease_owner: str,
    report_id: str | None = None,
    next_run_after: str | None = None,
    new_retry_count: int | None = None,
) -> bool:
    conn = connect_scheduler_db(db_path)
    try:
        clean_err = sanitize_error_text(error_summary) if error_summary else None
        if outcome == "done":
            cur = conn.execute(
                """
                UPDATE scheduled_tasks
                   SET status = 'done',
                       last_report_id = COALESCE(?, last_report_id),
                       last_error = NULL,
                       last_error_kind = NULL,
                       lease_owner = NULL,
                       heartbeat_at = NULL,
                       finished_at = ?,
                       updated_at = ?
                 WHERE task_id = ? AND status = 'running' AND lease_owner = ?
                """,
                (report_id, finished_at, finished_at, task["task_id"], lease_owner),
            )
        elif outcome == "waiting_retry":
            cur = conn.execute(
                """
                UPDATE scheduled_tasks
                   SET status = 'waiting_retry',
                       retry_count = ?,
                       run_after = ?,
                       last_error = ?,
                       last_error_kind = ?,
                       lease_owner = NULL,
                       heartbeat_at = NULL,
                       updated_at = ?
                 WHERE task_id = ? AND status = 'running' AND lease_owner = ?
                """,
                (int(new_retry_count or 0), next_run_after, clean_err, error_kind, finished_at, task["task_id"], lease_owner),
            )
        else:
            cur = conn.execute(
                """
                UPDATE scheduled_tasks
                   SET status = 'failed',
                       retry_count = ?,
                       last_error = ?,
                       last_error_kind = ?,
                       last_report_id = COALESCE(?, last_report_id),
                       lease_owner = NULL,
                       heartbeat_at = NULL,
                       finished_at = ?,
                       updated_at = ?
                 WHERE task_id = ? AND status = 'running' AND lease_owner = ?
                """,
                (
                    int(new_retry_count if new_retry_count is not None else task["retry_count"]),
                    clean_err,
                    error_kind,
                    report_id,
                    finished_at,
                    finished_at,
                    task["task_id"],
                    lease_owner,
                ),
            )
        if cur.rowcount != 1:
            conn.rollback()
            return False
        conn.execute(
            """
            INSERT INTO scheduler_runs (
                task_id, pipeline_id, attempt, started_at, finished_at,
                outcome, error_kind, error_summary, report_id, duration_sec
            ) VALUES (?,?,?,?,?,?,?,?,?,?)
            """,
            (
                task["task_id"],
                task["pipeline_id"],
                int(attempt),
                started_at,
                finished_at,
                outcome,
                error_kind,
                clean_err,
                report_id,
                round(duration_sec, 2),
            ),
        )
        conn.commit()
        return True
    finally:
        conn.close()


def _notify_daily_patrol(
    config: AppConfig,
    result: dict[str, Any] | None,
    *,
    run_err: str | None,
    cost_summary: dict[str, Any],
    duration_sec: float,
) -> None:
    try:
        smtp_cfg = load_smtp_config(project_root=config.project_root, app=config)
        state_dir = config.data_dir / "_mcp_state"
        tracking_summary = (result or {}).get("tracking_summary")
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
                merged = list(notify_summary.get("refresh_issues") or []) + step_issues
                notify_summary["refresh_issues"] = merged
                notify_summary["refresh_issues_count"] = len(merged)
        EmailNotifier(smtp_cfg, state_dir).send_daily_tracker_report(
            notify_summary,
            cost_summary=cost_summary,
            duration_sec=duration_sec,
            error=notify_error,
        )
    except Exception:
        pass


def run_scheduler_tick(
    config: AppConfig,
    *,
    max_tasks: int = 1,
    time_budget_sec: float = 1200.0,
    notify_daily_patrol: bool = True,
    clock: ClockProtocol | None = None,
    runner_fn: Callable[..., dict[str, Any]] | None = None,
    progress_cb: Callable[[str, str], None] | None = None,
) -> dict[str, Any]:
    """Acquire non-blocking flock, materialize templates, recover stale leases, and execute due tasks."""
    clk = assert_scheduler_write_allowed(clock)
    with try_acquire_scheduler_lock(config) as acquired:
        if not acquired:
            return {"status": "skipped_locked", "executed": [], "materialized": 0, "recovered": 0}

        db_path = scheduler_db_path(config)
        init_scheduler_db(db_path)
        seed_default_templates(config, clock=clk)
        recovered = recover_stale_leases(config, clock=clk)
        materialized = materialize_due_templates(config, clock=clk)

        t_loop_start = time.monotonic()
        executed: list[dict[str, Any]] = []
        invoke = runner_fn or run_pipeline
        state_dir = config.data_dir / "_mcp_state"

        for _ in range(max(1, int(max_tasks))):
            if executed and (time.monotonic() - t_loop_start) >= float(time_budget_sec):
                break
            now_str = _wall_now_str(clk)
            task = _claim_next_due_task(db_path, now_str)
            if task is None:
                break
            tid = task["task_id"]
            pid = task["pipeline_id"]
            lease_owner = str(task.get("lease_owner") or f"pid:{os.getpid()}")
            attempt = int(task["retry_count"]) + 1
            try:
                params = json.loads(str(task.get("params_json") or "{}"))
            except json.JSONDecodeError:
                params = {}

            def _cb(stage: str, msg: str) -> None:
                _touch_heartbeat(db_path, tid, clk)
                if progress_cb is not None:
                    progress_cb(stage, msg)

            t0 = time.monotonic()
            observed: list[LlmResponse] = []
            result: dict[str, Any] | None = None
            run_err: str | None = None
            try:
                with observe_llm_responses(observed.append):
                    result = invoke(
                        config,
                        pid,
                        params=params if isinstance(params, dict) else {},
                        progress_cb=_cb,
                        clock=clk,
                    )
            except Exception as exc:
                run_err = f"{type(exc).__name__}: {exc}"
            dur = time.monotonic() - t0
            fin_str = _wall_now_str(clk)
            report_id = (result or {}).get("report_id")

            # Classify outcome FIRST so transient waiting_retry never spams daily_patrol failure emails
            succeeded = run_err is None and result is not None and result.get("status") != "error"
            if succeeded:
                _finish_task(
                    db_path, task, attempt=attempt, started_at=now_str, finished_at=fin_str,
                    duration_sec=dur, outcome="done", lease_owner=lease_owner, report_id=report_id,
                )
                outcome_name = "done"
                executed.append({"task_id": tid, "pipeline_id": pid, "outcome": "done", "report_id": report_id})
            else:
                err_msg = run_err or "; ".join(str(e) for e in ((result or {}).get("errors") or [])[:3]) or "pipeline_error"
                is_transient, err_kind = classify_error_for_retry(err_msg)
                policy_name = str(task.get("backoff_policy") or "transient_standard")
                policy_allows_retry = bool(BACKOFF_POLICIES.get(policy_name))
                max_retries = int(task.get("max_retries") or 0)
                prev_retries = int(task.get("retry_count") or 0)
                if is_transient and policy_allows_retry and prev_retries < max_retries:
                    new_rc = prev_retries + 1
                    next_after = compute_backoff_run_after(fin_str, new_rc, policy_name)
                    _finish_task(
                        db_path, task, attempt=attempt, started_at=now_str, finished_at=fin_str,
                        duration_sec=dur, outcome="waiting_retry", error_kind=err_kind,
                        error_summary=err_msg, lease_owner=lease_owner, report_id=report_id,
                        next_run_after=next_after, new_retry_count=new_rc,
                    )
                    outcome_name = "waiting_retry"
                    executed.append({
                        "task_id": tid, "pipeline_id": pid, "outcome": "waiting_retry",
                        "error_kind": err_kind, "next_run_after": next_after, "retry_count": new_rc,
                    })
                else:
                    new_rc = prev_retries + (1 if is_transient else 0)
                    _finish_task(
                        db_path, task, attempt=attempt, started_at=now_str, finished_at=fin_str,
                        duration_sec=dur, outcome="failed", error_kind=err_kind,
                        error_summary=err_msg, lease_owner=lease_owner, report_id=report_id, new_retry_count=new_rc,
                    )
                    outcome_name = "failed"
                    executed.append({
                        "task_id": tid, "pipeline_id": pid, "outcome": "failed",
                        "error_kind": err_kind, "error": sanitize_error_text(err_msg),
                    })

            # Record cost ledger only for real executions; notify daily_patrol only on done or terminal failed
            if runner_fn is None:
                final_usage = summarize_llm_responses(observed) if observed else (result or {}).get("usage")
                cost_summary = calculate_usage_cost(final_usage, state_dir=state_dir)
                tracked = [str(x) for x in (((result or {}).get("tracking_summary") or {}).get("tickers") or [])]
                record_cost_ledger_entry(
                    state_dir,
                    source="daily_patrol" if pid == "daily_patrol" else "scheduler",
                    job_id=report_id,
                    job_type=f"pipeline:{pid}",
                    tickers=tracked,
                    status="succeeded" if outcome_name == "done" else "failed",
                    llm_usage=final_usage,
                    duration_sec=dur,
                )
                if pid == "daily_patrol" and notify_daily_patrol and outcome_name in ("done", "failed"):
                    _notify_daily_patrol(config, result, run_err=run_err, cost_summary=cost_summary, duration_sec=dur)

        return {
            "status": "ok",
            "materialized": len(materialized),
            "recovered": recovered,
            "executed": executed,
        }
