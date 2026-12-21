"""ADR-011/016 三层驾驶舱（04_owner_notes/）两段式确认提交、自动历史快照与 Append-Only 推翻日志。

三层作用域（Scope）分离职责：
  - macro  -> 04_owner_notes/_macro/MARKET.md（全市场宏观：利率/流动性、信用环境、风险偏好与全局约束）
  - theme  -> 04_owner_notes/_themes/<Slug>.md（行业/主题中观：行业供需格局、资本开支周期与行业证伪线）
  - ticker -> 04_owner_notes/<TICKER>.md（单标的微观：公司投资逻辑、持有期、挂载的 Theme 敞口与估值锚）
"""

from __future__ import annotations

import difflib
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
    build_theme_hub_catalog,
    extract_theme_mentions,
    load_evidence_links,
    normalize_theme_id,
)
from modules.core_store import AppConfig, get_db_connection, get_logger, load_archetypes, validate_ticker
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text, file_lock
from modules.logic_vcs.bridge import (
    list_rollback_commits, record_owner_rollback_commit, resolve_rollback_source,
    sync_and_record_owner_commit, validate_and_pack_vcs_metadata,
)
from modules.logic_vcs.vocab import LogicVcsError
from modules.qualitative_curator import ALLOWED_RISK_TRAITS

ALLOWED_SCOPES = frozenset({"ticker", "macro", "theme"})
ALLOWED_ACTION_TYPES = frozenset({"add", "revise", "overturn"})
ALLOWED_PATCH_MODES = frozenset({"replace", "append"})
_CONFIRMED_ARCHETYPE_RE = re.compile(r"已确认原型（Archetype）[^`]*`([a-z_]+)`")
_LAST_UPDATED_RE = re.compile(r"(?m)^-\s*\*\*最后确认更新时间\*\*：`([^`]+)`")
_THEME_DEF_RE = re.compile(r"(?m)^-\s*\*\*主题定义\*\*：(.+)$")
_PLACEHOLDER_BODY = "- （待补充）"
_VALID_ARCHETYPES = frozenset(
    {
        "compounder",
        "cyclical",
        "transition_capex",
        "deep_value",
        "real_asset_royalty",
        "cyclical_compounder",
    }
)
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

_ALL_CANONICAL_SECTION_HEADINGS = (
    _SECTION_TICKER_THESIS,
    _SECTION_TICKER_THESIS_LEGACY,
    _SECTION_TICKER_ANCHOR,
    _SECTION_MACRO_JUDGMENT,
    _SECTION_MACRO_KILL,
    _SECTION_THEME_JUDGMENT,
    _SECTION_THEME_KILL,
    _SECTION_HISTORY,
)
_CANONICAL_SECTION_RE = re.compile(
    r"(?m)^(?:"
    + "|".join(re.escape(h) for h in _ALL_CANONICAL_SECTION_HEADINGS)
    + r")\s*$"
)


class OwnerNotesError(ValueError):
    """驾驶舱两段式更新校验或并发冲突异常。"""


def _atomic_write(path: Path, content: str) -> None:
    atomic_write_text(path, content)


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
            stripped_leading = after.lstrip("\r\n")
            nxt = _CANONICAL_SECTION_RE.search(stripped_leading)
            if nxt:
                offset = len(after) - len(stripped_leading) + nxt.start()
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


def _normalize_risk_traits_input(risk_traits: list[str] | None) -> list[str] | None:
    if risk_traits is None:
        return None
    normalized: set[str] = set()
    for raw in risk_traits:
        tok = str(raw or "").strip().lower()
        if not tok:
            continue
        if tok not in ALLOWED_RISK_TRAITS:
            raise OwnerNotesError(
                f"非法 risk_trait: {raw!r}，允许值为: {', '.join(sorted(ALLOWED_RISK_TRAITS))}"
            )
        normalized.add(tok)
    return sorted(normalized)


def _extract_existing_risk_traits(md: str) -> list[str]:
    m = re.search(r"(?m)^-\s*\*\*辅助风控标签（Risk Traits）\*\*：(.+)$", md)
    if not m:
        return []
    found: set[str] = set()
    for tok in re.findall(r"[A-Za-z0-9_]+", m.group(1)):
        low = tok.lower()
        if low in ALLOWED_RISK_TRAITS:
            found.add(low)
    return sorted(found)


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
    risk_traits: list[str] | None = None,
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

    traits_list = (
        risk_traits
        if risk_traits is not None
        else _extract_existing_risk_traits(base_md)
    )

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
        *(
            [f"- **辅助风控标签（Risk Traits）**：{'、'.join(f'`{rt}`' for rt in traits_list)}"]
            if traits_list
            else []
        ),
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


