"""SQLite database initialization and connection management for Logic VCS."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from modules.core_store import AppConfig

from .clock import ClockProtocol, ensure_clock
from .vocab import LogicVcsError, LogicVcsIntegrityError

EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "logic_blobs",
        "logic_commits",
        "commit_context_snapshots",
        "commit_upstream_refs",
        "logic_refs",
        "logic_tags",
    }
)


def default_vcs_db_path(config: AppConfig) -> Path:
    """Default physical path inside 04_owner_notes/ (inherits ADR-011 L1 blind isolation)."""
    return config.owner_notes_dir / "_vcs" / "logic_vcs.sqlite"


def resolve_vcs_db_path(config: AppConfig, db_path: Path | None = None) -> Path:
    return Path(db_path).resolve() if db_path is not None else default_vcs_db_path(config).resolve()


def vcs_lock_path(config: AppConfig, db_path: Path | None = None) -> Path:
    resolved = resolve_vcs_db_path(config, db_path)
    return resolved.parent / f".{resolved.stem}.lock"


def get_vcs_connection(
    config: AppConfig,
    *,
    db_path: Path | None = None,
    read_only: bool = False,
) -> sqlite3.Connection:
    """Open a SQLite connection to logic_vcs.sqlite with foreign keys and busy timeout."""
    resolved = resolve_vcs_db_path(config, db_path)
    if read_only:
        if not resolved.is_file():
            raise LogicVcsError(f"Logic VCS database does not exist: {resolved}")
        uri = f"file:{quote(str(resolved))}?mode=ro"
        conn = sqlite3.connect(uri, uri=True, timeout=30.0)
    else:
        if not resolved.parent.exists():
            raise LogicVcsError(
                f"Logic VCS directory is not initialized (call init_vcs_db first): {resolved.parent}"
            )
        conn = sqlite3.connect(str(resolved), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 30000;")
    return conn


def init_vcs_db(
    config: AppConfig,
    *,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> Path:
    """Idempotently initialize logic_vcs.sqlite from contracts/logic_vcs_tables.sql."""
    clk = ensure_clock(clock)
    resolved = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)

    sql_path = config.contracts_dir / "logic_vcs_tables.sql"
    if not sql_path.is_file():
        raise LogicVcsError(f"Missing Logic VCS DDL contract: {sql_path}")
    ddl = sql_path.read_text(encoding="utf-8")

    resolved.parent.mkdir(parents=True, exist_ok=True)
    conn = get_vcs_connection(config, db_path=resolved, read_only=False)
    try:
        try:
            conn.execute("PRAGMA journal_mode = WAL;")
        except sqlite3.OperationalError:
            # Skip WAL switching on read-only/restricted filesystems
            pass
        conn.executescript(ddl)
        rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
        ).fetchall()
        existing_tables = {str(r["name"]) for r in rows}
    finally:
        conn.close()

    missing = EXPECTED_TABLES - existing_tables
    if missing:
        raise LogicVcsIntegrityError(
            f"Logic VCS DB missing expected tables after init: {', '.join(sorted(missing))}"
        )
    return resolved
