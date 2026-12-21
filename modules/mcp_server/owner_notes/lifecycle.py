"""Phase 2 commit and non-destructive rollback lifecycle for owner_notes."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, load_archetypes
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import file_lock
from modules.logic_vcs.bridge import (
    list_rollback_commits,
    record_owner_rollback_commit,
    resolve_rollback_source,
    sync_and_record_owner_commit,
)
from modules.logic_vcs.claims import (
    TERMINAL_CLAIM_STATUSES,
    apply_claims_ops_in_commit,
    get_claim,
)
from modules.logic_vcs.vocab import LogicVcsError

from .common import (
    OwnerNotesError,
    _CONFIRMED_ARCHETYPE_RE,
    _VALID_ARCHETYPES,
    _atomic_write,
    _history_dir,
    _proposals_dir,
    _resolve_note_target,
    _sha256_text,
)
from .proposals import _supersede_pending_proposals
from .reader import build_theme_notes_summary, find_affected_tickers_for_scope


def _apply_commit_hooks(
    config: AppConfig,
    *,
    target: dict[str, Any],
    note_path: Path,
    current_md: str | None,
    proposal: dict[str, Any],
) -> dict[str, Any]:
    """Execute atomic note write + archetype sync + logic_vcs commit (seam for RFC-002)."""
    arch_to_sync = proposal.get("confirmed_archetype_to_sync") or proposal.get("requested_archetype")
    valid_arch = set(load_archetypes(config).keys()) | set(_VALID_ARCHETYPES)
    sync_arch = (
        arch_to_sync
        if (target["scope"] == "ticker" and target["ticker"] and arch_to_sync in valid_arch)
        else None
    )
    claims_ops = proposal.get("claims_ops") or []
    for raw_op in claims_ops:
        ref_id = raw_op.get("supersedes_claim_id") or raw_op.get("claim_id")
        if ref_id:
            existing_clm = get_claim(config, str(ref_id))
            if existing_clm is None:
                raise OwnerNotesError(f"Referenced claim not found: {ref_id}")
            if existing_clm["status"] in TERMINAL_CLAIM_STATUSES:
                raise OwnerNotesError(
                    f"Referenced claim {ref_id} is already in terminal status {existing_clm['status']!r}"
                )
    vcs_res = sync_and_record_owner_commit(
        config,
        scope=target["scope"],
        target_id=target["target_id"],
        prev_md=current_md,
        new_md=proposal["proposed_content"],
        proposal=proposal,
        note_path=note_path,
        archetype_to_sync=sync_arch,
    )
    if claims_ops:
        vcs_res["claims_result"] = apply_claims_ops_in_commit(
            config,
            commit_id=vcs_res["logic_commit_id"],
            scope=target["scope"],
            target_id=target["target_id"],
            claims_ops=claims_ops,
        )
    return vcs_res


def commit_owner_note_update(
    config: AppConfig,
    *,
    proposal_id: str,
    confirmed: bool = False,
) -> dict[str, Any]:
    """
    第二阶段（确认落盘）：
    仅当 confirmed=True 时备份旧快照到 _history/ 并原子更新正式驾驶舱文件（支持 ticker / macro / theme）。
    """
    if confirmed is not True:
        raise OwnerNotesError(
            "安全门禁拦截：confirmed 必须显式为 True（且经过 Owner 口头确认）才允许修改正式驾驶舱文件。"
        )
    pid_clean = proposal_id.strip()
    if ".." in pid_clean or not re.fullmatch(r"prop_[A-Za-z0-9._-]+_[a-f0-9]+", pid_clean):
        raise OwnerNotesError(f"非法 proposal_id 格式: {proposal_id!r}")

    p_path = _proposals_dir(config) / f"{pid_clean}.json"
    if not p_path.is_file():
        raise OwnerNotesError(f"找不到变更提案 {proposal_id}")

    proposal = json.loads(p_path.read_text(encoding="utf-8"))
    if proposal.get("status") != "pending":
        if proposal.get("status") == "superseded" and proposal.get("superseded_by"):
            raise OwnerNotesError(
                f"提案 {proposal_id} 已被更新提案 {proposal['superseded_by']} 取代（superseded），请改用最新提案提交"
            )
        raise OwnerNotesError(f"提案 {proposal_id} 状态为 {proposal.get('status')!r}，不可重复提交")

    target = _resolve_note_target(
        config,
        scope=str(proposal.get("scope") or "ticker"),
        ticker=proposal.get("ticker"),
        theme_id=proposal.get("theme_id"),
    )
    note_path: Path = target["note_path"]
    with file_lock(config.owner_notes_dir / f".{target['history_prefix']}lock"):
        proposal = json.loads(p_path.read_text(encoding="utf-8"))
        if proposal.get("status") != "pending":
            if proposal.get("status") == "superseded" and proposal.get("superseded_by"):
                raise OwnerNotesError(
                    f"提案 {proposal_id} 已被更新提案 {proposal['superseded_by']} 取代（superseded），请改用最新提案提交"
                )
            raise OwnerNotesError(f"提案 {proposal_id} 状态为 {proposal.get('status')!r}，不可重复提交")

        current_md = note_path.read_text(encoding="utf-8") if note_path.is_file() else None
        if _sha256_text(current_md or "") != proposal["base_sha256"]:
            raise OwnerNotesError(
                f"{note_path.name} 在提案生成后已被外部改动（SHA-256 冲突），请重新生成提案避免覆盖人工编辑"
            )

        backup_path_str: str | None = None
        if current_md is not None:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            backup_path = _history_dir(config) / f"{target['history_prefix']}{ts}_{pid_clean[-6:]}.md"
            _atomic_write(backup_path, current_md)
            backup_path_str = str(backup_path)

        vcs_res = _apply_commit_hooks(
            config, target=target, note_path=note_path, current_md=current_md, proposal=proposal
        )
        proposal["status"] = "committed"
        proposal["committed_at"] = utc_now_iso()
        proposal["backup_snapshot"] = backup_path_str
        proposal["logic_commit_id"] = vcs_res["logic_commit_id"]
        _atomic_write(p_path, json.dumps(proposal, ensure_ascii=False, indent=2) + "\n")
        _supersede_pending_proposals(
            config,
            scope=target["scope"],
            target_id=target["target_id"],
            superseded_by=pid_clean,
            exclude_proposal_id=pid_clean,
        )

    resp: dict[str, Any] = {
        "status": "committed",
        "proposal_id": pid_clean,
        "scope": target["scope"],
        "target_id": target["target_id"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "action_type": proposal["action_type"],
        "note_path": str(note_path),
        "backup_snapshot": backup_path_str,
        "committed_at": proposal["committed_at"],
        "logic_commit_id": vcs_res["logic_commit_id"],
        "upstream_refs": vcs_res["upstream_refs"],
    }
    if "claims_result" in vcs_res:
        resp["claims_result"] = vcs_res["claims_result"]
    if target["scope"] in ("macro", "theme"):
        resp["affected_tickers"] = find_affected_tickers_for_scope(
            config, scope=target["scope"], theme_id=target["theme_id"]
        )
    if target["scope"] == "macro":
        resp["theme_notes_summary"] = build_theme_notes_summary(config)
    return resp


def rollback_owner_note(
    config: AppConfig,
    *,
    ticker: str = "",
    scope: str = "ticker",
    theme_id: str | None = None,
    snapshot_filename: str | None = None,
    commit_id: str | None = None,
    confirmed: bool = False,
) -> dict[str, Any]:
    """查看 _history/ 历史快照或将指定层级驾驶舱文件回退到指定备份（默认 Dry-Run 列出备份）。"""
    target = _resolve_note_target(config, scope=scope, ticker=ticker, theme_id=theme_id)
    prefix = target["history_prefix"]
    hist_dir = _history_dir(config)
    snap_name_re = re.compile(
        rf"^{re.escape(prefix)}\d{{8}}_\d{{6}}_(?:[a-f0-9]+|pre_rollback)\.md$"
    )
    snapshots = (
        sorted(
            (p for p in hist_dir.iterdir() if p.is_file() and snap_name_re.fullmatch(p.name)),
            reverse=True,
        )
        if hist_dir.is_dir()
        else []
    )
    available_commits = list_rollback_commits(config, scope=target["scope"], target_id=target["target_id"])
    if not snapshots and not available_commits:
        raise OwnerNotesError(f"{target['target_id']} 尚无历史快照可回退")

    if not confirmed:
        return {
            "status": "dry_run_preview",
            "scope": target["scope"],
            "target_id": target["target_id"],
            "ticker": target["ticker"],
            "theme_id": target["theme_id"],
            "available_snapshots": [
                {"filename": p.name, "size_bytes": p.stat().st_size} for p in snapshots[:15]
            ],
            "available_commits": available_commits,
            "next_step_instruction": "如需回退，请指定 commit_id 或 snapshot_filename（不传默认最近一版快照）并确认 confirmed=True。",
        }

    try:
        restored_content, restored_from_label = resolve_rollback_source(
            config,
            scope=target["scope"],
            target_id=target["target_id"],
            hist_dir=hist_dir,
            snap_name_re=snap_name_re,
            snapshots=snapshots,
            snapshot_filename=snapshot_filename,
            commit_id=commit_id,
        )
    except LogicVcsError as exc:
        raise OwnerNotesError(str(exc)) from exc

    note_path: Path = target["note_path"]
    with file_lock(config.owner_notes_dir / f".{prefix}lock"):
        prev_md = note_path.read_text(encoding="utf-8") if note_path.is_file() else None
        if prev_md is not None:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            _atomic_write(hist_dir / f"{prefix}{ts}_pre_rollback.md", prev_md)
        arch_match = _CONFIRMED_ARCHETYPE_RE.search(restored_content)
        valid_arch = set(load_archetypes(config).keys()) | set(_VALID_ARCHETYPES)
        sync_arch = (
            arch_match.group(1)
            if (target["scope"] == "ticker" and target["ticker"] and arch_match and arch_match.group(1) in valid_arch)
            else None
        )
        vcs_rb = record_owner_rollback_commit(
            config,
            scope=target["scope"],
            target_id=target["target_id"],
            prev_md=prev_md,
            restored_md=restored_content,
            restored_from=restored_from_label,
            reverted_commit_id=commit_id,
            note_path=note_path,
            archetype_to_sync=sync_arch,
        )
    return {
        "status": "rolled_back",
        "scope": target["scope"],
        "target_id": target["target_id"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "restored_from": restored_from_label,
        "logic_commit_id": vcs_rb["logic_commit_id"],
        "note_path": str(note_path),
    }
