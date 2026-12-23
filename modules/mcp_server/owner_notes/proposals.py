"""Phase 1 proposal generation and pending-proposal superseding for owner_notes."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, get_db_connection, load_archetypes
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import file_lock
from modules.logic_vcs.bridge import validate_and_pack_vcs_metadata
from modules.logic_vcs.claims import validate_claims_ops
from modules.logic_vcs.entity_view import classify_lifecycle_mode
from modules.logic_vcs.vocab import LogicVcsError

from .common import (
    ALLOWED_ACTION_TYPES,
    ALLOWED_PATCH_MODES,
    OwnerNotesError,
    _ACTION_LABELS,
    _CONFIRMED_ARCHETYPE_RE,
    _VALID_ARCHETYPES,
    _atomic_write,
    _extract_existing_linked_themes,
    _extract_existing_risk_traits,
    _normalize_linked_themes_input,
    _normalize_risk_traits_input,
    _proposals_dir,
    _resolve_note_target,
    _sha256_text,
)
from .reader import build_theme_notes_summary, find_affected_tickers_for_scope
from .render import (
    _apply_section_edits,
    _build_unified_diff,
    _extract_scope_section_bodies,
    _merge_section_body,
    _render_macro_note_markdown,
    _render_theme_note_markdown,
    _render_ticker_note_markdown,
)


def _supersede_pending_proposals(
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    superseded_by: str,
    exclude_proposal_id: str | None = None,
) -> list[str]:
    """将同一目标下更早的 pending 提案自动标为 superseded，防止多轮修改后误提交旧 proposal_id。"""
    p_dir = _proposals_dir(config)
    if not p_dir.is_dir():
        return []
    superseded_ids: list[str] = []
    now_iso = utc_now_iso()
    for p_path in sorted(p_dir.glob("prop_*.json")):
        try:
            doc = json.loads(p_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(doc, dict) or doc.get("status") != "pending":
            continue
        pid = str(doc.get("proposal_id") or "")
        if not pid or pid == exclude_proposal_id:
            continue
        if doc.get("scope") != scope or doc.get("target_id") != target_id:
            continue
        doc["status"] = "superseded"
        doc["superseded_by"] = superseded_by
        doc["superseded_at"] = now_iso
        _atomic_write(p_path, json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        superseded_ids.append(pid)
    return superseded_ids


def _build_claims_ops_preview(
    validated_ops: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    previews: list[dict[str, Any]] = []
    for spec in validated_ops:
        item = dict(spec)
        if spec.get("claim_type"):
            item["lifecycle_mode"] = classify_lifecycle_mode(
                spec.get("claim_type"), spec.get("horizon_precision")
            )
        previews.append(item)
    return previews


def _build_claims_only_diff_preview(
    claims_ops_preview: list[dict[str, Any]],
) -> str:
    lines = ["[claims_ops only — markdown body unchanged]"]
    for item in claims_ops_preview:
        op = str(item.get("op") or "")
        mode = item.get("lifecycle_mode")
        label = item.get("short_label") or item.get("claim_id") or item.get("supersedes_claim_id") or ""
        bits: list[str] = [op]
        if mode:
            bits.append(f"mode={mode}")
        if label:
            bits.append(str(label))
        if item.get("horizon_end_date"):
            bits.append(f"end={item['horizon_end_date']}")
        if item.get("review_date"):
            bits.append(f"review={item['review_date']}")
        if item.get("status"):
            bits.append(f"status={item['status']}")
        lines.append("+ " + " | ".join(bits))
    return "\n".join(lines)


def _build_proposal_payload(
    *,
    proposal_id: str,
    target: dict[str, Any],
    norm_archetype: str | None,
    confirmed_archetype_to_sync: str | None,
    act: str,
    mode: str,
    reason_summary: str,
    base_sha256: str,
    diff_preview: str,
    diff_stats: dict[str, int],
    existing_md: str | None,
    proposed_md: str,
    vcs_meta: dict[str, Any],
    claims_ops: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build persisted proposal payload (with optional RFC-002 claims_ops)."""
    payload: dict[str, Any] = {
        "schema_version": "1.2.0",
        "proposal_id": proposal_id,
        "status": "pending",
        "scope": target["scope"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "target_id": target["target_id"],
        "requested_archetype": norm_archetype,
        "confirmed_archetype_to_sync": confirmed_archetype_to_sync,
        "action_type": act,
        "patch_mode": mode,
        "reason_summary": reason_summary.strip(),
        "base_sha256": base_sha256,
        "created_at": utc_now_iso(),
        "diff_preview": diff_preview,
        "diff_stats": diff_stats,
        "existing_content": existing_md,
        "proposed_content": proposed_md,
        "vcs_meta": vcs_meta,
    }
    if claims_ops:
        payload["claims_ops"] = claims_ops
    return payload


def propose_owner_note_update(
    config: AppConfig,
    *,
    ticker: str = "",
    action_type: str,
    reason_summary: str,
    scope: str = "ticker",
    theme_id: str | None = None,
    investment_thesis_and_horizon: str | None = None,
    cycle_horizon_judgment: str | None = None,
    valuation_anchor_and_kill_criteria: str | None = None,
    core_positioning: str | None = None,
    linked_themes: list[str] | None = None,
    risk_traits: list[str] | None = None,
    archetype: str | None = None,
    patch_mode: str = "replace",
    section_edits: list[dict[str, str]] | None = None,
    driver_category: str | None = None,
    stance: str | None = None,
    confidence: str | None = None,
    holding_horizon: str | None = None,
    next_review_date: str | None = None,
    display_title: str | None = None,
    claims_ops: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """
    第一阶段（Dry-Run 预览）：
    生成三层驾驶舱（ticker / macro / theme）变更提案并暂存到 _proposals/，绝不改动正式文件。
    """
    target = _resolve_note_target(config, scope=scope, ticker=ticker, theme_id=theme_id)
    act = action_type.strip().lower()
    if act not in ALLOWED_ACTION_TYPES:
        raise OwnerNotesError(
            f"action_type 必须为 add / revise / overturn，收到: {action_type!r}"
        )
    mode = str(patch_mode or "replace").strip().lower()
    if mode not in ALLOWED_PATCH_MODES:
        raise OwnerNotesError(
            f"patch_mode 必须为 replace / append，收到: {patch_mode!r}"
        )
    if not reason_summary or not reason_summary.strip():
        raise OwnerNotesError("必须填写 reason_summary（说明为什么新增、修正或推翻原判断）")

    if section_edits is not None and not isinstance(section_edits, list):
        raise OwnerNotesError("section_edits 必须为对象数组")
    has_section_edits = bool(section_edits)

    # 新旧主判断字段互为兼容别名（优先新名 investment_thesis_and_horizon）
    main_judgment = (
        investment_thesis_and_horizon
        if investment_thesis_and_horizon is not None
        else cycle_horizon_judgment
    )
    norm_linked_themes = _normalize_linked_themes_input(linked_themes)
    norm_risk_traits = _normalize_risk_traits_input(risk_traits)
    norm_archetype: str | None = None
    if archetype is not None:
        if target["scope"] != "ticker":
            raise OwnerNotesError("archetype 参数仅适用于 scope='ticker' 的单标的笔记")
        norm_archetype = str(archetype).strip().lower()
        valid_archetypes = set(load_archetypes(config).keys()) | set(_VALID_ARCHETYPES)
        if norm_archetype not in valid_archetypes:
            raise OwnerNotesError(
                f"非法 archetype: {archetype!r}，允许值为: {', '.join(sorted(valid_archetypes))}"
            )

    if (
        main_judgment is None
        and valuation_anchor_and_kill_criteria is None
        and core_positioning is None
        and norm_linked_themes is None
        and norm_risk_traits is None
        and norm_archetype is None
        and not has_section_edits
        and not claims_ops
    ):
        raise OwnerNotesError(
            "至少需要提供 investment_thesis_and_horizon（或 cycle_horizon_judgment）、"
            "valuation_anchor_and_kill_criteria、core_positioning、linked_themes、risk_traits、archetype 或 section_edits 之一"
        )

    note_path: Path = target["note_path"]
    existing_md = note_path.read_text(encoding="utf-8") if note_path.is_file() else None
    base_sha256 = _sha256_text(existing_md or "")

    judg_body, kill_body = _extract_scope_section_bodies(existing_md, target["scope"])
    if has_section_edits:
        if existing_md is None:
            raise OwnerNotesError(
                "section_edits requires an existing note file; use patch_mode='replace' for new notes"
            )
        judg_body, kill_body = _apply_section_edits(judg_body, kill_body, section_edits or [])

    final_judgment = _merge_section_body(judg_body, main_judgment, mode)
    final_kill = _merge_section_body(kill_body, valuation_anchor_and_kill_criteria, mode)
    final_linked_themes = norm_linked_themes
    final_risk_traits = norm_risk_traits
    if target["scope"] == "ticker" and mode == "append" and existing_md is not None:
        if norm_linked_themes is not None:
            final_linked_themes = sorted(
                set(_extract_existing_linked_themes(existing_md)) | set(norm_linked_themes)
            )
        if norm_risk_traits is not None:
            final_risk_traits = sorted(
                set(_extract_existing_risk_traits(existing_md)) | set(norm_risk_traits)
            )

    is_claims_only_edit = (
        bool(claims_ops)
        and existing_md is not None
        and main_judgment is None
        and valuation_anchor_and_kill_criteria is None
        and core_positioning is None
        and norm_linked_themes is None
        and norm_risk_traits is None
        and norm_archetype is None
        and not has_section_edits
    )

    try:
        vcs_meta = validate_and_pack_vcs_metadata(
            config,
            driver_category=driver_category,
            stance=stance,
            confidence=confidence,
            holding_horizon=holding_horizon,
            next_review_date=next_review_date,
            display_title=display_title,
        )
        validated_claims_ops = validate_claims_ops(config, claims_ops)
    except LogicVcsError as exc:
        raise OwnerNotesError(str(exc)) from exc

    claims_ops_preview = (
        _build_claims_ops_preview(validated_claims_ops)
        if validated_claims_ops
        else []
    )

    if is_claims_only_edit and existing_md is not None:
        confirmed_archetype_to_sync = None
        proposed_md = existing_md
        diff_preview = _build_claims_only_diff_preview(claims_ops_preview)
        diff_stats: dict[str, int] = {
            "added_lines": 0,
            "removed_lines": 0,
            "claims_ops_count": len(validated_claims_ops),
        }
    else:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        history_line = f"- **`{today}` · [{_ACTION_LABELS[act]}]**：{reason_summary.strip()}"

        if target["scope"] == "ticker":
            norm_ticker = target["ticker"]
            conn = get_db_connection(config)
            try:
                row = conn.execute(
                    "SELECT company_name, archetype, archetype_confirmed_by_owner FROM companies WHERE ticker = ?",
                    (norm_ticker,),
                ).fetchone()
            finally:
                conn.close()
            company_name = row["company_name"] if row else None
            db_archetype = row["archetype"] if row else None
            confirmed_db_arch = (
                db_archetype if (row and row["archetype_confirmed_by_owner"] == 1) else None
            )
            existing_arch_m = _CONFIRMED_ARCHETYPE_RE.search(existing_md or "")
            existing_arch = (
                existing_arch_m.group(1)
                if existing_arch_m and existing_arch_m.group(1) != "待确认"
                else None
            )
            effective_archetype = norm_archetype or existing_arch or confirmed_db_arch
            confirmed_archetype_to_sync = norm_archetype or existing_arch
            proposed_md = _render_ticker_note_markdown(
                ticker=norm_ticker,
                company_name=company_name,
                archetype=effective_archetype,
                existing_md=existing_md,
                thesis_and_horizon=final_judgment,
                valuation_anchor_and_kill_criteria=final_kill,
                core_positioning=core_positioning,
                linked_themes=final_linked_themes,
                risk_traits=final_risk_traits,
                new_history_line=history_line,
            )
        elif target["scope"] == "macro":
            confirmed_archetype_to_sync = None
            proposed_md = _render_macro_note_markdown(
                existing_md=existing_md,
                macro_judgment=final_judgment,
                constraints_and_kill_criteria=final_kill,
                new_history_line=history_line,
            )
        else:
            confirmed_archetype_to_sync = None
            proposed_md = _render_theme_note_markdown(
                theme_id=target["theme_id"],
                existing_md=existing_md,
                theme_definition=core_positioning,
                theme_judgment=final_judgment,
                indicators_and_kill_criteria=final_kill,
                new_history_line=history_line,
            )

        diff_preview, diff_stats = _build_unified_diff(existing_md, proposed_md, note_path.name)

    proposal_id = f"{target['proposal_prefix']}{uuid.uuid4().hex[:10]}"
    proposal = _build_proposal_payload(
        proposal_id=proposal_id,
        target=target,
        norm_archetype=norm_archetype,
        confirmed_archetype_to_sync=confirmed_archetype_to_sync,
        act=act,
        mode=mode,
        reason_summary=reason_summary,
        base_sha256=base_sha256,
        diff_preview=diff_preview,
        diff_stats=diff_stats,
        existing_md=existing_md,
        proposed_md=proposed_md,
        vcs_meta=vcs_meta,
        claims_ops=validated_claims_ops,
    )
    p_path = _proposals_dir(config) / f"{proposal_id}.json"
    with file_lock(config.owner_notes_dir / f".{target['history_prefix']}lock"):
        _atomic_write(p_path, json.dumps(proposal, ensure_ascii=False, indent=2) + "\n")
        superseded_ids = _supersede_pending_proposals(
            config,
            scope=target["scope"],
            target_id=target["target_id"],
            superseded_by=proposal_id,
            exclude_proposal_id=proposal_id,
        )

    resp: dict[str, Any] = {
        "status": "pending_owner_confirmation",
        "proposal_id": proposal_id,
        "scope": target["scope"],
        "target_id": target["target_id"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "action_type": act,
        "action_label": _ACTION_LABELS[act],
        "patch_mode": mode,
        "note_path": str(note_path),
        "diff_preview": diff_preview,
        "diff_stats": diff_stats,
        "existing_content": existing_md or "(当前尚无个人笔记文件，将新建)",
        "proposed_content": proposed_md,
        "next_step_instruction": (
            "正式文件尚未修改。请向 Owner 展示以上 diff_preview（如为新建笔记或 Owner 要求查看全文，再附带 proposed_content）"
            "并征求明确同意；仅当 Owner 明确回复确认后，再调用 commit_owner_note_update(proposal_id, confirmed=True) 落盘。"
        ),
    }
    if claims_ops_preview:
        resp["claims_ops_preview"] = claims_ops_preview
    if superseded_ids:
        resp["superseded_proposals"] = superseded_ids
    if target["scope"] in ("macro", "theme"):
        resp["affected_tickers"] = find_affected_tickers_for_scope(
            config, scope=target["scope"], theme_id=target["theme_id"]
        )
    if target["scope"] == "macro":
        resp["theme_notes_summary"] = build_theme_notes_summary(config)
    return resp
