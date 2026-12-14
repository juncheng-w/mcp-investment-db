"""MCP 工具注册表与确定性/异步业务适配器（遵循 ADR-011 四层隔离与两段式驾驶舱规范）。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from modules.briefing_engine import (
    build_confidence_audit,
    build_theme_hub_catalog,
    gather_ticker_dossier_inputs,
    generate_briefing,
    load_evidence_links,
    load_layered_owner_notes,
    query_links_for_ticker,
    validate_mandate,
)
from modules.core_store import (
    AppConfig,
    get_db_connection,
    init_workspace,
    load_archetypes,
    load_manifest,
    upsert_company,
    validate_ticker,
)
from modules.delta_monitor import (
    get_ticker_policy,
    ingest_manual_event,
    load_tracking_policy,
    run_delta_monitor,
    run_tracking_cycle,
    set_ticker_policy,
    sync_policy_with_db_companies,
    triage_pending_events_for_ticker,
)
from modules.market_ingestor import ingest_market_ticker
from modules.metrics_engine import compute_ticker_metrics
from modules.qualitative_curator import curate_ticker, summarize_cost_ledger
from modules.sec_ingestor import ingest_ticker

from .jobs import JobManager
from .notifier import format_duration_cn
from .owner_notes import (
    commit_owner_note_update,
    propose_owner_note_update,
    rollback_owner_note,
)


class ToolExecutionError(ValueError):
    """MCP 工具参数校验或业务前置条件失败时抛出（返回清晰的 isError 提示）。"""


def _safe_tickers(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ToolExecutionError("tickers 必须是非空股票代码数组，例如 ['V', 'MU', 'ORCL']")
    return [validate_ticker(str(t)) for t in raw]


_COMPACT_QUARTER_FIELDS = (
    "fiscal_year",
    "fiscal_period",
    "period_end_date",
    "filing_date",
    "revenue",
    "gross_margin",
    "operating_margin",
    "ebitda",
    "ocf",
    "capex",
    "fcf_ex_sbc",
    "capex_to_dep",
    "dio",
    "net_debt_to_ebitda",
    "interest_coverage",
    "roic",
    "rpo_backlog",
)

_COMPACT_ANNUAL_FIELDS = _COMPACT_QUARTER_FIELDS + (
    "fcf_standard",
    "sbc_to_revenue",
    "net_debt",
    "diluted_shares",
    "source",
)


def _compact_period_row(row: dict[str, Any] | None, fields: tuple[str, ...]) -> dict[str, Any] | None:
    if row is None:
        return None
    return {k: row.get(k) for k in fields if k in row}


def _deduplicate_ticker_links(
    links: dict[str, list[dict[str, Any]]],
    ticker: str,
) -> list[dict[str, Any]]:
    norm_t = ticker.upper()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for bucket in ("outgoing", "incoming", "cross_company"):
        for item in links.get(bucket) or []:
            lid = str(item.get("link_id") or "")
            key = lid or f"{item.get('source_id')}->{item.get('relation')}->{item.get('target_id')}"
            if key in seen:
                continue
            seen.add(key)
            src_t = str(item.get("source_ticker") or "").upper()
            dst_t = str(item.get("target_ticker") or "").upper()
            if src_t == norm_t and dst_t == norm_t:
                direction, scope = "self", "intra_company"
            elif src_t == norm_t:
                direction, scope = "outgoing", "cross_company"
            else:
                direction, scope = "incoming", "cross_company"
            enriched = dict(item)
            enriched["direction"] = direction
            enriched["scope"] = scope
            out.append(enriched)
    return out


def _aggregate_insider_trades(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """按 同日+同人+同交易类型+10b5-1 聚合公开市场买卖（P/S），并折叠 M-Exercise / F-TaxWithhold 等非市场噪音。"""
    non_market_counts: dict[str, int] = {}
    buckets: dict[tuple[Any, ...], dict[str, Any]] = {}

    for tr in trades:
        ttype = str(tr.get("transaction_type") or "UNKNOWN")
        if not ttype.startswith(("P", "S")):
            non_market_counts[ttype] = non_market_counts.get(ttype, 0) + 1
            continue
        tdate = tr.get("transaction_date") or tr.get("filing_date") or "UNKNOWN"
        name = tr.get("insider_name") or "UNKNOWN"
        title = tr.get("insider_title")
        plan = tr.get("is_10b5_1")
        key = (tdate, name, ttype, plan)
        shares = float(tr.get("shares") or 0.0)
        val = float(tr.get("total_value") or 0.0)
        if key not in buckets:
            buckets[key] = {
                "transaction_date": tdate,
                "insider_name": name,
                "insider_title": title,
                "transaction_type": ttype,
                "is_10b5_1": plan,
                "fill_count": 1,
                "total_shares": shares,
                "total_value": val,
            }
        else:
            b = buckets[key]
            b["fill_count"] += 1
            b["total_shares"] += shares
            b["total_value"] += val

    market_trades: list[dict[str, Any]] = []
    for b in sorted(buckets.values(), key=lambda x: str(x["transaction_date"]), reverse=True):
        sh = b["total_shares"]
        tv = b["total_value"]
        b["total_shares"] = round(sh, 2)
        b["total_value"] = round(tv, 2)
        b["weighted_avg_price"] = round(tv / sh, 4) if sh > 0 and tv > 0 else None
        market_trades.append(b)

    return {
        "market_trades_aggregated": market_trades[:15],
        "non_market_folded_counts": non_market_counts,
    }


def _compact_knowledge(kb: dict[str, Any] | None) -> dict[str, Any] | None:
    if kb is None:
        return None
    return {
        "archetype": kb.get("archetype"),
        "updated_at": kb.get("updated_at"),
        "profile": kb.get("profile"),
        "cycle_timeline": kb.get("cycle_timeline"),
        "promise_tracker": kb.get("promise_tracker"),
        "red_team": kb.get("red_team"),
    }


def _read_decision_dossier(
    config: AppConfig,
    tickers: list[str],
    *,
    detail_level: str = "compact",
) -> dict[str, Any]:
    level = detail_level.strip().lower()
    if level not in ("compact", "standard", "full"):
        raise ToolExecutionError(
            f"detail_level 必须为 'compact' / 'standard' / 'full'，收到: {detail_level!r}"
        )

    links_doc = load_evidence_links(config)
    layered_notes = load_layered_owner_notes(
        config, tickers=tickers, evidence_links_doc=links_doc
    )
    dossiers: list[dict[str, Any]] = []
    for t in tickers:
        try:
            bundle = gather_ticker_dossier_inputs(config, t)
        except ValueError as exc:
            raise ToolExecutionError(str(exc)) from exc
        conf = build_confidence_audit(bundle)
        links = query_links_for_ticker(links_doc, t)
        trades = bundle.get("insider_trades") or []
        t_themes = layered_notes["linked_themes_by_ticker"].get(t, [])

        if level in ("compact", "standard"):
            latest_ann = _compact_period_row((bundle.get("annuals") or [None])[0], _COMPACT_ANNUAL_FIELDS)
            recent_q = [
                _compact_period_row(q, _COMPACT_QUARTER_FIELDS)
                for q in (bundle.get("quarterlies") or [])[:4]
            ]
            entry: dict[str, Any] = {
                "ticker": t,
                "company": bundle["company"],
                "period_alignment": bundle["period_alignment"],
                "latest_annual": latest_ann,
                "recent_quarterlies": recent_q,
                "valuation_snapshot": bundle.get("valuation_snapshot"),
                "latest_rpo": bundle.get("latest_rpo"),
                "confidence_audit": conf,
                "curated_knowledge_L1": _compact_knowledge(bundle.get("knowledge")),
                "linked_themes": t_themes,
                "owner_notes_L2": bundle.get("owner_note"),
                "evidence_links": _deduplicate_ticker_links(links, t),
            }
            if level == "standard":
                entry["insider_trades_aggregated"] = _aggregate_insider_trades(trades)
            dossiers.append(entry)
        else:
            dossiers.append(
                {
                    "ticker": t,
                    "company": bundle["company"],
                    "period_alignment": bundle["period_alignment"],
                    "latest_annual": (bundle.get("annuals") or [None])[0],
                    "recent_quarterlies": (bundle.get("quarterlies") or [])[:4],
                    "valuation_snapshot": bundle.get("valuation_snapshot"),
                    "latest_rpo": bundle.get("latest_rpo"),
                    "confidence_audit": conf,
                    "insider_trades_aggregated": _aggregate_insider_trades(trades),
                    "recent_insider_trades_raw": trades[:12],
                    "curated_knowledge_L1": bundle.get("knowledge"),
                    "linked_themes": t_themes,
                    "owner_notes_L2": bundle.get("owner_note"),
                    "evidence_links": _deduplicate_ticker_links(links, t),
                }
            )
    return {
        "detail_level": level,
        "note": "本数据包由纯确定性 Python 代码聚合（0 额外 LLM Token 消耗），包含一区硬事实（含完整 TTM 指标）、二区 L1 盲审定性档案、三区 L2 三层驾驶舱（全市场宏观 + 关联行业 Theme + 单标的微观）及去重双链网；请结合用户对话直接分析汇报，严禁给出买卖建议或目标价。",
        "owner_macro_context_L2": layered_notes["market_macro"],
        "owner_theme_notes_L2": layered_notes["relevant_theme_notes"],
        "theme_hub_catalog": build_theme_hub_catalog(config),
        "dossiers": dossiers,
    }


def _list_companies(config: AppConfig) -> dict[str, Any]:
    init_workspace(config)
    conn = get_db_connection(config)
    try:
        rows = conn.execute(
            "SELECT ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at "
            "FROM companies ORDER BY ticker"
        ).fetchall()
    finally:
        conn.close()

    items: list[dict[str, Any]] = []
    for r in rows:
        t = r["ticker"]
        bundle = gather_ticker_dossier_inputs(config, t)
        conf = build_confidence_audit(bundle)
        snap = bundle.get("valuation_snapshot") or {}
        pa = bundle.get("period_alignment") or {}
        items.append(
            {
                "ticker": t,
                "company_name": r["company_name"],
                "archetype": r["archetype"],
                "archetype_confirmed_by_owner": bool(r["archetype_confirmed_by_owner"]),
                "price": snap.get("price"),
                "snapshot_date": snap.get("snapshot_date"),
                "market_cap_usd": snap.get("market_cap"),
                "pb": snap.get("pb"),
                "pb_hist_percentile": snap.get("pb_hist_percentile"),
                "ev_ebitda": snap.get("ev_ebitda"),
                "ev_ebitda_hist_percentile": snap.get("ev_ebitda_hist_percentile"),
                "fcf_yield_ex_sbc": snap.get("fcf_yield_ex_sbc"),
                "ttm_basis": pa.get("ttm_basis_label"),
                "overall_coverage": conf["overall_coverage"],
                "history_years_used": conf["history_years_used"],
                "verified_citations_count": conf["verified_citations_count"],
                "upcoming_catalysts": conf["upcoming_catalysts"],
                "gaps": conf["gaps"],
                "has_owner_note": bundle.get("owner_note") is not None,
            }
        )
    layered_notes = load_layered_owner_notes(config)
    return {
        "count": len(items),
        "owner_context_summary": {
            "has_market_macro": layered_notes["has_market_macro"],
            "theme_notes_available": layered_notes["all_theme_ids_with_notes"],
        },
        "companies": items,
    }


_SECTION_HEADING_RE = re.compile(
    r"(?im)^\s*(?:note\s+\d+[^\n]{0,80}|item\s+\d+[a-z]?(?:\.|\b)[^\n]{0,80}|part\s+[ivx]+[^\n]{0,40})"
)


def _compile_single_kw_pattern(
    kw: str,
    *,
    whole_word: bool,
    case_sensitive: bool | None,
    match_inflections: bool = True,
) -> tuple[str, re.Pattern[str]]:
    esc = re.escape(kw)
    if whole_word and match_inflections and len(kw) >= 4 and kw.isascii() and kw.isalpha() and kw.islower():
        # 小写英文实词自动兼容常见单复数/时态后缀（如 prepayment -> prepayments, repurchase -> repurchases/repurchased/repurchasing）
        if kw.endswith("e"):
            esc = re.escape(kw[:-1]) + r"(?:es|ed|ing|e)"
        else:
            esc = esc + r"(?:s|es|ed|ing)?"
    if whole_word:
        prefix = r"\b" if re.match(r"^\w", kw) else ""
        suffix = r"\b" if re.search(r"\w$", kw) else ""
        esc = f"{prefix}{esc}{suffix}"
    if case_sensitive is None:
        is_upper_acronym = (
            len(kw) >= 2 and kw.isascii() and any(c.isalpha() for c in kw) and kw == kw.upper()
        )
        flag_str = "?-i" if is_upper_acronym else "?i"
        re_flags = 0 if is_upper_acronym else re.IGNORECASE
    else:
        flag_str = "?-i" if case_sensitive else "?i"
        re_flags = 0 if case_sensitive else re.IGNORECASE
    return f"({flag_str}:{esc})", re.compile(esc, re_flags)


def _compile_filing_search_pattern(
    keywords: list[str],
    *,
    whole_word: bool,
    case_sensitive: bool | None,
    match_inflections: bool = True,
) -> tuple[re.Pattern[str], list[tuple[str, re.Pattern[str]]]]:
    ordered = sorted(keywords, key=len, reverse=True)
    branches: list[str] = []
    per_kw: list[tuple[str, re.Pattern[str]]] = []
    for kw in ordered:
        br, pat = _compile_single_kw_pattern(
            kw,
            whole_word=whole_word,
            case_sensitive=case_sensitive,
            match_inflections=match_inflections,
        )
        branches.append(br)
        per_kw.append((kw, pat))
    return re.compile("|".join(branches)), per_kw


def _is_front_glossary_hit(text: str, pos: int) -> bool:
    """仅跳过 10-K/10-Q/DEF 14A 文首前段（前 10% / 35KB 内）的术语定义表与目录页，绝不误伤后文财务附注表格。"""
    if len(text) < 25000:
        return False
    front_cutoff = min(int(len(text) * 0.10), 35000)
    if pos >= front_cutoff:
        return False

    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    if line_end == -1:
        line_end = len(text)
    line = text[line_start:line_end]
    if re.search(r"\|[^|\n]{1,60}\|[^|\n]{5,}", line):
        return True
    window = text[max(0, pos - 600) : min(len(text), pos + 600)].lower()
    if any(marker in window for marker in ("table of contents", "glossary", "abbreviations", "defined terms")):
        return True
    if pos < min(int(len(text) * 0.04), 12000):
        return True
    return False


def _detect_section_hint(text: str, pos: int) -> str | None:
    window_start = max(0, pos - 45000)
    window = text[window_start:pos]
    last_hint: str | None = None
    for hm in _SECTION_HEADING_RE.finditer(window):
        cand = " ".join(hm.group(0).split())
        if len(cand) >= 4 and len(cand) <= 85:
            last_hint = cand
    return last_hint


def _score_snippet_relevance(
    snippet: str,
    matched_kws: list[str],
    total_occ: int,
) -> float:
    """轻量段落相关性打分：多词同段共现权重最高，自然语言叙事优先于纯利润表数字行（如 Hardware | 774）。"""
    score = len(matched_kws) * 15.0 + min(total_occ, 5) * 2.0
    words = len(re.findall(r"[A-Za-z]{4,}", snippet))
    pipes = snippet.count("|")
    if words >= 25:
        score += 4.0
    if pipes >= 6 and words < 18:
        score -= 6.0
    return round(score, 2)


def _search_raw_filings(
    config: AppConfig,
    *,
    ticker: str,
    keywords: list[str],
    doc_types: list[str] | None = None,
    max_hits_per_doc: int = 3,
    window_chars: int = 600,
    whole_word: bool = True,
    match_inflections: bool = True,
    case_sensitive: bool | None = None,
    skip_glossary: bool = True,
    section_filter: str | None = None,
    match_mode: str = "any",
    sort_by: str = "relevance",
    offset: int = 0,
) -> dict[str, Any]:
    norm_ticker = validate_ticker(ticker)
    if not keywords:
        raise ToolExecutionError("keywords 必须是非空关键词列表")
    clean_kws = [k.strip() for k in keywords if str(k).strip()]
    if not clean_kws:
        raise ToolExecutionError("keywords 不能为空白")

    mode = match_mode.strip().lower()
    if mode not in ("any", "all"):
        raise ToolExecutionError(f"match_mode 必须为 'any' 或 'all'，收到: {match_mode!r}")
    s_by = sort_by.strip().lower()
    if s_by not in ("relevance", "position"):
        raise ToolExecutionError(f"sort_by 必须为 'relevance' 或 'position'，收到: {sort_by!r}")

    allowed_types = set(
        doc_types
        or ("sec_10k", "sec_10q", "sec_8k", "sec_def14a", "manual_transcript")
    )
    manifest = load_manifest(config, norm_ticker)
    vault_dir = config.raw_vault_dir / norm_ticker

    ok_arts = [
        a
        for a in manifest.get("artifacts", [])
        if a.get("status") == "ok" and a.get("doc_type") in allowed_types
    ]
    ok_arts.sort(key=lambda a: (a.get("filing_date") or "", a.get("period_end_date") or ""), reverse=True)

    hits: list[dict[str, Any]] = []
    doc_summaries: list[dict[str, Any]] = []
    skipped_zero_hit_docs = 0
    clamped_window = max(200, min(int(window_chars), 2400))
    half = clamped_window // 2
    per_doc_cap = max(1, min(int(max_hits_per_doc), 12))
    offset_idx = max(0, int(offset))
    sec_kw = section_filter.strip().lower() if section_filter and section_filter.strip() else None

    pattern, per_kw_patterns = _compile_filing_search_pattern(
        clean_kws,
        whole_word=whole_word,
        case_sensitive=case_sensitive,
        match_inflections=match_inflections,
    )

    for art in ok_arts:
        fpath = vault_dir / art["relative_path"]
        if not fpath.is_file():
            continue
        text = fpath.read_text(encoding="utf-8", errors="replace")

        raw_matches: list[re.Match[str]] = []
        last_end = -1
        for m in pattern.finditer(text):
            if m.start() < last_end:
                continue
            raw_matches.append(m)
            last_end = min(len(text), m.end() + half)

        if not raw_matches:
            continue

        filtered_items: list[dict[str, Any]] = []
        for m in raw_matches:
            if skip_glossary and _is_front_glossary_hit(text, m.start()):
                continue
            start = max(0, m.start() - half)
            end = min(len(text), m.end() + half)
            snippet = text[start:end]

            # 计算当前段落窗口内命中的独立关键词与总频次（用于 AND 共现过滤与相关性排序）
            matched_kws_in_win: list[str] = []
            total_occ = 0
            for kw, kw_pat in per_kw_patterns:
                occ = len(kw_pat.findall(snippet))
                if occ > 0:
                    matched_kws_in_win.append(kw)
                    total_occ += occ

            if mode == "all" and len(matched_kws_in_win) < len(per_kw_patterns):
                continue

            sec_hint = _detect_section_hint(text, m.start())
            if sec_kw:
                local_head = text[max(0, m.start() - 1200) : m.start()].lower()
                hint_l = (sec_hint or "").lower()
                if sec_kw not in hint_l and sec_kw not in local_head:
                    continue

            rel_score = _score_snippet_relevance(snippet, matched_kws_in_win, total_occ)
            filtered_items.append(
                {
                    "artifact_id": art["artifact_id"],
                    "doc_type": art["doc_type"],
                    "source_doc": art["relative_path"],
                    "filing_date": art.get("filing_date"),
                    "period_end_date": art.get("period_end_date"),
                    "section_hint": sec_hint,
                    "matched_keyword": m.group(0),
                    "matched_keywords_in_window": matched_kws_in_win,
                    "relevance_score": rel_score,
                    "char_offset": m.start(),
                    "snippet": snippet,
                }
            )

        if s_by == "relevance":
            filtered_items.sort(key=lambda x: (-x["relevance_score"], x["char_offset"]))

        if not filtered_items:
            skipped_zero_hit_docs += 1
            continue

        selected = filtered_items[offset_idx : offset_idx + per_doc_cap]
        doc_summaries.append(
            {
                "artifact_id": art["artifact_id"],
                "doc_type": art["doc_type"],
                "source_doc": art["relative_path"],
                "filing_date": art.get("filing_date"),
                "total_hits_in_doc": len(raw_matches),
                "filtered_hits_in_doc": len(filtered_items),
                "returned_hits_in_doc": len(selected),
            }
        )
        for item in selected:
            if len(hits) >= 24:
                break
            hits.append(item)
        if len(hits) >= 24:
            break

    return {
        "ticker": norm_ticker,
        "keywords": clean_kws,
        "search_options": {
            "whole_word": whole_word,
            "match_inflections": match_inflections,
            "case_sensitive": "auto_acronym" if case_sensitive is None else case_sensitive,
            "skip_glossary": skip_glossary,
            "section_filter": sec_kw,
            "match_mode": mode,
            "sort_by": s_by,
            "window_chars": clamped_window,
            "offset": offset_idx,
            "max_hits_per_doc": per_doc_cap,
        },
        "hits_count": len(hits),
        "skipped_zero_hit_docs": skipped_zero_hit_docs,
        "doc_summaries": doc_summaries,
        "hits": hits,
    }


def _get_latest_briefing(
    config: AppConfig,
    *,
    report_name: str | None = None,
    max_chars: int = 40000,
) -> dict[str, Any]:
    bdir = config.data_dir / "05_briefings"
    if not bdir.is_dir():
        return {"available_reports": [], "selected_report": None}

    files = sorted(bdir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    available = [
        {"name": p.name, "size_bytes": p.stat().st_size}
        for p in files
    ]
    if not files:
        return {"available_reports": [], "selected_report": None}

    if report_name:
        safe_name = Path(report_name).name
        if not safe_name.endswith(".md"):
            safe_name += ".md"
        target = bdir / safe_name
        if not target.is_file():
            raise ToolExecutionError(f"找不到简报文件: {report_name}")
    else:
        target = files[0]

    content = target.read_text(encoding="utf-8")
    truncated = len(content) > max_chars
    return {
        "available_reports": available,
        "selected_report": {
            "name": target.name,
            "truncated": truncated,
            "content": content[:max_chars],
        },
    }


class McpToolRegistry:
    """暴露给 MCP Server (HTTP & stdio) 的工具清单与路由。"""

    def __init__(self, config: AppConfig, job_manager: JobManager) -> None:
        self.config = config
        self.jobs = job_manager

    def list_tools(self) -> list[dict[str, Any]]:
        return [
            {
                "name": "list_companies",
                "description": "【同步秒回·0 Token】列出库内所有追踪的美股标的、所属 Archetype、最新价格/市值/估值历史分位、信源覆盖度体检与近30天预期财报日历。",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_decision_dossier",
                "description": "【同步秒回·0 Token · 核心推荐】为指定标的聚合并返回四层确定性数据包：含完整TTM口径(ebitda/operating_income/roic/net_debt_to_ebitda/interest_coverage/fcf)、10年历史分位、置信度A/B/C审计(含季后增发预警)、L1盲审定性档案、L2三层驾驶舱自动继承(顶层全市场宏观 owner_macro_context_L2 + 关联行业周期 owner_theme_notes_L2 + 单标的微观 owner_notes_L2 及 linked_themes)与去重双链网(带direction/scope标签)。支持 detail_level='compact'(默认，省上下文) | 'standard'(附按同日同人聚合且折叠行权/扣税噪音后的 Form 4 市场买卖) | 'full'(完整原始字段)。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "detail_level": {
                            "type": "string",
                            "enum": ["compact", "standard", "full"],
                            "default": "compact",
                            "description": "compact=去重双链并精简季报(默认)；standard=增加按同日同人聚合且过滤行权/扣税噪音的Form 4明细；full=完整原始字段",
                        },
                    },
                    "required": ["tickers"],
                },
            },
            {
                "name": "search_raw_filings",
                "description": "【同步只读探查】按关键词在本地 Layer 1 Raw Vault（10-K/10-Q/8-K/DEF 14A/电话会原文）中精准检索一手原文。支持词边界(whole_word)、全大写缩写自动区分大小写(CHIPS不匹配chips)、跳过文首Glossary术语表、多词同段共现(match_mode='all'如 ['CHIPS','repurchase'] 或 ['Taiwan','long-lived'])、相关性排序(sort_by='relevance'自动压低纯利润表数字行)、章节过滤(section_filter)及分页(offset)。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ticker": {"type": "string"},
                        "keywords": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "doc_types": {"type": "array", "items": {"type": "string"}},
                        "max_hits_per_doc": {"type": "integer", "default": 3},
                        "window_chars": {
                            "type": "integer",
                            "default": 600,
                            "description": "每条命中的上下文窗口字符数（200~2400，查附注完整表格如 Note 22 建议传 1500）",
                        },
                        "whole_word": {"type": "boolean", "default": True},
                        "match_inflections": {
                            "type": "boolean",
                            "default": True,
                            "description": "默认 true：对小写英文词自动兼容常见单复数/时态后缀（prepayment 兼容 prepayments）",
                        },
                        "case_sensitive": {"type": "boolean", "description": "不传时自动对 CHIPS/RPO 等全大写缩写严格区分大小写"},
                        "skip_glossary": {"type": "boolean", "default": True},
                        "section_filter": {"type": "string", "description": "可选章节过滤词，如 'Note' / 'Geographic' / 'Item 1A' / 'MD&A'"},
                        "match_mode": {
                            "type": "string",
                            "enum": ["any", "all"],
                            "default": "any",
                            "description": "any=命中任一词（默认，按多词共现相关性排序）；all=要求全部关键词在同一段落窗口共现（AND 精准查条款）",
                        },
                        "sort_by": {
                            "type": "string",
                            "enum": ["relevance", "position"],
                            "default": "relevance",
                            "description": "relevance=按多词共现与正文叙事相关性排序（默认）；position=按文档先后顺序",
                        },
                        "offset": {"type": "integer", "default": 0, "description": "跳过前 N 条过滤后命中，用于分页下钻"},
                    },
                    "required": ["ticker", "keywords"],
                },
            },
            {
                "name": "get_evidence_links",
                "description": "【同步秒回】查询全局 ADR-010 Theme 中继枢纽及双向证据链接（supports/contradicts/depends_on/falsifies），支持按 ticker 过滤。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ticker": {"type": "string", "description": "可选，过滤与该标的或关联 Theme 有关的边"},
                    },
                },
            },
            {
                "name": "get_latest_briefing",
                "description": "【同步秒回】列出并读取已归档的 Obsidian 决策简报与增量巡检报告（05_briefings/*.md）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "report_name": {"type": "string", "description": "可选文件名，如 2026_golden_cycle_check.md 或 delta_monitor_latest.md"},
                    },
                },
            },
            {
                "name": "check_deltas",
                "description": "【增量监控】执行 Stage 6 delta_monitor 对比最新指标/公告与既有基线及 Theme 跨公司传导。默认纯确定性 0 Token 快速返回；仅在需要逐条AI红线核查时设 with_ai=true；仅在 Owner 复核异动并要求推进基线时设 commit_baseline=true。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "with_ai": {"type": "boolean", "default": False},
                        "commit_baseline": {"type": "boolean", "default": False},
                    },
                    "required": ["tickers"],
                },
            },
            {
                "name": "propose_owner_note_update",
                "description": "【驾驶舱第一阶段 · Dry-Run 预览 · 三层作用域】在对话与 Owner 讨论出新判断、修正或推翻原有假设后调用。严格按作用域分离：scope='macro' 更新唯一全市场宏观(04_owner_notes/_macro/MARKET.md)；scope='theme' 更新行业/主题中观周期(04_owner_notes/_themes/<Slug>.md，支持自定义新 Theme)；scope='ticker'(默认) 只更新单标的微观逻辑、持有期、挂载 Theme 与估值锚(04_owner_notes/<TICKER>.md)，不在单标的中重复抄写宏观。本工具只生成提案预览，绝不修改正式文件，须获 Owner 明确同意后再调用 commit。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["ticker", "macro", "theme"],
                            "default": "ticker",
                            "description": "目标层级：ticker=单标的微观(默认)，macro=全市场宏观，theme=行业/主题中观",
                        },
                        "ticker": {
                            "type": "string",
                            "description": "当 scope='ticker' 时必填的股票代码",
                        },
                        "theme_id": {
                            "type": "string",
                            "description": "当 scope='theme' 时必填，如 'Theme:Memory_Supply_Discipline' 或自定义 'Theme:Cybersecurity_Platformization'",
                        },
                        "action_type": {"type": "string", "enum": ["add", "revise", "overturn"]},
                        "reason_summary": {"type": "string", "description": "简明扼要说明新增、修正或为何推翻原判断"},
                        "investment_thesis_and_horizon": {
                            "type": "string",
                            "description": "主判断正文：scope='ticker' 为个股投资逻辑/持有期/宏观敞口；scope='macro' 为当前全市场宏观与流动性判断；scope='theme' 为当前行业周期位置与核心判断",
                        },
                        "cycle_horizon_judgment": {
                            "type": "string",
                            "description": "兼容别名（等同于 investment_thesis_and_horizon）",
                        },
                        "valuation_anchor_and_kill_criteria": {
                            "type": "string",
                            "description": "证伪红线正文：scope='ticker' 为估值心理锚与个股证伪红线；scope='macro' 为资产定价约束与宏观证伪线；scope='theme' 为先行观测指标与行业证伪线",
                        },
                        "core_positioning": {
                            "type": "string",
                            "description": "可选：scope='ticker' 更新核心定位备注；scope='theme' 更新主题定义",
                        },
                        "linked_themes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选（仅 scope='ticker'）：该标的显式挂载的 Theme ID 列表，如 ['Theme:Memory_Supply_Discipline', 'Theme:Hyperscaler_AI_CapEx']",
                        },
                    },
                    "required": ["action_type", "reason_summary"],
                },
            },
            {
                "name": "commit_owner_note_update",
                "description": "【驾驶舱第二阶段 · 确认落盘】严禁在未经 Owner 明确口头确认的情况下擅自调用！传入 propose 阶段返回的 proposal_id 并设 confirmed=true，系统会自动备份旧版至 _history/（后悔药）并更新对应层级正式驾驶舱与 Append-Only 演变账本；若为 macro/theme 更新，还会返回受影响的关联标的列表。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "proposal_id": {"type": "string"},
                        "confirmed": {"type": "boolean", "description": "必须为 true（且已获得 Owner 明确同意）"},
                    },
                    "required": ["proposal_id", "confirmed"],
                },
            },
            {
                "name": "rollback_owner_note",
                "description": "【驾驶舱后悔药】查看 _history/ 历史快照或将指定层级驾驶舱（ticker / macro / theme）回退到指定版本。默认 confirmed=false 只列出可用快照；confirmed=true 才执行回退。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["ticker", "macro", "theme"],
                            "default": "ticker",
                        },
                        "ticker": {"type": "string", "description": "scope='ticker' 时必填"},
                        "theme_id": {"type": "string", "description": "scope='theme' 时必填"},
                        "snapshot_filename": {"type": "string"},
                        "confirmed": {"type": "boolean", "default": False},
                    },
                },
            },
            {
                "name": "dispatch_ingest_and_metrics",
                "description": "【异步重任务 · 单并发排队】为指定美股增量拉取最新 SEC EDGAR 一手财报/Form 4/8-K 附件 + 10年日线行情，并运行纯确定性 metrics_engine 入库与导出 CSV。派单后会立即返回 job_id 与预计完成时间，请立刻告知 Owner 并结束本轮回复，严禁循环轮询 get_job_status（完成后系统会自动推送 QQ 邮件）。若接入全新未入库公司，请提供 archetype。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "archetype": {
                            "type": "string",
                            "enum": ["compounder", "cyclical", "transition_capex", "deep_value"],
                            "description": "可选：为新标的设置原型分类",
                        },
                        "force_sec": {
                            "type": "boolean",
                            "default": False,
                            "description": "是否强制重下所有历史 SEC 文件。注意：保持默认 false 即可自动增量拉取全部最新财报、8-K 与 Form 4！仅怀疑本地旧底稿损坏时才设 true（开启后会重下每家约 30 份历史文件，耗时增加 4 倍）。",
                        },
                    },
                    "required": ["tickers"],
                },
            },
            {
                "name": "dispatch_curate",
                "description": "【异步重任务 · 单并发排队】触发 L1 盲审定性官（qualitative_curator）抽取或增量刷新定性档案并过原话引用门禁（严禁传入主观对话上下文）。派单后请立刻向 Owner 汇报 job_id 与预计完成时间并结束本轮回复，严禁循环轮询 get_job_status（完成后自动推 QQ 邮件）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "enable_fast_triage": {"type": "boolean", "default": True},
                    },
                    "required": ["tickers"],
                },
            },
            {
                "name": "dispatch_briefing",
                "description": "【异步重任务 · 独立盲审归档】按《研究委托单》触发库内 briefing_engine 生成离线三分区归档简报并更新 Theme 双链网。内部已支持 SSE 流式保活、标的数>3时自动 Map-Reduce 分批初审+断点续跑以及运行中同参防重，请直接传入完整标的列表，无需手工拆分重派。派单后请立刻汇报预计完成时间并结束本轮回复，严禁循环轮询 get_job_status（完成后自动推 QQ 邮件）。如仅需快速对话探讨，推荐优先用 0 Token 的 get_decision_dossier。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "mandate_id": {"type": "string"},
                        "domain": {"type": "string"},
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "holding_horizon": {"type": "string", "enum": ["short", "medium", "long"]},
                        "cycle_thesis": {"type": "string"},
                        "focus_questions": {"type": "array", "items": {"type": "string"}},
                    },
                    "required": ["mandate_id", "domain", "tickers", "holding_horizon", "cycle_thesis"],
                },
            },
            {
                "name": "get_job_status",
                "description": "【同步秒回】查询异步后台任务的排队/运行/成功/失败状态、实时进度百分比、ETA 与开销摘要；不传 job_id 时返回最近任务列表。注意：若返回状态仍为 queued/running，请直接向 Owner 汇报进度并结束本轮回复，严禁在同一回合内连续轮询！",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                    },
                },
            },
            {
                "name": "manage_tracking_policy",
                "description": "【同步秒回 · 0 Token】查看或调整动态跟踪优先级与高阶模型预算门控（core=核心持仓允许自动升级高阶复核；strike_zone=击球区；watchlist=普通观察池默认仅用 flash-lite，绝不自动花高阶模型钱）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "sync", "set"],
                            "default": "list",
                        },
                        "ticker": {"type": "string", "description": "action=set 时必填"},
                        "tier": {
                            "type": "string",
                            "enum": ["core", "strike_zone", "watchlist"],
                        },
                        "auto_escalate": {"type": "boolean"},
                        "rss_enabled": {"type": "boolean"},
                        "strike_zone_val_pctile": {
                            "type": "number",
                            "description": "可选：估值击球区分位阈值 (0, 1]，例如 0.25 表示 25% 分位以下自动解锁复核",
                        },
                        "clear_strike_zone_pctile": {"type": "boolean", "default": False},
                        "notes": {"type": "string"},
                    },
                },
            },
            {
                "name": "ingest_market_event",
                "description": "【动态事件投喂】向指定标的的事件收件箱（event_inbox.jsonl）投喂一条突发新闻、行业动态或友商信号（自动哈希去重）；设 triage_now=true 时立即调用轻量 flash-lite 对照既定活假设包做撞针评估（受标的预算门控约束）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ticker": {"type": "string"},
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "source": {"type": "string", "default": "mcp"},
                        "url": {"type": "string"},
                        "published_at": {"type": "string"},
                        "triage_now": {"type": "boolean", "default": False},
                        "force_no_escalate": {"type": "boolean", "default": False},
                    },
                    "required": ["ticker", "title"],
                },
            },
            {
                "name": "dispatch_tracking_cycle",
                "description": "【异步重任务 · 单并发排队】启动一轮完整的动态跟踪周期：串行增量刷新行情/可选 SEC/免费 Yahoo RSS（内置 0 Token 标题滤噪）→ 确定性 Diff → flash-lite 批量假设撞针 → 仅 core/击球区受挑战标的升级高阶 Auditor 局部裁决 → 跨公司 Theme 传导并输出 dynamic_tracker_latest.md。派单后请立刻汇报预计完成时间并结束本轮回复，严禁循环轮询 get_job_status（完成后自动推 QQ 邮件）。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选；省略时自动巡检库内全部已建档标的",
                        },
                        "refresh_market": {"type": "boolean", "default": True},
                        "refresh_sec": {"type": "boolean", "default": False},
                        "refresh_rss": {"type": "boolean", "default": True},
                        "with_ai": {"type": "boolean", "default": True},
                        "force_no_escalate": {"type": "boolean", "default": False},
                        "commit_baseline": {"type": "boolean", "default": False},
                    },
                },
            },
            {
                "name": "get_api_cost_summary",
                "description": "【同步秒回 · 0 Token】查询系统大模型 API 开销账本：返回今日、近7天、本月及历史累计的 Token 消耗、按模型分项明细与估算费用（美元/人民币），以及最近若干笔任务开销记录。",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "default": 30,
                            "description": "近 N 天统计窗口（默认 30 天）",
                        },
                        "limit": {
                            "type": "integer",
                            "default": 10,
                            "description": "返回最近多少笔任务花费记录（默认 10 笔）",
                        },
                    },
                },
            },
        ]

    def call_tool(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}

        if name == "list_companies":
            return _list_companies(self.config)

        if name == "get_decision_dossier":
            return _read_decision_dossier(
                self.config,
                _safe_tickers(args.get("tickers")),
                detail_level=str(args.get("detail_level") or "compact"),
            )

        if name == "search_raw_filings":
            cs_raw = args.get("case_sensitive")
            cs_val = bool(cs_raw) if cs_raw is not None else None
            return _search_raw_filings(
                self.config,
                ticker=str(args.get("ticker") or ""),
                keywords=list(args.get("keywords") or []),
                doc_types=args.get("doc_types"),
                max_hits_per_doc=int(args.get("max_hits_per_doc") or 3),
                window_chars=int(args.get("window_chars") or 600),
                whole_word=bool(args.get("whole_word", True)),
                match_inflections=bool(args.get("match_inflections", True)),
                case_sensitive=cs_val,
                skip_glossary=bool(args.get("skip_glossary", True)),
                section_filter=args.get("section_filter"),
                match_mode=str(args.get("match_mode") or "any"),
                sort_by=str(args.get("sort_by") or "relevance"),
                offset=int(args.get("offset") or 0),
            )

        if name == "get_evidence_links":
            doc = load_evidence_links(self.config)
            ticker_opt = args.get("ticker")
            if ticker_opt:
                norm_t = validate_ticker(str(ticker_opt))
                links = _deduplicate_ticker_links(query_links_for_ticker(doc, norm_t), norm_t)
                return {"ticker": norm_t, "count": len(links), "links": links}
            layered_notes = load_layered_owner_notes(self.config)
            return {
                "updated_at": doc.get("updated_at"),
                "count": len(doc.get("links") or []),
                "theme_hub_catalog": build_theme_hub_catalog(self.config),
                "owner_macro_exists": layered_notes["has_market_macro"],
                "owner_theme_notes_available": layered_notes["all_theme_ids_with_notes"],
                "links": doc.get("links") or [],
            }

        if name == "get_latest_briefing":
            return _get_latest_briefing(self.config, report_name=args.get("report_name"))

        if name == "check_deltas":
            tickers = _safe_tickers(args.get("tickers"))
            return run_delta_monitor(
                self.config,
                tickers,
                with_ai=bool(args.get("with_ai", False)),
                commit_baseline=bool(args.get("commit_baseline", False)),
            )

        if name == "propose_owner_note_update":
            lt_raw = args.get("linked_themes")
            lt_val = list(lt_raw) if isinstance(lt_raw, list) else None
            return propose_owner_note_update(
                self.config,
                scope=str(args.get("scope") or "ticker"),
                ticker=str(args.get("ticker") or ""),
                theme_id=args.get("theme_id"),
                action_type=str(args.get("action_type") or ""),
                reason_summary=str(args.get("reason_summary") or ""),
                investment_thesis_and_horizon=args.get("investment_thesis_and_horizon"),
                cycle_horizon_judgment=args.get("cycle_horizon_judgment"),
                valuation_anchor_and_kill_criteria=args.get("valuation_anchor_and_kill_criteria"),
                core_positioning=args.get("core_positioning"),
                linked_themes=lt_val,
            )

        if name == "commit_owner_note_update":
            return commit_owner_note_update(
                self.config,
                proposal_id=str(args.get("proposal_id") or ""),
                confirmed=bool(args.get("confirmed", False)),
            )

        if name == "rollback_owner_note":
            return rollback_owner_note(
                self.config,
                scope=str(args.get("scope") or "ticker"),
                ticker=str(args.get("ticker") or ""),
                theme_id=args.get("theme_id"),
                snapshot_filename=args.get("snapshot_filename"),
                confirmed=bool(args.get("confirmed", False)),
            )

        if name == "dispatch_ingest_and_metrics":
            tickers = _safe_tickers(args.get("tickers"))
            archetype = args.get("archetype")
            force_sec = bool(args.get("force_sec", False))
            if archetype is not None:
                valid_arch = load_archetypes(self.config)
                if archetype not in valid_arch:
                    raise ToolExecutionError(f"非法 archetype: {archetype!r}")

            total_steps = len(tickers) * 3

            def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
                init_workspace(self.config)
                results: dict[str, Any] = {}
                failed_tickers: list[str] = []
                partial_tickers: list[str] = []
                for idx, t in enumerate(tickers):
                    t_rec: dict[str, Any] = {"status": "success", "errors": []}
                    try:
                        if archetype is not None:
                            conn = get_db_connection(self.config)
                            try:
                                upsert_company(conn, self.config, t, archetype=str(archetype))
                                conn.commit()
                            finally:
                                conn.close()
                        self.jobs.update_active_progress(
                            step_current=idx * 3 + 1,
                            step_total=total_steps,
                            current_ticker=t,
                        )
                        cb("sec_ingest", f"[{idx + 1}/{len(tickers)}] [{t}] 采集 SEC EDGAR 底稿")
                        sec_res = ingest_ticker(self.config, t, force=force_sec)
                        t_rec["sec"] = sec_res.get("status")

                        self.jobs.update_active_progress(
                            step_current=idx * 3 + 2,
                            step_total=total_steps,
                            current_ticker=t,
                        )
                        cb("market_ingest", f"[{idx + 1}/{len(tickers)}] [{t}] 采集 10 年日线行情")
                        try:
                            mkt_res = ingest_market_ticker(self.config, t)
                            t_rec["market_price"] = mkt_res.get("price")
                            t_rec["market_status"] = mkt_res.get("status")
                        except Exception as mkt_exc:
                            t_rec["market_price"] = None
                            t_rec["market_status"] = "failed"
                            t_rec["status"] = "partial"
                            t_rec["errors"].append(f"market_ingestor: {type(mkt_exc).__name__}: {mkt_exc}")
                            partial_tickers.append(t)

                        self.jobs.update_active_progress(
                            step_current=idx * 3 + 3,
                            step_total=total_steps,
                            current_ticker=t,
                        )
                        cb("metrics_engine", f"[{idx + 1}/{len(tickers)}] [{t}] 计算确定性硬指标与导出 CSV")
                        met_res = compute_ticker_metrics(self.config, t)
                        t_rec["metrics"] = {
                            "annual_periods": met_res.get("annual_periods"),
                            "quarterly_periods": met_res.get("quarterly_periods"),
                            "insider_trades": met_res.get("insider_trades"),
                            "has_valuation_snapshot": met_res.get("valuation_snapshot") is not None,
                        }
                    except Exception as exc:
                        t_rec["status"] = "failed"
                        t_rec["errors"].append(f"{type(exc).__name__}: {exc}")
                        failed_tickers.append(t)
                    results[t] = t_rec

                overall = (
                    "failed"
                    if len(failed_tickers) == len(tickers)
                    else ("partial" if (failed_tickers or partial_tickers) else "success")
                )
                return {
                    "overall_status": overall,
                    "tickers": tickers,
                    "partial_tickers": partial_tickers,
                    "failed_tickers": failed_tickers,
                    "results": results,
                }

            snap = self.jobs.submit(
                "ingest_and_metrics",
                {"tickers": tickers, "archetype": archetype, "force_sec": force_sec},
                _job,
                step_total=total_steps,
                deduplicate_active=True,
            )
            return _attach_dispatch_hints(snap, self.jobs)

        if name == "dispatch_curate":
            tickers = _safe_tickers(args.get("tickers"))
            fast = bool(args.get("enable_fast_triage", True))
            total_steps = len(tickers) * 4

            def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
                results: dict[str, Any] = {}
                failed_tickers: list[str] = []
                usage_chunks: list[dict[str, Any]] = []
                stage_offset_map = {
                    "slice": 1,
                    "triage": 2,
                    "extractor": 3,
                    "auditor": 3,
                    "repair": 4,
                    "done": 4,
                }
                for idx, t in enumerate(tickers):
                    self.jobs.update_active_progress(
                        step_current=idx * 4 + 1,
                        step_total=total_steps,
                        current_ticker=t,
                    )
                    cb("curate", f"[{idx + 1}/{len(tickers)}] [{t}] L1 盲审定性抽取与门禁核验")

                    def _sub_cb(st: str, msg: str, _idx: int = idx, _t: str = t) -> None:
                        off = stage_offset_map.get(st, 2)
                        self.jobs.update_active_progress(
                            step_current=_idx * 4 + off,
                            step_total=total_steps,
                            current_ticker=_t,
                        )
                        cb(f"{_t}:{st}", f"[{_idx + 1}/{len(tickers)}] [{_t}] {msg}")

                    try:
                        res = curate_ticker(
                            self.config,
                            t,
                            enable_fast_triage=fast,
                            progress_cb=_sub_cb,
                        )
                        if isinstance(res.get("llm_usage"), dict):
                            usage_chunks.append(res["llm_usage"])
                        results[t] = {
                            "status": res.get("status"),
                            "model": res.get("extracted_by_model"),
                            "fast_tier_model": res.get("fast_tier_model"),
                            "verified_citations": res.get("verified_citations_count"),
                            "timeline_entries": res.get("timeline_entries"),
                            "promises_tracked": res.get("promises_tracked"),
                            "repair_attempted": res.get("repair_attempted"),
                            "llm_usage": res.get("llm_usage"),
                        }
                    except Exception as exc:
                        failed_tickers.append(t)
                        results[t] = {
                            "status": "failed",
                            "error": f"{type(exc).__name__}: {exc}",
                        }

                overall = (
                    "failed"
                    if len(failed_tickers) == len(tickers)
                    else ("partial" if failed_tickers else "success")
                )
                return {
                    "overall_status": overall,
                    "tickers": tickers,
                    "failed_tickers": failed_tickers,
                    "llm_usage": _merge_llm_usage_dicts(usage_chunks),
                    "results": results,
                }

            snap = self.jobs.submit(
                "curate",
                {"tickers": tickers, "enable_fast_triage": fast},
                _job,
                step_total=total_steps,
                deduplicate_active=True,
            )
            return _attach_dispatch_hints(snap, self.jobs)

        if name == "dispatch_briefing":
            mandate_in = {
                "schema_version": "1.0.0",
                "mandate_id": args.get("mandate_id"),
                "domain": args.get("domain"),
                "tickers": _safe_tickers(args.get("tickers")),
                "holding_horizon": args.get("holding_horizon"),
                "cycle_thesis": args.get("cycle_thesis"),
                "focus_questions": args.get("focus_questions") or [],
            }
            mandate = validate_mandate(mandate_in)

            n_brief_tickers = len(mandate["tickers"])
            is_mr = n_brief_tickers > 3
            map_batches_est = (n_brief_tickers + 1) // 2 if is_mr else 0
            brief_total_steps = (1 + map_batches_est + 2) if is_mr else 4

            def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
                self.jobs.update_active_progress(
                    step_current=1,
                    step_total=brief_total_steps,
                    current_ticker=",".join(mandate["tickers"][:3]),
                )
                cb("briefing", f"生成委托单 {mandate['mandate_id']} 离线归档简报")
                map_done_cnt = 0

                def _b_cb(st: str, msg: str) -> None:
                    nonlocal map_done_cnt
                    if st == "gather":
                        cur_s = 1
                    elif st == "map_batch":
                        map_done_cnt += 1
                        cur_s = min(1 + map_done_cnt, brief_total_steps - 2)
                    elif st in ("reduce_reasoner", "tier3_reasoner"):
                        cur_s = brief_total_steps - 1
                    elif st in ("repair", "repair_links"):
                        cur_s = brief_total_steps - 1
                    elif st == "done":
                        cur_s = brief_total_steps
                    else:
                        cur_s = max(1, min(1 + map_done_cnt, brief_total_steps - 1))
                    self.jobs.update_active_progress(
                        step_current=cur_s,
                        step_total=brief_total_steps,
                    )
                    cb(st, msg)

                return generate_briefing(self.config, mandate, progress_cb=_b_cb)

            snap = self.jobs.submit(
                "briefing",
                {"mandate_id": mandate["mandate_id"], "tickers": mandate["tickers"]},
                _job,
                step_total=brief_total_steps,
                deduplicate_active=True,
            )
            return _attach_dispatch_hints(snap, self.jobs)

        if name == "get_job_status":
            jid = args.get("job_id")
            if jid:
                job = self.jobs.get_job(str(jid))
                if job is None:
                    raise ToolExecutionError(f"找不到任务: {jid}")
                if job.get("status") in ("queued", "running"):
                    job["assistant_action"] = "STOP_POLLING_AND_REPLY_TO_OWNER"
                    job["assistant_hint"] = (
                        f"任务 {job.get('job_id')} 仍在后台执行中（{job.get('progress_summary')}，"
                        f"预计完成时间 {job.get('estimated_finish_at_cst') or '-'}）。"
                        "请立刻将当前进度与预计完成时间告知 Owner 并结束本轮回复，严禁在当前回合内继续轮询 "
                        "get_job_status 或抢跑下游分析（任务结束后系统会自动发 QQ 邮件通知 Owner）。"
                    )
                return job
            return {"recent_jobs": self.jobs.list_jobs()}

        if name == "get_api_cost_summary":
            days = max(1, min(365, int(args.get("days") or 30)))
            limit = max(1, min(100, int(args.get("limit") or 10)))
            return summarize_cost_ledger(
                self.jobs._state_dir,
                days=days,
                limit=limit,
            )

        if name == "manage_tracking_policy":
            init_workspace(self.config)
            action = str(args.get("action") or "list").strip().lower()
            if action == "list":
                return load_tracking_policy(self.config)
            if action == "sync":
                return sync_policy_with_db_companies(self.config)
            if action == "set":
                ticker_raw = str(args.get("ticker") or "").strip()
                if not ticker_raw:
                    raise ToolExecutionError("manage_tracking_policy(action='set') 必须提供 ticker")
                return set_ticker_policy(
                    self.config,
                    ticker_raw,
                    tier=args.get("tier"),
                    auto_escalate=args.get("auto_escalate"),
                    rss_enabled=args.get("rss_enabled"),
                    strike_zone_val_pctile=args.get("strike_zone_val_pctile"),
                    clear_strike_zone_pctile=bool(args.get("clear_strike_zone_pctile", False)),
                    notes=args.get("notes"),
                )
            raise ToolExecutionError(f"未知 manage_tracking_policy action: {action!r}")

        if name == "ingest_market_event":
            init_workspace(self.config)
            norm_t = validate_ticker(str(args.get("ticker") or ""))
            title = str(args.get("title") or "").strip()
            if not title:
                raise ToolExecutionError("ingest_market_event 必须提供非空 title")
            ing = ingest_manual_event(
                self.config,
                norm_t,
                title=title,
                summary=str(args.get("summary") or ""),
                source=str(args.get("source") or "mcp"),
                url=args.get("url"),
                published_at=args.get("published_at"),
            )
            out: dict[str, Any] = {"ingest": ing}
            if bool(args.get("triage_now", False)):
                pol_doc = load_tracking_policy(self.config)
                pol = get_ticker_policy(pol_doc, norm_t)
                bundle = gather_ticker_dossier_inputs(self.config, norm_t)
                out["triage"] = triage_pending_events_for_ticker(
                    self.config,
                    None,
                    ticker=norm_t,
                    bundle=bundle,
                    policy_entry=pol,
                    force_no_escalate=bool(args.get("force_no_escalate", False)),
                )
            return out

        if name == "dispatch_tracking_cycle":
            raw_tickers = args.get("tickers")
            tickers_opt = _safe_tickers(raw_tickers) if raw_tickers else None
            refresh_market = bool(args.get("refresh_market", True))
            refresh_sec = bool(args.get("refresh_sec", False))
            refresh_rss = bool(args.get("refresh_rss", True))
            with_ai = bool(args.get("with_ai", True))
            force_no_escalate = bool(args.get("force_no_escalate", False))
            commit_baseline = bool(args.get("commit_baseline", False))

            def _job(cb: Callable[[str, str], None]) -> dict[str, Any]:
                return run_tracking_cycle(
                    self.config,
                    tickers_opt,
                    refresh_market=refresh_market,
                    refresh_sec=refresh_sec,
                    refresh_rss=refresh_rss,
                    with_ai=with_ai,
                    force_no_escalate=force_no_escalate,
                    commit_baseline=commit_baseline,
                    progress_cb=cb,
                )

            snap = self.jobs.submit(
                "tracking_cycle",
                {
                    "tickers": tickers_opt or "ALL",
                    "refresh_market": refresh_market,
                    "refresh_sec": refresh_sec,
                    "refresh_rss": refresh_rss,
                    "with_ai": with_ai,
                    "force_no_escalate": force_no_escalate,
                },
                _job,
                deduplicate_active=True,
            )
            return _attach_dispatch_hints(snap, self.jobs)

        raise ToolExecutionError(f"未知工具: {name}")


def _merge_llm_usage_dicts(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    by_tier: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    total_calls = 0
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    for u in chunks:
        if not isinstance(u, dict):
            continue
        total_calls += int(u.get("total_calls") or 0)
        total_prompt += int(u.get("total_prompt_tokens") or 0)
        total_cached += int(u.get("total_cached_tokens") or 0)
        total_completion += int(u.get("total_completion_tokens") or 0)
        for tier_name, stats in (u.get("by_tier") or {}).items():
            slot = by_tier.setdefault(
                tier_name,
                {
                    "calls": 0,
                    "models": [],
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                },
            )
            slot["calls"] += int(stats.get("calls") or 0)
            for m in stats.get("models") or []:
                if m not in slot["models"]:
                    slot["models"].append(m)
            slot["prompt_tokens"] += int(stats.get("prompt_tokens") or 0)
            slot["cached_tokens"] += int(stats.get("cached_tokens") or 0)
            slot["completion_tokens"] += int(stats.get("completion_tokens") or 0)
        for m_tag, ms in (u.get("by_model") or {}).items():
            m_slot = by_model.setdefault(
                m_tag,
                {
                    "calls": 0,
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                    "peak_calls": 0,
                    "peak_prompt_tokens": 0,
                    "peak_cached_tokens": 0,
                    "peak_completion_tokens": 0,
                    "offpeak_calls": 0,
                    "offpeak_prompt_tokens": 0,
                    "offpeak_cached_tokens": 0,
                    "offpeak_completion_tokens": 0,
                },
            )
            for k in m_slot:
                m_slot[k] += int(ms.get(k) or 0)
    return {
        "total_calls": total_calls,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "total_completion_tokens": total_completion,
        "by_tier": by_tier,
        "by_model": by_model,
    }


def _attach_dispatch_hints(snap: dict[str, Any], jobs: JobManager) -> dict[str, Any]:
    notifier = getattr(jobs, "_notifier", None)
    email_enabled = bool(notifier is not None and notifier.enabled)
    eta_txt = format_duration_cn(snap.get("eta_remaining_sec") or snap.get("estimated_total_sec"))
    finish_cst = snap.get("estimated_finish_at_cst") or "-"
    snap["notification_enabled"] = email_enabled
    snap["assistant_action"] = "STOP_POLLING_AND_REPLY_TO_OWNER"
    if snap.get("deduplicated"):
        snap["assistant_hint"] = (
            f"已有完全相同的任务 {snap.get('job_id')} 正在执行/排队（当前进度：{snap.get('progress_summary')}），"
            "已自动复用。请立刻回复 Owner 现状并结束本轮对话，严禁重复派发、手工拆分或循环轮询。"
        )
        return snap
    snap["assistant_hint"] = (
        f"任务 {snap.get('job_id')} 已入队，预计耗时 {eta_txt}（预计完成时间 {finish_cst}）。"
        "请立刻向 Owner 汇报上述任务 ID 与预计完成时间并结束本轮回复，严禁在当前回合内循环轮询 "
        "get_job_status 或在任务完成前抢跑 check_deltas。"
        + (
            "已启用 QQ 邮箱自动通知，接单与完成/失败均会自动发信。"
            if email_enabled
            else "待任务预计完成后再由 Owner 发起下一轮查询。"
        )
    )
    return snap
