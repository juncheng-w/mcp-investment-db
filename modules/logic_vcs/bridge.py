"""Thin integration bridge between modules/mcp_server/owner_notes.py and modules/logic_vcs."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .clock import ClockProtocol, ensure_clock
from .context_capture import capture_context_snapshot, extract_note_metadata
from .queries import get_commit_detail, get_commit_log, get_head_commit
from .schema import init_vcs_db
from .store import DISPLAY_TITLE_MAX_CHARS, compute_blob_hash, record_commit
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
    norm_title = None
    if display_title is not None and str(display_title).strip():
        norm_title = str(display_title).strip()[:DISPLAY_TITLE_MAX_CHARS]
    return {
        "driver_category": validate_vocab_value("driver_category", driver_category, required=False, vocab=vocab),
        "stance": validate_vocab_value("stance", stance, required=False, vocab=vocab),
        "confidence": validate_vocab_value("confidence", confidence, required=False, vocab=vocab),
        "holding_horizon": validate_vocab_value("holding_horizon", holding_horizon, required=False, vocab=vocab),
        "next_review_date": validate_iso_date(next_review_date, "next_review_date"),
        "display_title": norm_title,
    }


def _auto_sync_if_drifted(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    prev_md: str | None,
    branch: str,
    db_path: Path | None,
    clock: ClockProtocol,
) -> str | None:
    """If existing workspace note differs from HEAD, commit it as manual_sync to prevent chain gaps."""
    if prev_md is None:
        return None
    head = get_head_commit(config, scope=scope, target_id=target_id, branch=branch, db_path=db_path)
    prev_hash = compute_blob_hash(prev_md)
    if head is not None and head["blob_hash"] == prev_hash:
        return None
    meta = extract_note_metadata(scope, prev_md)
    snap = capture_context_snapshot(
        config,
        scope=scope,
        target_id=target_id,
        effective_date=clock.as_of_date(),
        is_backfilled=False,
        clock=clock,
    )
    rec = record_commit(
        config,
        scope=scope,
        target_id=target_id,
        content=prev_md,
        action_type="create" if head is None else "revise",
        commit_message="Auto-sync pre-existing workspace note before MCP change",
        source_channel="manual_sync",
        branch=branch,
        archetype=meta["archetype"],
        risk_traits=meta["risk_traits"],
        linked_themes=meta["linked_themes"],
        is_backfilled=False,
        context_snapshot=snap,
        db_path=db_path,
        clock=clock,
    )
    return str(rec["commit_id"])


def sync_and_record_owner_commit(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    prev_md: str | None,
    new_md: str,
    proposal: dict[str, Any],
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Record an MCP owner-note commit into logic_vcs, auto-syncing manual edits first if needed."""
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    init_vcs_db(config, db_path=db_path, clock=clk)

    auto_synced_id = _auto_sync_if_drifted(
        config,
        scope=norm_scope,
        target_id=norm_target,
        prev_md=prev_md,
        branch=branch,
        db_path=db_path,
        clock=clk,
    )
    meta = extract_note_metadata(norm_scope, new_md)
    vcs_meta = proposal.get("vcs_meta") if isinstance(proposal.get("vcs_meta"), dict) else {}
    snap = capture_context_snapshot(
        config,
        scope=norm_scope,
        target_id=norm_target,
        effective_date=clk.as_of_date(),
        is_backfilled=False,
        clock=clk,
    )
    rec = record_commit(
        config,
        scope=norm_scope,
        target_id=norm_target,
        content=new_md,
        action_type=str(proposal.get("action_type") or "revise"),
        commit_message=str(proposal.get("reason_summary") or "Owner note update"),
        source_channel="mcp_commit",
        branch=branch,
        proposal_id=str(proposal.get("proposal_id") or "") or None,
        display_title=vcs_meta.get("display_title"),
        driver_category=vcs_meta.get("driver_category"),
        stance=vcs_meta.get("stance"),
        confidence=vcs_meta.get("confidence"),
        holding_horizon=vcs_meta.get("holding_horizon"),
        next_review_date=vcs_meta.get("next_review_date"),
        archetype=meta["archetype"],
        risk_traits=meta["risk_traits"],
        linked_themes=meta["linked_themes"],
        is_backfilled=False,
        context_snapshot=snap,
        db_path=db_path,
        clock=clk,
    )
    return {
        "logic_commit_id": rec["commit_id"],
        "upstream_refs": rec["upstream_refs"],
        "auto_synced_commit_id": auto_synced_id,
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
    detail = get_commit_detail(config, commit_id, db_path=db_path)
    if detail is None:
        raise LogicVcsError(f"找不到指定逻辑提交: {commit_id}")
    if detail["scope"] != norm_scope or detail["target_id"] != norm_target:
        raise LogicVcsError(
            f"提交 {commit_id} 属于 {detail['scope']}:{detail['target_id']}，与目标 {norm_scope}:{norm_target} 不一致"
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
    if commit_id:
        return (
            resolve_revert_commit_content(config, scope=scope, target_id=target_id, commit_id=commit_id),
            f"commit:{commit_id}",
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
    branch: str = DEFAULT_BRANCH,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Record a non-destructive revert commit when rolling back an owner note."""
    clk = ensure_clock(clock)
    norm_scope, norm_target = normalize_scope_target(scope, target_id)
    init_vcs_db(config, db_path=db_path, clock=clk)

    auto_synced_id = _auto_sync_if_drifted(
        config,
        scope=norm_scope,
        target_id=norm_target,
        prev_md=prev_md,
        branch=branch,
        db_path=db_path,
        clock=clk,
    )
    resolved_reverted = reverted_commit_id
    if not resolved_reverted:
        target_hash = compute_blob_hash(restored_md)
        for item in get_commit_log(
            config, scope=norm_scope, target_id=norm_target, branch=branch, limit=100, db_path=db_path
        ):
            if item["blob_hash"] == target_hash:
                resolved_reverted = str(item["commit_id"])
                break

    meta = extract_note_metadata(norm_scope, restored_md)
    snap = capture_context_snapshot(
        config,
        scope=norm_scope,
        target_id=norm_target,
        effective_date=clk.as_of_date(),
        is_backfilled=False,
        clock=clk,
    )
    rec = record_commit(
        config,
        scope=norm_scope,
        target_id=norm_target,
        content=restored_md,
        action_type="revert",
        commit_message=f"Rollback restored from {restored_from}",
        source_channel="revert",
        branch=branch,
        reverted_commit_id=resolved_reverted,
        archetype=meta["archetype"],
        risk_traits=meta["risk_traits"],
        linked_themes=meta["linked_themes"],
        is_backfilled=False,
        context_snapshot=snap,
        db_path=db_path,
        clock=clk,
    )
    return {
        "logic_commit_id": rec["commit_id"],
        "reverted_commit_id": resolved_reverted,
        "upstream_refs": rec["upstream_refs"],
        "auto_synced_commit_id": auto_synced_id,
    }
