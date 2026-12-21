"""RFC-002 Future Uncertainty Lifecycle: logic_claims & claim_event_impacts (L2, zero LLM)."""

from __future__ import annotations

import hashlib
import sqlite3
import uuid
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import file_lock

from .claims_validation import (
    OPEN_CLAIM_STATUSES,
    RESOLVE_TARGET_STATUSES,
    SHORT_LABEL_MAX_CHARS,
    TERMINAL_CLAIM_STATUSES,
    claims_tables_exist as _claims_tables_exist,
    preflight_claims_ops_tx as _preflight_claims_ops_tx,
    row_to_claim as _row_to_claim,
    validate_claims_ops,
    validate_impact_link_tx as _validate_impact_link_tx,
)
from .clock import ClockProtocol, ensure_clock, format_utc_iso, parse_iso_utc
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path, vcs_lock_path
from .vocab import (
    DEFAULT_BRANCH,
    LogicVcsError,
    load_vocab,
    normalize_scope_target,
    validate_branch,
    validate_vocab_value,
)


def _insert_claim_tx(
    conn: sqlite3.Connection,
    *,
    scope: str,
    target_id: str,
    branch: str,
    created_commit_id: str,
    spec: dict[str, Any],
    clk: ClockProtocol,
    claim_group_id: str | None = None,
    supersedes_claim_id: str | None = None,
) -> dict[str, Any]:
    as_of = clk.as_of_date()
    recorded_at = format_utc_iso(clk.wall_now_utc())
    cid = f"clm_{uuid.uuid4().hex[:16]}"
    gid = (claim_group_id or spec.get("claim_group_id") or f"grp_{uuid.uuid4().hex[:12]}").strip()
    h_start = spec.get("horizon_start_date") or as_of
    h_end = spec.get("horizon_end_date")
    if h_end and h_end < h_start:
        raise LogicVcsError(f"horizon_end_date ({h_end}) < horizon_start_date ({h_start})")
    conn.execute(
        """
        INSERT INTO logic_claims (
            claim_id, claim_group_id, supersedes_claim_id, created_commit_id,
            scope, target_id, branch, short_label, claim_text, claim_type,
            as_of_date, horizon_start_date, horizon_end_date, horizon_precision,
            review_date, milestones_json, prob_estimate, uncertainty_band,
            observable_metric, falsification_rule, status,
            resolved_at, resolved_by_commit_id, resolution_note, recorded_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', NULL, NULL, NULL, ?)
        """,
        (
            cid, gid, supersedes_claim_id, created_commit_id,
            scope, target_id, branch, spec["short_label"], spec["claim_text"], spec["claim_type"],
            as_of, h_start, h_end, spec.get("horizon_precision") or "day",
            spec.get("review_date"), spec.get("milestones_json"), spec.get("prob_estimate"),
            spec.get("uncertainty_band"), spec.get("observable_metric"), spec.get("falsification_rule"),
            recorded_at,
        ),
    )
    row = conn.execute("SELECT * FROM logic_claims WHERE claim_id = ?", (cid,)).fetchone()
    return _row_to_claim(row)


def _link_impacts_tx(
    conn: sqlite3.Connection, impact_ids: list[str], commit_id: str, *, expected_claim_id: str | None
) -> int:
    _validate_impact_link_tx(conn, impact_ids, expected_claim_id=expected_claim_id)
    linked = 0
    for iid in impact_ids:
        cur = conn.execute(
            "UPDATE claim_event_impacts SET resulting_commit_id = ? "
            "WHERE impact_id = ? AND resulting_commit_id IS NULL",
            (commit_id, iid),
        )
        linked += cur.rowcount
    return linked


def preflight_claims_ops(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    claims_ops: list[dict[str, Any]],
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    """Read-only preflight validating claims_ops against DB state, scope/target/branch, and clock."""
    if not claims_ops:
        return []
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    norm_branch = validate_branch(branch)
    validated = validate_claims_ops(config, claims_ops)
    resolved_db = resolve_vcs_db_path(config, db_path)
    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True) if resolved_db.is_file() else None
    try:
        _preflight_claims_ops_tx(
            conn, validated=validated, norm_scope=norm_scope,
            norm_target=norm_target, norm_branch=norm_branch, as_of=clk.as_of_date(),
        )
    finally:
        if conn is not None:
            conn.close()
    return validated


