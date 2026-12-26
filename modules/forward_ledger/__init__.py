"""Shared L2 production forward-prediction ledger (RFC-014, zero LLM, zero new DB tables).

Stores immutable read-only baseline snapshots inside 04_owner_notes/_vcs/forward_snapshots/
(inheriting ADR-011 L1 blind isolation) and links falsifiable predictions to existing
`logic_claims` via valid `milestones` entries (`fwd:<snapshot_id>@<sha8>`).
"""

from .models import (
    FORBIDDEN_ADVICE_RE,
    FORWARD_CLAIM_TYPES,
    FORWARD_MILESTONE_PREFIX,
    SNAPSHOT_SCHEMA_VERSION,
    ForwardLedgerError,
    SnapshotIntegrityError,
)
from .propose import validate_and_build_claim_op, validate_forward_claim_draft
from .report import build_forward_ledger_report, render_forward_ledger_markdown
from .snapshot import (
    create_prod_snapshot,
    format_snapshot_milestone,
    load_snapshot,
    parse_forward_milestone,
    resolve_snapshots_dir,
    verify_snapshot,
)
from .sources import SNAPSHOT_SOURCES, ProdStateSnapshotSource, SnapshotSource

__all__ = [
    "FORBIDDEN_ADVICE_RE",
    "FORWARD_CLAIM_TYPES",
    "FORWARD_MILESTONE_PREFIX",
    "SNAPSHOT_SCHEMA_VERSION",
    "SNAPSHOT_SOURCES",
    "ForwardLedgerError",
    "ProdStateSnapshotSource",
    "SnapshotIntegrityError",
    "SnapshotSource",
    "build_forward_ledger_report",
    "create_prod_snapshot",
    "format_snapshot_milestone",
    "load_snapshot",
    "parse_forward_milestone",
    "render_forward_ledger_markdown",
    "resolve_snapshots_dir",
    "validate_and_build_claim_op",
    "validate_forward_claim_draft",
    "verify_snapshot",
]
