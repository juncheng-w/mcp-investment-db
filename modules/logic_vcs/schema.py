"""SQLite database initialization and connection management for Logic VCS."""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.core_store.manifest import file_lock

from .clock import ClockProtocol, ensure_clock
from .vocab import LogicVcsError, LogicVcsIntegrityError

_LOGGER = logging.getLogger("logic_vcs")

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

CLAIMS_TABLES: frozenset[str] = frozenset(
    {
        "logic_claims",
        "claim_event_impacts",
    }
)

RULES_TABLES: frozenset[str] = frozenset({"claim_rules"})

ALL_VCS_TABLES: frozenset[str] = EXPECTED_TABLES | CLAIMS_TABLES | RULES_TABLES

EXPECTED_TRIGGERS: frozenset[str] = frozenset(
    {
        "trg_logic_blobs_no_update",
        "trg_logic_blobs_no_delete",
        "trg_logic_commits_no_update",
        "trg_logic_commits_no_delete",
        "trg_commit_context_snapshots_no_update",
        "trg_commit_context_snapshots_no_delete",
        "trg_commit_upstream_refs_no_update",
        "trg_commit_upstream_refs_no_delete",
    }
)

CLAIMS_TRIGGERS: frozenset[str] = frozenset(
    {
        "trg_logic_claims_no_delete",
        "trg_logic_claims_terminal_immutable",
        "trg_logic_claims_core_immutable",
        "trg_claim_event_impacts_no_delete",
        "trg_claim_event_impacts_no_update",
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
    _lock_held: bool = False,
) -> Path:
    """Idempotently initialize logic_vcs.sqlite from contracts/logic_vcs_tables.sql."""
    clk = ensure_clock(clock)
    resolved = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)

    sql_path = config.contracts_dir / "logic_vcs_tables.sql"
    if not sql_path.is_file():
        raise LogicVcsError(f"Missing Logic VCS DDL contract: {sql_path}")
    ddl = sql_path.read_text(encoding="utf-8")
    claims_sql_path = config.contracts_dir / "logic_claims_tables.sql"
    claims_ddl = claims_sql_path.read_text(encoding="utf-8") if claims_sql_path.is_file() else ""

    def _run_init() -> None:
        from .rules import CLAIM_RULES_DDL

        resolved.parent.mkdir(parents=True, exist_ok=True)
        conn = get_vcs_connection(config, db_path=resolved, read_only=False)
        try:
            try:
                conn.execute("PRAGMA journal_mode = WAL;")
            except sqlite3.OperationalError as exc:
                _LOGGER.warning("Skipping WAL mode on %s: %s", resolved, exc)
            conn.executescript(ddl)
            if claims_ddl:
                conn.executescript(claims_ddl)
                conn.executescript(CLAIM_RULES_DDL)
            rows = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
            existing_tables = {str(r["name"]) for r in rows}
        finally:
            conn.close()

        expected = ALL_VCS_TABLES if claims_ddl else EXPECTED_TABLES
        missing = expected - existing_tables
        if missing:
            raise LogicVcsIntegrityError(
                f"Logic VCS DB missing expected tables after init: {', '.join(sorted(missing))}"
            )

    if _lock_held:
        _run_init()
    else:
        with file_lock(vcs_lock_path(config, resolved)):
            _run_init()
    return resolved
