"""L2 Git-like Logic Version Control System (RFC-001).

Stores immutable commits, content-addressed Markdown blobs, frozen Point-in-Time
context snapshots, and cross-layer upstream dependency references under
data/04_owner_notes/_vcs/logic_vcs.sqlite (inherits ADR-011 L1 blind isolation).
"""

from .claims import (
    OPEN_CLAIM_STATUSES,
    TERMINAL_CLAIM_STATUSES,
    apply_claims_ops_in_commit,
    create_claim,
    get_claim,
    list_claims,
    preflight_claims_ops,
    record_claim_impact,
    resolve_claim,
    supersede_claim,
    validate_claims_ops,
)
from .clock import ClockProtocol, FixedClock, LiveClock, ensure_clock, format_utc_iso
from .integrity import verify_chain
from .projection import build_timeline_projection
from .tick import build_bitemporal_horizon_view, run_logic_health_tick
from .queries import (
    diff_commits,
    fetch_upstream_refs_map,
    get_commit_detail,
    get_commit_log,
    get_head_commit,
    list_tags,
    time_travel,
)
from .schema import default_vcs_db_path, get_vcs_connection, init_vcs_db
from .refs import create_tag, revert_to_commit
from .store import (
    compute_blob_hash,
    compute_commit_id,
    normalize_markdown,
    record_commit,
    record_commits_batch,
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
    "OPEN_CLAIM_STATUSES",
    "TERMINAL_CLAIM_STATUSES",
    "apply_claims_ops_in_commit",
    "build_bitemporal_horizon_view",
    "build_timeline_projection",
    "compute_blob_hash",
    "compute_commit_id",
    "create_claim",
    "create_tag",
    "default_vcs_db_path",
    "diff_commits",
    "ensure_clock",
    "fetch_upstream_refs_map",
    "format_utc_iso",
    "get_claim",
    "get_commit_detail",
    "get_commit_log",
    "get_head_commit",
    "get_vcs_connection",
    "init_vcs_db",
    "list_claims",
    "list_tags",
    "load_vocab",
    "normalize_markdown",
    "normalize_scope_target",
    "preflight_claims_ops",
    "record_claim_impact",
    "record_commit",
    "record_commits_batch",
    "resolve_claim",
    "revert_to_commit",
    "run_logic_health_tick",
    "supersede_claim",
    "time_travel",
    "validate_claims_ops",
    "validate_iso_date",
    "verify_chain",
]
