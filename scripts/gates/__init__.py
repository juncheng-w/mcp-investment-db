"""Modular V2.0 engineering governance gate package (scripts/gates)."""

from .bloat import DEFAULT_MAX_GROWTH, DEFAULT_MAX_LINES, check_file_bloat
from .contracts import check_contract_sync
from .docs import (
    BOARD_MAX_BYTES,
    DECISIONS_MAX_BYTES,
    INTENT_MAX_BYTES,
    REQUIRED_GOVERNANCE_FILES,
    check_governance_docs,
)
from .isolation import check_architecture_isolation
from .l2_isolation import check_l2_dual_track_isolation
from .locked import (
    LOCKED_PREFIXES,
    _validate_rfc_approval,
    check_locked_zones,
    parse_architecture_locked_modules,
)
from .tests_runner import run_unit_tests
from .types import CheckResult

__all__ = [
    "BOARD_MAX_BYTES",
    "CheckResult",
    "DECISIONS_MAX_BYTES",
    "DEFAULT_MAX_GROWTH",
    "DEFAULT_MAX_LINES",
    "INTENT_MAX_BYTES",
    "LOCKED_PREFIXES",
    "REQUIRED_GOVERNANCE_FILES",
    "_validate_rfc_approval",
    "check_architecture_isolation",
    "check_contract_sync",
    "check_file_bloat",
    "check_governance_docs",
    "check_l2_dual_track_isolation",
    "check_locked_zones",
    "parse_architecture_locked_modules",
    "run_unit_tests",
]
