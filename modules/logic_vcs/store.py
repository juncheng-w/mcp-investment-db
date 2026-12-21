"""Append-only commit, blob, ref, tag, revert, and chain-verification engine."""

from __future__ import annotations

import difflib
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import file_lock

from .clock import ClockProtocol, ensure_clock, format_utc_iso, parse_iso_utc
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path, vcs_lock_path
from .vocab import (
    DEFAULT_BRANCH,
    MACRO_TARGET_ID,
    LogicVcsError,
    LogicVcsIntegrityError,
    load_vocab,
    normalize_scope_target,
    validate_branch,
    validate_iso_date,
    validate_vocab_value,
)

DISPLAY_TITLE_MAX_CHARS = 40

_COMMIT_HASH_FIELDS: tuple[str, ...] = (
    "parent_commit_id",
    "merge_parent_id",
    "branch",
    "scope",
    "target_id",
    "blob_hash",
    "committed_at",
    "effective_date",
    "source_channel",
    "proposal_id",
    "reverted_commit_id",
    "author",
    "action_type",
    "commit_message",
    "display_title",
    "driver_category",
    "stance",
    "confidence",
    "holding_horizon",
    "next_review_date",
    "archetype",
    "risk_traits_json",
    "linked_themes_json",
    "is_backfilled",
    "ext_json",
)

_SNAPSHOT_COLUMNS: tuple[str, ...] = (
    "price",
    "price_date",
    "market_cap",
    "enterprise_value",
    "pe_ttm",
    "pb",
    "ev_sales",
    "ev_ebitda",
    "fcf_yield_ex_sbc",
    "pb_hist_percentile",
    "ev_sales_hist_percentile",
    "ev_ebitda_hist_percentile",
    "fcf_yield_ex_sbc_hist_percentile",
    "latest_fiscal_period",
    "latest_filing_date",
    "tracking_tier",
    "strike_zone_val_pctile",
    "curated_kb_updated_at",
    "curated_kb_sha256",
    "evidence_links_sha256",
    "context_extra_json",
)


def normalize_markdown(content: str) -> str:
    """Normalize CRLF/CR line endings to LF and ensure trailing newline for stable hashing."""
    text = (content or "").replace("\r\n", "\n").replace("\r", "\n")
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def compute_blob_hash(content: str) -> str:
    """Return 64-hex SHA-256 of normalized UTF-8 Markdown content."""
    return hashlib.sha256(normalize_markdown(content).encode("utf-8")).hexdigest()


def compute_commit_id(payload: dict[str, Any]) -> str:
    """Deterministic SHA-256 over immutable commit fields (excludes wall-clock recorded_at)."""
    canonical_obj = {k: payload.get(k) for k in _COMMIT_HASH_FIELDS}
    canonical = json.dumps(canonical_obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _canonical_json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        parsed = json.loads(value)
        return json.dumps(parsed, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _canonical_str_list_json(items: list[str] | None) -> str | None:
    if items is None:
        return None
    cleaned = sorted({str(x).strip() for x in items if str(x).strip()})
    return json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))


def _build_unified_diff(parent_content: str | None, new_content: str, target_id: str) -> str:
    old_lines = (parent_content or "").splitlines()
    new_lines = new_content.splitlines()
    safe_name = target_id.replace(":", "_")
    return "\n".join(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{safe_name}.md",
            tofile=f"b/{safe_name}.md",
            lineterm="",
            n=2,
        )
    )


def _resolve_display_title(display_title: str | None, commit_message: str) -> str | None:
    if display_title is not None and display_title.strip():
        return display_title.strip()[:DISPLAY_TITLE_MAX_CHARS]
    return None


