"""MCP 工具注册表与确定性/异步业务适配器（遵循 ADR-011 四层隔离与两段式驾驶舱规范）。"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable

from modules.briefing_engine import (
    build_confidence_audit,
    build_theme_hub_catalog,
    extract_theme_mentions,
    gather_ticker_dossier_inputs,
    generate_briefing,
    load_evidence_links,
    load_layered_owner_notes,
    normalize_theme_id,
    query_links_for_ticker,
    validate_mandate,
)
from modules.core_store import (
    AppConfig,
    get_db_connection,
    get_logger,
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
    set_tickers_policy_batch,
    sync_policy_with_db_companies,
    triage_pending_events_for_ticker,
)
from modules.market_ingestor import ingest_market_ticker
from modules.metrics_engine import compute_ticker_metrics
from modules.qualitative_curator import (
    ALLOWED_RISK_TRAITS,
    curate_ticker,
    infer_deterministic_risk_traits,
    summarize_cost_ledger,
)
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    summarize_llm_responses,
)
from modules.qualitative_curator.pricing import record_cost_ledger_entry
from modules.sec_ingestor import ingest_ticker

from .jobs import JobManager
from .notifier import format_duration
from .owner_notes import (
    _extract_existing_risk_traits,
    commit_owner_note_update,
    find_affected_tickers_for_scope,
    propose_owner_note_update,
    read_owner_notes,
    rollback_owner_note,
)
from .vcs_tools import VCS_TOOL_NAMES, dispatch_vcs_tool, get_propose_vcs_schema_properties, get_vcs_tool_definitions

_ANNOT_READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_ANNOT_LOCAL_WRITE = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_ANNOT_LOCAL_IDEMPOTENT = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_ANNOT_EVENT_INGEST = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
_ANNOT_EXTERNAL_OP = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": True,
}


class ToolExecutionError(ValueError):
    """Raised when MCP tool validation or business preconditions fail (returned with isError=true)."""


def _safe_tickers(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ToolExecutionError("tickers must be a non-empty array of ticker symbols, e.g. ['AAPL', 'MSFT']")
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
            f"detail_level must be 'compact', 'standard', or 'full'; got: {detail_level!r}"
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
            note_path = config.owner_notes_dir / f"{t}.md"
            if note_path.is_file():
                note_txt = note_path.read_text(encoding="utf-8")
                t_themes = sorted(
                    set(layered_notes["linked_themes_by_ticker"].get(t, []))
                    | set(extract_theme_mentions(note_txt))
                )
                for tid in t_themes:
                    if tid in layered_notes["relevant_theme_notes"]:
                        continue
                    try:
                        _, slug = normalize_theme_id(tid)
                    except ValueError:
                        continue
                    t_path = config.owner_notes_dir / "_themes" / f"{slug}.md"
                    if t_path.is_file():
                        layered_notes["relevant_theme_notes"][tid] = t_path.read_text(
                            encoding="utf-8"
                        )
                dossiers.append(
                    {
                        "ticker": t,
                        "in_database": False,
                        "note_only": True,
                        "linked_themes": t_themes,
                        "risk_traits": _extract_existing_risk_traits(note_txt),
                        "owner_notes_L2": note_txt,
                        "note": (
                            "Owner research note only (not yet ingested into SQLite); "
                            "request user approval before running dispatch_ingest_and_metrics."
                        ),
                    }
                )
                continue
            raise ToolExecutionError(str(exc)) from exc
        conf = build_confidence_audit(bundle)
        links = query_links_for_ticker(links_doc, t)
        trades = bundle.get("insider_trades") or []
        t_themes = layered_notes["linked_themes_by_ticker"].get(t, [])
        t_traits = sorted(
            set(infer_deterministic_risk_traits(bundle))
            | set(_extract_existing_risk_traits(bundle.get("owner_note") or ""))
        )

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
                "risk_traits": t_traits,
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
                    "risk_traits": t_traits,
                    "owner_notes_L2": bundle.get("owner_note"),
                    "evidence_links": _deduplicate_ticker_links(links, t),
                }
            )
    return {
        "detail_level": level,
        "note": (
            "Aggregated deterministically from local storage (0 LLM tokens): includes objective TTM/FY/Latest-Q "
            "financials, through-cycle valuation percentiles, source coverage audit, citation-verified "
            "qualitative records, layered research notes (macro, theme, ticker), and deduplicated "
            "evidence links. Use these facts alongside external research to form independent conclusions "
            "and open-universe proposals, keeping verified database facts distinct from external assumptions."
        ),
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

    policy_doc = load_tracking_policy(config)
    tier_counts: dict[str, int] = {
        "core": 0,
        "strike_zone": 0,
        "watchlist": 0,
        "archived": 0,
        "excluded": 0,
    }
    items: list[dict[str, Any]] = []
    for r in rows:
        t = r["ticker"]
        bundle = gather_ticker_dossier_inputs(config, t)
        conf = build_confidence_audit(bundle)
        snap = bundle.get("valuation_snapshot") or {}
        pa = bundle.get("period_alignment") or {}
        pol = get_ticker_policy(policy_doc, t)
        tier_val = str(pol.get("tier") or "watchlist")
        tier_counts[tier_val] = tier_counts.get(tier_val, 0) + 1
        items.append(
            {
                "ticker": t,
                "company_name": r["company_name"],
                "archetype": r["archetype"],
                "archetype_confirmed_by_owner": bool(r["archetype_confirmed_by_owner"]),
                "tracking_tier": tier_val,
                "patrol_enabled": bool(pol.get("patrol_enabled", True)),
                "rss_enabled": bool(pol.get("rss_enabled", True)),
                "strike_zone_val_pctile": pol.get("strike_zone_val_pctile"),
                "auto_escalate": bool(pol.get("auto_escalate", False)),
                "tracking_notes": pol.get("notes") or "",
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
    db_tickers = {r["ticker"] for r in rows}
    note_only_tickers: list[str] = []
    if config.owner_notes_dir.is_dir():
        for md_path in sorted(config.owner_notes_dir.glob("*.md")):
            if md_path.name.startswith(("_", ".")):
                continue
            try:
                t_sym = validate_ticker(md_path.stem)
            except ValueError:
                continue
            if t_sym not in db_tickers:
                note_only_tickers.append(t_sym)
    return {
        "count": len(items),
        "tracking_tier_counts": tier_counts,
        "owner_context_summary": {
            "has_market_macro": layered_notes["has_market_macro"],
            "theme_notes_available": layered_notes["all_theme_ids_with_notes"],
            "note_only_tickers": note_only_tickers,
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


_DEFAULT_DOC_TYPES = (
    "sec_10k",
    "sec_10q",
    "sec_8k",
    "sec_def14a",
    "manual_transcript",
)

_DOC_TYPE_ALIASES: dict[str, str] = {
    "sec10k": "sec_10k",
    "10k": "sec_10k",
    "20f": "sec_10k",
    "40f": "sec_10k",
    "annual": "sec_10k",
    "sec10q": "sec_10q",
    "10q": "sec_10q",
    "quarterly": "sec_10q",
    "sec8k": "sec_8k",
    "8k": "sec_8k",
    "6k": "sec_8k",
    "current": "sec_8k",
    "ex99": "sec_8k",
    "ex991": "sec_8k",
    "secdef14a": "sec_def14a",
    "def14a": "sec_def14a",
    "proxy": "sec_def14a",
    "manualtranscript": "manual_transcript",
    "transcript": "manual_transcript",
    "transcripts": "manual_transcript",
    "earningscall": "manual_transcript",
    "call": "manual_transcript",
}


def _normalize_doc_types(doc_types: list[str] | None) -> set[str]:
    if not doc_types:
        return set(_DEFAULT_DOC_TYPES)
    resolved: set[str] = set()
    for raw in doc_types:
        norm_key = re.sub(r"[^a-z0-9]+", "", str(raw or "").lower())
        canonical = _DOC_TYPE_ALIASES.get(norm_key)
        if canonical is None:
            raise ToolExecutionError(
                f"Unsupported doc_type {raw!r}; supported values include: "
                "10-K/20-F/sec_10k, 10-Q/sec_10q, 8-K/6-K/sec_8k, DEF 14A/sec_def14a, transcript/manual_transcript"
            )
        resolved.add(canonical)
    return resolved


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
        raise ToolExecutionError("keywords must be a non-empty list of search terms")
    clean_kws = [k.strip() for k in keywords if str(k).strip()]
    if not clean_kws:
        raise ToolExecutionError("keywords cannot contain only whitespace")

    mode = match_mode.strip().lower()
    if mode not in ("any", "all"):
        raise ToolExecutionError(f"match_mode must be 'any' or 'all'; got: {match_mode!r}")
    s_by = sort_by.strip().lower()
    if s_by not in ("relevance", "position"):
        raise ToolExecutionError(f"sort_by must be 'relevance' or 'position'; got: {sort_by!r}")

    allowed_types = _normalize_doc_types(doc_types)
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

    vault_root = vault_dir.resolve()
    truncated = False
    for art in ok_arts:
        fpath = (vault_dir / art["relative_path"]).resolve()
        if not fpath.is_relative_to(vault_root) or not fpath.is_file():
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
        if len(filtered_items) > offset_idx + per_doc_cap:
            truncated = True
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
                truncated = True
                break
            hits.append(item)
        if len(hits) >= 24:
            truncated = True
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
        "truncated": truncated,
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
            raise ToolExecutionError(f"Briefing file not found: {report_name}")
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
                "description": (
                    "Synchronous, 0-token read of all tracked US equities: archetype, latest price/market cap/"
                    "valuation percentiles, tracking_tier (core/strike_zone/watchlist/archived/excluded), "
                    "source coverage status, and upcoming 30-day earnings calendar. "
                    "Also reports owner_context_summary including note_only_tickers present in 04_owner_notes/ "
                    "without a database record yet."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            },
            {
                "name": "get_decision_dossier",
                "description": (
                    "Synchronous, 0-token primary research lookup. Returns deterministic TTM/FY/Latest-Q metrics "
                    "(EBITDA, operating income, ROIC, Net Debt/EBITDA, interest coverage, FCF), 10-year valuation "
                    "percentiles, source coverage audit (including post-period equity issuance alerts), "
                    "citation-verified qualitative dossiers, layered research notes (macro, theme, ticker), and "
                    "deduplicated evidence links. Use detail_level='compact' (default), 'standard' (adds aggregated "
                    "open-market Form 4 insider trades with exercises/tax-withholding folded), or 'full'."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "detail_level": {
                            "type": "string",
                            "enum": ["compact", "standard", "full"],
                            "default": "compact",
                            "description": "compact=deduplicated links & trimmed quarterlies (default); standard=adds aggregated Form 4 market trades; full=complete raw fields.",
                        },
                    },
                    "required": ["tickers"],
                },
            },
            {
                "name": "get_owner_notes",
                "description": (
                    "Synchronous, 0-token direct reader for scoped research notes (04_owner_notes/). "
                    "Use this directly before proposing note edits instead of chaining list_companies, "
                    "get_evidence_links, and get_decision_dossier. Call scope='all' ONCE for full macro "
                    "context, all full theme texts (theme_contents), theme summaries, and tracked/note-only "
                    "ticker summaries—no need to follow up with scope='macro' or scope='theme'. Also supports "
                    "'macro', 'theme', and 'ticker' (reads disk markdown directly, including note-only tickers)."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["all", "macro", "theme", "ticker"],
                            "default": "all",
                            "description": "Note scope to inspect: all (default), macro, theme, or ticker.",
                        },
                        "ticker": {
                            "type": "string",
                            "description": "Optional when scope='ticker'; omit to list all ticker note summaries.",
                        },
                        "theme_id": {
                            "type": "string",
                            "description": "Optional when scope='theme', e.g. 'Theme:Sector_Supply_Cycle'; omit to read all theme notes.",
                        },
                        "include_pending_proposals": {
                            "type": "boolean",
                            "default": False,
                            "description": "When true, includes unconfirmed pending proposals for the requested scope.",
                        },
                    },
                },
            },
            {
                "name": "search_raw_filings",
                "description": (
                    "Synchronous full-text search across local raw filings (10-K/20-F/40-F/10-Q/8-K/6-K/DEF 14A/"
                    "transcripts). Supports word boundaries, automatic case-sensitivity for uppercase acronyms, "
                    "front-matter glossary skipping, co-occurrence filtering (match_mode='all' e.g. ['covenant', 'repurchase']), "
                    "relevance ranking, section filtering, and pagination."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ticker": {"type": "string"},
                        "keywords": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "doc_types": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional filing filter; accepts canonical IDs or aliases (10-K/20-F/40-F/sec_10k, 10-Q/sec_10q, 8-K/6-K/sec_8k, DEF 14A/sec_def14a, transcript/manual_transcript).",
                        },
                        "max_hits_per_doc": {"type": "integer", "default": 3},
                        "window_chars": {
                            "type": "integer",
                            "default": 600,
                            "description": "Character window around each match (200-2400; use ~1500 for full footnote tables).",
                        },
                        "whole_word": {"type": "boolean", "default": True},
                        "match_inflections": {
                            "type": "boolean",
                            "default": True,
                            "description": "When true (default), matches common plural/tense inflections for lowercase words.",
                        },
                        "case_sensitive": {
                            "type": "boolean",
                            "description": "Omit to auto-apply case sensitivity to all-caps acronyms while matching normal words case-insensitively.",
                        },
                        "skip_glossary": {"type": "boolean", "default": True},
                        "section_filter": {
                            "type": "string",
                            "description": "Optional heading/section filter such as 'Note', 'Geographic', 'Item 1A', or 'MD&A'.",
                        },
                        "match_mode": {
                            "type": "string",
                            "enum": ["any", "all"],
                            "default": "any",
                            "description": "any=match any keyword (default, ranked by co-occurrence); all=require all keywords within the same snippet window.",
                        },
                        "sort_by": {
                            "type": "string",
                            "enum": ["relevance", "position"],
                            "default": "relevance",
                            "description": "relevance=rank by multi-term co-occurrence and prose density (default); position=filing order.",
                        },
                        "offset": {
                            "type": "integer",
                            "default": 0,
                            "description": "Number of filtered hits per document to skip for pagination.",
                        },
                    },
                    "required": ["ticker", "keywords"],
                },
            },
            {
                "name": "get_evidence_links",
                "description": (
                    "Synchronous query returning the Theme hub catalog and bi-directional evidence links "
                    "(supports/contradicts/depends_on/falsifies), optionally filtered by ticker. Prefer passing "
                    "ticker for single-company checks; avoid calling unfiltered during macro/theme framework "
                    "reviews or out-of-database company evaluations (use get_owner_notes(scope='macro'/'theme') instead)."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ticker": {
                            "type": "string",
                            "description": "Optional ticker filter returning links for that company and its connected themes.",
                        },
                    },
                },
            },
            {
                "name": "get_latest_briefing",
                "description": (
                    "Synchronous read listing and returning archived Markdown briefings and delta/tracker "
                    "reports from data/05_briefings/."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "report_name": {
                            "type": "string",
                            "description": "Optional report filename, e.g. sector_review.md or delta_monitor_latest.md.",
                        },
                    },
                },
            },
            {
                "name": "check_deltas",
                "description": (
                    "Compare current metrics, filings, and Form 4 activity against saved baselines and propagate "
                    "Theme alerts. Defaults to 0-token deterministic checks; set with_ai=true for AI kill-criteria "
                    "evaluation, and commit_baseline=true only after reviewing deltas."
                ),
                "annotations": dict(_ANNOT_EXTERNAL_OP),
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
                "description": (
                    "Phase 1 dry-run preview for updating scoped research notes (04_owner_notes/). Keep scopes "
                    "strictly separated: scope='macro' for global market context (04_owner_notes/_macro/MARKET.md); "
                    "scope='theme' for sector/theme cycles (04_owner_notes/_themes/<Slug>.md); scope='ticker' "
                    "(default) for company-specific thesis, horizon, linked themes, and valuation anchors "
                    "(04_owner_notes/<TICKER>.md). Prefer patch_mode='append' or section_edits for incremental "
                    "updates on existing notes to avoid rewriting unaffected sections, and present the returned "
                    "diff_preview to the user. Generates a preview only; never modifies live notes until confirmed "
                    "via commit_owner_note_update."
                ),
                "annotations": dict(_ANNOT_LOCAL_WRITE),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["ticker", "macro", "theme"],
                            "default": "ticker",
                            "description": "Target scope: ticker (default), macro (global market), or theme (sector/theme).",
                        },
                        "ticker": {
                            "type": "string",
                            "description": "Required when scope='ticker'.",
                        },
                        "theme_id": {
                            "type": "string",
                            "description": "Required when scope='theme', e.g. 'Theme:Sector_Supply_Cycle'.",
                        },
                        "action_type": {"type": "string", "enum": ["add", "revise", "overturn"]},
                        "patch_mode": {
                            "type": "string",
                            "enum": ["replace", "append"],
                            "default": "replace",
                            "description": "replace=overwrite provided sections (default); append=append provided text onto existing sections and union linked_themes.",
                        },
                        "section_edits": {
                            "type": "array",
                            "description": "Optional exact in-place text replacements applied within editable sections of an existing note.",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "target": {
                                        "type": "string",
                                        "description": "Exact unique substring in an editable section to replace.",
                                    },
                                    "replacement": {
                                        "type": "string",
                                        "description": "Replacement text for the matched substring.",
                                    },
                                },
                                "required": ["target", "replacement"],
                            },
                        },
                        "reason_summary": {
                            "type": "string",
                            "description": "Concise summary of why the thesis is being added, revised, or overturned.",
                        },
                        "investment_thesis_and_horizon": {
                            "type": "string",
                            "description": "Primary thesis text: company thesis/horizon (ticker), macro & liquidity view (macro), or sector cycle view (theme).",
                        },
                        "cycle_horizon_judgment": {
                            "type": "string",
                            "description": "Backward-compatible alias for investment_thesis_and_horizon.",
                        },
                        "valuation_anchor_and_kill_criteria": {
                            "type": "string",
                            "description": "Falsification text: valuation anchor & kill criteria (ticker), pricing constraints (macro), or leading indicators (theme).",
                        },
                        "core_positioning": {
                            "type": "string",
                            "description": "Optional core positioning label (ticker) or theme definition (theme).",
                        },
                        "linked_themes": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional (scope='ticker' only): list of Theme IDs linked to this company.",
                        },
                        "risk_traits": {
                            "type": "array",
                            "items": {
                                "type": "string",
                                "enum": sorted(ALLOWED_RISK_TRAITS),
                            },
                            "description": "Optional (scope='ticker' only): secondary risk-trait tags augmenting archetype audit focus.",
                        },
                        "archetype": {
                            "type": "string",
                            "enum": sorted(load_archetypes(self.config).keys()),
                            "description": (
                                "Optional (scope='ticker' only): confirm or switch the primary research archetype "
                                "(updates companies.archetype upon commit)."
                            ),
                        },
                        **get_propose_vcs_schema_properties(self.config),
                    },
                    "required": ["action_type", "reason_summary"],
                },
            },
            {
                "name": "commit_owner_note_update",
                "description": (
                    "Phase 2 commit for research notes. Never call without explicit user approval of the proposal "
                    "preview. Pass proposal_id from propose_owner_note_update with confirmed=true to snapshot the "
                    "previous version under _history/, update the note, and return affected tickers for macro/theme edits."
                ),
                "annotations": dict(_ANNOT_LOCAL_WRITE),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "proposal_id": {"type": "string"},
                        "confirmed": {"type": "boolean", "description": "Must be true after explicit user approval."},
                    },
                    "required": ["proposal_id", "confirmed"],
                },
            },
            {
                "name": "rollback_owner_note",
                "description": (
                    "List _history/ snapshots or roll back a scoped note (ticker, macro, or theme) to a prior "
                    "version. Defaults to confirmed=false (list snapshots only); set confirmed=true to restore."
                ),
                "annotations": dict(_ANNOT_LOCAL_WRITE),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "scope": {
                            "type": "string",
                            "enum": ["ticker", "macro", "theme"],
                            "default": "ticker",
                        },
                        "ticker": {"type": "string", "description": "Required when scope='ticker'."},
                        "theme_id": {"type": "string", "description": "Required when scope='theme'."},
                        "snapshot_filename": {"type": "string"},
                        "commit_id": {"type": "string", "description": "Optional logic commit ID to revert to (non-destructive)."},
                        "confirmed": {"type": "boolean", "default": False},
                    },
                },
            },
            {
                "name": "dispatch_ingest_and_metrics",
                "description": (
                    "Async serial job: incrementally fetch SEC EDGAR filings/Form 4/8-K/6-K and 10-year daily "
                    "prices, then deterministically compute financial metrics and export CSVs. Immediately returns "
                    "job_id and ETA—report to the user and end your turn without polling get_job_status (email "
                    "notification is sent on completion if SMTP is configured). Provide archetype for new tickers."
                ),
                "annotations": dict(_ANNOT_EXTERNAL_OP),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                        "archetype": {
                            "type": "string",
                            "enum": sorted(load_archetypes(self.config).keys()),
                            "description": "Optional archetype assignment for newly added tickers.",
                        },
                        "force_sec": {
                            "type": "boolean",
                            "default": False,
                            "description": "Re-download all historical SEC filings. Keep false (default) for incremental updates; set true only if local files are corrupted (~4x slower).",
                        },
                    },
                    "required": ["tickers"],
                },
            },
            {
                "name": "dispatch_curate",
                "description": (
                    "Async serial job: run blind-audited qualitative extraction and verbatim citation validation "
                    "for the given tickers (never reads 04_owner_notes/). Immediately returns job_id and ETA—"
                    "report to the user and end your turn without polling get_job_status."
                ),
                "annotations": dict(_ANNOT_EXTERNAL_OP),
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
                "description": (
                    "Async serial job: generate an archived cross-company reference briefing and update Theme "
                    "evidence links for a research mandate. Supports automatic Map-Reduce checkpointing for >3 "
                    "tickers and active job deduplication—pass the full ticker list in one call. Report job_id "
                    "and ETA immediately and end your turn without polling. For interactive Q&A, prefer 0-token get_decision_dossier."
                ),
                "annotations": dict(_ANNOT_EXTERNAL_OP),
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
                "description": (
                    "Operational tool—call ONLY when the user explicitly asks about background jobs; do not "
                    "invoke during general portfolio or research reviews. Synchronous lookup of background job "
                    "status, progress percentage, ETA, and LLM cost summary (omit job_id to list recent jobs). "
                    "If status is queued or running, report progress to the user and end your turn immediately—"
                    "never poll in a loop."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "job_id": {"type": "string"},
                    },
                },
            },
            {
                "name": "manage_tracking_policy",
                "description": (
                    "Synchronous, 0-token management of per-ticker dynamic tracking priority and escalation "
                    "budget gates (core=always auto-escalate; strike_zone=strictly unlocks escalation only when "
                    "valuation percentile falls below strike_zone_val_pctile; watchlist=triage tier only by default; "
                    "archived=cold-stored/dormant with RSS and scheduled tracking paused while keeping the thesis "
                    "non-rejected for on-demand reads; excluded=ruled-out or falsified tickers with RSS and "
                    "automated tracking disabled)."
                ),
                "annotations": dict(_ANNOT_LOCAL_IDEMPOTENT),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["list", "sync", "set", "set_batch"],
                            "default": "list",
                        },
                        "ticker": {"type": "string", "description": "Required when action='set'."},
                        "tickers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Required when action='set_batch'.",
                        },
                        "tier": {
                            "type": "string",
                            "enum": ["core", "strike_zone", "watchlist", "archived", "excluded"],
                        },
                        "patrol_enabled": {
                            "type": "boolean",
                            "description": "Independent daily scheduled patrol switch (keeps tier intact when false).",
                        },
                        "auto_escalate": {"type": "boolean"},
                        "rss_enabled": {"type": "boolean"},
                        "strike_zone_val_pctile": {
                            "type": "number",
                            "description": "Optional valuation percentile threshold in (0, 1], e.g. 0.25 unlocks escalation below the 25th percentile.",
                        },
                        "clear_strike_zone_pctile": {"type": "boolean", "default": False},
                        "notes": {"type": "string"},
                    },
                },
            },
            {
                "name": "ingest_market_event",
                "description": (
                    "Append an objective market news item or sector signal to event_inbox.jsonl (with hash "
                    "deduplication). Accepts a single ticker, a tickers array, or a theme_id (which fans out "
                    "to all tracked database companies linked to that Theme). Set triage_now=true to immediately "
                    "run budget-gated triage against active falsification criteria."
                ),
                "annotations": dict(_ANNOT_EVENT_INGEST),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "ticker": {
                            "type": "string",
                            "description": "Single ticker symbol (optional if tickers or theme_id is provided).",
                        },
                        "tickers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional list of ticker symbols for multi-company event fan-out.",
                        },
                        "theme_id": {
                            "type": "string",
                            "description": "Optional Theme hub ID (e.g. 'Theme:Sector_Supply_Cycle') to fan out the event across all linked database companies.",
                        },
                        "title": {"type": "string"},
                        "summary": {"type": "string"},
                        "source": {"type": "string", "default": "mcp"},
                        "url": {"type": "string"},
                        "published_at": {"type": "string"},
                        "triage_now": {"type": "boolean", "default": False},
                        "force_no_escalate": {"type": "boolean", "default": False},
                    },
                    "required": ["title"],
                },
            },
            {
                "name": "dispatch_tracking_cycle",
                "description": (
                    "Async serial job: run a full dynamic tracking cycle (incremental market/SEC/Yahoo RSS "
                    "refresh with 0-token noise filtering -> deterministic diff -> batch event triage -> "
                    "budget-gated escalation -> cross-company Theme propagation -> dynamic_tracker_latest.md). "
                    "Report job_id and ETA immediately and end your turn without polling."
                ),
                "annotations": dict(_ANNOT_EXTERNAL_OP),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "tickers": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Optional; defaults to all tracked companies when omitted.",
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
                "description": (
                    "Operational tool—call ONLY when the user explicitly asks about API costs; do not invoke "
                    "during general portfolio or research reviews. Synchronous, 0-token query of the LLM API "
                    "cost ledger: returns today, 7-day, month-to-date, and cumulative token usage, per-model "
                    "breakdown, estimated cost, and recent run records."
                ),
                "annotations": dict(_ANNOT_READ_ONLY),
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "default": 30,
                            "description": "Lookback window in days (default 30).",
                        },
                        "limit": {
                            "type": "integer",
                            "default": 10,
                            "description": "Maximum number of recent ledger entries to return (default 10).",
                        },
                    },
                },
            },
            *get_vcs_tool_definitions(self.config),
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

        if name == "get_owner_notes":
            return read_owner_notes(
                self.config,
                scope=str(args.get("scope") or "all"),
                ticker=args.get("ticker"),
                theme_id=args.get("theme_id"),
                include_pending_proposals=bool(args.get("include_pending_proposals", False)),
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
            with_ai = bool(args.get("with_ai", False))
            commit_baseline = bool(args.get("commit_baseline", False))
            observed: list[LlmResponse] = []
            try:
                with observe_llm_responses(observed.append):
                    return run_delta_monitor(
                        self.config,
                        tickers,
                        with_ai=with_ai,
                        commit_baseline=commit_baseline,
                    )
            finally:
                if observed:
                    try:
                        record_cost_ledger_entry(
                            self.jobs._state_dir,
                            source="mcp_sync",
                            job_id=None,
                            job_type="check_deltas",
                            tickers=tickers,
                            status="succeeded",
                            llm_usage=summarize_llm_responses(observed),
                        )
                    except Exception as exc:
                        get_logger("mcp_server").warning("Failed to record sync check_deltas ledger: %s", exc)

        if name == "propose_owner_note_update":
            lt_raw = args.get("linked_themes")
            lt_val = list(lt_raw) if isinstance(lt_raw, list) else None
            rt_raw = args.get("risk_traits")
            rt_val = list(rt_raw) if isinstance(rt_raw, list) else None
            se_raw = args.get("section_edits")
            se_val = list(se_raw) if isinstance(se_raw, list) else None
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
                risk_traits=rt_val,
                archetype=args.get("archetype"),
                patch_mode=str(args.get("patch_mode") or "replace"),
                section_edits=se_val,
                driver_category=args.get("driver_category"), stance=args.get("stance"),
                confidence=args.get("confidence"), holding_horizon=args.get("holding_horizon"),
                next_review_date=args.get("next_review_date"), display_title=args.get("display_title"),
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
                commit_id=args.get("commit_id"),
                confirmed=bool(args.get("confirmed", False)),
            )

        if name in VCS_TOOL_NAMES:
            return dispatch_vcs_tool(self.config, name, args)

        if name == "dispatch_ingest_and_metrics":
            tickers = _safe_tickers(args.get("tickers"))
            archetype = args.get("archetype")
            force_sec = bool(args.get("force_sec", False))
            if archetype is not None:
                valid_arch = load_archetypes(self.config)
                if archetype not in valid_arch:
                    raise ToolExecutionError(f"Invalid archetype: {archetype!r}")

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
                        cb("sec_ingest", f"[{idx + 1}/{len(tickers)}] [{t}] Fetching SEC EDGAR filings")
                        sec_res = ingest_ticker(self.config, t, force=force_sec)
                        t_rec["sec"] = sec_res.get("status")

                        self.jobs.update_active_progress(
                            step_current=idx * 3 + 2,
                            step_total=total_steps,
                            current_ticker=t,
                        )
                        cb("market_ingest", f"[{idx + 1}/{len(tickers)}] [{t}] Fetching 10-year daily prices")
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
                        cb("metrics_engine", f"[{idx + 1}/{len(tickers)}] [{t}] Computing deterministic metrics & CSVs")
                        met_res = compute_ticker_metrics(self.config, t)
                        t_rec["metrics"] = {
                            "annual_periods": met_res.get("annual_periods"),
                            "quarterly_periods": met_res.get("quarterly_periods"),
                            "insider_trades": met_res.get("insider_trades"),
                            "has_valuation_snapshot": met_res.get("valuation_snapshot") is not None,
                        }
                    except Exception as exc:
                        if t in partial_tickers:
                            partial_tickers.remove(t)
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
                    cb("curate", f"[{idx + 1}/{len(tickers)}] [{t}] Running blind-audited qualitative curation")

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
                cb("briefing", f"Generating reference briefing for mandate {mandate['mandate_id']}")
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
                    raise ToolExecutionError(f"Job not found: {jid}")
                if job.get("status") in ("queued", "running"):
                    finish_est = job.get("estimated_finish_at") or job.get("estimated_finish_at_cst") or "-"
                    job["assistant_action"] = "STOP_POLLING_AND_REPLY_TO_OWNER"
                    job["assistant_hint"] = (
                        f"Job {job.get('job_id')} is still running ({job.get('progress_summary')}, "
                        f"estimated completion {finish_est}). "
                        "Report this status and ETA to the user and end your turn immediately. "
                        "Do not poll get_job_status in a loop or run downstream check_deltas prematurely."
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
                    raise ToolExecutionError("manage_tracking_policy(action='set') requires ticker")
                return set_ticker_policy(
                    self.config,
                    ticker_raw,
                    tier=args.get("tier"),
                    patrol_enabled=args.get("patrol_enabled"),
                    auto_escalate=args.get("auto_escalate"),
                    rss_enabled=args.get("rss_enabled"),
                    strike_zone_val_pctile=args.get("strike_zone_val_pctile"),
                    clear_strike_zone_pctile=bool(args.get("clear_strike_zone_pctile", False)),
                    notes=args.get("notes"),
                )
            if action == "set_batch":
                tickers_raw = _safe_tickers(args.get("tickers"))
                return set_tickers_policy_batch(
                    self.config,
                    tickers_raw,
                    tier=args.get("tier"),
                    patrol_enabled=args.get("patrol_enabled"),
                    auto_escalate=args.get("auto_escalate"),
                    rss_enabled=args.get("rss_enabled"),
                    strike_zone_val_pctile=args.get("strike_zone_val_pctile"),
                    clear_strike_zone_pctile=bool(args.get("clear_strike_zone_pctile", False)),
                    notes=args.get("notes"),
                )
            raise ToolExecutionError(f"Unknown manage_tracking_policy action: {action!r}")

        if name == "ingest_market_event":
            init_workspace(self.config)
            title = str(args.get("title") or "").strip()
            if not title:
                raise ToolExecutionError("ingest_market_event requires a non-empty title")

            single_ticker_raw = str(args.get("ticker") or "").strip()
            tickers_raw = args.get("tickers")
            theme_id_raw = str(args.get("theme_id") or "").strip()
            if not single_ticker_raw and not tickers_raw and not theme_id_raw:
                raise ToolExecutionError(
                    "ingest_market_event requires ticker, tickers, or theme_id"
                )

            summary_val = str(args.get("summary") or "")
            source_val = str(args.get("source") or "mcp")
            url_val = args.get("url")
            published_val = args.get("published_at")
            triage_now = bool(args.get("triage_now", False))
            force_no_escalate = bool(args.get("force_no_escalate", False))

            # Fast-path backward compatibility for single-ticker calls
            if single_ticker_raw and not tickers_raw and not theme_id_raw:
                norm_t = validate_ticker(single_ticker_raw)
                ing = ingest_manual_event(
                    self.config,
                    norm_t,
                    title=title,
                    summary=summary_val,
                    source=source_val,
                    url=url_val,
                    published_at=published_val,
                )
                out: dict[str, Any] = {"ingest": ing}
                if triage_now:
                    pol_doc = load_tracking_policy(self.config)
                    pol = get_ticker_policy(pol_doc, norm_t)
                    bundle = gather_ticker_dossier_inputs(
                        self.config, norm_t, include_owner_notes=False
                    )
                    observed_tr: list[LlmResponse] = []
                    try:
                        with observe_llm_responses(observed_tr.append):
                            out["triage"] = triage_pending_events_for_ticker(
                                self.config,
                                None,
                                ticker=norm_t,
                                bundle=bundle,
                                policy_entry=pol,
                                force_no_escalate=force_no_escalate,
                            )
                    finally:
                        if observed_tr:
                            try:
                                record_cost_ledger_entry(
                                    self.jobs._state_dir,
                                    source="mcp_sync",
                                    job_id=None,
                                    job_type="ingest_market_event_triage",
                                    tickers=[norm_t],
                                    status="succeeded",
                                    llm_usage=summarize_llm_responses(observed_tr),
                                )
                            except Exception as exc:
                                get_logger("mcp_server").warning("Failed to record sync triage ledger: %s", exc)
                return out

            # Multi-ticker / Theme fan-out path
            candidate_tickers: set[str] = set()
            if single_ticker_raw:
                candidate_tickers.add(validate_ticker(single_ticker_raw))
            if tickers_raw is not None:
                if not isinstance(tickers_raw, list):
                    raise ToolExecutionError("tickers must be a list of ticker symbols")
                if tickers_raw:
                    candidate_tickers.update(_safe_tickers(tickers_raw))

            canonical_theme_id: str | None = None
            if theme_id_raw:
                try:
                    canonical_theme_id, _ = normalize_theme_id(theme_id_raw)
                except ValueError as exc:
                    raise ToolExecutionError(str(exc)) from exc
                candidate_tickers.update(
                    find_affected_tickers_for_scope(
                        self.config, scope="theme", theme_id=canonical_theme_id
                    )
                )

            if not candidate_tickers:
                raise ToolExecutionError(
                    f"No target tickers resolved for theme_id={canonical_theme_id or theme_id_raw!r}"
                )

            conn = get_db_connection(self.config)
            try:
                rows = conn.execute("SELECT ticker FROM companies").fetchall()
                db_tickers = {str(r["ticker"]) for r in rows}
            finally:
                conn.close()

            sorted_candidates = sorted(candidate_tickers)
            db_targets = [t for t in sorted_candidates if t in db_tickers]
            skipped_note_only = [t for t in sorted_candidates if t not in db_tickers]
            if not db_targets:
                raise ToolExecutionError(
                    "No tracked database companies matched the target(s)/theme "
                    f"(note-only tickers skipped: {skipped_note_only})"
                )

            per_ticker_results: dict[str, Any] = {}
            total_added = 0
            total_dups = 0
            pol_doc = load_tracking_policy(self.config) if triage_now else None

            for t in db_targets:
                ing = ingest_manual_event(
                    self.config,
                    t,
                    title=title,
                    summary=summary_val,
                    source=source_val,
                    url=url_val,
                    published_at=published_val,
                )
                total_added += int(ing.get("added_pending_count") or 0)
                total_dups += int(ing.get("duplicates_skipped") or 0)
                rec: dict[str, Any] = {"ingest": ing}
                if triage_now and pol_doc is not None:
                    pol = get_ticker_policy(pol_doc, t)
                    bundle = gather_ticker_dossier_inputs(
                        self.config, t, include_owner_notes=False
                    )
                    observed_fan: list[LlmResponse] = []
                    try:
                        with observe_llm_responses(observed_fan.append):
                            rec["triage"] = triage_pending_events_for_ticker(
                                self.config,
                                None,
                                ticker=t,
                                bundle=bundle,
                                policy_entry=pol,
                                force_no_escalate=force_no_escalate,
                            )
                    finally:
                        if observed_fan:
                            try:
                                record_cost_ledger_entry(
                                    self.jobs._state_dir,
                                    source="mcp_sync",
                                    job_id=None,
                                    job_type="ingest_market_event_triage",
                                    tickers=[t],
                                    status="succeeded",
                                    llm_usage=summarize_llm_responses(observed_fan),
                                )
                            except Exception as exc:
                                get_logger("mcp_server").warning("Failed to record sync fanout triage ledger: %s", exc)
                per_ticker_results[t] = rec

            return {
                "mode": "fanout",
                "theme_id": canonical_theme_id,
                "target_tickers": db_targets,
                "skipped_note_only_tickers": skipped_note_only,
                "total_added_pending": total_added,
                "total_duplicates_skipped": total_dups,
                "results": per_ticker_results,
            }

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
                    "commit_baseline": commit_baseline,
                },
                _job,
                deduplicate_active=True,
            )
            return _attach_dispatch_hints(snap, self.jobs)

        raise ToolExecutionError(f"Unknown tool: {name}")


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
    eta_txt = format_duration(snap.get("eta_remaining_sec") or snap.get("estimated_total_sec"), lang="en")
    finish_at = snap.get("estimated_finish_at") or snap.get("estimated_finish_at_cst") or "-"
    snap["notification_enabled"] = email_enabled
    snap["assistant_action"] = "STOP_POLLING_AND_REPLY_TO_OWNER"
    if snap.get("deduplicated"):
        snap["assistant_hint"] = (
            f"An identical job {snap.get('job_id')} is already active ({snap.get('progress_summary')}) "
            "and was reused automatically. Report this status to the user and end your turn immediately. "
            "Do not resubmit, split, or poll in a loop."
        )
        return snap
    notify_note = (
        "SMTP email notifications are enabled for job start and completion."
        if email_enabled
        else "Wait until the estimated completion time before querying get_job_status in a subsequent turn."
    )
    snap["assistant_hint"] = (
        f"Job {snap.get('job_id')} is queued (estimated duration {eta_txt}, estimated completion {finish_at}). "
        "Report the job_id and ETA to the user and end your turn immediately. "
        "Do not poll get_job_status in a loop or run downstream check_deltas prematurely. "
        + notify_note
    )
    return snap
