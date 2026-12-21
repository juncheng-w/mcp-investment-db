"""Three-layer Markdown rendering, section patching, and unified diff helpers."""

from __future__ import annotations

import difflib
import re
from typing import Any

from modules.briefing_engine import STANDARD_THEME_HUBS
from modules.core_store.logging_utils import utc_now_iso

from .common import (
    OwnerNotesError,
    _PLACEHOLDER_BODY,
    _SECTION_HISTORY,
    _SECTION_MACRO_JUDGMENT,
    _SECTION_MACRO_KILL,
    _SECTION_THEME_JUDGMENT,
    _SECTION_THEME_KILL,
    _SECTION_TICKER_ANCHOR,
    _SECTION_TICKER_THESIS,
    _SECTION_TICKER_THESIS_LEGACY,
    _extract_existing_history_lines,
    _extract_existing_linked_themes,
    _extract_existing_risk_traits,
    _extract_section_body,
)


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