def apply_claims_ops_in_commit(
    config: AppConfig,
    *,
    commit_id: str,
    scope: str,
    target_id: str,
    claims_ops: list[dict[str, Any]],
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Atomically apply validated claims_ops tied to an already-recorded logic_commit."""
    if not claims_ops:
        return {"created": [], "superseded": [], "resolved": [], "linked_impacts": 0}
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    norm_branch = validate_branch(branch)
    validated = validate_claims_ops(config, claims_ops)
    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)
    init_vcs_db(config, db_path=resolved_db, clock=clk)

    created: list[dict[str, Any]] = []
    superseded: list[dict[str, Any]] = []
    resolved_list: list[dict[str, Any]] = []
    linked_impacts = 0
    as_of = clk.as_of_date()

    with file_lock(vcs_lock_path(config, resolved_db)):
        conn = get_vcs_connection(config, db_path=resolved_db, read_only=False)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            _preflight_claims_ops_tx(
                conn, validated=validated, norm_scope=norm_scope,
                norm_target=norm_target, norm_branch=norm_branch, as_of=as_of,
            )
            for spec in validated:
                op = spec["op"]
                expected_imp_claim: str | None = None
                if op == "create":
                    created.append(
                        _insert_claim_tx(
                            conn, scope=norm_scope, target_id=norm_target, branch=norm_branch,
                            created_commit_id=commit_id, spec=spec, clk=clk,
                        )
                    )
                elif op == "supersede":
                    old_id = spec["supersedes_claim_id"]
                    expected_imp_claim = old_id
                    old_row = conn.execute("SELECT claim_group_id FROM logic_claims WHERE claim_id = ?", (old_id,)).fetchone()
                    conn.execute(
                        "UPDATE logic_claims SET status='superseded', resolved_at=?, "
                        "resolved_by_commit_id=?, resolution_note=? WHERE claim_id=?",
                        (as_of, commit_id, spec.get("resolution_note"), old_id),
                    )
                    superseded.append(_row_to_claim(conn.execute("SELECT * FROM logic_claims WHERE claim_id = ?", (old_id,)).fetchone()))
                    created.append(
                        _insert_claim_tx(
                            conn, scope=norm_scope, target_id=norm_target, branch=norm_branch,
                            created_commit_id=commit_id, spec=spec, clk=clk,
                            claim_group_id=str(old_row["claim_group_id"]),
                            supersedes_claim_id=old_id,
                        )
                    )
                else:
                    cid = spec["claim_id"]
                    expected_imp_claim = cid
                    conn.execute(
                        "UPDATE logic_claims SET status=?, resolved_at=?, "
                        "resolved_by_commit_id=?, resolution_note=? WHERE claim_id=?",
                        (spec["status"], as_of, commit_id, spec.get("resolution_note"), cid),
                    )
                    resolved_list.append(_row_to_claim(conn.execute("SELECT * FROM logic_claims WHERE claim_id = ?", (cid,)).fetchone()))
                if spec.get("impact_ids"):
                    linked_impacts += _link_impacts_tx(
                        conn, spec["impact_ids"], commit_id, expected_claim_id=expected_imp_claim
                    )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    return {"created": created, "superseded": superseded, "resolved": resolved_list, "linked_impacts": linked_impacts}


def create_claim(
    config: AppConfig, *, created_commit_id: str, scope: str, target_id: str,
    branch: str = DEFAULT_BRANCH, db_path: Path | None = None, clock: ClockProtocol | None = None,
    **fields: Any,
) -> dict[str, Any]:
    res = apply_claims_ops_in_commit(
        config, commit_id=created_commit_id, scope=scope, target_id=target_id,
        claims_ops=[{"op": "create", **fields}], branch=branch, db_path=db_path, clock=clock,
    )
    return res["created"][0]


def supersede_claim(
    config: AppConfig, *, supersedes_claim_id: str, created_commit_id: str, scope: str, target_id: str,
    branch: str = DEFAULT_BRANCH, db_path: Path | None = None, clock: ClockProtocol | None = None,
    **fields: Any,
) -> dict[str, Any]:
    res = apply_claims_ops_in_commit(
        config, commit_id=created_commit_id, scope=scope, target_id=target_id,
        claims_ops=[{"op": "supersede", "supersedes_claim_id": supersedes_claim_id, **fields}],
        branch=branch, db_path=db_path, clock=clock,
    )
    return {"superseded": res["superseded"][0], "created": res["created"][0], "linked_impacts": res["linked_impacts"]}


def resolve_claim(
    config: AppConfig, *, claim_id: str, resolved_by_commit_id: str, status: str,
    resolution_note: str | None = None, db_path: Path | None = None, clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    resolved_db = resolve_vcs_db_path(config, db_path)
    existing = get_claim(config, claim_id, db_path=resolved_db)
    if existing is None:
        raise LogicVcsError(f"Claim not found: {claim_id}")
    res = apply_claims_ops_in_commit(
        config, commit_id=resolved_by_commit_id, scope=existing["scope"], target_id=existing["target_id"],
        claims_ops=[{"op": "resolve", "claim_id": claim_id, "status": status, "resolution_note": resolution_note}],
        branch=existing["branch"], db_path=resolved_db, clock=clock,
    )
    return res["resolved"][0]


def record_claim_impact(
    config: AppConfig, *, claim_id: str, event_source: str, event_ref: str,
    event_published_at: str, impact_direction: str, summary: str,
    impact_weight: str = "medium", resulting_commit_id: str | None = None,
    db_path: Path | None = None, clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Idempotently record an event impact against a logic_claim (never mutates claim status)."""
    clk = ensure_clock(clock)
    vocab = load_vocab(config)
    src = validate_vocab_value("event_source", event_source, required=True, vocab=vocab)
    direction = validate_vocab_value("impact_direction", impact_direction, required=True, vocab=vocab)
    weight = validate_vocab_value("impact_weight", impact_weight, required=True, vocab=vocab)
    clean_ref, clean_sum = str(event_ref or "").strip(), str(summary or "").strip()
    if not clean_ref or not clean_sum:
        raise LogicVcsError("event_ref and summary are required")
    pub_raw = str(event_published_at or "").strip()
    if not pub_raw:
        raise LogicVcsError("event_published_at is required")
    obs_iso = format_utc_iso(clk.now_utc())
    has_time = len(pub_raw) > 10
    pub_dt = parse_iso_utc(pub_raw) if has_time else parse_iso_utc(f"{pub_raw[:10]}T00:00:00Z")
    if pub_raw[:10] > obs_iso[:10] or (has_time and pub_dt > clk.now_utc()):
        raise LogicVcsError(f"event_published_at ({pub_raw}) cannot be after observed_at ({obs_iso})")
    pub_norm = format_utc_iso(pub_dt) if has_time else pub_raw[:10]
    impact_id = "imp_" + hashlib.sha256(f"{claim_id}|{src}|{clean_ref}".encode("utf-8")).hexdigest()[:16]

    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)
    init_vcs_db(config, db_path=resolved_db, clock=clk)
    recorded_at = format_utc_iso(clk.wall_now_utc())

    with file_lock(vcs_lock_path(config, resolved_db)):
        conn = get_vcs_connection(config, db_path=resolved_db, read_only=False)
        try:
            claim = conn.execute("SELECT claim_id, status FROM logic_claims WHERE claim_id = ?", (claim_id,)).fetchone()
            if claim is None:
                raise LogicVcsError(f"Claim not found: {claim_id}")
            existing = conn.execute("SELECT * FROM claim_event_impacts WHERE impact_id = ?", (impact_id,)).fetchone()
            if existing is not None:
                if resulting_commit_id and existing["resulting_commit_id"] is None:
                    conn.execute(
                        "UPDATE claim_event_impacts SET resulting_commit_id = ? WHERE impact_id = ?",
                        (resulting_commit_id, impact_id),
                    )
                    conn.commit()
                    existing = conn.execute("SELECT * FROM claim_event_impacts WHERE impact_id = ?", (impact_id,)).fetchone()
                return {**dict(existing), "idempotent_reused": True}
            conn.execute(
                """
                INSERT INTO claim_event_impacts (
                    impact_id, claim_id, event_source, event_ref, event_published_at,
                    observed_at, impact_direction, impact_weight, summary,
                    resulting_commit_id, recorded_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (impact_id, claim_id, src, clean_ref, pub_norm, obs_iso, direction, weight, clean_sum, resulting_commit_id, recorded_at),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM claim_event_impacts WHERE impact_id = ?", (impact_id,)).fetchone()
            return {**dict(row), "idempotent_reused": False}
        finally:
            conn.close()


def get_claim(config: AppConfig, claim_id: str, *, db_path: Path | None = None) -> dict[str, Any] | None:
    resolved_db = resolve_vcs_db_path(config, db_path)
    if not resolved_db.is_file():
        return None
    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        if not _claims_tables_exist(conn):
            return None
        row = conn.execute("SELECT * FROM logic_claims WHERE claim_id = ?", (claim_id.strip(),)).fetchone()
        if row is None:
            return None
        out = _row_to_claim(row)
        out["impacts"] = [
            dict(i) for i in conn.execute(
                "SELECT * FROM claim_event_impacts WHERE claim_id = ? ORDER BY event_published_at ASC, recorded_at ASC",
                (claim_id.strip(),),
            ).fetchall()
        ]
        return out
    finally:
        conn.close()


def list_claims(
    config: AppConfig, *, scope: str | None = None, target_id: str | None = None,
    status: str | None = None, claim_group_id: str | None = None,
    include_resolved: bool = True, branch: str = DEFAULT_BRANCH, limit: int = 100,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    resolved_db = resolve_vcs_db_path(config, db_path)
    if not resolved_db.is_file():
        return []
    vocab = load_vocab(config)
    clauses, params = ["branch = ?"], [validate_branch(branch)]
    if scope:
        if target_id:
            ns, nt = normalize_scope_target(scope, target_id, vocab=vocab)
            clauses.extend(["scope = ?", "target_id = ?"])
            params.extend([ns, nt])
        else:
            clauses.append("scope = ?")
            params.append(validate_vocab_value("scope", scope, required=True, vocab=vocab))
    elif target_id:
        clauses.append("target_id = ?")
        params.append(target_id.strip().upper())
    if status:
        clauses.append("status = ?")
        params.append(validate_vocab_value("claim_status", status, required=True, vocab=vocab))
    elif not include_resolved:
        clauses.append("status IN ('open', 'under_review')")
    if claim_group_id:
        clauses.append("claim_group_id = ?")
        params.append(claim_group_id.strip())
    clamped = max(1, min(int(limit or 100), 500))
    conn = get_vcs_connection(config, db_path=resolved_db, read_only=True)
    try:
        if not _claims_tables_exist(conn):
            return []
        rows = conn.execute(
            f"SELECT * FROM logic_claims WHERE {' AND '.join(clauses)} "
            f"ORDER BY as_of_date DESC, recorded_at DESC LIMIT ?",
            [*params, clamped],
        ).fetchall()
        cids = [str(r["claim_id"]) for r in rows]
        imp_map: dict[str, list[dict[str, Any]]] = {cid: [] for cid in cids}
        if cids:
            ph = ", ".join("?" for _ in cids)
            for ir in conn.execute(
                f"SELECT * FROM claim_event_impacts WHERE claim_id IN ({ph}) "
                f"ORDER BY event_published_at ASC, recorded_at ASC",
                cids,
            ).fetchall():
                imp_map[str(ir["claim_id"])].append(dict(ir))
        return [{**_row_to_claim(r), "impacts": imp_map.get(str(r["claim_id"]), [])} for r in rows]
    finally:
        conn.close()


__all__ = [
    "OPEN_CLAIM_STATUSES",
    "RESOLVE_TARGET_STATUSES",
    "SHORT_LABEL_MAX_CHARS",
    "TERMINAL_CLAIM_STATUSES",
    "_claims_tables_exist",
    "apply_claims_ops_in_commit",
    "create_claim",
    "get_claim",
    "list_claims",
    "preflight_claims_ops",
    "record_claim_impact",
    "resolve_claim",
    "supersede_claim",
    "validate_claims_ops",
]