def _resolve_upstream_refs(
    conn: sqlite3.Connection,
    *,
    scope: str,
    branch: str,
    linked_themes: list[str],
    override_refs: list[dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    if override_refs is not None:
        return [
            {
                "upstream_scope": str(r["upstream_scope"]),
                "upstream_target_id": str(r["upstream_target_id"]),
                "upstream_commit_id": r.get("upstream_commit_id"),
            }
            for r in override_refs
        ]
    refs: list[dict[str, Any]] = []
    if scope in ("theme", "ticker"):
        row = conn.execute(
            "SELECT head_commit_id FROM logic_refs WHERE scope = 'macro' AND target_id = ? AND branch = ?",
            (MACRO_TARGET_ID, branch),
        ).fetchone()
        refs.append(
            {
                "upstream_scope": "macro",
                "upstream_target_id": MACRO_TARGET_ID,
                "upstream_commit_id": str(row["head_commit_id"]) if row else None,
            }
        )
    if scope == "ticker":
        for theme_id in sorted(set(linked_themes)):
            row = conn.execute(
                "SELECT head_commit_id FROM logic_refs WHERE scope = 'theme' AND target_id = ? AND branch = ?",
                (theme_id, branch),
            ).fetchone()
            refs.append(
                {
                    "upstream_scope": "theme",
                    "upstream_target_id": theme_id,
                    "upstream_commit_id": str(row["head_commit_id"]) if row else None,
                }
            )
    return refs


def _row_to_commit_summary(row: sqlite3.Row, upstream_refs: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "commit_id": row["commit_id"],
        "parent_commit_id": row["parent_commit_id"],
        "branch": row["branch"],
        "scope": row["scope"],
        "target_id": row["target_id"],
        "blob_hash": row["blob_hash"],
        "committed_at": row["committed_at"],
        "recorded_at": row["recorded_at"],
        "effective_date": row["effective_date"],
        "source_channel": row["source_channel"],
        "action_type": row["action_type"],
        "commit_message": row["commit_message"],
        "display_title": row["display_title"],
        "driver_category": row["driver_category"],
        "stance": row["stance"],
        "confidence": row["confidence"],
        "holding_horizon": row["holding_horizon"],
        "next_review_date": row["next_review_date"],
        "reverted_commit_id": row["reverted_commit_id"],
        "is_backfilled": bool(row["is_backfilled"]),
        "upstream_refs": upstream_refs,
    }


def record_commit(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None = None,
    content: str,
    action_type: str,
    commit_message: str,
    source_channel: str,
    branch: str = DEFAULT_BRANCH,
    proposal_id: str | None = None,
    reverted_commit_id: str | None = None,
    author: str = "owner",
    display_title: str | None = None,
    driver_category: str | None = None,
    stance: str | None = None,
    confidence: str | None = None,
    holding_horizon: str | None = None,
    next_review_date: str | None = None,
    archetype: str | None = None,
    risk_traits: list[str] | None = None,
    linked_themes: list[str] | None = None,
    is_backfilled: bool = False,
    ext: dict[str, Any] | None = None,
    committed_at: str | None = None,
    effective_date: str | None = None,
    context_snapshot: dict[str, Any] | None = None,
    upstream_refs: list[dict[str, Any]] | None = None,
    parent_commit_id: str | None = None,
    use_explicit_parent: bool = False,
    skip_if_unchanged: bool = False,
    idempotent_by_commit_id: bool = False,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Append an immutable commit (+ blob, snapshot, upstream refs, ref head update)."""
    clk = ensure_clock(clock)
    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)

    vocab = load_vocab(config)
    norm_scope, norm_target = normalize_scope_target(scope, target_id, vocab=vocab)
    norm_branch = validate_branch(branch)
    norm_action = validate_vocab_value("action_type", action_type, required=True, vocab=vocab)
    norm_channel = validate_vocab_value("source_channel", source_channel, required=True, vocab=vocab)
    norm_driver = validate_vocab_value("driver_category", driver_category, required=False, vocab=vocab)
    norm_stance = validate_vocab_value("stance", stance, required=False, vocab=vocab)
    norm_conf = validate_vocab_value("confidence", confidence, required=False, vocab=vocab)
    norm_horizon = validate_vocab_value("holding_horizon", holding_horizon, required=False, vocab=vocab)
    norm_next_review = validate_iso_date(next_review_date, "next_review_date")

    msg_clean = str(commit_message or "").strip()
    if not msg_clean:
        raise LogicVcsError("commit_message must be non-empty")

    norm_content = normalize_markdown(content)
    blob_hash = compute_blob_hash(norm_content)
    byte_size = len(norm_content.encode("utf-8"))

    now_iso = format_utc_iso(parse_iso_utc(committed_at) if committed_at else clk.now_utc())
    eff_date = validate_iso_date(effective_date, "effective_date") or now_iso[:10]
    recorded_at = format_utc_iso(clk.wall_now_utc())

    norm_themes = sorted({str(t).strip() for t in (linked_themes or []) if str(t).strip()})
    themes_json = _canonical_str_list_json(norm_themes) if linked_themes is not None else None
    traits_json = _canonical_str_list_json(risk_traits) if risk_traits is not None else None
    ext_json = _canonical_json_or_none(ext) if ext is not None else None
    norm_title = _resolve_display_title(display_title, msg_clean)
    backfilled_int = 1 if is_backfilled else 0

    init_vcs_db(config, db_path=resolved_db, clock=clk)

    with file_lock(vcs_lock_path(config, resolved_db)):
        conn = get_vcs_connection(config, db_path=resolved_db)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            if use_explicit_parent:
                parent_id = parent_commit_id
            else:
                head_row = conn.execute(
                    "SELECT head_commit_id FROM logic_refs WHERE scope = ? AND target_id = ? AND branch = ?",
                    (norm_scope, norm_target, norm_branch),
                ).fetchone()
                parent_id = str(head_row["head_commit_id"]) if head_row else None

            parent_content: str | None = None
            parent_blob_hash: str | None = None
            if parent_id is not None:
                p_row = conn.execute(
                    "SELECT c.blob_hash, b.content FROM logic_commits c "
                    "JOIN logic_blobs b ON b.blob_hash = c.blob_hash WHERE c.commit_id = ?",
                    (parent_id,),
                ).fetchone()
                if p_row is None:
                    raise LogicVcsError(f"Parent commit not found: {parent_id}")
                parent_blob_hash = str(p_row["blob_hash"])
                parent_content = str(p_row["content"])

            if skip_if_unchanged and parent_id is not None and parent_blob_hash == blob_hash:
                existing_head = conn.execute(
                    "SELECT * FROM logic_commits WHERE commit_id = ?", (parent_id,)
                ).fetchone()
                existing_refs = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT upstream_scope, upstream_target_id, upstream_commit_id "
                        "FROM commit_upstream_refs WHERE commit_id = ?",
                        (parent_id,),
                    ).fetchall()
                ]
                conn.rollback()
                result = _row_to_commit_summary(existing_head, existing_refs)
                result["skipped"] = True
                return result

            payload: dict[str, Any] = {
                "parent_commit_id": parent_id,
                "merge_parent_id": None,
                "branch": norm_branch,
                "scope": norm_scope,
                "target_id": norm_target,
                "blob_hash": blob_hash,
                "committed_at": now_iso,
                "effective_date": eff_date,
                "source_channel": norm_channel,
                "proposal_id": proposal_id,
                "reverted_commit_id": reverted_commit_id,
                "author": author.strip() or "owner",
                "action_type": norm_action,
                "commit_message": msg_clean,
                "display_title": norm_title,
                "driver_category": norm_driver,
                "stance": norm_stance,
                "confidence": norm_conf,
                "holding_horizon": norm_horizon,
                "next_review_date": norm_next_review,
                "archetype": archetype,
                "risk_traits_json": traits_json,
                "linked_themes_json": themes_json,
                "is_backfilled": backfilled_int,
                "ext_json": ext_json,
            }
            commit_id = compute_commit_id(payload)

            if idempotent_by_commit_id:
                existing = conn.execute(
                    "SELECT * FROM logic_commits WHERE commit_id = ?", (commit_id,)
                ).fetchone()
                if existing is not None:
                    existing_refs = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT upstream_scope, upstream_target_id, upstream_commit_id "
                            "FROM commit_upstream_refs WHERE commit_id = ?",
                            (commit_id,),
                        ).fetchall()
                    ]
                    conn.rollback()
                    result = _row_to_commit_summary(existing, existing_refs)
                    result["skipped"] = True
                    return result

            diff_text = _build_unified_diff(parent_content, norm_content, norm_target)
            conn.execute(
                "INSERT OR IGNORE INTO logic_blobs (blob_hash, content, byte_size, created_at) "
                "VALUES (?, ?, ?, ?)",
                (blob_hash, norm_content, byte_size, recorded_at),
            )
            conn.execute(
                """
                INSERT INTO logic_commits (
                    commit_id, parent_commit_id, merge_parent_id, branch, scope, target_id,
                    blob_hash, diff_from_parent, committed_at, recorded_at, effective_date,
                    source_channel, proposal_id, reverted_commit_id, author, action_type,
                    commit_message, display_title, driver_category, stance, confidence,
                    holding_horizon, next_review_date, archetype, risk_traits_json,
                    linked_themes_json, is_backfilled, ext_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    commit_id,
                    payload["parent_commit_id"],
                    payload["merge_parent_id"],
                    payload["branch"],
                    payload["scope"],
                    payload["target_id"],
                    payload["blob_hash"],
                    diff_text,
                    payload["committed_at"],
                    recorded_at,
                    payload["effective_date"],
                    payload["source_channel"],
                    payload["proposal_id"],
                    payload["reverted_commit_id"],
                    payload["author"],
                    payload["action_type"],
                    payload["commit_message"],
                    payload["display_title"],
                    payload["driver_category"],
                    payload["stance"],
                    payload["confidence"],
                    payload["holding_horizon"],
                    payload["next_review_date"],
                    payload["archetype"],
                    payload["risk_traits_json"],
                    payload["linked_themes_json"],
                    payload["is_backfilled"],
                    payload["ext_json"],
                ),
            )

            snap = context_snapshot or {}
            captured_at = str(snap.get("captured_at") or now_iso)
            snap_vals = [snap.get(col) for col in _SNAPSHOT_COLUMNS]
            placeholders = ", ".join("?" for _ in _SNAPSHOT_COLUMNS)
            col_sql = ", ".join(_SNAPSHOT_COLUMNS)
            conn.execute(
                f"INSERT INTO commit_context_snapshots (commit_id, captured_at, {col_sql}) "
                f"VALUES (?, ?, {placeholders})",
                [commit_id, captured_at, *snap_vals],
            )

            resolved_refs = _resolve_upstream_refs(
                conn,
                scope=norm_scope,
                branch=norm_branch,
                linked_themes=norm_themes,
                override_refs=upstream_refs,
            )
            for ref in resolved_refs:
                conn.execute(
                    "INSERT INTO commit_upstream_refs "
                    "(commit_id, upstream_scope, upstream_target_id, upstream_commit_id) "
                    "VALUES (?, ?, ?, ?)",
                    (
                        commit_id,
                        ref["upstream_scope"],
                        ref["upstream_target_id"],
                        ref["upstream_commit_id"],
                    ),
                )

            conn.execute(
                """
                INSERT INTO logic_refs (scope, target_id, branch, head_commit_id, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(scope, target_id, branch) DO UPDATE SET
                    head_commit_id = excluded.head_commit_id,
                    updated_at = excluded.updated_at
                """,
                (norm_scope, norm_target, norm_branch, commit_id, recorded_at),
            )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM logic_commits WHERE commit_id = ?", (commit_id,)
            ).fetchone()
            result = _row_to_commit_summary(row, resolved_refs)
            result["skipped"] = False
            return result
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()


def revert_to_commit(
    config: AppConfig,
    *,
    scope: str,
    target_id: str | None = None,
    target_commit_id: str,
    commit_message: str | None = None,
    branch: str = DEFAULT_BRANCH,
    context_snapshot: dict[str, Any] | None = None,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Create a new non-destructive revert commit pointing to target_commit_id's blob."""
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT c.commit_id, c.scope, c.target_id, c.archetype, c.risk_traits_json, "
            "c.linked_themes_json, b.content FROM logic_commits c "
            "JOIN logic_blobs b ON b.blob_hash = c.blob_hash WHERE c.commit_id = ?",
            (target_commit_id.strip(),),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LogicVcsError(f"Target commit not found: {target_commit_id}")
    if row["scope"] != norm_scope or row["target_id"] != norm_target:
        raise LogicVcsError(
            f"Commit {target_commit_id} belongs to {row['scope']}:{row['target_id']}, "
            f"not {norm_scope}:{norm_target}"
        )
    risk_traits = json.loads(row["risk_traits_json"]) if row["risk_traits_json"] else None
    linked_themes = json.loads(row["linked_themes_json"]) if row["linked_themes_json"] else None
    msg = commit_message or f"Revert to commit {target_commit_id[:10]}"
    return record_commit(
        config,
        scope=norm_scope,
        target_id=norm_target,
        content=str(row["content"]),
        action_type="revert",
        commit_message=msg,
        source_channel="revert",
        branch=branch,
        reverted_commit_id=target_commit_id.strip(),
        archetype=row["archetype"],
        risk_traits=risk_traits,
        linked_themes=linked_themes,
        context_snapshot=context_snapshot,
        db_path=db_path,
        clock=clock,
    )


def create_tag(
    config: AppConfig,
    *,
    tag_name: str,
    scope: str | None = None,
    target_id: str | None = None,
    commit_id: str | None = None,
    note: str | None = None,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Create a named single-target tag or global milestone snapshot tag (scope=None)."""
    clk = ensure_clock(clock)
    clean_tag = str(tag_name or "").strip()
    if not clean_tag:
        raise LogicVcsError("tag_name must be non-empty")
    norm_branch = validate_branch(branch)
    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)
    init_vcs_db(config, db_path=resolved_db, clock=clk)
    created_at = format_utc_iso(clk.wall_now_utc())

    with file_lock(vcs_lock_path(config, resolved_db)):
        conn = get_vcs_connection(config, db_path=resolved_db)
        try:
            exists = conn.execute(
                "SELECT 1 FROM logic_tags WHERE tag_name = ?", (clean_tag,)
            ).fetchone()
            if exists is not None:
                raise LogicVcsError(f"Tag already exists: {clean_tag}")

            if scope is None or not str(scope).strip():
                rows = conn.execute(
                    "SELECT scope, target_id, head_commit_id FROM logic_refs "
                    "WHERE branch = ? ORDER BY scope, target_id",
                    (norm_branch,),
                ).fetchall()
                heads = {f"{r['scope']}:{r['target_id']}": str(r["head_commit_id"]) for r in rows}
                heads_json = json.dumps(heads, sort_keys=True, ensure_ascii=False)
                conn.execute(
                    "INSERT INTO logic_tags (tag_name, scope, target_id, commit_id, snapshot_heads_json, note, created_at) "
                    "VALUES (?, NULL, NULL, NULL, ?, ?, ?)",
                    (clean_tag, heads_json, note, created_at),
                )
                conn.commit()
                return {
                    "tag_name": clean_tag,
                    "tag_type": "global_snapshot",
                    "branch": norm_branch,
                    "targets_count": len(heads),
                    "snapshot_heads": heads,
                    "note": note,
                    "created_at": created_at,
                }

            norm_scope, norm_target = normalize_scope_target(scope, target_id)
            if commit_id:
                c_row = conn.execute(
                    "SELECT commit_id, scope, target_id FROM logic_commits WHERE commit_id = ?",
                    (commit_id.strip(),),
                ).fetchone()
                if c_row is None:
                    raise LogicVcsError(f"Commit not found for tag: {commit_id}")
                if c_row["scope"] != norm_scope or c_row["target_id"] != norm_target:
                    raise LogicVcsError(
                        f"Commit {commit_id} belongs to {c_row['scope']}:{c_row['target_id']}, "
                        f"not {norm_scope}:{norm_target}"
                    )
                resolved_cid = str(c_row["commit_id"])
            else:
                r_row = conn.execute(
                    "SELECT head_commit_id FROM logic_refs WHERE scope = ? AND target_id = ? AND branch = ?",
                    (norm_scope, norm_target, norm_branch),
                ).fetchone()
                if r_row is None:
                    raise LogicVcsError(f"No HEAD commit found for {norm_scope}:{norm_target} on {norm_branch}")
                resolved_cid = str(r_row["head_commit_id"])

            conn.execute(
                "INSERT INTO logic_tags (tag_name, scope, target_id, commit_id, snapshot_heads_json, note, created_at) "
                "VALUES (?, ?, ?, ?, NULL, ?, ?)",
                (clean_tag, norm_scope, norm_target, resolved_cid, note, created_at),
            )
            conn.commit()
            return {
                "tag_name": clean_tag,
                "tag_type": "target",
                "scope": norm_scope,
                "target_id": norm_target,
                "commit_id": resolved_cid,
                "note": note,
                "created_at": created_at,
            }
        finally:
            conn.close()


def verify_chain(config: AppConfig, *, db_path: Path | None = None) -> dict[str, Any]:
    """Verify SQLite integrity, foreign keys, blob SHA-256 hashes, commit DAG hashes, and refs."""
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    errors: list[str] = []
    checked_blobs = 0
    checked_commits = 0
    checked_refs = 0
    try:
        ic_row = conn.execute("PRAGMA integrity_check;").fetchone()
        if not ic_row or str(ic_row[0]).lower() != "ok":
            errors.append(f"SQLite integrity_check failed: {ic_row[0] if ic_row else 'empty'}")

        fk_rows = conn.execute("PRAGMA foreign_key_check;").fetchall()
        for fk in fk_rows:
            errors.append(f"Foreign key violation: {tuple(fk)}")

        for row in conn.execute("SELECT blob_hash, content, byte_size FROM logic_blobs").fetchall():
            checked_blobs += 1
            raw_bytes = str(row["content"]).encode("utf-8")
            actual_hash = hashlib.sha256(raw_bytes).hexdigest()
            if actual_hash != row["blob_hash"]:
                errors.append(f"Blob hash mismatch: stored={row['blob_hash']} actual={actual_hash}")
            if len(raw_bytes) != row["byte_size"]:
                errors.append(f"Blob byte_size mismatch for {row['blob_hash']}: stored={row['byte_size']} actual={len(raw_bytes)}")

        commits_by_id: dict[str, sqlite3.Row] = {}
        for row in conn.execute("SELECT * FROM logic_commits").fetchall():
            checked_commits += 1
            commits_by_id[str(row["commit_id"])] = row
            recomputed = compute_commit_id(dict(row))
            if recomputed != row["commit_id"]:
                errors.append(f"Commit hash tampered: stored={row['commit_id']} recomputed={recomputed}")

        for cid, row in commits_by_id.items():
            pid = row["parent_commit_id"]
            if pid is not None:
                parent = commits_by_id.get(str(pid))
                if parent is None:
                    errors.append(f"Commit {cid} references missing parent {pid}")
                elif parent["scope"] != row["scope"] or parent["target_id"] != row["target_id"]:
                    errors.append(f"Commit {cid} parent {pid} scope/target mismatch")

        for ref in conn.execute("SELECT scope, target_id, branch, head_commit_id FROM logic_refs").fetchall():
            checked_refs += 1
            head = commits_by_id.get(str(ref["head_commit_id"]))
            if head is None:
                errors.append(f"Ref {ref['scope']}:{ref['target_id']} ({ref['branch']}) points to missing commit")
            elif head["scope"] != ref["scope"] or head["target_id"] != ref["target_id"]:
                errors.append(f"Ref {ref['scope']}:{ref['target_id']} points to mismatched commit {ref['head_commit_id']}")
    finally:
        conn.close()

    return {
        "ok": not errors,
        "checked_blobs": checked_blobs,
        "checked_commits": checked_commits,
        "checked_refs": checked_refs,
        "errors": errors,
    }
