"""modules/live_cards: L2 declarative Live Cards engine, AST evaluator & market pulse (RFC-015).

Zero arbitrary code execution (AST whitelist only).
Zero bare wall-clock calls (all timestamps injected via ResearchClock).
VIRTUAL clock mode strictly forbids production writes under 04_owner_notes/_live_cards/.
"""

from .evaluator import evaluate_all_active_cards, evaluate_card, render_card_brief_markdown
from .expr_eval import ExprValidationError, evaluate_expression, validate_expression
from .market_pulse import build_market_pulse, resolve_metric_ref
from .models import (
    CARD_KINDS,
    CARD_SCHEMA_VERSION,
    CARD_STATUSES,
    DOMINO_STATUSES,
    SIGNAL_TONES,
    TRIGGER_MODES,
    WIDGET_TYPES,
    LiveCardError,
    LiveCardNotFoundError,
    get_live_card_schema_doc,
    validate_card_spec,
)
from .store import (
    archive_card,
    cards_root_dir,
    commit_proposal,
    discard_proposal,
    get_card,
    get_proposal,
    list_card_history,
    list_cards,
    list_proposals,
    load_runtime_state,
    propose_card,
    rollback_card,
    save_card_direct,
    save_runtime_state,
)

__all__ = [
    "CARD_KINDS",
    "CARD_SCHEMA_VERSION",
    "CARD_STATUSES",
    "DOMINO_STATUSES",
    "ExprValidationError",
    "LiveCardError",
    "LiveCardNotFoundError",
    "SIGNAL_TONES",
    "TRIGGER_MODES",
    "WIDGET_TYPES",
    "archive_card",
    "build_market_pulse",
    "cards_root_dir",
    "commit_proposal",
    "discard_proposal",
    "evaluate_all_active_cards",
    "evaluate_card",
    "evaluate_expression",
    "get_card",
    "get_live_card_schema_doc",
    "get_proposal",
    "list_card_history",
    "list_cards",
    "list_proposals",
    "load_runtime_state",
    "propose_card",
    "render_card_brief_markdown",
    "resolve_metric_ref",
    "rollback_card",
    "save_card_direct",
    "save_runtime_state",
    "validate_card_spec",
    "validate_expression",
]
