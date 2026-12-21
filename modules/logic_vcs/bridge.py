"""Thin atomic integration bridge between owner_notes.py and modules/logic_vcs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, get_db_connection
from modules.core_store.manifest import atomic_write_text

from .clock import ClockProtocol, ensure_clock, format_utc_iso
from .context_capture import capture_context_snapshot, extract_note_metadata
from .queries import get_commit_detail, get_commit_log, get_head_commit
from .schema import get_vcs_connection, init_vcs_db, resolve_vcs_db_path
from .store import compute_blob_hash, record_commits_batch, validate_display_title
from .vocab import (
    DEFAULT_BRANCH,
    LogicVcsError,
    load_vocab,
    normalize_scope_target,
    validate_iso_date,
    validate_vocab_value,
)


def validate_and_pack_vcs_metadata(
    config: AppConfig,
    *,
    driver_category: str | None = None,
    stance: str | None = None,
    confidence: str | None = None,
    holding_horizon: str | None = None,
    next_review_date: str | None = None,
    display_title: str | None = None,
) -> dict[str, Any]:
    """Validate optional RFC-001 metadata fields against contracts/logic_vcs_vocab.json."""
    vocab = load_vocab(config)
    return {
        "driver_category": validate_vocab_value("driver_category", driver_category, required=False, vocab=vocab),
        "stance": validate_vocab_value("stance", stance, required=False, vocab=vocab),
        "confidence": validate_vocab_value("confidence", confidence, required=False, vocab=vocab),
        "holding_horizon": validate_vocab_value("holding_horizon", holding_horizon, required=False, vocab=vocab),
        "next_review_date": validate_iso_date(next_review_date, "next_review_date"),
        "display_title": validate_display_title(display_title),
    }


def _build_presync_spec_if_drifted(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    prev_md: str | None,
    branch: str,
    db_path: Path | None,
    clock: ClockProtocol,
) -> dict[str, Any] | None:
    if prev_md is None:
        return None
    head = get_head_commit(config, scope=scope, target_id=target_id, branch=branch, db_path=db_path)
    if head is not None and head["blob_hash"] == compute_blob_hash(prev_md):
        return None
    meta = extract_note_metadata(scope, prev_md)
    snap = capture_context_snapshot(
        config, scope=scope, target_id=target_id, effective_date=clock.as_of_date(), is_backfilled=False, clock=clock
    )
    return {
        "scope": scope,
        "target_id": target_id,
        "content": prev_md,
        "action_type": "create" if head is None else "revise",
        "commit_message": "Auto-sync pre-existing workspace note before MCP change",
        "source_channel": "manual_sync",
        "branch": branch,
        "archetype": meta["archetype"],
        "risk_traits": meta["risk_traits"],
        "linked_themes": meta["linked_themes"],
        "is_backfilled": False,
        "context_snapshot": snap,
    }


def _find_commit_id_by_blob(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    branch: str,
    blob_hash: str,
    db_path: Path | None,
) -> str | None:
    resolved = resolve_vcs_db_path(config, db_path)
    if not resolved.is_file():
        return None
    conn = get_vcs_connection(config, db_path=resolved, read_only=True)
    try:
        row = conn.execute(
            "SELECT commit_id FROM logic_commits WHERE scope=? AND target_id=? AND branch=? AND blob_hash=? "
            "ORDER BY committed_at DESC, rowid DESC LIMIT 1",
            (scope, target_id, branch, blob_hash),
        ).fetchone()
        return str(row["commit_id"]) if row else None
    finally:
        conn.close()


def _snapshot_company_archetype(config: AppConfig, ticker: str) -> dict[str, Any] | None:
    conn = get_db_connection(config)
    try:
        row = conn.execute(
            "SELECT archetype, archetype_confirmed_by_owner, updated_at FROM companies WHERE ticker = ?",
            (ticker,),
        ).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def _restore_company_archetype(config: AppConfig, ticker: str, prev: dict[str, Any] | None) -> None:
    if prev is None:
        return
    conn = get_db_connection(config)
    try:
        conn.execute(
            "UPDATE companies SET archetype = ?, archetype_confirmed_by_owner = ?, updated_at = ? WHERE ticker = ?",
            (prev["archetype"], prev["archetype_confirmed_by_owner"], prev["updated_at"], ticker),
        )
        conn.commit()
    finally:
        conn.close()


def _sync_company_archetype(config: AppConfig, ticker: str, archetype: str, updated_at: str) -> None:
    conn = get_db_connection(config)
    try:
        conn.execute(
            "UPDATE companies SET archetype = ?, archetype_confirmed_by_owner = 1, updated_at = ? WHERE ticker = ?",
            (archetype, updated_at, ticker),
        )
        conn.commit()
    finally:
        conn.close()


def sync_and_record_owner_commit(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    prev_md: str | None,
    new_md: str,
    proposal: dict[str, Any],
    note_path: Path | None = None,
    archetype_to_sync: str | None = None,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Record owner commit atomically with optional pre-sync & compensating restore on VCS error."""
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    init_vcs_db(config, db_path=db_path, clock=clk)

    presync_spec = _build_presync_spec_if_drifted(
        config, scope=norm_scope, target_id=norm_target, prev_md=prev_md, branch=branch, db_path=db_path, clock=clk
    )
    meta = extract_note_metadata(norm_scope, new_md)
    vcs_meta = proposal.get("vcs_meta") if isinstance(proposal.get("vcs_meta"), dict) else {}
    snap = capture_context_snapshot(
        config, scope=norm_scope, target_id=norm_target, effective_date=clk.as_of_date(), is_backfilled=False, clock=clk
    )
    main_spec: dict[str, Any] = {
        "scope": norm_scope,
        "target_id": norm_target,
        "content": new_md,
        "action_type": str(proposal.get("action_type") or "revise"),
        "commit_message": str(proposal.get("reason_summary") or "Owner note update"),
        "source_channel": "mcp_commit",
        "branch": branch,
        "proposal_id": str(proposal.get("proposal_id") or "") or None,
        "display_title": vcs_meta.get("display_title"),
        "driver_category": vcs_meta.get("driver_category"),
        "stance": vcs_meta.get("stance"),
        "confidence": vcs_meta.get("confidence"),
        "holding_horizon": vcs_meta.get("holding_horizon"),
        "next_review_date": vcs_meta.get("next_review_date"),
        "archetype": meta["archetype"],
        "risk_traits": meta["risk_traits"],
        "linked_themes": meta["linked_themes"],
        "is_backfilled": False,
        "context_snapshot": snap,
    }
    specs = [presync_spec, main_spec] if presync_spec is not None else [main_spec]
    prev_arch_row = (
        _snapshot_company_archetype(config, norm_target)
        if (norm_scope == "ticker" and archetype_to_sync)
        else None
    )
    if note_path is not None:
        atomic_write_text(note_path, new_md)
    if norm_scope == "ticker" and archetype_to_sync:
        _sync_company_archetype(config, norm_target, archetype_to_sync, format_utc_iso(clk.wall_now_utc()))
    try:
        recs = record_commits_batch(config, specs, db_path=db_path, clock=clk)
    except Exception:
        if note_path is not None:
            if prev_md is None:
                note_path.unlink(missing_ok=True)
            else:
                atomic_write_text(note_path, prev_md)
        if norm_scope == "ticker" and archetype_to_sync:
            _restore_company_archetype(config, norm_target, prev_arch_row)
        raise

    main_rec = recs[-1]
    return {
        "logic_commit_id": main_rec["commit_id"],
        "upstream_refs": main_rec["upstream_refs"],
        "auto_synced_commit_id": recs[0]["commit_id"] if presync_spec is not None else None,
    }


