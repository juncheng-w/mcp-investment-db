"""Validation helpers and status constants for RFC-002 logic_claims & claim_event_impacts."""

from __future__ import annotations

import json
import math
import sqlite3
from typing import Any

from modules.core_store import AppConfig

from .schema import CLAIMS_TABLES
from .vocab import LogicVcsError, load_vocab, validate_iso_date, validate_vocab_value

SHORT_LABEL_MAX_CHARS = 40
OPEN_CLAIM_STATUSES: frozenset[str] = frozenset({"open", "under_review"})
TERMINAL_CLAIM_STATUSES: frozenset[str] = frozenset(
    {"confirmed", "partially_confirmed", "falsified", "expired_unresolved", "superseded"}
)
RESOLVE_TARGET_STATUSES: frozenset[str] = frozenset(
    {"confirmed", "partially_confirmed", "falsified", "expired_unresolved"}
)


def validate_short_label(raw: Any) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise LogicVcsError("short_label is required and must be a non-empty string")
    clean = raw.strip()
    if len(clean) > SHORT_LABEL_MAX_CHARS:
        raise LogicVcsError(
            f"short_label exceeds {SHORT_LABEL_MAX_CHARS} chars (got {len(clean)})"
        )
    return clean


def validate_prob(raw: Any) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise LogicVcsError("prob_estimate must be a float in [0.01, 0.99], not bool")
    try:
        val = float(raw)
    except (TypeError, ValueError) as exc:
        raise LogicVcsError(f"Invalid prob_estimate: {raw!r}") from exc
    if not math.isfinite(val) or val < 0.01 or val > 0.99:
        raise LogicVcsError(f"prob_estimate must be within [0.01, 0.99], got {val}")
    return round(val, 4)


def validate_milestones(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise LogicVcsError("milestones must be a list of {'date', 'label'} objects")
    cleaned: list[dict[str, str]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise LogicVcsError("Each milestone must be an object with 'date' and 'label'")
        m_date = validate_iso_date(item.get("date"), "milestone.date")
        if m_date is None:
            raise LogicVcsError("Each milestone requires a valid YYYY-MM-DD 'date'")
        m_label = str(item.get("label") or "").strip()
        if not m_label:
            raise LogicVcsError("Each milestone requires a non-empty 'label'")
        cleaned.append({"date": m_date, "label": m_label[:80]})
    return json.dumps(cleaned, ensure_ascii=False, sort_keys=True) if cleaned else None


def claims_tables_exist(conn: sqlite3.Connection) -> bool:
    rows = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('logic_claims', 'claim_event_impacts')"
    ).fetchall()
    return {str(r[0]) for r in rows} == CLAIMS_TABLES


def row_to_claim(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    raw_ms = out.pop("milestones_json", None)
    out["milestones"] = json.loads(raw_ms) if raw_ms else []
    return out


def _opt_str(raw: Any) -> str | None:
    if raw is None:
        return None
    clean = str(raw).strip()
    return clean or None


def validate_claims_ops(
    config: AppConfig,
    claims_ops: Any,
    *,
    vocab: dict[str, tuple[str, ...]] | None = None,
) -> list[dict[str, Any]]:
    """Validate optional proposal-time claims_ops before persisting any owner_notes proposal."""
    if claims_ops is None:
        return []
    if not isinstance(claims_ops, list):
        raise LogicVcsError("claims_ops must be a list of claim operation objects")
    loaded = vocab if vocab is not None else load_vocab(config)
    validated: list[dict[str, Any]] = []
    for idx, raw_op in enumerate(claims_ops):
        if not isinstance(raw_op, dict):
            raise LogicVcsError(f"claims_ops[{idx}] must be an object")
        op_name = str(raw_op.get("op") or "").strip().lower()
        if op_name not in ("create", "supersede", "resolve"):
            raise LogicVcsError(
                f"claims_ops[{idx}].op must be 'create', 'supersede', or 'resolve', got {op_name!r}"
            )
        if op_name == "resolve":
            cid = str(raw_op.get("claim_id") or "").strip()
            if not cid:
                raise LogicVcsError(f"claims_ops[{idx}] op='resolve' requires claim_id")
            status = validate_vocab_value(
                "claim_status", raw_op.get("status"), required=True, vocab=loaded
            )
            if status not in RESOLVE_TARGET_STATUSES:
                raise LogicVcsError(
                    f"claims_ops[{idx}].status for resolve must be one of "
                    f"{sorted(RESOLVE_TARGET_STATUSES)}, got {status!r}"
                )
            validated.append(
                {
                    "op": "resolve",
                    "claim_id": cid,
                    "status": status,
                    "resolution_note": _opt_str(raw_op.get("resolution_note")),
                }
            )
            continue

        short_label = validate_short_label(raw_op.get("short_label"))
        claim_text = str(raw_op.get("claim_text") or "").strip()
        if not claim_text:
            raise LogicVcsError(f"claims_ops[{idx}].claim_text is required")
        claim_type = validate_vocab_value(
            "claim_type", raw_op.get("claim_type"), required=True, vocab=loaded
        )
        horizon_precision = (
            validate_vocab_value(
                "horizon_precision", raw_op.get("horizon_precision"), required=False, vocab=loaded
            )
            or "day"
        )
        horizon_start = validate_iso_date(raw_op.get("horizon_start_date"), "horizon_start_date")
        horizon_end = validate_iso_date(raw_op.get("horizon_end_date"), "horizon_end_date")
        review_date = validate_iso_date(raw_op.get("review_date"), "review_date")
        if horizon_start and horizon_end and horizon_end < horizon_start:
            raise LogicVcsError(
                f"claims_ops[{idx}].horizon_end_date ({horizon_end}) < horizon_start_date ({horizon_start})"
            )
        if horizon_end is None and review_date is None:
            raise LogicVcsError(
                f"claims_ops[{idx}] with open-ended horizon_end_date=None must specify review_date"
            )
        spec: dict[str, Any] = {
            "op": op_name,
            "short_label": short_label,
            "claim_text": claim_text,
            "claim_type": claim_type,
            "horizon_start_date": horizon_start,
            "horizon_end_date": horizon_end,
            "horizon_precision": horizon_precision,
            "review_date": review_date,
            "milestones_json": validate_milestones(raw_op.get("milestones")),
            "prob_estimate": validate_prob(raw_op.get("prob_estimate")),
            "uncertainty_band": validate_vocab_value(
                "uncertainty_band", raw_op.get("uncertainty_band"), required=False, vocab=loaded
            ),
            "observable_metric": _opt_str(raw_op.get("observable_metric")),
            "falsification_rule": _opt_str(raw_op.get("falsification_rule")),
        }
        if op_name == "supersede":
            old_id = str(raw_op.get("supersedes_claim_id") or "").strip()
            if not old_id:
                raise LogicVcsError(f"claims_ops[{idx}] op='supersede' requires supersedes_claim_id")
            spec["supersedes_claim_id"] = old_id
            spec["resolution_note"] = _opt_str(raw_op.get("resolution_note"))
        elif raw_op.get("claim_group_id"):
            spec["claim_group_id"] = str(raw_op["claim_group_id"]).strip()
        if raw_op.get("impact_ids") is not None:
            if not isinstance(raw_op["impact_ids"], list):
                raise LogicVcsError(f"claims_ops[{idx}].impact_ids must be a list")
            spec["impact_ids"] = [str(x).strip() for x in raw_op["impact_ids"] if str(x).strip()]
        validated.append(spec)
    return validated
