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


def _extract_impact_ids(raw_op: dict[str, Any], idx: int) -> list[str] | None:
    if raw_op.get("impact_ids") is None:
        return None
    if not isinstance(raw_op["impact_ids"], list):
        raise LogicVcsError(f"claims_ops[{idx}].impact_ids must be a list")
    return [str(x).strip() for x in raw_op["impact_ids"] if str(x).strip()]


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
    seen_target_claims: set[str] = set()
    for idx, raw_op in enumerate(claims_ops):
        if not isinstance(raw_op, dict):
            raise LogicVcsError(f"claims_ops[{idx}] must be an object")
        op_name = str(raw_op.get("op") or "").strip().lower()
        if op_name not in ("create", "supersede", "resolve"):
            raise LogicVcsError(
                f"claims_ops[{idx}].op must be 'create', 'supersede', or 'resolve', got {op_name!r}"
            )
        impact_ids = _extract_impact_ids(raw_op, idx)
        if op_name == "resolve":
            cid = str(raw_op.get("claim_id") or "").strip()
            if not cid:
                raise LogicVcsError(f"claims_ops[{idx}] op='resolve' requires claim_id")
            if cid in seen_target_claims:
                raise LogicVcsError(f"Duplicate/conflicting claims_ops targeting claim_id={cid!r}")
            seen_target_claims.add(cid)
            status = validate_vocab_value(
                "claim_status", raw_op.get("status"), required=True, vocab=loaded
            )
            if status not in RESOLVE_TARGET_STATUSES:
                raise LogicVcsError(
                    f"claims_ops[{idx}].status for resolve must be one of "
                    f"{sorted(RESOLVE_TARGET_STATUSES)}, got {status!r}"
                )
            spec_res: dict[str, Any] = {
                "op": "resolve",
                "claim_id": cid,
                "status": status,
                "resolution_note": _opt_str(raw_op.get("resolution_note")),
            }
            if impact_ids is not None:
                spec_res["impact_ids"] = impact_ids
            validated.append(spec_res)
            continue

        short_label = validate_short_label(raw_op.get("short_label"))
        claim_text = str(raw_op.get("claim_text") or "").strip()
        if not claim_text:
            raise LogicVcsError(f"claims_ops[{idx}].claim_text is required")
        claim_type = validate_vocab_value(
            "claim_type", raw_op.get("claim_type"), required=True, vocab=loaded
        )
        horizon_start = validate_iso_date(raw_op.get("horizon_start_date"), "horizon_start_date")
        horizon_end = validate_iso_date(raw_op.get("horizon_end_date"), "horizon_end_date")
        review_date = validate_iso_date(raw_op.get("review_date"), "review_date")
        raw_prec = validate_vocab_value(
            "horizon_precision", raw_op.get("horizon_precision"), required=False, vocab=loaded
        )
        if horizon_end is None:
            horizon_precision = raw_prec or "open_ended"
            if review_date is None:
                raise LogicVcsError(
                    f"claims_ops[{idx}] with open-ended horizon_end_date=None must specify review_date"
                )
        else:
            horizon_precision = raw_prec or "day"
            if horizon_precision == "open_ended":
                raise LogicVcsError(
                    f"claims_ops[{idx}] cannot set horizon_precision='open_ended' with horizon_end_date={horizon_end}"
                )
        if horizon_start and horizon_end and horizon_end < horizon_start:
            raise LogicVcsError(
                f"claims_ops[{idx}].horizon_end_date ({horizon_end}) < horizon_start_date ({horizon_start})"
            )
        raw_ms = raw_op.get("milestones")
        if raw_ms is None and raw_op.get("milestones_json") is not None:
            raw_ms_json = raw_op.get("milestones_json")
            if not isinstance(raw_ms_json, str):
                raise LogicVcsError(f"claims_ops[{idx}].milestones_json must be a JSON string")
            try:
                raw_ms = json.loads(raw_ms_json)
            except json.JSONDecodeError as exc:
                raise LogicVcsError(f"claims_ops[{idx}].milestones_json is invalid JSON") from exc
        spec: dict[str, Any] = {
            "op": op_name,
            "short_label": short_label,
            "claim_text": claim_text,
            "claim_type": claim_type,
            "horizon_start_date": horizon_start,
            "horizon_end_date": horizon_end,
            "horizon_precision": horizon_precision,
            "review_date": review_date,
            "milestones_json": validate_milestones(raw_ms),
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
            if old_id in seen_target_claims:
                raise LogicVcsError(f"Duplicate/conflicting claims_ops targeting claim_id={old_id!r}")
            seen_target_claims.add(old_id)
            spec["supersedes_claim_id"] = old_id
            spec["resolution_note"] = _opt_str(raw_op.get("resolution_note"))
        elif raw_op.get("claim_group_id"):
            spec["claim_group_id"] = str(raw_op["claim_group_id"]).strip()
        if impact_ids is not None:
            spec["impact_ids"] = impact_ids
        validated.append(spec)
    return validated


def validate_impact_link_tx(
    conn: sqlite3.Connection, impact_ids: list[str], *, expected_claim_id: str | None
) -> None:
    seen: set[str] = set()
    for iid in impact_ids:
        if iid in seen:
            raise LogicVcsError(f"Duplicate impact_id in claims_ops: {iid}")
        seen.add(iid)
        ir = conn.execute(
            "SELECT impact_id, claim_id, resulting_commit_id FROM claim_event_impacts WHERE impact_id = ?",
            (iid,),
        ).fetchone()
        if ir is None:
            raise LogicVcsError(f"Event impact not found: {iid}")
        if ir["resulting_commit_id"] is not None:
            raise LogicVcsError(
                f"Event impact {iid} is already linked to commit {ir['resulting_commit_id']}"
            )
        if expected_claim_id is not None and str(ir["claim_id"]) != expected_claim_id:
            raise LogicVcsError(
                f"Event impact {iid} belongs to claim {ir['claim_id']}, not {expected_claim_id}"
            )


def preflight_claims_ops_tx(
    conn: sqlite3.Connection | None,
    *,
    validated: list[dict[str, Any]],
    norm_scope: str,
    norm_target: str,
    norm_branch: str,
    as_of: str,
) -> None:
    has_tables = conn is not None and claims_tables_exist(conn)
    for spec in validated:
        op = spec["op"]
        if op in ("create", "supersede"):
            h_start = spec.get("horizon_start_date") or as_of
            h_end = spec.get("horizon_end_date")
            if h_end and h_end < h_start:
                raise LogicVcsError(
                    f"horizon_end_date ({h_end}) < effective horizon_start_date ({h_start})"
                )
        ref_id = (
            spec.get("supersedes_claim_id")
            if op == "supersede"
            else (spec.get("claim_id") if op == "resolve" else None)
        )
        if ref_id:
            if not has_tables or conn is None:
                raise LogicVcsError(f"Referenced claim not found: {ref_id}")
            row = conn.execute(
                "SELECT scope, target_id, branch, status FROM logic_claims WHERE claim_id = ?",
                (ref_id,),
            ).fetchone()
            if row is None:
                raise LogicVcsError(f"Referenced claim not found: {ref_id}")
            if (str(row["scope"]), str(row["target_id"]), str(row["branch"])) != (
                norm_scope,
                norm_target,
                norm_branch,
            ):
                raise LogicVcsError(
                    f"Claim {ref_id} belongs to {row['scope']}:{row['target_id']}@{row['branch']}, "
                    f"not {norm_scope}:{norm_target}@{norm_branch}"
                )
            if str(row["status"]) in TERMINAL_CLAIM_STATUSES:
                raise LogicVcsError(f"Claim {ref_id} is already in terminal status {row['status']!r}")
        if spec.get("impact_ids"):
            if not has_tables or conn is None:
                raise LogicVcsError(f"Event impact not found: {spec['impact_ids'][0]}")
            validate_impact_link_tx(conn, spec["impact_ids"], expected_claim_id=ref_id)
