"""Append-only commit, blob, ref, tag, and revert engine for Logic VCS."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import file_lock

from .clock import ClockProtocol, ensure_clock, format_utc_iso, parse_iso_utc
from .hashing import (
    DISPLAY_TITLE_MAX_CHARS,
    build_unified_diff,
    canonical_json_or_none,
    canonical_str_list_json,
    canonicalize_linked_themes,
    compute_blob_hash,
    compute_commit_id,
    normalize_markdown,
    validate_display_title,
)
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path, vcs_lock_path
from .vocab import (
    DEFAULT_BRANCH,
    MACRO_TARGET_ID,
    LogicVcsError,
    load_vocab,
    normalize_scope_target,
    validate_branch,
    validate_iso_date,
    validate_vocab_value,
)

_SNAPSHOT_COLUMNS: tuple[str, ...] = (
    "price", "price_date", "market_cap", "enterprise_value", "pe_ttm", "pb",
    "ev_sales", "ev_ebitda", "fcf_yield_ex_sbc", "pb_hist_percentile",
    "ev_sales_hist_percentile", "ev_ebitda_hist_percentile",
    "fcf_yield_ex_sbc_hist_percentile", "latest_fiscal_period",
    "latest_filing_date", "tracking_tier", "strike_zone_val_pctile",
    "curated_kb_updated_at", "curated_kb_sha256", "evidence_links_sha256",
    "context_extra_json",
)


_canonical_json_or_none = canonical_json_or_none
_canonical_str_list_json = canonical_str_list_json
_canonicalize_linked_themes = canonicalize_linked_themes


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
        for theme_id in linked_themes:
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


def _row_to_summary(row: sqlite3.Row, upstream_refs: list[dict[str, Any]], *, skipped: bool = False) -> dict[str, Any]:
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
        "skipped": skipped,
    }


def _insert_commit_in_tx(
    conn: sqlite3.Connection,
    config: AppConfig,
    clk: ClockProtocol,
    *,
    scope: str,
    content: str,
    action_type: str,
    commit_message: str,
    source_channel: str,
    target_id: str | None = None,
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
) -> dict[str, Any]:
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
    norm_title = validate_display_title(display_title)
    norm_reverted = reverted_commit_id.strip() if (reverted_commit_id and reverted_commit_id.strip()) else None
    if norm_reverted is not None and norm_action != "revert":
        raise LogicVcsError(f"reverted_commit_id is only allowed when action_type='revert' (got {norm_action!r})")

    msg_clean = str(commit_message or "").strip()
    if not msg_clean:
        raise LogicVcsError("commit_message must be non-empty")

    norm_content = normalize_markdown(content)
    blob_hash = compute_blob_hash(norm_content)
    byte_size = len(norm_content.encode("utf-8"))
    now_iso = format_utc_iso(parse_iso_utc(committed_at) if committed_at else clk.now_utc())
    eff_date = validate_iso_date(effective_date, "effective_date") or now_iso[:10]
    recorded_at = format_utc_iso(clk.wall_now_utc())
    norm_themes = _canonicalize_linked_themes(linked_themes)
    themes_json = _canonical_str_list_json(norm_themes) if linked_themes is not None else None
    traits_json = _canonical_str_list_json(risk_traits) if risk_traits is not None else None
    ext_json = _canonical_json_or_none(ext) if ext is not None else None

    if use_explicit_parent:
        parent_id = parent_commit_id.strip() if (parent_commit_id and parent_commit_id.strip()) else None
        if parent_id is None:
            existing_root = conn.execute(
                "SELECT commit_id FROM logic_commits WHERE scope=? AND target_id=? AND branch=? LIMIT 1",
                (norm_scope, norm_target, norm_branch),
            ).fetchone()
            if existing_root is not None:
                raise LogicVcsError(
                    f"Cannot create second root commit for {norm_scope}:{norm_target}@{norm_branch}"
                )
    else:
        head_row = conn.execute(
            "SELECT head_commit_id FROM logic_refs WHERE scope=? AND target_id=? AND branch=?",
            (norm_scope, norm_target, norm_branch),
        ).fetchone()
        parent_id = str(head_row["head_commit_id"]) if head_row else None

    parent_content: str | None = None
    parent_blob_hash: str | None = None
    if parent_id is not None:
        p_row = conn.execute(
            "SELECT c.scope, c.target_id, c.branch, c.blob_hash, b.content FROM logic_commits c "
            "JOIN logic_blobs b ON b.blob_hash = c.blob_hash WHERE c.commit_id = ?",
            (parent_id,),
        ).fetchone()
        if p_row is None:
            raise LogicVcsError(f"Parent commit not found: {parent_id}")
        if (p_row["scope"], p_row["target_id"], p_row["branch"]) != (norm_scope, norm_target, norm_branch):
            raise LogicVcsError(
                f"Parent commit {parent_id} belongs to {p_row['scope']}:{p_row['target_id']}@{p_row['branch']}"
            )
        parent_blob_hash = str(p_row["blob_hash"])
        parent_content = str(p_row["content"])

    if skip_if_unchanged and parent_id is not None and parent_blob_hash == blob_hash:
        existing_head = conn.execute("SELECT * FROM logic_commits WHERE commit_id = ?", (parent_id,)).fetchone()
        existing_refs = [
            dict(r)
            for r in conn.execute(
                "SELECT upstream_scope, upstream_target_id, upstream_commit_id "
                "FROM commit_upstream_refs WHERE commit_id = ?",
                (parent_id,),
            ).fetchall()
        ]
        return _row_to_summary(existing_head, existing_refs, skipped=True)

    payload: dict[str, Any] = {
        "parent_commit_id": parent_id, "merge_parent_id": None, "branch": norm_branch,
        "scope": norm_scope, "target_id": norm_target, "blob_hash": blob_hash,
        "committed_at": now_iso, "effective_date": eff_date, "source_channel": norm_channel,
        "proposal_id": proposal_id, "reverted_commit_id": norm_reverted,
        "author": author.strip() or "owner", "action_type": norm_action,
        "commit_message": msg_clean, "display_title": norm_title,
        "driver_category": norm_driver, "stance": norm_stance, "confidence": norm_conf,
        "holding_horizon": norm_horizon, "next_review_date": norm_next_review,
        "archetype": archetype, "risk_traits_json": traits_json,
        "linked_themes_json": themes_json, "is_backfilled": 1 if is_backfilled else 0,
        "ext_json": ext_json,
    }
    commit_id = compute_commit_id(payload)

    if idempotent_by_commit_id:
        existing = conn.execute("SELECT * FROM logic_commits WHERE commit_id = ?", (commit_id,)).fetchone()
        if existing is not None:
            existing_refs = [
                dict(r)
                for r in conn.execute(
                    "SELECT upstream_scope, upstream_target_id, upstream_commit_id "
                    "FROM commit_upstream_refs WHERE commit_id = ?",
                    (commit_id,),
                ).fetchall()
            ]
            return _row_to_summary(existing, existing_refs, skipped=True)

    diff_text = build_unified_diff(parent_content, norm_content, norm_target)
    conn.execute(
        "INSERT OR IGNORE INTO logic_blobs (blob_hash, content, byte_size, created_at) VALUES (?, ?, ?, ?)",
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
        tuple(
            [
                commit_id, payload["parent_commit_id"], None, payload["branch"],
                payload["scope"], payload["target_id"], payload["blob_hash"], diff_text,
                payload["committed_at"], recorded_at, payload["effective_date"],
                payload["source_channel"], payload["proposal_id"], payload["reverted_commit_id"],
                payload["author"], payload["action_type"], payload["commit_message"],
                payload["display_title"], payload["driver_category"], payload["stance"],
                payload["confidence"], payload["holding_horizon"], payload["next_review_date"],
                payload["archetype"], payload["risk_traits_json"], payload["linked_themes_json"],
                payload["is_backfilled"], payload["ext_json"],
            ]
        ),
    )
    snap = context_snapshot or {}
    snap_cols_sql = ", ".join(_SNAPSHOT_COLUMNS)
    snap_ph = ", ".join("?" for _ in _SNAPSHOT_COLUMNS)
    conn.execute(
        f"INSERT INTO commit_context_snapshots (commit_id, captured_at, {snap_cols_sql}) VALUES (?, ?, {snap_ph})",
        [commit_id, str(snap.get("captured_at") or now_iso), *[snap.get(c) for c in _SNAPSHOT_COLUMNS]],
    )
    resolved_refs = _resolve_upstream_refs(
        conn, scope=norm_scope, branch=norm_branch, linked_themes=norm_themes, override_refs=upstream_refs
    )
    for ref in resolved_refs:
        conn.execute(
            "INSERT INTO commit_upstream_refs (commit_id, upstream_scope, upstream_target_id, upstream_commit_id) "
            "VALUES (?, ?, ?, ?)",
            (commit_id, ref["upstream_scope"], ref["upstream_target_id"], ref["upstream_commit_id"]),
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
    row = conn.execute("SELECT * FROM logic_commits WHERE commit_id = ?", (commit_id,)).fetchone()
    return _row_to_summary(row, resolved_refs, skipped=False)


def record_commit(
    config: AppConfig,
    *,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """Append an immutable commit in a locked atomic transaction."""
    clk = ensure_clock(clock)
    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)
    with file_lock(vcs_lock_path(config, resolved_db)):
        init_vcs_db(config, db_path=resolved_db, clock=clk, _lock_held=True)
        conn = get_vcs_connection(config, db_path=resolved_db)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            result = _insert_commit_in_tx(conn, config, clk, **kwargs)
            conn.commit()
            return result
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()


def record_commits_batch(
    config: AppConfig,
    commit_specs: list[dict[str, Any]],
    *,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    """Atomically append one or more commits inside a single file_lock + SQLite transaction."""
    clk = ensure_clock(clock)
    resolved_db = resolve_vcs_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved_db, config.data_dir)
    with file_lock(vcs_lock_path(config, resolved_db)):
        init_vcs_db(config, db_path=resolved_db, clock=clk, _lock_held=True)
        conn = get_vcs_connection(config, db_path=resolved_db)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            results = [_insert_commit_in_tx(conn, config, clk, **spec) for spec in commit_specs]
            conn.commit()
            return results
        except Exception:
            if conn.in_transaction:
                conn.rollback()
            raise
        finally:
            conn.close()


def revert_to_commit(config: AppConfig, **kwargs: Any) -> dict[str, Any]:
    """Re-export revert_to_commit from modules.logic_vcs.refs for backward compatibility."""
    from .refs import revert_to_commit as _revert

    return _revert(config, **kwargs)


def create_tag(config: AppConfig, **kwargs: Any) -> dict[str, Any]:
    """Re-export create_tag from modules.logic_vcs.refs for backward compatibility."""
    from .refs import create_tag as _create_tag

    return _create_tag(config, **kwargs)


def verify_chain(config: AppConfig, *, db_path: Path | None = None) -> dict[str, Any]:
    """Re-export verify_chain from modules.logic_vcs.integrity for backward compatibility."""
    from .integrity import verify_chain as _verify_chain

    return _verify_chain(config, db_path=db_path)
