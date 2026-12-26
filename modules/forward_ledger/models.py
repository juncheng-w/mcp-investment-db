"""Constants, errors, and advice-blocking guardrail for modules/forward_ledger (L2)."""

from __future__ import annotations

import re

SNAPSHOT_SCHEMA_VERSION = "1.0.0"
FORWARD_MILESTONE_PREFIX = "fwd:"
FORWARD_MILESTONE_MAX_CHARS = 80

# Must stay a subset of contracts/logic_vcs_vocab.json claim_types.
FORWARD_CLAIM_TYPES: tuple[str, ...] = (
    "industry_cycle",
    "fundamental_metric",
    "catalyst_event",
    "macro_regime",
    "kill_condition",
)

# Blocks EN/ZH buy/sell/position/target-price investment advice language (aligned with synthesizer.py).
FORBIDDEN_ADVICE_RE = re.compile(
    r"(?:\b(?:strong\s+buy|strong\s+sell|buy\s+now|sell\s+now|buy\s+rating|sell\s+rating|"
    r"buy\s+(?:the\s+)?(?:stock|shares)|sell\s+(?:the\s+)?(?:stock|shares)|"
    r"target\s+price|price\s+target|price\s+objective|fair\s+value|overweight|underweight|"
    r"outperform|underperform|accumulate|add\s+position|trim\s+position|position\s+size|"
    r"go\s+long|go\s+short|short\s+sell|recommend\s+buying|recommend\s+selling|all[- ]in|load\s+up)\b|"
    r"买入|卖出|目标价|加仓|减仓|仓位|强烈推荐|抄底|做空)",
    re.IGNORECASE,
)


class ForwardLedgerError(ValueError):
    """Validation, target-discovery, or contract error in forward_ledger."""


class SnapshotIntegrityError(ForwardLedgerError):
    """Raised when an immutable forward snapshot is missing or fails SHA-256 verification."""