def find_affected_tickers_for_scope(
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
        except Exception as exc:
            get_logger("mcp_server").warning(
                "Failed to load evidence_links for theme %s: %s", theme_id, exc
            )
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


_find_affected_tickers_for_scope = find_affected_tickers_for_scope


def _summarize_section_bullets(body: str, *, max_items: int = 2, max_chars: int = 260) -> list[str]:
    """提取区块内前若干条核心判断/红线摘要，供 scope='all' 索引快速暴露底层范式与排除规则。"""
    if not body or body.strip() == _PLACEHOLDER_BODY:
        return []
    items: list[str] = []
    used = 0
    for raw_line in body.splitlines():
        line = raw_line.strip()
        if not line.startswith("- "):
            continue
        cleaned = re.sub(r"\s+", " ", line[2:].strip())
        if not cleaned or cleaned == "（待补充）":
            continue
        if len(cleaned) > 150:
            cleaned = cleaned[:147] + "..."
        if used + len(cleaned) > max_chars and items:
            break
        items.append(cleaned)
        used += len(cleaned)
        if len(items) >= max_items:
            break
    return items


def build_theme_notes_summary(config: AppConfig) -> list[dict[str, Any]]:
    """列出 04_owner_notes/_themes/*.md 摘要、核心判断/排除预览、更新时间及反查关联标的。"""
    themes_dir = config.owner_notes_dir / "_themes"
    if not themes_dir.is_dir():
        return []
    summaries: list[dict[str, Any]] = []
    for md_path in sorted(themes_dir.glob("*.md")):
        try:
            canonical_tid, _ = normalize_theme_id(md_path.stem)
        except ValueError:
            continue
        try:
            txt = md_path.read_text(encoding="utf-8")
        except OSError:
            continue
        m_def = _THEME_DEF_RE.search(txt)
        def_val = (
            m_def.group(1).strip()
            if m_def
            else STANDARD_THEME_HUBS.get(canonical_tid, "")
        )
        m_upd = _LAST_UPDATED_RE.search(txt)
        judg_body, kill_body = _extract_scope_section_bodies(txt, "theme")
        summaries.append(
            {
                "theme_id": canonical_tid,
                "definition": def_val,
                "last_updated": m_upd.group(1).strip() if m_upd else None,
                "affected_tickers": find_affected_tickers_for_scope(
                    config, scope="theme", theme_id=canonical_tid
                ),
                "core_judgments_preview": _summarize_section_bullets(judg_body),
                "kill_and_exclusion_preview": _summarize_section_bullets(kill_body),
                "size_bytes": len(txt.encode("utf-8")),
            }
        )
    return summaries


def _list_ticker_notes_summary(
    config: AppConfig,
) -> tuple[list[dict[str, Any]], list[str]]:
    """汇总 04_owner_notes/<TICKER>.md 元数据，并区分数据库已入库标的与 note-only 标的。"""
    db_tickers: set[str] = set()
    conn = get_db_connection(config)
    try:
        rows = conn.execute("SELECT ticker FROM companies").fetchall()
        db_tickers = {str(r["ticker"]) for r in rows}
    finally:
        conn.close()

    summaries: list[dict[str, Any]] = []
    note_only: list[str] = []
    if not config.owner_notes_dir.is_dir():
        return summaries, note_only

    for md_path in sorted(config.owner_notes_dir.glob("*.md")):
        if md_path.name.startswith(("_", ".")):
            continue
        try:
            norm_t = validate_ticker(md_path.stem)
        except ValueError:
            continue
        try:
            txt = md_path.read_text(encoding="utf-8")
        except OSError:
            continue
        linked = sorted(
            set(_extract_existing_linked_themes(txt)) | set(extract_theme_mentions(txt))
        )
        m_upd = _LAST_UPDATED_RE.search(txt)
        in_db = norm_t in db_tickers
        if not in_db:
            note_only.append(norm_t)
        summaries.append(
            {
                "ticker": norm_t,
                "in_database": in_db,
                "linked_themes": linked,
                "risk_traits": _extract_existing_risk_traits(txt),
                "last_updated": m_upd.group(1).strip() if m_upd else None,
                "size_bytes": len(txt.encode("utf-8")),
            }
        )
    return summaries, note_only


def _list_pending_proposals(
    config: AppConfig,
    *,
    scope: str | None = None,
    target_id: str | None = None,
) -> list[dict[str, Any]]:
    p_dir = _proposals_dir(config)
    if not p_dir.is_dir():
        return []
    pending: list[dict[str, Any]] = []
    for p_path in p_dir.glob("prop_*.json"):
        try:
            doc = json.loads(p_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(doc, dict) or doc.get("status") != "pending":
            continue
        if scope and doc.get("scope") != scope:
            continue
        if target_id and doc.get("target_id") != target_id:
            continue
        pending.append(
            {
                "proposal_id": doc.get("proposal_id"),
                "scope": doc.get("scope"),
                "target_id": doc.get("target_id"),
                "action_type": doc.get("action_type"),
                "reason_summary": doc.get("reason_summary"),
                "created_at": doc.get("created_at"),
            }
        )
    pending.sort(key=lambda item: str(item.get("created_at") or ""), reverse=True)
    return pending[:20]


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


def _extract_scope_section_bodies(
    existing_md: str | None, scope: str
) -> tuple[str, str]:
    base_md = existing_md or ""
    if scope == "ticker":
        return (
            _extract_section_body(
                base_md, _SECTION_TICKER_THESIS, _SECTION_TICKER_THESIS_LEGACY
            ),
            _extract_section_body(base_md, _SECTION_TICKER_ANCHOR),
        )
    if scope == "macro":
        return (
            _extract_section_body(base_md, _SECTION_MACRO_JUDGMENT),
            _extract_section_body(base_md, _SECTION_MACRO_KILL),
        )
    return (
        _extract_section_body(base_md, _SECTION_THEME_JUDGMENT),
        _extract_section_body(base_md, _SECTION_THEME_KILL),
    )


def _apply_section_edits(
    judg_body: str,
    kill_body: str,
    section_edits: list[dict[str, Any]],
) -> tuple[str, str]:
    """在可编辑正文区块内执行精准、无歧义的局部替换（不触碰 Append-Only 历史账本）。"""
    if not isinstance(section_edits, list) or not section_edits:
        raise OwnerNotesError("section_edits 必须为非空列表")
    cur_judg = judg_body
    cur_kill = kill_body
    for idx, edit in enumerate(section_edits):
        if not isinstance(edit, dict):
            raise OwnerNotesError(f"section_edits[{idx}] 必须为对象")
        target = edit.get("target")
        replacement = edit.get("replacement")
        if not isinstance(target, str) or not target:
            raise OwnerNotesError(f"section_edits[{idx}].target 必须为非空字符串")
        if not isinstance(replacement, str):
            raise OwnerNotesError(f"section_edits[{idx}].replacement 必须为字符串")
        c1 = cur_judg.count(target)
        c2 = cur_kill.count(target)
        total = c1 + c2
        if total == 0:
            raise OwnerNotesError(
                f"section_edits target not found in editable sections: {target[:80]!r}"
            )
        if total > 1:
            raise OwnerNotesError(
                f"section_edits target matched {total} times; include more surrounding context: {target[:80]!r}"
            )
        if c1 == 1:
            cur_judg = cur_judg.replace(target, replacement, 1)
        else:
            cur_kill = cur_kill.replace(target, replacement, 1)
    return cur_judg, cur_kill


def _merge_section_body(
    existing_body: str, new_text: str | None, patch_mode: str
) -> str:
    if new_text is None:
        return existing_body
    cleaned = new_text.strip()
    if (
        patch_mode == "append"
        and existing_body
        and existing_body != _PLACEHOLDER_BODY
    ):
        return f"{existing_body}\n{cleaned}" if cleaned else existing_body
    return cleaned or _PLACEHOLDER_BODY


def _build_unified_diff(
    existing_md: str | None, proposed_md: str, filename: str
) -> tuple[str, dict[str, int]]:
    old_lines = (existing_md or "").splitlines()
    new_lines = proposed_md.splitlines()
    diff_lines = list(
        difflib.unified_diff(
            old_lines,
            new_lines,
            fromfile=f"a/{filename}",
            tofile=f"b/{filename}",
            lineterm="",
            n=2,
        )
    )
    added = sum(
        1 for line in diff_lines if line.startswith("+") and not line.startswith("+++")
    )
    removed = sum(
        1 for line in diff_lines if line.startswith("-") and not line.startswith("---")
    )
    return "\n".join(diff_lines), {"added_lines": added, "removed_lines": removed}


def _read_all_theme_contents(config: AppConfig) -> dict[str, str]:
    themes_content: dict[str, str] = {}
    themes_dir = config.owner_notes_dir / "_themes"
    if not themes_dir.is_dir():
        return themes_content
    for md_path in sorted(themes_dir.glob("*.md")):
        try:
            canonical_tid, _ = normalize_theme_id(md_path.stem)
        except ValueError:
            continue
        try:
            themes_content[canonical_tid] = md_path.read_text(encoding="utf-8")
        except OSError:
            continue
    return themes_content


def read_owner_notes(
    config: AppConfig,
    *,
    scope: str = "all",
    ticker: str | None = None,
    theme_id: str | None = None,
    include_pending_proposals: bool = False,
) -> dict[str, Any]:
    """
    只读查询三层驾驶舱笔记（04_owner_notes/），支持单层精确读取或全局索引。
    对 scope='ticker' 直接读取磁盘文件，兼容尚未入库 SQLite 的 note-only 标的。
    """
    norm_scope = str(scope or "all").strip().lower()
    if norm_scope not in {"all", "macro", "theme", "ticker"}:
        raise OwnerNotesError(
            f"scope 必须为 all / macro / theme / ticker，收到: {scope!r}"
        )

    out: dict[str, Any] = {"scope": norm_scope}
    pending_target_id: str | None = None

    if norm_scope == "macro":
        target = _resolve_note_target(config, scope="macro")
        note_path: Path = target["note_path"]
        exists = note_path.is_file()
        out.update(
            {
                "target_id": target["target_id"],
                "note_path": str(note_path),
                "exists": exists,
                "content": note_path.read_text(encoding="utf-8") if exists else None,
                "affected_tickers": find_affected_tickers_for_scope(config, scope="macro"),
                "theme_notes_summary": build_theme_notes_summary(config),
            }
        )
        pending_target_id = target["target_id"]

    elif norm_scope == "theme":
        if theme_id and str(theme_id).strip():
            target = _resolve_note_target(config, scope="theme", theme_id=theme_id)
            note_path = target["note_path"]
            exists = note_path.is_file()
            out.update(
                {
                    "theme_id": target["theme_id"],
                    "target_id": target["target_id"],
                    "note_path": str(note_path),
                    "exists": exists,
                    "content": note_path.read_text(encoding="utf-8") if exists else None,
                    "affected_tickers": find_affected_tickers_for_scope(
                        config, scope="theme", theme_id=target["theme_id"]
                    ),
                }
            )
            pending_target_id = target["target_id"]
        else:
            out.update(
                {
                    "themes": _read_all_theme_contents(config),
                    "theme_notes_summary": build_theme_notes_summary(config),
                    "theme_hub_catalog": build_theme_hub_catalog(config),
                }
            )

    elif norm_scope == "ticker":
        if ticker and str(ticker).strip():
            target = _resolve_note_target(config, scope="ticker", ticker=ticker)
            norm_t = target["ticker"]
            note_path = target["note_path"]
            exists = note_path.is_file()
            content = note_path.read_text(encoding="utf-8") if exists else None

            in_db = False
            conn = get_db_connection(config)
            try:
                row = conn.execute(
                    "SELECT 1 FROM companies WHERE ticker = ?", (norm_t,)
                ).fetchone()
                in_db = row is not None
            finally:
                conn.close()

            linked_themes = (
                sorted(
                    set(_extract_existing_linked_themes(content))
                    | set(extract_theme_mentions(content))
                )
                if content
                else []
            )
            linked_theme_notes: dict[str, str] = {}
            for tid in linked_themes:
                try:
                    _, slug = normalize_theme_id(tid)
                except ValueError:
                    continue
                t_path = config.owner_notes_dir / "_themes" / f"{slug}.md"
                if t_path.is_file():
                    linked_theme_notes[tid] = t_path.read_text(encoding="utf-8")

            out.update(
                {
                    "ticker": norm_t,
                    "target_id": target["target_id"],
                    "note_path": str(note_path),
                    "exists": exists,
                    "in_database": in_db,
                    "content": content,
                    "linked_themes": linked_themes,
                    "risk_traits": _extract_existing_risk_traits(content) if content else [],
                    "linked_theme_notes": linked_theme_notes,
                }
            )
            pending_target_id = target["target_id"]
        else:
            ticker_summaries, note_only = _list_ticker_notes_summary(config)
            out.update(
                {
                    "count": len(ticker_summaries),
                    "tickers": ticker_summaries,
                    "note_only_tickers": note_only,
                }
            )

    else:  # norm_scope == "all"
        macro_target = _resolve_note_target(config, scope="macro")
        macro_path: Path = macro_target["note_path"]
        macro_exists = macro_path.is_file()
        ticker_summaries, note_only = _list_ticker_notes_summary(config)
        out.update(
            {
                "macro": {
                    "exists": macro_exists,
                    "note_path": str(macro_path),
                    "content": macro_path.read_text(encoding="utf-8") if macro_exists else None,
                },
                "themes": build_theme_notes_summary(config),
                "theme_contents": _read_all_theme_contents(config),
                "theme_hub_catalog": build_theme_hub_catalog(config),
                "tickers": ticker_summaries,
                "note_only_tickers": note_only,
            }
        )

    if include_pending_proposals:
        out["pending_proposals"] = _list_pending_proposals(
            config,
            scope=None if norm_scope == "all" else norm_scope,
            target_id=pending_target_id,
        )
    return out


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
    driver_category: str | None = None, stance: str | None = None, confidence: str | None = None,
    holding_horizon: str | None = None, next_review_date: str | None = None, display_title: str | None = None,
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
    if (
        target["scope"] == "ticker"
        and mode == "append"
        and existing_md is not None
    ):
        if norm_linked_themes is not None:
            final_linked_themes = sorted(
                set(_extract_existing_linked_themes(existing_md)) | set(norm_linked_themes)
            )
        if norm_risk_traits is not None:
            final_risk_traits = sorted(
                set(_extract_existing_risk_traits(existing_md)) | set(norm_risk_traits)
            )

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

    try:
        vcs_meta = validate_and_pack_vcs_metadata(
            config, driver_category=driver_category, stance=stance, confidence=confidence,
            holding_horizon=holding_horizon, next_review_date=next_review_date, display_title=display_title,
        )
    except LogicVcsError as exc:
        raise OwnerNotesError(str(exc)) from exc
    proposal_id = f"{target['proposal_prefix']}{uuid.uuid4().hex[:10]}"
    proposal = {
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
    if superseded_ids:
        resp["superseded_proposals"] = superseded_ids
    if target["scope"] in ("macro", "theme"):
        resp["affected_tickers"] = find_affected_tickers_for_scope(
            config, scope=target["scope"], theme_id=target["theme_id"]
        )
    if target["scope"] == "macro":
        resp["theme_notes_summary"] = build_theme_notes_summary(config)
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

        _atomic_write(note_path, proposal["proposed_content"])
        arch_to_sync = proposal.get("confirmed_archetype_to_sync") or proposal.get("requested_archetype")
        if target["scope"] == "ticker" and target["ticker"] and arch_to_sync:
            valid_archetypes = set(load_archetypes(config).keys()) | set(_VALID_ARCHETYPES)
            if arch_to_sync in valid_archetypes:
                conn = get_db_connection(config)
                try:
                    conn.execute(
                        "UPDATE companies SET archetype = ?, archetype_confirmed_by_owner = 1, updated_at = ? "
                        "WHERE ticker = ?",
                        (arch_to_sync, utc_now_iso(), target["ticker"]),
                    )
                    conn.commit()
                finally:
                    conn.close()
        vcs_res = sync_and_record_owner_commit(
            config, scope=target["scope"], target_id=target["target_id"],
            prev_md=current_md, new_md=proposal["proposed_content"], proposal=proposal,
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
            config, scope=target["scope"], target_id=target["target_id"], hist_dir=hist_dir,
            snap_name_re=snap_name_re, snapshots=snapshots, snapshot_filename=snapshot_filename, commit_id=commit_id,
        )
    except LogicVcsError as exc:
        raise OwnerNotesError(str(exc)) from exc

    note_path: Path = target["note_path"]
    with file_lock(config.owner_notes_dir / f".{prefix}lock"):
        prev_md = note_path.read_text(encoding="utf-8") if note_path.is_file() else None
        if prev_md is not None:
            ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
            _atomic_write(hist_dir / f"{prefix}{ts}_pre_rollback.md", prev_md)
        _atomic_write(note_path, restored_content)
        if target["scope"] == "ticker" and target["ticker"]:
            arch_match = _CONFIRMED_ARCHETYPE_RE.search(restored_content)
            valid_archetypes = set(load_archetypes(config).keys()) | set(_VALID_ARCHETYPES)
            if arch_match and arch_match.group(1) in valid_archetypes:
                conn = get_db_connection(config)
                try:
                    conn.execute(
                        "UPDATE companies SET archetype = ?, archetype_confirmed_by_owner = 1, updated_at = ? WHERE ticker = ?",
                        (arch_match.group(1), utc_now_iso(), target["ticker"]),
                    )
                    conn.commit()
                finally:
                    conn.close()
        vcs_rb = record_owner_rollback_commit(
            config, scope=target["scope"], target_id=target["target_id"],
            prev_md=prev_md, restored_md=restored_content, restored_from=restored_from_label, reverted_commit_id=commit_id,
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
