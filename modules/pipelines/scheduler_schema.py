"""SQLite schema & controlled vocabularies for the L2 single-concurrency task scheduler (RFC-011)."""

from __future__ import annotations

import fcntl
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from modules.core_store import AppConfig

from .registry import PipelineError

TASK_STATUSES: tuple[str, ...] = (
    "pending",
    "waiting_retry",
    "running",
    "done",
    "failed",
    "paused",
    "canceled",
)
ACTIVE_TASK_STATUSES: tuple[str, ...] = ("pending", "waiting_retry", "running", "paused")
TASK_SOURCES: tuple[str, ...] = ("template", "manual_ui", "cli", "auto_followup")
TEMPLATE_RECURRENCES: tuple[str, ...] = ("daily_at", "weekly_on", "monthly_on")

# Retry delay minutes indexed by attempt count (0-based after first transient failure)
BACKOFF_POLICIES: dict[str, tuple[int, ...]] = {
    "none": (),
    "transient_standard": (30, 120, 240, 360, 360),
    "offpeak_prefer": (45, 180, 360, 360, 360),
}

SCHEDULER_DDL = """
CREATE TABLE IF NOT EXISTS schedule_templates (
    template_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    pipeline_id TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    recurrence TEXT NOT NULL CHECK(recurrence IN ('daily_at','weekly_on','monthly_on')),
    schedule_spec_json TEXT NOT NULL,
    timezone TEXT NOT NULL DEFAULT 'Asia/Shanghai',
    priority INTEGER NOT NULL DEFAULT 50 CHECK(priority BETWEEN 1 AND 100),
    enabled INTEGER NOT NULL DEFAULT 1 CHECK(enabled IN (0, 1)),
    last_materialized_slot TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_tasks (
    task_id TEXT PRIMARY KEY,
    pipeline_id TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    title TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','waiting_retry','running','done','failed','paused','canceled')),
    priority INTEGER NOT NULL DEFAULT 50 CHECK(priority BETWEEN 1 AND 100),
    run_after TEXT NOT NULL,
    dedup_key TEXT,
    source TEXT NOT NULL CHECK(source IN ('template','manual_ui','cli','auto_followup')),
    template_id TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0 CHECK(retry_count >= 0),
    max_retries INTEGER NOT NULL DEFAULT 5 CHECK(max_retries >= 0),
    backoff_policy TEXT NOT NULL DEFAULT 'transient_standard',
    last_error TEXT,
    last_error_kind TEXT,
    last_report_id TEXT,
    lease_owner TEXT,
    heartbeat_at TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_sched_active_dedup
    ON scheduled_tasks(dedup_key)
    WHERE dedup_key IS NOT NULL AND status IN ('pending','waiting_retry','running','paused');

CREATE INDEX IF NOT EXISTS idx_sched_due
    ON scheduled_tasks(status, run_after, priority DESC);

CREATE TABLE IF NOT EXISTS scheduler_runs (
    run_seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    pipeline_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    outcome TEXT NOT NULL CHECK(outcome IN ('done','waiting_retry','failed','canceled')),
    error_kind TEXT,
    error_summary TEXT,
    report_id TEXT,
    duration_sec REAL
);

CREATE INDEX IF NOT EXISTS idx_sched_runs_task
    ON scheduler_runs(task_id, run_seq DESC);
"""


def scheduler_db_path(config: AppConfig) -> Path:
    state_dir = (config.data_dir / "_mcp_state").resolve()
    db_path = state_dir / "scheduler.sqlite"
    if db_path.is_symlink():
        raise PipelineError("scheduler.sqlite must not be a symlink")
    return db_path


def scheduler_lock_path(config: AppConfig) -> Path:
    state_dir = (config.data_dir / "_mcp_state").resolve()
    lock_path = state_dir / "scheduler.lock"
    if lock_path.is_symlink():
        raise PipelineError("scheduler.lock must not be a symlink")
    return lock_path


def connect_scheduler_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    if db_path.is_symlink():
        raise PipelineError("scheduler.sqlite must not be a symlink")
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_scheduler_db(db_path: Path) -> None:
    conn = connect_scheduler_db(db_path)
    try:
        conn.executescript(SCHEDULER_DDL)
        conn.commit()
    finally:
        conn.close()


@contextmanager
def try_acquire_scheduler_lock(config: AppConfig) -> Iterator[bool]:
    """Non-blocking exclusive flock shared by tick, CLI manual runs, and Web Console runs."""
    lock_path = scheduler_lock_path(config)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    if lock_path.is_symlink():
        raise PipelineError("scheduler.lock must not be a symlink")
    with lock_path.open("a+", encoding="utf-8") as fh:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        try:
            yield True
        finally:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
