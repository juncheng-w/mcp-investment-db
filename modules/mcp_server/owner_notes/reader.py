"""Read-only three-layer owner_notes inspection, theme summaries, and affected-ticker lookup."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from modules.briefing_engine import (
    STANDARD_THEME_HUBS,
    build_theme_hub_catalog,
    extract_theme_mentions,
    load_evidence_links,
    normalize_theme_id,
)
from modules.core_store import AppConfig, get_db_connection, get_logger, validate_ticker
from modules.logic_vcs import build_entity_view, render_entity_markdown

from .common import (
    OwnerNotesError,
    _LAST_UPDATED_RE,
    _PLACEHOLDER_BODY,
    _THEME_DEF_RE,
    _extract_existing_linked_themes,
    _extract_existing_risk_traits,
    _proposals_dir,
    _resolve_note_target,
)
from .render import _extract_scope_section_bodies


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


def _attach_entity_view(
    out: dict[str, Any],
    config: AppConfig,
    *,
    scope: str,
    target_id: str,
    raw_content: str | None,
) -> None:
    entity_view = build_entity_view(
        config,
        scope=scope,
        target_id=target_id,
        include_resolved=False,
    )
    out["entity_view"] = entity_view
    out["rendered_markdown"] = render_entity_markdown(
        entity_view, raw_note_content=raw_content
    )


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
        content = note_path.read_text(encoding="utf-8") if exists else None
        out.update(
            {
                "target_id": target["target_id"],
                "note_path": str(note_path),
                "exists": exists,
                "content": content,
                "affected_tickers": find_affected_tickers_for_scope(config, scope="macro"),
                "theme_notes_summary": build_theme_notes_summary(config),
            }
        )
        _attach_entity_view(
            out, config, scope="macro", target_id=target["target_id"], raw_content=content
        )
        pending_target_id = target["target_id"]

    elif norm_scope == "theme":
        if theme_id and str(theme_id).strip():
            target = _resolve_note_target(config, scope="theme", theme_id=theme_id)
            note_path = target["note_path"]
            exists = note_path.is_file()
            content = note_path.read_text(encoding="utf-8") if exists else None
            out.update(
                {
                    "theme_id": target["theme_id"],
                    "target_id": target["target_id"],
                    "note_path": str(note_path),
                    "exists": exists,
                    "content": content,
                    "affected_tickers": find_affected_tickers_for_scope(
                        config, scope="theme", theme_id=target["theme_id"]
                    ),
                }
            )
            _attach_entity_view(
                out, config, scope="theme", target_id=target["target_id"], raw_content=content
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
            _attach_entity_view(
                out, config, scope="ticker", target_id=target["target_id"], raw_content=content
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
