"""Full-text SEC filing and transcript search with relevance scoring."""

from __future__ import annotations

import re
from typing import Any

from modules.core_store import AppConfig, load_manifest, validate_ticker

from .common import ToolExecutionError

_SECTION_HEADING_RE = re.compile(
    r"(?im)^\s*(?:note\s+\d+[^\n]{0,80}|item\s+\d+[a-z]?(?:\.|\b)[^\n]{0,80}|part\s+[ivx]+[^\n]{0,40})"
)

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
