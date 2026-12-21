"""Branch ref tags and non-destructive revert helpers for Logic VCS."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import file_lock

from .clock import ClockProtocol, ensure_clock, format_utc_iso
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path, vcs_lock_path
from .store import record_commit
from .vocab import DEFAULT_BRANCH, LogicVcsError, normalize_scope_target, validate_branch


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
    norm_branch = validate_branch(branch)
    clean_cid = target_commit_id.strip()
    conn = get_vcs_connection(config, db_path=db_path, read_only=True)
    try:
        row = conn.execute(
            "SELECT c.commit_id, c.scope, c.target_id, c.branch, c.archetype, c.risk_traits_json, "
            "c.linked_themes_json, b.content FROM logic_commits c "
            "JOIN logic_blobs b ON b.blob_hash = c.blob_hash WHERE c.commit_id = ?",
            (clean_cid,),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        raise LogicVcsError(f"Target commit not found: {clean_cid}")
    if (row["scope"], row["target_id"], row["branch"]) != (norm_scope, norm_target, norm_branch):
        raise LogicVcsError(
            f"Commit {clean_cid} belongs to {row['scope']}:{row['target_id']}@{row['branch']}, "
            f"not {norm_scope}:{norm_target}@{norm_branch}"
        )
    return record_commit(
        config,
        scope=norm_scope,
        target_id=norm_target,
        content=str(row["content"]),
        action_type="revert",
        commit_message=commit_message or f"Revert to commit {clean_cid[:10]}",
        source_channel="revert",
        branch=norm_branch,
        reverted_commit_id=clean_cid,
        archetype=row["archetype"],
        risk_traits=json.loads(row["risk_traits_json"]) if row["risk_traits_json"] else None,
        linked_themes=json.loads(row["linked_themes_json"]) if row["linked_themes_json"] else None,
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
    created_at = format_utc_iso(clk.wall_now_utc())

    with file_lock(vcs_lock_path(config, resolved_db)):
        init_vcs_db(config, db_path=resolved_db, clock=clk, _lock_held=True)
        conn = get_vcs_connection(config, db_path=resolved_db)
        try:
            if conn.execute("SELECT 1 FROM logic_tags WHERE tag_name = ?", (clean_tag,)).fetchone():
                raise LogicVcsError(f"Tag already exists: {clean_tag}")

            if scope is None or not str(scope).strip():
                if (target_id and str(target_id).strip()) or (commit_id and str(commit_id).strip()):
                    raise LogicVcsError(
                        "scope is required when target_id or commit_id is provided for a tag"
                    )
                rows = conn.execute(
                    "SELECT scope, target_id, head_commit_id FROM logic_refs "
                    "WHERE branch = ? ORDER BY scope, target_id",
                    (norm_branch,),
                ).fetchall()
                heads = {f"{r['scope']}:{r['target_id']}": str(r["head_commit_id"]) for r in rows}
                conn.execute(
                    "INSERT INTO logic_tags (tag_name, scope, target_id, commit_id, snapshot_heads_json, note, created_at) "
                    "VALUES (?, NULL, NULL, NULL, ?, ?, ?)",
                    (clean_tag, json.dumps(heads, sort_keys=True, ensure_ascii=False), note, created_at),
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
            if commit_id and commit_id.strip():
                clean_cid = commit_id.strip()
                c_row = conn.execute(
                    "SELECT commit_id, scope, target_id FROM logic_commits WHERE commit_id = ?",
                    (clean_cid,),
                ).fetchone()
                if c_row is None:
                    raise LogicVcsError(f"Commit not found for tag: {clean_cid}")
                if c_row["scope"] != norm_scope or c_row["target_id"] != norm_target:
                    raise LogicVcsError(
                        f"Commit {clean_cid} belongs to {c_row['scope']}:{c_row['target_id']}, "
                        f"not {norm_scope}:{norm_target}"
                    )
                resolved_cid = str(c_row["commit_id"])
            else:
                r_row = conn.execute(
                    "SELECT head_commit_id FROM logic_refs WHERE scope=? AND target_id=? AND branch=?",
                    (norm_scope, norm_target, norm_branch),
                ).fetchone()
                if r_row is None:
                    raise LogicVcsError(
                        f"No HEAD commit found for {norm_scope}:{norm_target} on {norm_branch}"
                    )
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
