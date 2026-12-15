"""Raw Vault 财报与公告关键章节确定性定位切片器（保留 100% 原文以便门禁核验）。"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

# SEC 10-K / 10-Q / DEF 14A 关键章节检索模式
_SECTION_PATTERNS: dict[str, list[tuple[str, re.Pattern[str], int]]] = {
    "sec_10k": [
        (
            "Item 1 Business",
            re.compile(r"(?im)^\s*item\s+1\.?\s+business\b"),
            12000,
        ),
        (
            "Item 1A Risk Factors",
            re.compile(r"(?im)^\s*item\s+1a\.?\s+risk\s+factors\b"),
            10000,
        ),
        (
            "Item 7 MD&A",
            re.compile(
                r"(?im)^\s*item\s+7\.?\s+management[’'`]?s\s+discussion\s+and\s+analysis"
            ),
            22000,
        ),
        # 外企 20-F 年报等效章节（对 10-K 零干扰）
        (
            "20-F Item 4 Information on the Company",
            re.compile(r"(?im)^\s*item\s+4\.?\s+information\s+on\s+the\s+company\b"),
            12000,
        ),
        (
            "20-F Item 3D Risk Factors",
            re.compile(r"(?im)^\s*(?:item\s+3\.?d\.?|d\.)\s+risk\s+factors\b"),
            10000,
        ),
        (
            "20-F Item 5 Operating and Financial Review",
            re.compile(r"(?im)^\s*item\s+5\.?\s+operating\s+and\s+financial\s+review\b"),
            22000,
        ),
        # 加拿大 MJDS 40-F（AIF / 风险因素 / MD&A，对 10-K / 20-F 零干扰）
        (
            "40-F Business / AIF",
            re.compile(
                r"(?im)^\s*(?:general\s+development\s+of\s+the\s+business|description\s+of\s+the\s+business|mineral\s+projects|royalty\s+and\s+stream\s+interests)\b"
            ),
            12000,
        ),
        (
            "40-F Risk Factors",
            re.compile(r"(?im)^\s*risk\s+factors\b"),
            10000,
        ),
        (
            "40-F MD&A",
            re.compile(r"(?im)^\s*management[’'`]?s\s+discussion\s+and\s+analysis\b"),
            22000,
        ),
    ],
    "sec_10q": [
        (
            "Item 2 MD&A",
            re.compile(
                r"(?im)^\s*item\s+2\.?\s+management[’'`]?s\s+discussion\s+and\s+analysis"
            ),
            12000,
        ),
    ],
    "sec_def14a": [
        (
            "Executive Compensation / CD&A",
            re.compile(
                r"(?im)(compensation\s+discussion\s+and\s+analysis|annual\s+incentive\s+plan|performance\s+metrics|executive\s+compensation\s+summary)"
            ),
            12000,
        ),
    ],
    "sec_8k": [
        (
            "8-K Body / Exhibit 99.1",
            re.compile(r"(?im)(item\s+2\.02|item\s+7\.01|item\s+8\.01|results\s+of\s+operations|press\s+release|financial\s+results)"),
            8000,
        ),
    ],
}

# ADR-010: 全篇高权重关键词锚点扫描（跳过卷首术语表/目录，精准直击回购限制、地理长期资产表、流动性与 RPO 附注）
_KEYWORD_ANCHORS: tuple[tuple[str, re.Pattern[str], int, bool], ...] = (
    (
        "Share Repurchase & CHIPS/Legal Restrictions",
        re.compile(
            r"(?i)(repurchase[^\n]{0,120}(?:chips|prohibit|restrict|suspend)|chips\s+act[^\n]{0,160}(?:repurchase|restrict|prohibit)|share\s+repurchase\s+authorization)"
        ),
        2400,
        False,
    ),
    (
        "Geographic / Long-Lived Assets Table",
        re.compile(
            r"(?i)(geographic\s+information|long-lived\s+assets\s+by\s+(?:country|geographic)|long-lived\s+assets[^\n]{0,200}(?:taiwan|singapore|japan|united\s+states)|property,\s+plant,\s+and\s+equipment[^\n]{0,160}(?:taiwan|singapore|geographic))"
        ),
        2400,
        True,
    ),
    (
        "Liquidity & Debt Maturities",
        re.compile(
            r"(?i)(liquidity\s+and\s+capital\s+resources|maturities\s+of\s+(?:long-term\s+)?debt|principal\s+maturities)"
        ),
        2200,
        False,
    ),
    (
        "RPO / Strategic Customer Agreements",
        re.compile(
            r"(?i)(remaining\s+performance\s+obligations|take-or-pay|strategic\s+customer\s+agreements|customer\s+prepayments)"
        ),
        2000,
        False,
    ),
)


def _find_body_match(text: str, pattern: re.Pattern[str]) -> int | None:
    """
    SEC 财报开头常有目录（Table of Contents），第一次匹配往往在目录页。
    策略：找到全部匹配，若存在多个匹配，优先选择正文位置（前 8% 之后，或倒数第二个/第二个非目录匹配）。
    """
    matches = [m.start() for m in pattern.finditer(text)]
    if not matches:
        return None
    if len(matches) == 1:
        return matches[0]

    # 跳过前 5% 常见目录区；若有命中则取正文首个命中
    toc_cutoff = min(int(len(text) * 0.05), 25000)
    for pos in matches:
        if pos > toc_cutoff:
            return pos
    return matches[-1]


def _detect_10k_subformat(header: str, body: str) -> str | None:
    head_l = header.lower()
    if "form: 40-f" in head_l:
        return "40f"
    if "form: 20-f" in head_l:
        return "20f"
    if "form: 10-k" in head_l:
        return "10k"
    return None


def _spec_matches_subformat(label: str, subfmt: str | None) -> bool:
    if subfmt is None:
        return True
    if subfmt == "40f":
        return label.startswith("40-F")
    if subfmt == "20f":
        return label.startswith("20-F")
    if subfmt == "10k":
        return label.startswith("Item ")
    return True


def slice_filing_text(doc_type: str, full_text: str, *, max_total_chars: int = 46000) -> str:
    """
    按文档类型抽取高信噪比原文切片（100% 保留原文字符，绝不改写，确保后续引文门禁可查证）。
    ADR-010：对 10-K / 10-Q 额外执行全篇关键词锚点扫描，确保回购禁令、地缘资产与债务到期不被截断。
    """
    if full_text[:200].lstrip().startswith("==="):
        meta_end = full_text.find("===========================", 0, 2000)
        if meta_end == -1:
            meta_end = full_text.find("==================================", 0, 2000)
        body_start = full_text.find("\n", meta_end) + 1 if meta_end != -1 else 0
    else:
        body_start = 0
    header = full_text[:body_start].strip()
    body = full_text[body_start:]

    if doc_type == "manual_transcript":
        clipped = body[: min(max_total_chars, 22000)]
        return f"{header}\n\n[SECTION: Transcript Verbatim]\n{clipped}" if header else f"[SECTION: Transcript Verbatim]\n{clipped}"

    subfmt = _detect_10k_subformat(header, body) if doc_type == "sec_10k" else None
    specs = [s for s in _SECTION_PATTERNS.get(doc_type, []) if _spec_matches_subformat(s[0], subfmt)]
    chunks: list[str] = [header] if header else []
    covered_spans: list[tuple[int, int]] = []
    used = len(header)
    # 为 10-K / 10-Q 预留 9500 字符给全篇关键词锚点，防止主章节吃满预算
    primary_budget_cap = max_total_chars - (9500 if doc_type in ("sec_10k", "sec_10q") else 0)

    for label, pat, budget in specs:
        if used >= primary_budget_cap:
            break
        pos = _find_body_match(body, pat)
        if pos is None:
            continue
        if any(s <= pos < e for s, e in covered_spans):
            continue
        take = min(budget, primary_budget_cap - used)
        end_pos = min(len(body), pos + take)
        excerpt = body[pos:end_pos].strip()
        if excerpt:
            chunks.append(f"\n--- [VERBATIM SECTION: {label}] ---\n{excerpt}")
            covered_spans.append((pos, end_pos))
            used += len(excerpt)

    # 全篇关键词定向扫描（跳过卷首目录/术语表，仅摘取尚未被主章节覆盖的重要段落）
    if doc_type in ("sec_10k", "sec_10q"):
        front_cutoff = min(int(len(body) * 0.05), 18000)
        for kw_label, kw_pat, kw_budget, pick_last in _KEYWORD_ANCHORS:
            if used >= max_total_chars:
                break
            candidates = [
                m.start()
                for m in kw_pat.finditer(body, front_cutoff)
                if not any(s <= m.start() < e for s, e in covered_spans)
            ]
            if not candidates:
                continue
            best_pos = candidates[-1] if pick_last else candidates[0]
            win_start = max(front_cutoff, best_pos - 300)
            win_end = min(len(body), win_start + min(kw_budget, max_total_chars - used))
            snippet = body[win_start:win_end].strip()
            if snippet:
                chunks.append(f"\n--- [VERBATIM KEYWORD ANCHOR: {kw_label}] ---\n{snippet}")
                covered_spans.append((win_start, win_end))
                used += len(snippet)

    if len(chunks) <= (1 if header else 0):
        fallback_len = min(max_total_chars - used, 9000)
        chunks.append(f"\n--- [VERBATIM EXCERPT] ---\n{body[:fallback_len].strip()}")

    return "\n".join(chunks)


_ACCESSION_RE = re.compile(r"(\d{10}-\d{2}-\d{6})")
_EX99_SLOT_RE = re.compile(r"_ex99_(\d+)")


def build_source_packet(
    ticker_vault: Path,
    manifest: dict[str, Any],
    *,
    max_10k: int = 1,
    max_10q: int = 3,
    max_def14a: int = 1,
    max_8k: int = 8,
    max_transcripts: int = 2,
) -> list[dict[str, Any]]:
    """
    从 Raw Vault manifest 中挑选最新关键文本底稿并切出高信噪比原文包。
    对 40-F 自动纳入全部 EX-99.1~99.3（AIF/MD&A/财报）并跳过封面页；8-K/6-K 优先纳入 EX-99 附件并跳过冗余封面页。
    """
    ok_arts = [a for a in manifest.get("artifacts", []) if a.get("status") == "ok"]

    def _acc_of(art: dict[str, Any]) -> str:
        raw = f"{art.get('relative_path') or ''} {art.get('artifact_id') or ''}"
        m = _ACCESSION_RE.search(raw)
        return m.group(1) if m else str(art.get("artifact_id") or "")

    def _ex_slot(art: dict[str, Any]) -> int:
        m = _EX99_SLOT_RE.search(str(art.get("relative_path") or ""))
        return int(m.group(1)) if m else 0

    def pick_10k_groups(limit: int) -> list[dict[str, Any]]:
        matched = [a for a in ok_arts if a.get("doc_type") == "sec_10k"]
        groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for a in matched:
            gk = (
                str(a.get("period_end_date") or ""),
                str(a.get("filing_date") or ""),
                _acc_of(a),
            )
            groups.setdefault(gk, []).append(a)
        ordered_keys = sorted(groups.keys(), key=lambda k: (k[0], k[1]), reverse=True)[:limit]
        chosen: list[dict[str, Any]] = []
        for gk in ordered_keys:
            items = groups[gk]
            exhibits = sorted(
                [a for a in items if _ex_slot(a) > 0],
                key=_ex_slot,
            )
            if exhibits:
                chosen.extend(exhibits)
            else:
                chosen.extend(items[:1])
        return chosen

    def pick(doc_type: str, limit: int) -> list[dict[str, Any]]:
        matched = [a for a in ok_arts if a.get("doc_type") == doc_type]
        if doc_type == "sec_8k":
            accs_with_ex = {_acc_of(a) for a in matched if _ex_slot(a) > 0}
            filtered = [
                a for a in matched if _ex_slot(a) > 0 or _acc_of(a) not in accs_with_ex
            ]
            # 按日期降序，同日优先 EX-99.1 -> EX-99.2/3 -> 主文档
            filtered.sort(
                key=lambda a: (
                    a.get("filing_date") or "",
                    10 - _ex_slot(a) if _ex_slot(a) > 0 else 0,
                ),
                reverse=True,
            )
            return filtered[:limit]
        matched.sort(
            key=lambda a: (a.get("period_end_date") or "", a.get("filing_date") or ""),
            reverse=True,
        )
        return matched[:limit]

    selected = (
        pick_10k_groups(max_10k)
        + pick("sec_10q", max_10q)
        + pick("sec_def14a", max_def14a)
        + pick("sec_8k", max_8k)
        + pick("manual_transcript", max_transcripts)
    )

    packet: list[dict[str, Any]] = []
    for art in selected:
        rel_path = art["relative_path"]
        file_path = ticker_vault / rel_path
        if not file_path.is_file():
            continue
        raw_text = file_path.read_text(encoding="utf-8", errors="replace")
        excerpt = slice_filing_text(art["doc_type"], raw_text)
        packet.append(
            {
                "artifact_id": art["artifact_id"],
                "source_doc": rel_path,
                "doc_type": art["doc_type"],
                "fiscal_period": art.get("fiscal_period") or art.get("period_end_date") or art.get("filing_date") or "N/A",
                "period_end_date": art.get("period_end_date"),
                "filing_date": art.get("filing_date"),
                "excerpt": excerpt,
            }
        )
    return packet
