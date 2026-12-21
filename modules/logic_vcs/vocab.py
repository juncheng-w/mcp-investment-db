"""SSOT vocabulary loader and scope/date validators for modules/logic_vcs."""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

from modules.briefing_engine import normalize_theme_id
from modules.core_store import AppConfig, validate_ticker

DEFAULT_BRANCH = "main"
MACRO_TARGET_ID = "MARKET"
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

_VOCAB_FIELD_TO_KEY: dict[str, str] = {
    "scope": "scopes",
    "action_type": "action_types",
    "driver_category": "driver_categories",
    "stance": "stances",
    "confidence": "confidence_levels",
    "holding_horizon": "holding_horizons",
    "source_channel": "source_channels",
    "claim_type": "claim_types",
    "uncertainty_band": "uncertainty_bands",
    "claim_status": "claim_statuses",
    "horizon_precision": "horizon_precisions",
    "impact_direction": "impact_directions",
    "impact_weight": "impact_weights",
    "event_source": "event_sources",
}


class LogicVcsError(ValueError):
    """Validation, state, or usage error in logic_vcs."""


class LogicVcsIntegrityError(RuntimeError):
    """Hash-chain, blob, or SQLite integrity error in logic_vcs."""


def default_contracts_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "contracts"


def load_vocab(
    config: AppConfig | None = None, *, contracts_dir: Path | None = None
) -> dict[str, tuple[str, ...]]:
    """Load controlled vocabularies solely from contracts/logic_vcs_vocab.json."""
    c_dir = contracts_dir or (config.contracts_dir if config is not None else default_contracts_dir())
    vocab_path = c_dir / "logic_vcs_vocab.json"
    if not vocab_path.is_file():
        raise LogicVcsError(f"Missing SSOT vocabulary contract: {vocab_path}")
    try:
        raw = json.loads(vocab_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise LogicVcsError(f"Failed to parse {vocab_path}: {exc}") from exc
    if not isinstance(raw, dict):
        raise LogicVcsError(f"Invalid vocabulary contract object in {vocab_path}")

    vocab: dict[str, tuple[str, ...]] = {}
    for key in _VOCAB_FIELD_TO_KEY.values():
        items = raw.get(key)
        if not isinstance(items, list) or not items or not all(isinstance(x, str) and x for x in items):
            raise LogicVcsError(f"Invalid or missing vocabulary list '{key}' in {vocab_path}")
        vocab[key] = tuple(items)
    return vocab


def validate_vocab_value(
    field_name: str,
    value: str | None,
    *,
    required: bool,
    vocab: dict[str, tuple[str, ...]],
) -> str | None:
    """Validate a single controlled-vocabulary field against contracts/logic_vcs_vocab.json."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise LogicVcsError(f"Field '{field_name}' is required")
        return None
    if not isinstance(value, str):
        raise LogicVcsError(f"Field '{field_name}' must be a string, got {type(value).__name__}")
    norm = value.strip()
    vocab_key = _VOCAB_FIELD_TO_KEY.get(field_name)
    if vocab_key is None:
        raise LogicVcsError(f"Unknown vocabulary field: {field_name!r}")
    allowed = vocab[vocab_key]
    if norm not in allowed:
        raise LogicVcsError(
            f"Invalid {field_name}: {value!r} (allowed: {', '.join(allowed)})"
        )
    return norm


def validate_iso_date(value: str | None, field_name: str = "date") -> str | None:
    """Validate a strict YYYY-MM-DD calendar date."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise LogicVcsError(f"Field '{field_name}' must be YYYY-MM-DD string")
    norm = value.strip()
    if not _ISO_DATE_RE.fullmatch(norm):
        raise LogicVcsError(f"Invalid {field_name}: {value!r} (expected YYYY-MM-DD)")
    try:
        date.fromisoformat(norm)
    except ValueError as exc:
        raise LogicVcsError(f"Invalid calendar date for {field_name}: {value!r}") from exc
    return norm


def normalize_scope_target(
    scope: str,
    target_id: str | None = None,
    *,
    vocab: dict[str, tuple[str, ...]] | None = None,
) -> tuple[str, str]:
    """Normalize (scope, target_id) into canonical VCS coordinates.

    Note: owner_notes.py returns target_id='MACRO:MARKET' for macro; normalize to 'MARKET' here
    for RFC-001 storage consistency without breaking existing owner_notes responses.
    """
    loaded = vocab if vocab is not None else load_vocab()
    norm_scope = str(scope or "").strip().lower()
    validate_vocab_value("scope", norm_scope, required=True, vocab=loaded)

    if norm_scope == "macro":
        raw_t = str(target_id or "").strip().upper()
        if raw_t in ("", "MARKET", "MACRO:MARKET"):
            return "macro", MACRO_TARGET_ID
        raise LogicVcsError(f"Invalid target_id for scope='macro': {target_id!r} (expected 'MARKET')")

    if norm_scope == "theme":
        if not target_id or not str(target_id).strip():
            raise LogicVcsError("scope='theme' requires a theme target_id (e.g. 'Theme:Example')")
        try:
            canonical_tid, _ = normalize_theme_id(str(target_id))
        except ValueError as exc:
            raise LogicVcsError(str(exc)) from exc
        return "theme", canonical_tid

    # ticker
    if not target_id or not str(target_id).strip():
        raise LogicVcsError("scope='ticker' requires a ticker target_id")
    try:
        norm_ticker = validate_ticker(str(target_id))
    except ValueError as exc:
        raise LogicVcsError(str(exc)) from exc
    return "ticker", norm_ticker


def validate_branch(branch: str | None) -> str:
    norm = (branch or DEFAULT_BRANCH).strip()
    if not norm or not re.fullmatch(r"[A-Za-z0-9._/\-]+", norm) or ".." in norm:
        raise LogicVcsError(f"Invalid branch name: {branch!r}")
    return norm
