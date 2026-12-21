"""Shared constants, regexes, validation, and path helpers for owner_notes."""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from modules.briefing_engine import extract_theme_mentions, normalize_theme_id
from modules.core_store import AppConfig, validate_ticker
from modules.core_store.manifest import atomic_write_text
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
