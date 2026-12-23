"""L2 low-cost logic distiller with deterministic PoT dry-run gating."""

from .context import build_metrics_menu, extract_key_numbers, find_missing_numbers, format_metrics_menu_text
from .drift_review import align_drifted_entities, align_from_drift_report, check_drifted_edges
from .event_bridge import apply_event_bridge_report, scan_event_bridge_candidates
from .gate import validate_and_dry_eval
from .prompt import build_distill_prompts, build_repair_prompts
from .runner import (
    apply_distilled_batch,
    distill_document,
    distill_owner_notes_batch,
    resolve_privacy_scope,
)

__all__ = [
    "align_drifted_entities",
    "align_from_drift_report",
    "apply_distilled_batch",
    "apply_event_bridge_report",
    "build_distill_prompts",
    "build_metrics_menu",
    "build_repair_prompts",
    "check_drifted_edges",
    "distill_document",
    "distill_owner_notes_batch",
    "extract_key_numbers",
    "find_missing_numbers",
    "format_metrics_menu_text",
    "resolve_privacy_scope",
    "scan_event_bridge_candidates",
    "validate_and_dry_eval",
]
