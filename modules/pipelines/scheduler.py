"""L2 single-concurrency SQLite task timetable & backlog queue (RFC-011).

All operational timestamps (`run_after`, `heartbeat_at`, `created_at`) strictly use
`ClockProtocol.wall_now_utc()` in UTC ISO-8601 (`YYYY-MM-DDTHH:MM:SSZ`) — NEVER business `as_of`.
VIRTUAL clock mode is hard-blocked from mutating `data/_mcp_state/scheduler.sqlite`.
"""

from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import timedelta
from typing import Any

from modules.causal_ontology.time_contract import (
    compute_next_schedule_utc,
    format_utc_timestamp,
    parse_utc_timestamp,
)
from modules.core_store import AppConfig
from modules.logic_vcs import ClockProtocol, ensure_clock

from .registry import PipelineError, PipelineNotFoundError, get_pipeline_spec
from .scheduler_schema import (
    ACTIVE_TASK_STATUSES,
    BACKOFF_POLICIES,
    TASK_SOURCES,
    connect_scheduler_db,
    init_scheduler_db,
    scheduler_db_path,
)

_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}")
_SECRET_RE = re.compile(
    r"(?:AIza[0-9A-Za-z_\-]{12,}"
    r"|sk-[0-9A-Za-z_\-]{12,}"
    r"|ghp_[0-9A-Za-z]{20,}"
    r"|Bearer\s+[0-9A-Za-z._\-]{10,}"
    r"|Basic\s+[A-Za-z0-9+/=]{8,}"
    r"|x-goog-api-key:\s*\S+"
    r"|(?<=[?&])(?:api_)?key=[^&\s]+"
    r"|(?:api_?key|token|password|secret)=[^&\s]+)",
    re.IGNORECASE,
)

DEFAULT_TEMPLATES: tuple[dict[str, Any], ...] = (
    {
        "template_id": "tpl_daily_patrol",
        "title": "每日总巡检",
        "pipeline_id": "daily_patrol",
        "params": {"refresh_sec": True, "include_eia": False, "with_ai": True, "include_intel": True},
        "recurrence": "daily_at",
        "schedule_spec": {"hour": 6, "minute": 30},
        "timezone": "Asia/Shanghai",
        "priority": 80,
        "enabled": 1,
    },
    {
        "template_id": "tpl_weekly_drift_review",
        "title": "每周上游漂移边分诊（仅扫描）",
        "pipeline_id": "drift_review",
        "params": {"use_ai": True},
        "recurrence": "weekly_on",
        "schedule_spec": {"weekday": 0, "hour": 7, "minute": 0},
        "timezone": "Asia/Shanghai",
        "priority": 40,
        "enabled": 1,
    },
)


def assert_scheduler_write_allowed(clock: ClockProtocol | None) -> ClockProtocol:
    clk = ensure_clock(clock)
    mode = str(getattr(clk, "mode", "live") or "live").lower()
    if mode != "live":
        raise PipelineError(f"Scheduler writes are forbidden in clock mode {mode!r}")
    return clk


def _wall_now_str(clock: ClockProtocol | None) -> str:
    return format_utc_timestamp(ensure_clock(clock).wall_now_utc())


def sanitize_error_text(raw: Any, *, max_len: int = 380) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    text = _SECRET_RE.sub("<redacted>", text)
    text = _ABS_PATH_RE.sub("<path>", text)
    text = " ".join(text.split())
    return text[:max_len]


def classify_error_for_retry(error_message: str) -> tuple[bool, str]:
    """Classify an error as transient (deferrable to off-peak) vs permanent."""
    msg = str(error_message or "").lower()
    for hard_code in ("http 400", "http 401", "http 403", "http 404"):
        if hard_code in msg:
            return False, "permanent"
    if re.search(r"\b(?:http\s+503|503\s+server\s+error|service\s+unavailable|status[\"']?\s*[:=]\s*[\"']?unavailable|high\s+demand|overloaded)\b", msg):
        return True, "transient_503"
    if re.search(r"\b(?:http\s+429|429\s+client\s+error|resource_exhausted|rate\s+limit|too\s+many\s+requests)\b", msg):
        return True, "transient_429"
    if any(tok in msg for tok in (
        "timeouterror", "timed out", "timeout", "网络异常",
        "connectionerror", "connectionreset", "connection reset by peer",
        "connection refused", "remotedisconnected", "http 502", "http 504",
    )):
        return True, "transient_timeout"
    return False, "permanent"


