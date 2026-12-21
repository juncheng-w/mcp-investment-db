"""L2 Git-like Logic Version Control System (RFC-001).

Stores immutable commits, content-addressed Markdown blobs, frozen Point-in-Time
context snapshots, and cross-layer upstream dependency references under
data/04_owner_notes/_vcs/logic_vcs.sqlite (inherits ADR-011 L1 blind isolation).
"""

from .clock import ClockProtocol, FixedClock, LiveClock, ensure_clock, format_utc_iso
from .queries import (
    build_timeline_projection,
    diff_commits,
    get_commit_detail,
    get_commit_log,
    get_head_commit,
    list_tags,
    time_travel,
)
from .schema import default_vcs_db_path, get_vcs_connection, init_vcs_db
from .store import (
    compute_blob_hash,
    compute_commit_id,
    create_tag,
    normalize_markdown,
    record_commit,
    revert_to_commit,
    verify_chain,
)
from .vocab import (
    DEFAULT_BRANCH,
    MACRO_TARGET_ID,
    LogicVcsError,
    LogicVcsIntegrityError,
    load_vocab,
    normalize_scope_target,
    validate_iso_date,
)

__all__ = [
    "ClockProtocol",
    "DEFAULT_BRANCH",
    "FixedClock",
    "LiveClock",
    "LogicVcsError",
    "LogicVcsIntegrityError",
    "MACRO_TARGET_ID",
    "build_timeline_projection",
    "compute_blob_hash",
    "compute_commit_id",
    "create_tag",
    "default_vcs_db_path",
    "diff_commits",
    "ensure_clock",
    "format_utc_iso",
    "get_commit_detail",
    "get_commit_log",
    "get_head_commit",
    "get_vcs_connection",
    "init_vcs_db",
    "list_tags",
    "load_vocab",
    "normalize_markdown",
    "normalize_scope_target",
    "record_commit",
    "revert_to_commit",
    "time_travel",
    "validate_iso_date",
    "verify_chain",
]
