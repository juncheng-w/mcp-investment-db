"""ADR-011/016 三层驾驶舱（04_owner_notes/）两段式确认提交、自动历史快照与 Append-Only 推翻日志。

三层作用域（Scope）分离职责：
  - macro  -> 04_owner_notes/_macro/MARKET.md（全市场宏观：利率/流动性、信用环境、风险偏好与全局约束）
  - theme  -> 04_owner_notes/_themes/<Slug>.md（行业/主题中观：行业供需格局、资本开支周期与行业证伪线）
  - ticker -> 04_owner_notes/<TICKER>.md（单标的微观：公司投资逻辑、持有期、挂载的 Theme 敞口与估值锚）
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.briefing_engine import (
    STANDARD_THEME_HUBS,
    extract_theme_mentions,
    load_evidence_links,
    normalize_theme_id,
)
from modules.core_store import AppConfig, get_db_connection, validate_ticker
from modules.core_store.logging_utils import utc_now_iso

ALLOWED_SCOPES = frozenset({"ticker", "macro", "theme"})
ALLOWED_ACTION_TYPES = frozenset({"add", "revise", "overturn"})
_CONFIRMED_ARCHETYPE_RE = re.compile(r"已确认原型（Archetype）[^`]*`([a-z_]+)`")
_VALID_ARCHETYPES = frozenset({"compounder", "cyclical", "transition_capex", "deep_value"})
_ACTION_LABELS = {
    "add": "新增判断",
    "revise": "修正假设",
    "overturn": "推翻原判断",
}

# 单标的微观层标题（新标题，解析时向后兼容旧标题）
_SECTION_TICKER_THESIS = "## 我的投资逻辑、持有期与宏观/行业敞口"
_SECTION_TICKER_THESIS_LEGACY = "## 我的周期判断与持有期设定"
_SECTION_TICKER_ANCHOR = "## 我的估值心理锚与证伪红线"

# 全市场宏观层标题
_SECTION_MACRO_JUDGMENT = "## 当前宏观周期与流动性判断"
_SECTION_MACRO_KILL = "## 资产定价约束与宏观证伪红线"

# 行业 / Theme 中观层标题
_SECTION_THEME_JUDGMENT = "## 当前行业周期位置与核心判断"
_SECTION_THEME_KILL = "## 核心先行观测指标与行业证伪红线"

# 三层共用的 Append-Only 推翻与修正账本
_SECTION_HISTORY = "## 判断演变与推翻记录（Append-Only）"


class OwnerNotesError(ValueError):
    """驾驶舱两段式更新校验或并发冲突异常。"""


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _proposals_dir(config: AppConfig) -> Path:
    return config.owner_notes_dir / "_proposals"


def _history_dir(config: AppConfig) -> Path:
    return config.owner_notes_dir / "_history"


def _extract_existing_history_lines(existing_md: str) -> list[str]:
    if _SECTION_HISTORY not in existing_md:
        return []
    tail = existing_md.split(_SECTION_HISTORY, 1)[1].strip()
    return [line for line in tail.splitlines() if line.strip()]


def _extract_section_body(md: str, *headings: str) -> str:
    for heading in headings:
        if heading in md:
            after = md.split(heading, 1)[1]
            nxt = re.search(r"(?m)^##\s+", after.lstrip("\r\n"))
            if nxt:
                offset = len(after) - len(after.lstrip("\r\n")) + nxt.start()
                body = after[:offset].strip()
            else:
                body = after.strip()
            return body or "- （待补充）"
    return "- （待补充）"


def _resolve_note_target(
    config: AppConfig,
    *,
    scope: str = "ticker",
    ticker: str | None = None,
    theme_id: str | None = None,
) -> dict[str, Any]:
    """根据 scope 确定目标路径、历史前缀与规范化标识。"""
    norm_scope = str(scope or "ticker").strip().lower()
    if norm_scope not in ALLOWED_SCOPES:
        raise OwnerNotesError(
            f"scope 必须为 ticker / macro / theme，收到: {scope!r}"
        )

    if norm_scope == "ticker":
        if not ticker or not str(ticker).strip():
            raise OwnerNotesError("scope='ticker' 时必须提供有效 ticker")
        try:
            norm_ticker = validate_ticker(str(ticker))
        except ValueError as exc:
            raise OwnerNotesError(str(exc)) from exc
        return {
            "scope": "ticker",
            "ticker": norm_ticker,
            "theme_id": None,
            "target_id": norm_ticker,
            "note_path": config.owner_notes_dir / f"{norm_ticker}.md",
            "history_prefix": f"{norm_ticker}_",
            "proposal_prefix": f"prop_{norm_ticker}_",
        }

    if norm_scope == "macro":
        return {
            "scope": "macro",
            "ticker": None,
            "theme_id": None,
            "target_id": "MACRO:MARKET",
            "note_path": config.owner_notes_dir / "_macro" / "MARKET.md",
            "history_prefix": "MACRO_MARKET_",
            "proposal_prefix": "prop_MACRO_MARKET_",
        }

    # norm_scope == "theme"
    if not theme_id or not str(theme_id).strip():
        raise OwnerNotesError("scope='theme' 时必须提供 theme_id（如 'Theme:Memory_Supply_Discipline'）")
    try:
        canonical_tid, slug = normalize_theme_id(str(theme_id))
    except ValueError as exc:
        raise OwnerNotesError(str(exc)) from exc
    return {
        "scope": "theme",
        "ticker": None,
        "theme_id": canonical_tid,
        "theme_slug": slug,
        "target_id": canonical_tid,
        "note_path": config.owner_notes_dir / "_themes" / f"{slug}.md",
        "history_prefix": f"THEME_{slug}_",
        "proposal_prefix": f"prop_THEME_{slug}_",
    }


def _normalize_linked_themes_input(linked_themes: list[str] | None) -> list[str] | None:
    if linked_themes is None:
        return None
    normalized: set[str] = set()
    for raw in linked_themes:
        if not str(raw or "").strip():
            continue
        try:
            tid, _ = normalize_theme_id(str(raw))
        except ValueError as exc:
            raise OwnerNotesError(str(exc)) from exc
        normalized.add(tid)
    return sorted(normalized)


def _extract_existing_linked_themes(md: str) -> list[str]:
    m = re.search(r"(?m)^-\s*\*\*挂载的行业/宏观主题（Themes）\*\*：(.+)$", md)
    if m:
        return extract_theme_mentions(m.group(1))
    return []


def _render_ticker_note_markdown(
    *,
    ticker: str,
    company_name: str | None,
    archetype: str | None,
    existing_md: str | None,
    thesis_and_horizon: str | None,
    valuation_anchor_and_kill_criteria: str | None,
    core_positioning: str | None,
    linked_themes: list[str] | None,
    new_history_line: str,
) -> str:
    base_md = existing_md or ""
    if core_positioning is None:
        m_pos = re.search(r"(?m)^-\s*\*\*核心定位备注\*\*：(.+)$", base_md)
        pos_val = m_pos.group(1).strip() if m_pos else "由 Owner 通过外部对话确认维护"
    else:
        pos_val = core_positioning.strip()

    themes_list = (
        linked_themes
        if linked_themes is not None
        else _extract_existing_linked_themes(base_md)
    )
    themes_str = "、".join(f"`{t}`" for t in themes_list) if themes_list else "（待挂载，按 Theme:<Slug> 填写）"

    thesis_body = (
        thesis_and_horizon.strip()
        if thesis_and_horizon is not None
        else _extract_section_body(base_md, _SECTION_TICKER_THESIS, _SECTION_TICKER_THESIS_LEGACY)
    )
    anchor_body = (
        valuation_anchor_and_kill_criteria.strip()
        if valuation_anchor_and_kill_criteria is not None
        else _extract_section_body(base_md, _SECTION_TICKER_ANCHOR)
    )
    history_lines = _extract_existing_history_lines(base_md)
    history_lines.append(new_history_line)

    title_name = f" ({company_name})" if company_name else ""
    parts = [
        f"# Owner Notes: {ticker}{title_name}",
        "",
        f"- **已确认原型（Archetype）**：`{archetype or '待确认'}`",
        f"- **核心定位备注**：{pos_val}",
        f"- **挂载的行业/宏观主题（Themes）**：{themes_str}",
        f"- **最后确认更新时间**：`{utc_now_iso()}`",
        "",
        _SECTION_TICKER_THESIS,
        thesis_body,
        "",
        _SECTION_TICKER_ANCHOR,
        anchor_body,
        "",
        _SECTION_HISTORY,
        *history_lines,
        "",
    ]
    return "\n".join(parts)


def _render_macro_note_markdown(
    *,
    existing_md: str | None,
    macro_judgment: str | None,
    constraints_and_kill_criteria: str | None,
    new_history_line: str,
) -> str:
    base_md = existing_md or ""
    judg_body = (
        macro_judgment.strip()
        if macro_judgment is not None
        else _extract_section_body(base_md, _SECTION_MACRO_JUDGMENT)
    )
    kill_body = (
        constraints_and_kill_criteria.strip()
        if constraints_and_kill_criteria is not None
        else _extract_section_body(base_md, _SECTION_MACRO_KILL)
    )
    history_lines = _extract_existing_history_lines(base_md)
    history_lines.append(new_history_line)

    parts = [
        "# Market Macro Notes: 全市场宏观判断 (MARKET)",
        "",
        "- **作用域**：全市场宏观（利率/美联储政策、信用利差与再融资环境、通胀/名义增长、风险偏好与全局久期约束）",
        f"- **最后确认更新时间**：`{utc_now_iso()}`",
        "",
        _SECTION_MACRO_JUDGMENT,
        judg_body,
        "",
        _SECTION_MACRO_KILL,
        kill_body,
        "",
        _SECTION_HISTORY,
        *history_lines,
        "",
    ]
    return "\n".join(parts)


def _render_theme_note_markdown(
    *,
    theme_id: str,
    existing_md: str | None,
    theme_definition: str | None,
    theme_judgment: str | None,
    indicators_and_kill_criteria: str | None,
    new_history_line: str,
) -> str:
    base_md = existing_md or ""
    if theme_definition is None:
        m_def = re.search(r"(?m)^-\s*\*\*主题定义\*\*：(.+)$", base_md)
        def_val = (
            m_def.group(1).strip()
            if m_def
            else STANDARD_THEME_HUBS.get(theme_id, "由 Owner 自定义的行业/主题周期枢纽")
        )
    else:
        def_val = theme_definition.strip()

    judg_body = (
        theme_judgment.strip()
        if theme_judgment is not None
        else _extract_section_body(base_md, _SECTION_THEME_JUDGMENT)
    )
    kill_body = (
        indicators_and_kill_criteria.strip()
        if indicators_and_kill_criteria is not None
        else _extract_section_body(base_md, _SECTION_THEME_KILL)
    )
    history_lines = _extract_existing_history_lines(base_md)
    history_lines.append(new_history_line)

    parts = [
        f"# Theme Owner Notes: {theme_id}",
        "",
        "- **作用域**：行业/主题中观周期（单标的请通过 `Theme:` 挂载继承，不在个股笔记重复维护）",
        f"- **主题定义**：{def_val}",
        f"- **最后确认更新时间**：`{utc_now_iso()}`",
        "",
        _SECTION_THEME_JUDGMENT,
        judg_body,
        "",
        _SECTION_THEME_KILL,
        kill_body,
        "",
        _SECTION_HISTORY,
        *history_lines,
        "",
    ]
    return "\n".join(parts)


def _find_affected_tickers_for_scope(
    config: AppConfig,
    *,
    scope: str,
    theme_id: str | None = None,
) -> list[str]:
    """当更新 macro 或 theme 判断时，反查所有受影响的已建档标的（供 Owner 复核提示）。"""
    if scope == "macro":
        conn = get_db_connection(config)
        try:
            rows = conn.execute("SELECT ticker FROM companies ORDER BY ticker").fetchall()
            return [str(r["ticker"]) for r in rows]
        finally:
            conn.close()

    if scope == "theme" and theme_id:
        affected: set[str] = set()
        # 1. 从 evidence_links.json 反查直接连向该 Theme 的标的
        try:
            doc = load_evidence_links(config)
            for lnk in doc.get("links") or []:
                if not isinstance(lnk, dict):
                    continue
                if lnk.get("target_id") == theme_id and lnk.get("source_ticker") not in (None, "", "THEME"):
                    affected.add(str(lnk["source_ticker"]))
                if lnk.get("source_id") == theme_id and lnk.get("target_ticker") not in (None, "", "THEME"):
                    affected.add(str(lnk["target_ticker"]))
        except Exception:
            pass
        # 2. 从各标的 <TICKER>.md 挂载声明反查
        if config.owner_notes_dir.is_dir():
            for md_path in config.owner_notes_dir.glob("*.md"):
                stem = md_path.stem
                try:
                    norm_t = validate_ticker(stem)
                except ValueError:
                    continue
                try:
                    txt = md_path.read_text(encoding="utf-8")
                except OSError:
                    continue
                if theme_id in extract_theme_mentions(txt):
                    affected.add(norm_t)
        return sorted(affected)

    return []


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
    if not reason_summary or not reason_summary.strip():
        raise OwnerNotesError("必须填写 reason_summary（说明为什么新增、修正或推翻原判断）")

    # 新旧主判断字段互为兼容别名（优先新名 investment_thesis_and_horizon）
    main_judgment = (
        investment_thesis_and_horizon
        if investment_thesis_and_horizon is not None
        else cycle_horizon_judgment
    )
    norm_linked_themes = _normalize_linked_themes_input(linked_themes)

    if (
        main_judgment is None
        and valuation_anchor_and_kill_criteria is None
        and core_positioning is None
        and norm_linked_themes is None
    ):
        raise OwnerNotesError(
            "至少需要提供 investment_thesis_and_horizon（或 cycle_horizon_judgment）、"
            "valuation_anchor_and_kill_criteria、core_positioning 或 linked_themes 之一"
        )

    note_path: Path = target["note_path"]
    existing_md = note_path.read_text(encoding="utf-8") if note_path.is_file() else None
    base_sha256 = _sha256_text(existing_md or "")

    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    history_line = f"- **`{today}` · [{_ACTION_LABELS[act]}]**：{reason_summary.strip()}"

    if target["scope"] == "ticker":
        norm_ticker = target["ticker"]
        conn = get_db_connection(config)
        try:
            row = conn.execute(
                "SELECT company_name, archetype FROM companies WHERE ticker = ?", (norm_ticker,)
            ).fetchone()
        finally:
            conn.close()
        company_name = row["company_name"] if row else None
        archetype = row["archetype"] if row else None
        proposed_md = _render_ticker_note_markdown(
            ticker=norm_ticker,
            company_name=company_name,
            archetype=archetype,
            existing_md=existing_md,
            thesis_and_horizon=main_judgment,
            valuation_anchor_and_kill_criteria=valuation_anchor_and_kill_criteria,
            core_positioning=core_positioning,
            linked_themes=norm_linked_themes,
            new_history_line=history_line,
        )
    elif target["scope"] == "macro":
        proposed_md = _render_macro_note_markdown(
            existing_md=existing_md,
            macro_judgment=main_judgment,
            constraints_and_kill_criteria=valuation_anchor_and_kill_criteria,
            new_history_line=history_line,
        )
    else:
        proposed_md = _render_theme_note_markdown(
            theme_id=target["theme_id"],
            existing_md=existing_md,
            theme_definition=core_positioning,
            theme_judgment=main_judgment,
            indicators_and_kill_criteria=valuation_anchor_and_kill_criteria,
            new_history_line=history_line,
        )

    proposal_id = f"{target['proposal_prefix']}{uuid.uuid4().hex[:10]}"
    proposal = {
        "schema_version": "1.1.0",
        "proposal_id": proposal_id,
        "status": "pending",
        "scope": target["scope"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "target_id": target["target_id"],
        "action_type": act,
        "reason_summary": reason_summary.strip(),
        "base_sha256": base_sha256,
        "created_at": utc_now_iso(),
        "existing_content": existing_md,
        "proposed_content": proposed_md,
    }
    p_path = _proposals_dir(config) / f"{proposal_id}.json"
    _atomic_write(p_path, json.dumps(proposal, ensure_ascii=False, indent=2) + "\n")

    resp: dict[str, Any] = {
        "status": "pending_owner_confirmation",
        "proposal_id": proposal_id,
        "scope": target["scope"],
        "target_id": target["target_id"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "action_type": act,
        "action_label": _ACTION_LABELS[act],
        "note_path": str(note_path),
        "existing_content": existing_md or "(当前尚无个人笔记文件，将新建)",
        "proposed_content": proposed_md,
        "next_step_instruction": (
            "正式文件尚未修改。请向 Owner 原文展示以上拟更新内容并征求明确同意；"
            "仅当 Owner 明确回复确认后，再调用 commit_owner_note_update(proposal_id, confirmed=True) 落盘。"
        ),
    }
    if target["scope"] in ("macro", "theme"):
        resp["affected_tickers"] = _find_affected_tickers_for_scope(
            config, scope=target["scope"], theme_id=target["theme_id"]
        )
    return resp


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
        raise OwnerNotesError(f"提案 {proposal_id} 状态为 {proposal.get('status')!r}，不可重复提交")

    target = _resolve_note_target(
        config,
        scope=str(proposal.get("scope") or "ticker"),
        ticker=proposal.get("ticker"),
        theme_id=proposal.get("theme_id"),
    )
    note_path: Path = target["note_path"]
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

    _atomic_write(note_path, proposal["proposed_content"])
    if target["scope"] == "ticker" and target["ticker"]:
        arch_match = _CONFIRMED_ARCHETYPE_RE.search(proposal["proposed_content"])
        if arch_match and arch_match.group(1) in _VALID_ARCHETYPES:
            conn = get_db_connection(config)
            try:
                conn.execute(
                    "UPDATE companies SET archetype = ?, archetype_confirmed_by_owner = 1, updated_at = ? "
                    "WHERE ticker = ?",
                    (arch_match.group(1), utc_now_iso(), target["ticker"]),
                )
                conn.commit()
            finally:
                conn.close()
    proposal["status"] = "committed"
    proposal["committed_at"] = utc_now_iso()
    proposal["backup_snapshot"] = backup_path_str
    _atomic_write(p_path, json.dumps(proposal, ensure_ascii=False, indent=2) + "\n")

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
    }
    if target["scope"] in ("macro", "theme"):
        resp["affected_tickers"] = _find_affected_tickers_for_scope(
            config, scope=target["scope"], theme_id=target["theme_id"]
        )
    return resp


def rollback_owner_note(
    config: AppConfig,
    *,
    ticker: str = "",
    scope: str = "ticker",
    theme_id: str | None = None,
    snapshot_filename: str | None = None,
    confirmed: bool = False,
) -> dict[str, Any]:
    """查看 _history/ 历史快照或将指定层级驾驶舱文件回退到指定备份（默认 Dry-Run 列出备份）。"""
    target = _resolve_note_target(config, scope=scope, ticker=ticker, theme_id=theme_id)
    prefix = target["history_prefix"]
    hist_dir = _history_dir(config)
    snapshots = (
        sorted(hist_dir.glob(f"{prefix}*.md"), reverse=True)
        if hist_dir.is_dir()
        else []
    )
    if not snapshots:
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
            "next_step_instruction": "如需回退，请指定 snapshot_filename（不传默认最近一版）并确认 confirmed=True。",
        }

    target_snap = snapshots[0] if not snapshot_filename else (hist_dir / Path(snapshot_filename).name)
    if not target_snap.is_file() or not target_snap.name.startswith(prefix):
        raise OwnerNotesError(f"找不到有效历史快照: {snapshot_filename}")

    note_path: Path = target["note_path"]
    if note_path.is_file():
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        pre_rollback_bak = hist_dir / f"{prefix}{ts}_pre_rollback.md"
        _atomic_write(pre_rollback_bak, note_path.read_text(encoding="utf-8"))

    restored_content = target_snap.read_text(encoding="utf-8")
    _atomic_write(note_path, restored_content)
    return {
        "status": "rolled_back",
        "scope": target["scope"],
        "target_id": target["target_id"],
        "ticker": target["ticker"],
        "theme_id": target["theme_id"],
        "restored_from": target_snap.name,
        "note_path": str(note_path),
    }