def compute_backoff_run_after(
    now_utc: str,
    retry_count_after_fail: int,
    policy_name: str = "transient_standard",
) -> str:
    delays = BACKOFF_POLICIES.get(policy_name, BACKOFF_POLICIES["transient_standard"])
    if not delays:
        return format_utc_timestamp(now_utc)
    idx = min(max(0, retry_count_after_fail - 1), len(delays) - 1)
    dt = parse_utc_timestamp(now_utc) + timedelta(minutes=int(delays[idx]))
    return format_utc_timestamp(dt)


def _row_to_task_dict(row: sqlite3.Row) -> dict[str, Any]:
    try:
        params = json.loads(str(row["params_json"] or "{}"))
    except json.JSONDecodeError:
        params = {}
    return {
        "task_id": row["task_id"],
        "pipeline_id": row["pipeline_id"],
        "params": params if isinstance(params, dict) else {},
        "title": row["title"],
        "status": row["status"],
        "priority": int(row["priority"]),
        "run_after": row["run_after"],
        "dedup_key": row["dedup_key"],
        "source": row["source"],
        "template_id": row["template_id"],
        "retry_count": int(row["retry_count"]),
        "max_retries": int(row["max_retries"]),
        "backoff_policy": row["backoff_policy"],
        "last_error": sanitize_error_text(row["last_error"]) if row["last_error"] else None,
        "last_error_kind": row["last_error_kind"],
        "last_report_id": row["last_report_id"],
        "lease_owner": row["lease_owner"],
        "heartbeat_at": row["heartbeat_at"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "started_at": row["started_at"],
        "finished_at": row["finished_at"],
    }


def _row_to_template_dict(row: sqlite3.Row, now_utc: str) -> dict[str, Any]:
    try:
        params = json.loads(str(row["params_json"] or "{}"))
    except json.JSONDecodeError:
        params = {}
    try:
        spec = json.loads(str(row["schedule_spec_json"] or "{}"))
    except json.JSONDecodeError:
        spec = {}
    next_run_at = None
    next_slot = None
    if row["enabled"]:
        next_run_at, next_slot = compute_next_schedule_utc(
            row["recurrence"], spec, now_utc, tz_name=row["timezone"]
        )
    return {
        "template_id": row["template_id"],
        "title": row["title"],
        "pipeline_id": row["pipeline_id"],
        "params": params if isinstance(params, dict) else {},
        "recurrence": row["recurrence"],
        "schedule_spec": spec if isinstance(spec, dict) else {},
        "timezone": row["timezone"],
        "priority": int(row["priority"]),
        "enabled": bool(row["enabled"]),
        "last_materialized_slot": row["last_materialized_slot"],
        "next_run_at": next_run_at,
        "next_slot": next_slot,
        "updated_at": row["updated_at"],
    }


def seed_default_templates(config: AppConfig, *, clock: ClockProtocol | None = None) -> int:
    """Idempotently ensure default recurring templates exist without overwriting user toggles."""
    clk = assert_scheduler_write_allowed(clock)
    db_path = scheduler_db_path(config)
    init_scheduler_db(db_path)
    now_str = _wall_now_str(clk)
    inserted = 0
    conn = connect_scheduler_db(db_path)
    try:
        for tpl in DEFAULT_TEMPLATES:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO schedule_templates (
                    template_id, title, pipeline_id, params_json, recurrence,
                    schedule_spec_json, timezone, priority, enabled, last_materialized_slot, updated_at
                ) VALUES (?,?,?,?,?,?,?,?,?,NULL,?)
                """,
                (
                    tpl["template_id"],
                    tpl["title"],
                    tpl["pipeline_id"],
                    json.dumps(tpl["params"], ensure_ascii=False, sort_keys=True),
                    tpl["recurrence"],
                    json.dumps(tpl["schedule_spec"], ensure_ascii=False, sort_keys=True),
                    tpl["timezone"],
                    int(tpl["priority"]),
                    int(tpl["enabled"]),
                    now_str,
                ),
            )
            inserted += cur.rowcount
        conn.commit()
    finally:
        conn.close()
    return inserted


def _validate_priority(priority: Any) -> int:
    if isinstance(priority, bool):
        raise PipelineError("priority must be an integer 1..100")
    try:
        val = int(priority)
    except (TypeError, ValueError) as exc:
        raise PipelineError(f"Invalid priority: {priority!r}") from exc
    if not (1 <= val <= 100):
        raise PipelineError(f"priority must be 1..100, got {val}")
    return val


def _validate_non_negative_int(raw: Any, name: str) -> int:
    if isinstance(raw, bool):
        raise PipelineError(f"{name} must be an integer")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise PipelineError(f"Invalid {name}: {raw!r}") from exc
    if val < 0:
        raise PipelineError(f"{name} must be >= 0")
    return val


def enqueue_task(
    config: AppConfig,
    pipeline_id: str,
    *,
    params: dict[str, Any] | None = None,
    title: str | None = None,
    run_after: str | None = None,
    priority: int = 50,
    dedup_key: str | None = None,
    source: str = "cli",
    template_id: str | None = None,
    max_retries: int = 5,
    backoff_policy: str = "transient_standard",
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Validate and enqueue a task into `scheduled_tasks` with active `dedup_key` protection."""
    clk = assert_scheduler_write_allowed(clock)
    spec = get_pipeline_spec(pipeline_id)
    src = str(source or "cli").strip()
    if src not in TASK_SOURCES:
        raise PipelineError(f"Invalid task source: {source!r}")
    if backoff_policy not in BACKOFF_POLICIES:
        raise PipelineError(f"Invalid backoff_policy: {backoff_policy!r}")
    prio = _validate_priority(priority)
    retries = _validate_non_negative_int(max_retries, "max_retries")
    if params is not None and not isinstance(params, dict):
        raise PipelineError("params must be an object")
    clean_params = dict(params or {})
    now_str = _wall_now_str(clk)
    run_after_utc = format_utc_timestamp(run_after) if run_after else now_str
    clean_dedup = str(dedup_key).strip()[:160] if dedup_key and str(dedup_key).strip() else None
    clean_title = str(title or "").strip()[:160] or spec.name

    db_path = scheduler_db_path(config)
    init_scheduler_db(db_path)
    stamp = parse_utc_timestamp(now_str).strftime("%Y%m%d_%H%M%S")
    task_id = f"tsk_{stamp}_{secrets.token_hex(3)}"

    conn = connect_scheduler_db(db_path)
    try:
        if clean_dedup:
            placeholders = ",".join("?" for _ in ACTIVE_TASK_STATUSES)
            existing = conn.execute(
                f"SELECT * FROM scheduled_tasks WHERE dedup_key = ? AND status IN ({placeholders})",
                (clean_dedup, *ACTIVE_TASK_STATUSES),
            ).fetchone()
            if existing is not None:
                data = _row_to_task_dict(existing)
                data["deduplicated"] = True
                return data
        conn.execute(
            """
            INSERT INTO scheduled_tasks (
                task_id, pipeline_id, params_json, title, status, priority, run_after,
                dedup_key, source, template_id, retry_count, max_retries, backoff_policy,
                created_at, updated_at
            ) VALUES (?,?,?,?, 'pending', ?,?,?,?,?, 0, ?,?,?,?)
            """,
            (
                task_id,
                spec.id,
                json.dumps(clean_params, ensure_ascii=False, sort_keys=True),
                clean_title,
                prio,
                run_after_utc,
                clean_dedup,
                src,
                template_id,
                retries,
                backoff_policy,
                now_str,
                now_str,
            ),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM scheduled_tasks WHERE task_id = ?", (task_id,)).fetchone()
        data = _row_to_task_dict(row)
        data["deduplicated"] = False
        return data
    except sqlite3.IntegrityError:
        if clean_dedup:
            placeholders = ",".join("?" for _ in ACTIVE_TASK_STATUSES)
            existing = conn.execute(
                f"SELECT * FROM scheduled_tasks WHERE dedup_key = ? AND status IN ({placeholders})",
                (clean_dedup, *ACTIVE_TASK_STATUSES),
            ).fetchone()
            if existing is not None:
                data = _row_to_task_dict(existing)
                data["deduplicated"] = True
                return data
        raise
    finally:
        conn.close()


def materialize_due_templates(config: AppConfig, *, clock: ClockProtocol | None = None) -> list[dict[str, Any]]:
    """Materialize recurring templates whose scheduled slot is due (`<= now`).

    Each template is isolated so one corrupt template never blocks healthy templates or due tasks.
    """
    clk = assert_scheduler_write_allowed(clock)
    db_path = scheduler_db_path(config)
    init_scheduler_db(db_path)
    now_str = _wall_now_str(clk)
    now_dt = parse_utc_timestamp(now_str)

    conn = connect_scheduler_db(db_path)
    try:
        templates = conn.execute("SELECT * FROM schedule_templates WHERE enabled = 1").fetchall()
    finally:
        conn.close()

    lookback_hours = {"daily_at": 18, "weekly_on": 24 * 6 + 18, "monthly_on": 24 * 27}
    created: list[dict[str, Any]] = []
    for tpl in templates:
        try:
            rec = str(tpl["recurrence"])
            # Brand-new templates (no prior slot) only look back 18h so seeding never retroactively fires last week/month
            lb_hours = lookback_hours.get(rec, 18) if tpl["last_materialized_slot"] else 18
            probe_utc = format_utc_timestamp(now_dt - timedelta(hours=lb_hours))
            spec = json.loads(str(tpl["schedule_spec_json"] or "{}"))
            params = json.loads(str(tpl["params_json"] or "{}"))
            cand_utc, slot_key = compute_next_schedule_utc(
                rec, spec, probe_utc, tz_name=tpl["timezone"], inclusive=True
            )
            if cand_utc > now_str:
                continue
            if tpl["last_materialized_slot"] and slot_key <= str(tpl["last_materialized_slot"]):
                continue
            task = enqueue_task(
                config,
                tpl["pipeline_id"],
                params=params if isinstance(params, dict) else {},
                title=f"{tpl['title']} ({slot_key})",
                run_after=cand_utc,
                priority=int(tpl["priority"]),
                dedup_key=f"tpl:{tpl['template_id']}:{slot_key}",
                source="template",
                template_id=tpl["template_id"],
                clock=clk,
            )
            conn = connect_scheduler_db(db_path)
            try:
                conn.execute(
                    "UPDATE schedule_templates SET last_materialized_slot = ?, updated_at = ? WHERE template_id = ?",
                    (slot_key, now_str, tpl["template_id"]),
                )
                conn.commit()
            finally:
                conn.close()
            if not task.get("deduplicated"):
                created.append(task)
        except Exception:
            continue
    return created


def recover_stale_leases(
    config: AppConfig, *, lease_timeout_min: int = 90, clock: ClockProtocol | None = None
) -> int:
    """Move stuck `running` tasks whose heartbeat expired to `waiting_retry` (or `failed` if exhausted)."""
    clk = assert_scheduler_write_allowed(clock)
    db_path = scheduler_db_path(config)
    init_scheduler_db(db_path)
    now_dt = parse_utc_timestamp(_wall_now_str(clk))
    now_str = format_utc_timestamp(now_dt)
    stale_before = format_utc_timestamp(now_dt - timedelta(minutes=max(1, int(lease_timeout_min))))
    retry_at = format_utc_timestamp(now_dt + timedelta(minutes=5))
    conn = connect_scheduler_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        stale_rows = conn.execute(
            """
            SELECT task_id, pipeline_id, retry_count, max_retries, backoff_policy, started_at
              FROM scheduled_tasks
             WHERE status = 'running'
               AND COALESCE(heartbeat_at, started_at, updated_at) <= ?
            """,
            (stale_before,),
        ).fetchall()
        for r in stale_rows:
            prev_rc = int(r["retry_count"] or 0)
            new_rc = prev_rc + 1
            max_r = int(r["max_retries"] or 0)
            allow_retry = bool(BACKOFF_POLICIES.get(str(r["backoff_policy"] or "transient_standard"))) and prev_rc < max_r
            outcome = "waiting_retry" if allow_retry else "failed"
            msg = (
                "Recovered stale running lease after heartbeat timeout"
                if allow_retry
                else "Failed after stale running lease exceeded max_retries"
            )
            if allow_retry:
                conn.execute(
                    """
                    UPDATE scheduled_tasks
                       SET status = 'waiting_retry',
                           retry_count = ?,
                           run_after = ?,
                           last_error_kind = 'lease_recovered',
                           last_error = ?,
                           lease_owner = NULL,
                           heartbeat_at = NULL,
                           updated_at = ?
                     WHERE task_id = ? AND status = 'running'
                    """,
                    (new_rc, retry_at, msg, now_str, r["task_id"]),
                )
            else:
                conn.execute(
                    """
                    UPDATE scheduled_tasks
                       SET status = 'failed',
                           retry_count = ?,
                           last_error_kind = 'lease_recovered',
                           last_error = ?,
                           lease_owner = NULL,
                           heartbeat_at = NULL,
                           finished_at = ?,
                           updated_at = ?
                     WHERE task_id = ? AND status = 'running'
                    """,
                    (new_rc, msg, now_str, now_str, r["task_id"]),
                )
            conn.execute(
                """
                INSERT INTO scheduler_runs (
                    task_id, pipeline_id, attempt, started_at, finished_at,
                    outcome, error_kind, error_summary, report_id, duration_sec
                ) VALUES (?,?,?,?,?,?,?,?,NULL,NULL)
                """,
                (r["task_id"], r["pipeline_id"], new_rc, r["started_at"] or now_str, now_str, outcome, "lease_recovered", msg),
            )
        conn.commit()
        return len(stale_rows)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _mutate_task_status(
    config: AppConfig,
    task_id: str,
    *,
    allowed_from: tuple[str, ...],
    new_status: str,
    extra_sets: dict[str, Any] | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    clk = assert_scheduler_write_allowed(clock)
    db_path = scheduler_db_path(config)
    init_scheduler_db(db_path)
    now_str = _wall_now_str(clk)
    ph = ",".join("?" for _ in allowed_from)
    conn = connect_scheduler_db(db_path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM scheduled_tasks WHERE task_id = ?", (str(task_id),)).fetchone()
        if row is None:
            conn.rollback()
            raise PipelineNotFoundError(f"Scheduled task not found: {task_id!r}")
        sets = {"status": new_status, "updated_at": now_str}
        if extra_sets:
            sets.update(extra_sets)
        cols = ", ".join(f"{k} = ?" for k in sets)
        cur = conn.execute(
            f"UPDATE scheduled_tasks SET {cols} WHERE task_id = ? AND status IN ({ph})",
            (*sets.values(), str(task_id), *allowed_from),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise PipelineError(f"Cannot transition task {task_id!r} from {row['status']!r} to {new_status!r}")
        conn.commit()
        updated = conn.execute("SELECT * FROM scheduled_tasks WHERE task_id = ?", (str(task_id),)).fetchone()
        return _row_to_task_dict(updated)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def pause_task(config: AppConfig, task_id: str, *, clock: ClockProtocol | None = None) -> dict[str, Any]:
    return _mutate_task_status(config, task_id, allowed_from=("pending", "waiting_retry"), new_status="paused", clock=clock)


def resume_task(config: AppConfig, task_id: str, *, clock: ClockProtocol | None = None) -> dict[str, Any]:
    return _mutate_task_status(config, task_id, allowed_from=("paused",), new_status="pending", clock=clock)


def cancel_task(config: AppConfig, task_id: str, *, clock: ClockProtocol | None = None) -> dict[str, Any]:
    now_str = _wall_now_str(clock)
    return _mutate_task_status(
        config,
        task_id,
        allowed_from=("pending", "waiting_retry", "paused"),
        new_status="canceled",
        extra_sets={"finished_at": now_str},
        clock=clock,
    )


def prioritize_task(config: AppConfig, task_id: str, *, clock: ClockProtocol | None = None) -> dict[str, Any]:
    now_str = _wall_now_str(clock)
    return _mutate_task_status(
        config,
        task_id,
        allowed_from=("pending", "waiting_retry", "paused"),
        new_status="pending",
        extra_sets={"priority": 95, "run_after": now_str},
        clock=clock,
    )


def reschedule_task(
    config: AppConfig,
    task_id: str,
    run_after: str,
    *,
    priority: int | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {"run_after": format_utc_timestamp(run_after)}
    if priority is not None:
        extra["priority"] = _validate_priority(priority)
    return _mutate_task_status(
        config,
        task_id,
        allowed_from=("pending", "waiting_retry", "paused"),
        new_status="pending",
        extra_sets=extra,
        clock=clock,
    )


def set_template_enabled(
    config: AppConfig, template_id: str, enabled: bool, *, clock: ClockProtocol | None = None
) -> dict[str, Any]:
    clk = assert_scheduler_write_allowed(clock)
    db_path = scheduler_db_path(config)
    init_scheduler_db(db_path)
    now_str = _wall_now_str(clk)
    conn = connect_scheduler_db(db_path)
    try:
        row = conn.execute("SELECT * FROM schedule_templates WHERE template_id = ?", (str(template_id),)).fetchone()
        if row is None:
            raise PipelineNotFoundError(f"Schedule template not found: {template_id!r}")
        conn.execute(
            "UPDATE schedule_templates SET enabled = ?, updated_at = ? WHERE template_id = ?",
            (1 if enabled else 0, now_str, str(template_id)),
        )
        conn.commit()
        updated = conn.execute("SELECT * FROM schedule_templates WHERE template_id = ?", (str(template_id),)).fetchone()
        return _row_to_template_dict(updated, now_str)
    finally:
        conn.close()


def build_schedule_overview(
    config: AppConfig, *, limit_tasks: int = 50, limit_runs: int = 30, clock: ClockProtocol | None = None
) -> dict[str, Any]:
    """Read-only overview of recurring templates, active/recent tasks, and run history."""
    db_path = scheduler_db_path(config)
    now_str = _wall_now_str(clock)
    if not db_path.is_file():
        return {
            "now_utc": now_str,
            "summary": {"active": 0, "pending": 0, "waiting_retry": 0, "running": 0, "paused": 0, "failed": 0},
            "templates": [],
            "active_tasks": [],
            "recent_tasks": [],
            "recent_runs": [],
        }
    conn = connect_scheduler_db(db_path)
    try:
        tpl_rows = conn.execute("SELECT * FROM schedule_templates ORDER BY priority DESC, template_id ASC").fetchall()
        templates = [_row_to_template_dict(r, now_str) for r in tpl_rows]
        ph = ",".join("?" for _ in ACTIVE_TASK_STATUSES)
        active_rows = conn.execute(
            f"SELECT * FROM scheduled_tasks WHERE status IN ({ph}) ORDER BY priority DESC, run_after ASC LIMIT ?",
            (*ACTIVE_TASK_STATUSES, int(limit_tasks)),
        ).fetchall()
        recent_rows = conn.execute(
            f"SELECT * FROM scheduled_tasks WHERE status NOT IN ({ph}) ORDER BY updated_at DESC LIMIT ?",
            (*ACTIVE_TASK_STATUSES, int(limit_tasks)),
        ).fetchall()
        run_rows = conn.execute(
            "SELECT * FROM scheduler_runs ORDER BY run_seq DESC LIMIT ?",
            (int(limit_runs),),
        ).fetchall()
        counts = {
            r["status"]: int(r["cnt"])
            for r in conn.execute("SELECT status, COUNT(*) AS cnt FROM scheduled_tasks GROUP BY status").fetchall()
        }
    finally:
        conn.close()

    active_tasks = [_row_to_task_dict(r) for r in active_rows]
    recent_tasks = [_row_to_task_dict(r) for r in recent_rows]
    recent_runs = [
        {
            "run_seq": int(r["run_seq"]),
            "task_id": r["task_id"],
            "pipeline_id": r["pipeline_id"],
            "attempt": int(r["attempt"]),
            "started_at": r["started_at"],
            "finished_at": r["finished_at"],
            "outcome": r["outcome"],
            "error_kind": r["error_kind"],
            "error_summary": sanitize_error_text(r["error_summary"]) if r["error_summary"] else None,
            "report_id": r["report_id"],
            "duration_sec": r["duration_sec"],
        }
        for r in run_rows
    ]
    return {
        "now_utc": now_str,
        "summary": {
            "active": sum(counts.get(s, 0) for s in ACTIVE_TASK_STATUSES),
            "pending": counts.get("pending", 0),
            "waiting_retry": counts.get("waiting_retry", 0),
            "running": counts.get("running", 0),
            "paused": counts.get("paused", 0),
            "failed": counts.get("failed", 0),
        },
        "templates": templates,
        "active_tasks": active_tasks,
        "recent_tasks": recent_tasks,
        "recent_runs": recent_runs,
    }