def list_rollback_commits(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    limit: int = 15,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    logs = get_commit_log(
        config, scope=norm_scope, target_id=norm_target, branch=branch, limit=limit, db_path=db_path
    )
    return [
        {
            "commit_id": item["commit_id"],
            "effective_date": item["effective_date"],
            "action_type": item["action_type"],
            "source_channel": item["source_channel"],
            "commit_message": item["commit_message"],
            "is_backfilled": item["is_backfilled"],
        }
        for item in logs
    ]


def resolve_revert_commit_content(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    commit_id: str,
    db_path: Path | None = None,
) -> str:
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    clean_cid = commit_id.strip()
    detail = get_commit_detail(config, clean_cid, db_path=db_path)
    if detail is None:
        raise LogicVcsError(f"找不到指定逻辑提交: {clean_cid}")
    if detail["scope"] != norm_scope or detail["target_id"] != norm_target:
        raise LogicVcsError(
            f"提交 {clean_cid} 属于 {detail['scope']}:{detail['target_id']}，与目标 {norm_scope}:{norm_target} 不一致"
        )
    return str(detail["content"])


def resolve_rollback_source(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    hist_dir: Path,
    snap_name_re: Any,
    snapshots: list[Path],
    snapshot_filename: str | None,
    commit_id: str | None,
) -> tuple[str, str]:
    """Resolve (restored_content, restored_from_label) from commit_id or legacy _history/ snapshot."""
    if commit_id and commit_id.strip():
        clean_cid = commit_id.strip()
        return (
            resolve_revert_commit_content(config, scope=scope, target_id=target_id, commit_id=clean_cid),
            f"commit:{clean_cid}",
        )
    if snapshot_filename:
        cand = Path(snapshot_filename).name
        if not snap_name_re.fullmatch(cand):
            raise LogicVcsError(f"找不到有效历史快照: {snapshot_filename}")
        target_snap = hist_dir / cand
    elif snapshots:
        target_snap = snapshots[0]
    else:
        raise LogicVcsError(f"{target_id} 尚无 _history 快照，请指定 commit_id 回退")
    if not target_snap.is_file():
        raise LogicVcsError(f"找不到有效历史快照: {snapshot_filename}")
    return target_snap.read_text(encoding="utf-8"), target_snap.name


def record_owner_rollback_commit(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    prev_md: str | None,
    restored_md: str,
    restored_from: str,
    reverted_commit_id: str | None = None,
    note_path: Path | None = None,
    archetype_to_sync: str | None = None,
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Record non-destructive revert commit atomically with compensating restore on VCS failure."""
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    init_vcs_db(config, db_path=db_path, clock=clk)

    presync_spec = _build_presync_spec_if_drifted(
        config, scope=norm_scope, target_id=norm_target, prev_md=prev_md, branch=branch, db_path=db_path, clock=clk
    )
    resolved_reverted = reverted_commit_id.strip() if (reverted_commit_id and reverted_commit_id.strip()) else None
    if not resolved_reverted:
        resolved_reverted = _find_commit_id_by_blob(
            config, scope=norm_scope, target_id=norm_target, branch=branch,
            blob_hash=compute_blob_hash(restored_md), db_path=db_path,
        )
    meta = extract_note_metadata(norm_scope, restored_md)
    snap = capture_context_snapshot(
        config, scope=norm_scope, target_id=norm_target, effective_date=clk.as_of_date(), is_backfilled=False, clock=clk
    )
    revert_spec: dict[str, Any] = {
        "scope": norm_scope,
        "target_id": norm_target,
        "content": restored_md,
        "action_type": "revert",
        "commit_message": f"Rollback restored from {restored_from}",
        "source_channel": "revert",
        "branch": branch,
        "reverted_commit_id": resolved_reverted,
        "archetype": meta["archetype"],
        "risk_traits": meta["risk_traits"],
        "linked_themes": meta["linked_themes"],
        "is_backfilled": False,
        "context_snapshot": snap,
    }
    specs = [presync_spec, revert_spec] if presync_spec is not None else [revert_spec]
    prev_arch_row = (
        _snapshot_company_archetype(config, norm_target)
        if (norm_scope == "ticker" and archetype_to_sync)
        else None
    )
    if note_path is not None:
        atomic_write_text(note_path, restored_md)
    if norm_scope == "ticker" and archetype_to_sync:
        _sync_company_archetype(config, norm_target, archetype_to_sync, format_utc_iso(clk.wall_now_utc()))
    try:
        recs = record_commits_batch(config, specs, db_path=db_path, clock=clk)
    except Exception:
        if note_path is not None:
            if prev_md is None:
                note_path.unlink(missing_ok=True)
            else:
                atomic_write_text(note_path, prev_md)
        if norm_scope == "ticker" and archetype_to_sync:
            _restore_company_archetype(config, norm_target, prev_arch_row)
        raise

    main_rec = recs[-1]
    return {
        "logic_commit_id": main_rec["commit_id"],
        "reverted_commit_id": resolved_reverted,
        "upstream_refs": main_rec["upstream_refs"],
        "auto_synced_commit_id": recs[0]["commit_id"] if presync_spec is not None else None,
    }
