"""Cheap upstream drift triage and one-click confirm_review alignment (L2).

Workflow:
  1. 0-Token detection via logic_vcs.tick.run_logic_health_tick + diff_commits.
  2. 0-Token structural-only filter (timestamp/formatting/slim-migration-only diffs).
  3. Lightweight `triage` LLM check (privacy_scope='private') classifying remaining edges
     as NO_IMPACT (safe for one-click confirm_review) vs IMPACTED (requires human review).
  4. `align_drifted_entities` refreshes upstream_refs pointers via immutable confirm_review
     commits while preserving the note body and existing head_commit metadata verbatim.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.manifest import atomic_write_text
from modules.logic_vcs import (
    ClockProtocol,
    build_entity_view,
    diff_commits,
    ensure_clock,
    get_head_commit,
    human_save_entity_note,
    run_logic_health_tick,
)
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses

_META_UPDATED_LINE_RE = re.compile(r"^\s*-\s*\*\*最后确认更新时间\*\*")
_STRUCTURAL_TITLE_HINTS: tuple[str, ...] = ("瘦身：拆入三态生命周期", "拆入三态生命周期")


def _resolve_note_path(config: AppConfig, scope: str, target_id: str) -> Path:
    if scope == "macro":
        return config.owner_notes_dir / "_macro" / f"{target_id}.md"
    if scope == "theme":
        slug = target_id.split(":", 1)[1] if target_id.startswith("Theme:") else target_id
        return config.owner_notes_dir / "_themes" / f"{slug}.md"
    return config.owner_notes_dir / f"{target_id}.md"


def _is_trivial_diff(diff_text: str, up_head: dict[str, Any] | None) -> tuple[bool, str]:
    """0-Token heuristic to skip LLM when upstream only touched timestamps/structure/pointers."""
    if str((up_head or {}).get("action_type") or "") == "confirm_review":
        return True, "upstream_confirm_review_pointer_only"
    title = str((up_head or {}).get("display_title") or (up_head or {}).get("commit_message") or "")
    if any(hint in title for hint in _STRUCTURAL_TITLE_HINTS):
        return True, f"structural_migration ({title[:30]})"

    changed_lines: list[str] = []
    for ln in (diff_text or "").splitlines():
        if ln.startswith(("+++", "---", "@@")):
            continue
        if ln.startswith(("+", "-")):
            body = ln[1:].strip()
            if not body:
                continue
            changed_lines.append(body)
    if not changed_lines:
        return True, "empty_or_whitespace_only_diff"
    if all(_META_UPDATED_LINE_RE.match(ln) for ln in changed_lines):
        return True, "updated_timestamp_only"
    return False, ""


def _build_triage_prompts(
    *,
    scope: str,
    target_id: str,
    downstream_claims: list[dict[str, Any]],
    upstream_scope: str,
    upstream_target_id: str,
    diff_text: str,
) -> tuple[str, str]:
    sys_p = (
        "你是投研逻辑漂移分诊助手。请判断上游宏观/主题的这次变更是否会实质影响下游标的/主题的核心投资假设、红线或估值纪律。"
        "严格输出单个 JSON 对象（不要代码块）："
        '{"verdict": "NO_IMPACT"|"IMPACTED", "reason": "1-2句简洁中文理由", "affected_claims": ["claim_id或短标题"]}'
    )
    claims_summary = "\n".join(
        f"- [{c.get('lifecycle_mode')}] {c.get('claim_id')}: {c.get('short_label')} (红线: {c.get('falsification_rule') or '—'})"
        for c in downstream_claims[:12]
    ) or "- （暂无活跃 claims）"
    trimmed_diff = (diff_text or "")[:6000]
    user_p = (
        f"下游实体: {scope}:{target_id}\n"
        f"下游活跃预期/红线:\n{claims_summary}\n\n"
        f"上游实体: {upstream_scope}:{upstream_target_id}\n"
        f"上游 Diff (pinned -> head):\n{trimmed_diff}\n"
    )
    return sys_p, user_p


def check_drifted_edges(
    config: AppConfig,
    *,
    use_ai: bool = True,
    client: LlmClient | None = None,
    out_dir: Path | None = None,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Detect all drifted upstream edges and optionally triage real impact cheaply."""
    clk = ensure_clock(clock)
    tick = run_logic_health_tick(config, clock=clk, db_path=db_path)
    drifted_targets = tick.get("drifted_targets") or []

    llm = (client or LlmClient(config)) if use_ai else None
    start_idx = len(llm.call_history) if llm is not None else 0

    edge_reports: list[dict[str, Any]] = []
    target_summaries: list[dict[str, Any]] = []

    for tgt in drifted_targets:
        scope = str(tgt["scope"])
        target_id = str(tgt["target_id"])
        ent = build_entity_view(config, scope=scope, target_id=target_id, clock=clk, db_path=db_path)
        active_claims = [
            c for bucket in ent["claims_by_lifecycle"].values() for c in bucket
        ]
        t_edges: list[dict[str, Any]] = []
        for d in tgt.get("drifted_upstreams") or []:
            up_scope = str(d["upstream_scope"])
            up_tid = str(d["upstream_target_id"])
            pinned_cid = str(d["pinned_commit_id"])
            curr_cid = str(d["current_head_commit_id"])

            diff_res = diff_commits(config, pinned_cid, curr_cid, db_path=db_path)
            diff_text = str((diff_res or {}).get("text_diff") or "")
            up_head = get_head_commit(config, scope=up_scope, target_id=up_tid, db_path=db_path)

            is_trivial, trivial_reason = _is_trivial_diff(diff_text, up_head)
            if is_trivial:
                verdict = "NO_IMPACT"
                reason = f"0-Token 自动判定无实质影响：{trivial_reason}"
                affected: list[str] = []
                source = "deterministic"
            elif llm is None:
                verdict = "NEEDS_REVIEW"
                reason = "上游存在正文变更（--no-ai 模式未调用 triage）"
                affected = []
                source = "deterministic"
            else:
                sys_p, user_p = _build_triage_prompts(
                    scope=scope,
                    target_id=target_id,
                    downstream_claims=active_claims,
                    upstream_scope=up_scope,
                    upstream_target_id=up_tid,
                    diff_text=diff_text,
                )
                payload, _ = llm.chat_json(
                    "triage", sys_p, user_p, max_tokens=8192, privacy_scope="private"
                )
                raw_v = str(payload.get("verdict") or "IMPACTED").strip().upper()
                verdict = "NO_IMPACT" if raw_v == "NO_IMPACT" else "IMPACTED"
                reason = str(payload.get("reason") or "").strip() or "（无说明）"
                affected = [str(x) for x in (payload.get("affected_claims") or []) if str(x).strip()]
                source = "triage_llm"

            entry = {
                "scope": scope,
                "target_id": target_id,
                "upstream_scope": up_scope,
                "upstream_target_id": up_tid,
                "pinned_commit_id": pinned_cid,
                "current_head_commit_id": curr_cid,
                "verdict": verdict,
                "source": source,
                "reason": reason,
                "affected_claims": affected,
            }
            edge_reports.append(entry)
            t_edges.append(entry)

        all_no_impact = bool(t_edges) and all(e["verdict"] == "NO_IMPACT" for e in t_edges)
        target_summaries.append(
            {
                "scope": scope,
                "target_id": target_id,
                "drifted_count": len(t_edges),
                "safe_to_align": all_no_impact,
                "edges": t_edges,
            }
        )

    usage = summarize_llm_responses(llm.call_history[start_idx:]) if llm is not None else {}
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    target_dir = out_dir or (config.runs_dir / f"drift_check_{ts}")
    target_dir.mkdir(parents=True, exist_ok=True)
    report_path = target_dir / "report.json"

    report = {
        "schema_version": "1.0.0",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "as_of": clk.as_of_date(),
        "use_ai": use_ai,
        "report_path": str(report_path),
        "total_targets": len(target_summaries),
        "total_edges": len(edge_reports),
        "no_impact_edges": sum(1 for e in edge_reports if e["verdict"] == "NO_IMPACT"),
        "impacted_edges": sum(1 for e in edge_reports if e["verdict"] == "IMPACTED"),
        "needs_review_edges": sum(1 for e in edge_reports if e["verdict"] == "NEEDS_REVIEW"),
        "usage": usage,
        "targets": target_summaries,
    }
    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def align_drifted_entities(
    config: AppConfig,
    targets: list[tuple[str, str]],
    *,
    reason_note: str = "上游结构瘦身/无实质观点变更，确认对齐引用指针",
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Align drifted upstream_refs via immutable confirm_review commits (body unchanged)."""
    clk = ensure_clock(clock)
    results: list[dict[str, Any]] = []
    for scope, target_id in targets:
        note_path = _resolve_note_path(config, scope, target_id)
        if not note_path.is_file():
            raise FileNotFoundError(f"找不到笔记文件: {note_path}")
        body = note_path.read_text(encoding="utf-8")
        head = get_head_commit(config, scope=scope, target_id=target_id, db_path=db_path) or {}
        saved = human_save_entity_note(
            config,
            scope=scope,
            target_id=target_id,
            content=body,
            commit_message=f"confirm_review: {reason_note}",
            action_type="confirm_review",
            display_title="对齐上游漂移引用（无实质影响）",
            driver_category="periodic_review",
            stance=head.get("stance"),
            confidence=head.get("confidence"),
            holding_horizon=head.get("holding_horizon"),
            next_review_date=head.get("next_review_date"),
            clock=clk,
            db_path=db_path,
        )
        ev = build_entity_view(config, scope=scope, target_id=target_id, clock=clk, db_path=db_path)
        results.append(
            {
                "scope": scope,
                "target_id": target_id,
                "commit_id": saved["logic_commit_id"],
                "remaining_drifted": ev["counts"]["drifted_upstreams"],
            }
        )
    return results


def align_from_drift_report(
    config: AppConfig,
    report_path: Path,
    *,
    clock: ClockProtocol | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Align ONLY targets whose every drifted edge was classified as NO_IMPACT."""
    report = json.loads(report_path.read_text(encoding="utf-8"))
    safe_targets = [
        (str(t["scope"]), str(t["target_id"]))
        for t in (report.get("targets") or [])
        if t.get("safe_to_align") is True
    ]
    if not safe_targets:
        return []
    return align_drifted_entities(config, safe_targets, clock=clock, db_path=db_path)
