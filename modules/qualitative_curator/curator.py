"""qualitative_curator 主流程：分层调用 LLM 抽取定性档案 -> 过门禁 -> 落盘 JSON & 可读 MD。"""

from __future__ import annotations

import copy
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.core_store import (
    AppConfig,
    atomic_write_text,
    finish_pipeline_run,
    get_db_connection,
    get_logger,
    init_workspace,
    load_archetypes,
    load_manifest,
    start_pipeline_run,
    validate_ticker,
)
from modules.core_store.logging_utils import utc_now_iso

from .gate import (
    ValidationGateError,
    merge_append_only_knowledge,
    validate_knowledge_schema,
    verify_citations_against_vault,
)
from .llm_client import LlmClient, LlmClientError, LlmResponse, summarize_llm_responses
from .locale import (
    get_archetype_prompt_guidance,
    infer_deterministic_risk_traits,
    merge_archetype_and_trait_guidance,
    narrative_language_instruction,
    normalize_output_lang,
    resolve_output_lang,
)
from .slicer import build_source_packet

PROMPT_VERSION = "3.0.0"
ProgressCallback = Callable[[str, str], None]


def _atomic_write_text(path: Path, text: str) -> None:
    atomic_write_text(path, text)


def _load_readonly_metrics_context(config: AppConfig, ticker: str) -> dict[str, Any]:
    """只读方式从 Metrics DB 读取确定性数字摘要，防止 LLM 自行心算或猜数字（显式排除 notes_summary 严守盲审隔离）。"""
    conn = get_db_connection(config)
    try:
        comp = conn.execute(
            """
            SELECT ticker, company_name, cik, sector, industry, exchange, archetype, updated_at
            FROM companies WHERE ticker = ?
            """,
            (ticker,),
        ).fetchone()
        if comp is None:
            raise ValueError(f"companies 表中找不到 {ticker}，请先运行 core_store / sec_ingestor")
        if not comp["archetype"]:
            raise ValueError(
                f"{ticker} 尚未分配研究原型 (archetype)，请先在 companies 表确认其原型"
            )

        snap = conn.execute(
            "SELECT * FROM valuation_snapshots WHERE ticker = ? ORDER BY snapshot_date DESC LIMIT 1",
            (ticker,),
        ).fetchone()
        annuals = conn.execute(
            """
            SELECT fiscal_year, period_end_date, revenue, gross_margin, operating_margin,
                   net_income, ocf, capex, sbc, fcf_standard, fcf_ex_sbc, roic, capex_to_dep,
                   net_debt_to_ebitda, interest_coverage, dio, rpo_backlog
            FROM financial_periods
            WHERE ticker = ? AND period_type = 'annual'
            ORDER BY period_end_date DESC LIMIT 4
            """,
            (ticker,),
        ).fetchall()
        quarters = conn.execute(
            """
            SELECT fiscal_year, fiscal_period, period_end_date, revenue, gross_margin,
                   operating_margin, capex, fcf_ex_sbc, capex_to_dep, net_debt_to_ebitda,
                   dio, rpo_backlog
            FROM financial_periods
            WHERE ticker = ? AND period_type = 'quarterly'
            ORDER BY period_end_date DESC LIMIT 4
            """,
            (ticker,),
        ).fetchall()
    finally:
        conn.close()

    return {
        "company": dict(comp),
        "valuation_snapshot": dict(snap) if snap else None,
        "recent_annuals": [dict(r) for r in annuals],
        "recent_quarters": [dict(r) for r in quarters],
    }


def _fast_triage_optional(
    llm: LlmClient,
    ticker: str,
    archetype: str,
    archetype_cfg: dict[str, Any],
    packet: list[dict[str, Any]],
) -> tuple[str | None, LlmResponse | None]:
    """
    轻量初筛（triage -> 默认回落 fast）：对 8-K 与 DEF 14A 提炼关键原文定位线索（仅作索引提示，
    不替代原始切片，避免低层漏抽导致高层失真）。若无 8-K/DEF 14A 则跳过。
    """
    aux_docs = [p for p in packet if p["doc_type"] in ("sec_8k", "sec_def14a")]
    if not aux_docs:
        return None, None

    guidance = get_archetype_prompt_guidance(archetype, archetype_cfg)
    blocks = []
    for d in aux_docs:
        blocks.append(
            f"=== FILE: {d['source_doc']} (type={d['doc_type']}, filing={d['filing_date']}) ===\n"
            f"{d['excerpt'][:7000]}"
        )
    sys_prompt = (
        "You are a financial document triage analyst.\n"
        "Review the 8-K and DEF 14A excerpts below and extract the 3 to 5 most material items "
        "relevant to business fundamentals, governance incentives, and capital allocation.\n"
        "Constraints:\n"
        "1. Each `verbatim_quote` must be copied character-for-character from the English source text.\n"
        "2. Do not offer investment recommendations or price targets.\n"
        '3. Output strictly one valid JSON object: {"highlights": [{"source_doc": "...", "topic": "...", "verbatim_quote": "..."}]}.'
    )
    user_prompt = (
        f"Company: {ticker} | Archetype focus: {json.dumps(guidance['qualitative_focus'], ensure_ascii=False)}\n\n"
        + "\n\n".join(blocks)
    )
    try:
        parsed, resp = llm.chat_json("triage", sys_prompt, user_prompt, max_tokens=16384)
        return json.dumps(parsed, ensure_ascii=False, indent=2), resp
    except (LlmClientError, ValueError) as exc:
        # 初筛为可选增强，失败不阻断后续抽取直接读原始切片，但必须记录告警
        get_logger("qualitative_curator").warning(
            "[%s] 轻量初筛 (triage) 失败，跳过并直读完整底稿切片: %s", ticker, exc
        )
        return None, None


def _build_extractor_prompts(
    *,
    ticker: str,
    archetype: str,
    archetype_cfg: dict[str, Any],
    metrics_ctx: dict[str, Any],
    packet: list[dict[str, Any]],
    fast_highlights: str | None,
    now_iso: str,
    output_lang: str = "en",
) -> tuple[str, str]:
    """第 1 步（extractor -> 默认回落 fast）：忠实摘录 profile / cycle_timeline / promise_tracker。"""
    inferred_traits = infer_deterministic_risk_traits(metrics_ctx)
    guidance = merge_archetype_and_trait_guidance(archetype, archetype_cfg, inferred_traits)
    lang_directive = narrative_language_instruction(output_lang)

    system_prompt = (
        "You are a factual qualitative research extractor for an equity fundamental database.\n"
        "Your sole responsibility is to extract structured, verifiable facts from raw SEC filings "
        "and transcripts strictly matching the JSON schema below (only `profile`, `cycle_timeline`, "
        "and `promise_tracker`; downside risk modeling is handled in a separate stage).\n\n"
        "Constraints (schema and citation gates validate every field deterministically):\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets. Never invent "
        "figures not present in the filings or the read-only Metrics DB summary.\n"
        "2. " + lang_directive + "\n"
        "3. Every `citations[].quote_snippet` must be an exact, verbatim English substring copied "
        "character-for-character from the source excerpts below (8-25 words recommended; do not "
        "translate, paraphrase, or stitch non-contiguous sentences).\n"
        "4. `citations[].source_doc` must match one of the exact `SOURCE_DOC` relative paths below.\n"
        "5. `cycle_timeline` must cover at least the most recent 2-3 supported reporting periods in "
        "chronological order (oldest to newest), detailing sequential tone or guidance changes in "
        "`delta_vs_prior_quarter`.\n"
        "6. Keep each field concise and factual (1-2 sentences per item; 1-2 citations per block). "
        "Escape any literal double quotes inside JSON strings as `\\\"`.\n"
        "7. Output strictly one valid JSON object with no surrounding prose or markdown fences."
    )

    schema_example = {
        "schema_version": "1.0.0",
        "ticker": ticker,
        "archetype": archetype,
        "updated_at": now_iso,
        "profile": {
            "business_model": "Concise summary of core business model and unit economics",
            "revenue_drivers": ["Primary revenue driver 1", "Primary revenue driver 2"],
            "moat_sources": ["Competitive advantage source 1", "Competitive advantage source 2"],
            "moat_erosion_signs": ["Observed erosion indicators, or key monitoring points if none"],
            "capital_allocation_incentives": "Executive compensation metrics (DEF 14A CD&A) and capital allocation track record",
            "citations": [
                {
                    "source_doc": "Exact SOURCE_DOC path from documents below",
                    "period": "FY2026",
                    "location": "Item 1 Business / DEF 14A CD&A",
                    "quote_snippet": "exact verbatim English quote copied directly from the filing",
                }
            ],
        },
        "cycle_timeline": [
            {
                "fiscal_period": "FY2026Q3",
                "period_end_date": "2026-05-28",
                "demand_tone": "Management commentary on end-market demand",
                "pricing_power_tone": "Management commentary on pricing and gross margin trajectory",
                "inventory_or_capacity_note": "Commentary on inventory levels, capacity utilization, or lead times",
                "capex_guidance_note": "Capital expenditure plans and investment intensity",
                "capital_return_note": "Share repurchases, dividends, or debt reduction actions",
                "delta_vs_prior_quarter": "Key sequential change relative to the prior period",
                "citations": [
                    {
                        "source_doc": "Exact SOURCE_DOC path from documents below",
                        "period": "FY2026Q3",
                        "location": "Item 2 MD&A",
                        "quote_snippet": "exact verbatim English quote copied directly from the filing",
                    }
                ],
            }
        ],
        "promise_tracker": [
            {
                "made_in_period": "FY2025",
                "commitment": "Specific operational, CapEx, margin, or capital-return commitment stated by management",
                "target_window": "FY2026",
                "status": "One of: kept | partially_kept | missed | pending | withdrawn",
                "verification_note": "Factual progress or outcome based on subsequent filings",
                "citations": [
                    {
                        "source_doc": "Exact SOURCE_DOC path from documents below",
                        "period": "FY2026",
                        "location": "Item 7 MD&A",
                        "quote_snippet": "exact verbatim English quote copied directly from the filing",
                    }
                ],
            }
        ],
    }

    doc_sections = []
    for idx, d in enumerate(packet, start=1):
        doc_sections.append(
            f"================ DOCUMENT {idx} ================\n"
            f"SOURCE_DOC: {d['source_doc']}\n"
            f"DOC_TYPE: {d['doc_type']} | PERIOD: {d['fiscal_period']} | FILING_DATE: {d['filing_date']}\n"
            f"------------------------------------------------\n"
            f"{d['excerpt']}\n"
        )

    parts = [
        f"Target company: {ticker} ({metrics_ctx['company'].get('company_name')})",
        f"Assigned archetype: {archetype} ({guidance['label']})",
        *(
            [f"Active L0 risk traits (metric-triggered): {', '.join(inferred_traits)}"]
            if inferred_traits
            else []
        ),
        f"Archetype qualitative focus: {json.dumps(guidance['qualitative_focus'], ensure_ascii=False)}",
        "\nRead-only deterministic financial context (from Metrics DB; do not alter or extrapolate):\n"
        + json.dumps(
            {
                "valuation_snapshot": metrics_ctx["valuation_snapshot"],
                "recent_annuals": metrics_ctx["recent_annuals"][:3],
            },
            ensure_ascii=False,
            indent=2,
        ),
    ]
    if fast_highlights:
        parts.append(f"\nTriage highlights (8-K / DEF 14A index clues):\n{fast_highlights}")

    parts.append(
        "\nStrict JSON output schema (preserve all key names exactly):\n"
        + json.dumps(schema_example, ensure_ascii=False, indent=2)
    )
    parts.append(
        "\nPrimary source excerpts (`quote_snippet` must be copied verbatim from these texts):\n"
        + "\n".join(doc_sections)
    )

    return system_prompt, "\n".join(parts)


def _extract_compact_risk_snippets(
    packet: list[dict[str, Any]], *, max_total_chars: int = 18000
) -> list[dict[str, str]]:
    """
    为高阶 Auditor（红队设计）确定性裁出高信噪比风险片段（Risk Factors + 关键词锚点），
    避免把整包 10-K/10-Q/电话会原文重复喂给昂贵模型，同时保留可供原文溯源的英文短句。
    """
    snippets: list[dict[str, str]] = []
    used = 0
    for d in packet:
        if used >= max_total_chars:
            break
        excerpt = str(d.get("excerpt") or "")
        # 按 slicer.py 的节头切分，优先保留 Risk Factors 与全篇关键词锚点（回购禁令/台湾地理/债务到期/RPO）
        marker = "\n--- [VERBATIM "
        selected_parts: list[str] = []
        if marker in excerpt:
            for part in excerpt.split(marker)[1:]:
                header_line = part.split("\n", 1)[0]
                if "Risk Factors" in header_line or header_line.startswith("KEYWORD ANCHOR:"):
                    selected_parts.append(f"--- [VERBATIM {part[:4000].strip()}")
        if not selected_parts:
            # 若无显式 Risk 段落（如精简底稿/8-K/电话会），保留开头浓缩片段供原文引用
            cap = 3500 if d.get("doc_type") in ("sec_10k", "sec_10q") else 2000
            selected_parts.append(excerpt[:cap].strip())

        combined = "\n\n".join(p for p in selected_parts if p)
        remaining = max_total_chars - used
        if len(combined) > remaining:
            combined = combined[:remaining]
        if combined:
            snippets.append(
                {
                    "source_doc": str(d["source_doc"]),
                    "doc_type": str(d.get("doc_type") or ""),
                    "fiscal_period": str(d.get("fiscal_period") or ""),
                    "excerpt": combined,
                }
            )
            used += len(combined)
    return snippets


def _build_auditor_prompts(
    *,
    ticker: str,
    archetype: str,
    archetype_cfg: dict[str, Any],
    metrics_ctx: dict[str, Any],
    extracted_facts: dict[str, Any],
    packet: list[dict[str, Any]],
    output_lang: str = "en",
) -> tuple[str, str]:
    """第 2 步（auditor -> 默认回落 curator）：基于精简事实与风险片段专注设计红队与证伪阈值。"""
    inferred_traits = infer_deterministic_risk_traits(metrics_ctx)
    guidance = merge_archetype_and_trait_guidance(archetype, archetype_cfg, inferred_traits)
    lang_directive = narrative_language_instruction(output_lang)

    system_prompt = (
        "You are a downside-risk and thesis-falsification analyst for an equity fundamental database.\n"
        "Using the deterministic financial summary, the extracted qualitative facts, and the risk "
        "excerpts below, construct the `red_team` section defining primary downside scenarios and "
        "measurable falsification thresholds (`kill_criteria`).\n\n"
        "Constraints:\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets. Never invent metrics.\n"
        "2. " + lang_directive + "\n"
        "3. Provide at least 2 `red_team.top_failure_paths` entries and at least 2 `red_team.kill_criteria` "
        "entries grounded in the company's archetype risk profile and measurable thresholds.\n"
        "4. Provide at least 1 `red_team.citations` entry where `source_doc` matches an exact `SOURCE_DOC` "
        "below and `quote_snippet` is copied verbatim in English (8-25 words).\n"
        "5. Output strictly one valid JSON object containing the top-level `red_team` key, with no extra text."
    )

    schema_example = {
        "red_team": {
            "top_failure_paths": [
                {
                    "scenario": "Specific downside scenario name",
                    "mechanism": "Transmission mechanism linking industry cycle or capital structure to impairment",
                    "early_warning_signal": "Observable leading indicator",
                },
                {
                    "scenario": "Second downside scenario",
                    "mechanism": "Transmission mechanism",
                    "early_warning_signal": "Observable leading indicator",
                },
            ],
            "kill_criteria": [
                {
                    "metric_or_event": "Trackable metric or corporate event",
                    "threshold": "Explicit quantitative threshold or trigger condition",
                    "rationale": "Why breaching this threshold invalidates the core investment thesis",
                },
                {
                    "metric_or_event": "Second falsification metric or event",
                    "threshold": "Quantitative threshold",
                    "rationale": "Falsification rationale",
                },
            ],
            "citations": [
                {
                    "source_doc": "Exact SOURCE_DOC path from excerpts below",
                    "period": "FY2026",
                    "location": "Item 1A Risk Factors",
                    "quote_snippet": "exact verbatim English quote copied directly from the risk excerpt",
                }
            ],
        }
    }

    risk_snippets = _extract_compact_risk_snippets(packet)
    risk_blocks = [
        f"=== SOURCE_DOC: {s['source_doc']} ({s['doc_type']} | {s['fiscal_period']}) ===\n{s['excerpt']}"
        for s in risk_snippets
    ]

    compact_facts = {
        "profile": extracted_facts.get("profile"),
        "cycle_timeline": extracted_facts.get("cycle_timeline"),
        "promise_tracker": extracted_facts.get("promise_tracker"),
    }

    parts = [
        f"Target company: {ticker} ({metrics_ctx['company'].get('company_name')})",
        f"Assigned archetype: {archetype} ({guidance['label']})",
        *(
            [f"Active L0 risk traits (metric-triggered): {', '.join(inferred_traits)}"]
            if inferred_traits
            else []
        ),
        f"Archetype risk themes: {json.dumps(guidance['red_team_themes'], ensure_ascii=False)}",
        "\nRead-only financial summary (Metrics DB):\n"
        + json.dumps(
            {
                "valuation_snapshot": metrics_ctx["valuation_snapshot"],
                "recent_annuals": metrics_ctx["recent_annuals"][:3],
                "recent_quarters": metrics_ctx["recent_quarters"][:2],
            },
            ensure_ascii=False,
            indent=2,
        ),
        "\nExtracted qualitative facts (from Extractor):\n"
        + json.dumps(compact_facts, ensure_ascii=False, indent=2),
        "\nStrict JSON output schema:\n" + json.dumps(schema_example, ensure_ascii=False, indent=2),
        "\nRisk factors and keyword excerpts (`red_team.citations.quote_snippet` must be copied verbatim from here):\n"
        + "\n\n".join(risk_blocks),
    ]
    return system_prompt, "\n".join(parts)


_CIT_ERROR_PATH_RE = re.compile(
    r"^((?:profile|red_team|cycle_timeline\[\d+\]|promise_tracker\[\d+\])\.citations\[\d+\])(?::|\.)"
)
_CIT_PATH_PARSE_RE = re.compile(
    r"^(profile|red_team|cycle_timeline|promise_tracker)(?:\[(\d+)\])?\.citations\[(\d+)\]$"
)


def _identify_failing_sections(gate_errors: list[str]) -> list[str]:
    """根据门禁报错前缀定位需要局部修复的顶层区块，避免整包重写。"""
    order = ("profile", "cycle_timeline", "promise_tracker", "red_team")
    found: list[str] = []
    for err in gate_errors:
        for sec in order:
            if err.startswith(sec):
                if sec not in found:
                    found.append(sec)
                break
    return found or list(order)


def _extract_citation_error_paths(gate_errors: list[str]) -> list[str] | None:
    """若全部门禁报错均精确落到单个 citations[i] 条目，则返回去重路径列表，否则返回 None。"""
    if not gate_errors:
        return None
    paths: list[str] = []
    for err in gate_errors:
        m = _CIT_ERROR_PATH_RE.match(err.strip())
        if not m:
            return None
        p = m.group(1)
        if p not in paths:
            paths.append(p)
    return paths or None


def _get_citation_at_path(candidate: dict[str, Any], path: str) -> dict[str, Any] | None:
    m = _CIT_PATH_PARSE_RE.match(path)
    if not m:
        return None
    sec, item_idx_s, cit_idx_s = m.group(1), m.group(2), m.group(3)
    cit_idx = int(cit_idx_s)
    container: Any = candidate.get(sec)
    if item_idx_s is not None:
        item_idx = int(item_idx_s)
        if not isinstance(container, list) or not (0 <= item_idx < len(container)):
            return None
        container = container[item_idx]
    if not isinstance(container, dict):
        return None
    cits = container.get("citations")
    if not isinstance(cits, list) or not (0 <= cit_idx < len(cits)):
        return None
    return cits[cit_idx] if isinstance(cits[cit_idx], dict) else None


def _non_empty_key_count(obj: dict[str, Any]) -> int:
    cnt = 0
    for v in obj.values():
        if isinstance(v, str) and v.strip():
            cnt += 1
        elif isinstance(v, list) and len(v) > 0:
            cnt += 1
        elif isinstance(v, dict) and len(v) > 0:
            cnt += 1
    return cnt


def _non_destructive_merge_dict(orig: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """合并修复补丁：绝不用空串、空列表或缺失键覆盖初版已通过校验的有效内容。"""
    merged = copy.deepcopy(orig)
    for k, pv in patch.items():
        ov = merged.get(k)
        if pv is None:
            continue
        if isinstance(pv, str):
            if pv.strip():
                merged[k] = pv
            elif not (isinstance(ov, str) and ov.strip()):
                merged[k] = pv
        elif isinstance(pv, dict) and isinstance(ov, dict):
            merged[k] = _non_destructive_merge_dict(ov, pv)
        elif isinstance(pv, list) and isinstance(ov, list):
            merged[k] = _non_destructive_merge_list(ov, pv)
        else:
            merged[k] = copy.deepcopy(pv)
    return merged


def _non_destructive_merge_list(orig: list[Any], patch: list[Any]) -> list[Any]:
    if not patch:
        return copy.deepcopy(orig)
    if not orig:
        return copy.deepcopy(patch)

    if all(isinstance(x, str) for x in patch):
        if any(x.strip() for x in patch):
            return copy.deepcopy(patch)
        return copy.deepcopy(orig)

    if all(isinstance(x, dict) for x in patch) and all(isinstance(x, dict) for x in orig):
        if len(patch) == len(orig):
            return [_non_destructive_merge_dict(o, p) for o, p in zip(orig, patch)]

        # 周期时间线等带 period 标识的列表：按期间按键更新，保留未触及的历史期间
        if all("fiscal_period" in x for x in orig) and any(
            isinstance(x.get("fiscal_period"), str) and x.get("fiscal_period", "").strip()
            for x in patch
        ):
            out = copy.deepcopy(orig)
            idx_by_key = {
                (
                    str(item.get("fiscal_period") or "").strip().upper(),
                    str(item.get("period_end_date") or "").strip(),
                ): i
                for i, item in enumerate(out)
            }
            for p_item in patch:
                key = (
                    str(p_item.get("fiscal_period") or "").strip().upper(),
                    str(p_item.get("period_end_date") or "").strip(),
                )
                if key in idx_by_key:
                    out[idx_by_key[key]] = _non_destructive_merge_dict(
                        out[idx_by_key[key]], p_item
                    )
                else:
                    out.append(copy.deepcopy(p_item))
            return out

        # 若 patch 为较短且稀疏的子集，按索引局部合并并保留其余原有元素，防止列表截断丢失
        orig_avg_keys = sum(_non_empty_key_count(x) for x in orig) / len(orig)
        patch_avg_keys = sum(_non_empty_key_count(x) for x in patch) / len(patch)
        if len(patch) < len(orig) and patch_avg_keys < orig_avg_keys * 0.8:
            out = copy.deepcopy(orig)
            for i, p_item in enumerate(patch):
                out[i] = _non_destructive_merge_dict(out[i], p_item)
            return out

    return copy.deepcopy(patch)


def _non_destructive_merge_value(orig: Any, patch: Any) -> Any:
    if isinstance(orig, dict) and isinstance(patch, dict):
        return _non_destructive_merge_dict(orig, patch)
    if isinstance(orig, list) and isinstance(patch, list):
        return _non_destructive_merge_list(orig, patch)
    return copy.deepcopy(patch)


def _apply_repair_patch(
    candidate: dict[str, Any],
    patched: dict[str, Any],
    failing_sections: list[str],
) -> dict[str, Any]:
    """将 Repair 模型返回的补丁安全合并回 candidate（同时兼容 citation_patches 与整区块补丁）。"""
    repaired = copy.deepcopy(candidate)

    cit_patches = patched.get("citation_patches")
    if isinstance(cit_patches, dict):
        for path, patch_cit in cit_patches.items():
            if not isinstance(patch_cit, dict):
                continue
            target_cit = _get_citation_at_path(repaired, str(path).strip())
            if target_cit is not None:
                merged_cit = _non_destructive_merge_dict(target_cit, patch_cit)
                target_cit.clear()
                target_cit.update(merged_cit)

    for sec in failing_sections:
        if sec in patched:
            repaired[sec] = _non_destructive_merge_value(repaired.get(sec), patched[sec])
        elif sec == "red_team" and "top_failure_paths" in patched:
            repaired["red_team"] = _non_destructive_merge_value(repaired.get("red_team"), patched)

    return repaired


def _build_localized_repair_prompts(
    *,
    candidate: dict[str, Any],
    failing_sections: list[str],
    gate_errors: list[str],
    packet: list[dict[str, Any]],
    output_lang: str = "en",
) -> tuple[str, str]:
    """构造局部修复 Prompt：纯引文错误走精确 citation_patches 手术修补，结构缺失才发完整区块并禁止省略字段。"""
    lang_directive = narrative_language_instruction(output_lang)
    cit_paths = _extract_citation_error_paths(gate_errors)
    valid_docs = [str(p["source_doc"]) for p in packet]
    err_blob = "\n".join(gate_errors)
    risk_focus = "red_team" in failing_sections
    doc_refs_parts: list[str] = []
    for p in packet:
        sdoc = str(p["source_doc"])
        excerpt = str(p["excerpt"])
        # 被报错直接点名的文件给足全量切片（最多 24K），避免截断到前 6K 看不到 Item 1A/MD&A
        budget = 24000 if sdoc in err_blob else 10000
        if risk_focus and len(excerpt) > budget:
            compact = _extract_compact_risk_snippets([p], max_total_chars=budget)
            snippet_txt = compact[0]["excerpt"] if compact else ""
            if len(snippet_txt) < 2000:
                snippet_txt = excerpt[:budget]
        else:
            snippet_txt = excerpt[:budget]
        doc_refs_parts.append(f"=== SOURCE_DOC: {sdoc} ===\n{snippet_txt}")
    doc_refs = "\n\n".join(doc_refs_parts)

    if cit_paths:
        failing_citations = {
            path: _get_citation_at_path(candidate, path) for path in cit_paths
        }
        sys_prompt = (
            "You are a JSON citation validation-gate repair specialist.\n"
            "Fix ONLY the failing citation objects listed below by replacing invalid "
            "`quote_snippet` values with exact verbatim English substrings from the source "
            "documents and ensuring `source_doc` matches an allowed path.\n"
            "Preserve valid `period` and `location` values on every citation.\n"
            'Output strictly one valid JSON object: {"citation_patches": {"<citation_path>": '
            '{"source_doc": "...", "period": "...", "location": "...", "quote_snippet": "..."}}}.'
        )
        user_prompt = (
            "The following citations failed verbatim-citation or field validation:\n"
            + "\n".join(f"- {e}" for e in gate_errors)
            + f"\n\nFailing top-level sections: {json.dumps(failing_sections, ensure_ascii=False)}"
            + f"\nAllowed exact SOURCE_DOC paths: {json.dumps(valid_docs, ensure_ascii=False)}"
            + "\n\nFailing citations to repair (return ONLY `citation_patches` keyed by these exact paths):\n"
            + json.dumps(failing_citations, ensure_ascii=False, indent=2)
            + "\n\nSource document excerpts for verbatim citation verification:\n"
            + doc_refs
        )
        return sys_prompt, user_prompt

    sys_prompt = (
        "You are a JSON validation-gate repair specialist.\n"
        "Fix the failing sections listed below according to the gate errors (in particular, "
        "replace invalid `quote_snippet` values with exact verbatim English substrings from the "
        "source documents and ensure `source_doc` matches an allowed path).\n"
        "CRITICAL: Return the COMPLETE JSON object for each failing top-level section key with ALL "
        "required fields and prose preserved—NEVER omit unchanged fields or replace valid text with "
        "empty strings or empty lists.\n"
        f"{lang_directive}\n"
        "Output strictly a valid JSON object containing only the failing top-level section keys."
    )
    failing_subset = {sec: candidate.get(sec) for sec in failing_sections}
    user_prompt = (
        "The following sections failed schema or verbatim-citation validation:\n"
        + "\n".join(f"- {e}" for e in gate_errors)
        + f"\n\nAllowed exact SOURCE_DOC paths: {json.dumps(valid_docs, ensure_ascii=False)}"
        + f"\n\nReturn a COMPLETE JSON object containing these top-level keys {json.dumps(failing_sections, ensure_ascii=False)} (keep all existing valid fields intact):\n"
        + json.dumps(failing_subset, ensure_ascii=False, indent=2)
        + "\n\nSource document excerpts for verbatim citation verification:\n"
        + doc_refs
    )
    return sys_prompt, user_prompt


def render_readable_markdown(
    knowledge: dict[str, Any],
    *,
    output_lang: str | None = None,
) -> str:
    """将结构化定性 JSON 渲染为易读的 Markdown 档案视图（支持 en/zh）。"""
    meta = knowledge.get("curation_meta") or {}
    lang = normalize_output_lang(output_lang or meta.get("output_lang") or "en")
    prof = knowledge["profile"]
    rt = knowledge["red_team"]

    def fmt_cits(cits: list[dict[str, Any]]) -> list[str]:
        src_label = "来源" if lang == "zh" else "Source"
        out = []
        for c in cits:
            out.append(
                f"  - {src_label}: `{c['source_doc']}` ({c['period']} | {c['location']})  \n"
                f"    > \"{c['quote_snippet']}\""
            )
        return out

    if lang == "zh":
        lines = [
            f"# 定性知识档案：{knowledge['ticker']} (`{knowledge['archetype']}`)",
            "",
            f"- **更新时间**：`{knowledge['updated_at']}`",
            f"- **事实摘录模型 (`extractor`)**：`{meta.get('extracted_by_model', 'N/A')}` | **风险分析模型 (`auditor`)**：`{meta.get('audited_by_model', meta.get('extracted_by_model', 'N/A'))}`（Prompt v`{meta.get('prompt_version', PROMPT_VERSION)}`）",
            f"- **门禁核验通过引文数**：`{meta.get('verified_citations_count', 'N/A')}` 条（100% 在 Raw Vault 原文查证）",
            "",
            "---",
            "",
            "## 1. 商业模式、护城河与管理层激励（Profile）",
            f"- **商业模式**：{prof['business_model']}",
            "- **核心收入驱动**：" + "；".join(prof["revenue_drivers"]),
            "- **护城河来源**：" + "；".join(prof["moat_sources"]),
            "- **潜在侵蚀观察点**：" + ("；".join(prof.get("moat_erosion_signs") or []) or "暂无"),
            f"- **高管激励与资本配置（DEF 14A）**：{prof['capital_allocation_incentives']}",
            "- **原文佐证**：",
            *fmt_cits(prof["citations"]),
            "",
            "---",
            "",
            "## 2. 周期与管理层口径时间线（Append-Only Cycle Timeline）",
        ]
        for entry in knowledge["cycle_timeline"]:
            lines.extend(
                [
                    f"### {entry['fiscal_period']}（截止 `{entry['period_end_date']}`）",
                    f"- **需求口径**：{entry['demand_tone']}",
                    f"- **定价/毛利口径**：{entry['pricing_power_tone']}",
                    f"- **库存/产能/交付**：{entry['inventory_or_capacity_note']}",
                    f"- **CapEx 指引**：{entry['capex_guidance_note']}",
                    f"- **股东回报/资本动作**：{entry.get('capital_return_note') or '未重点提及'}",
                    f"- **较上期核心变化（Delta）**：**{entry['delta_vs_prior_quarter']}**",
                    "- **原文佐证**：",
                    *fmt_cits(entry["citations"]),
                    "",
                ]
            )
        lines.extend(["---", "", "## 3. 管理层承诺与兑现追踪（Promise Tracker）"])
        if not knowledge["promise_tracker"]:
            lines.append("- 本期暂无可量化追踪的历史承诺条目。")
        else:
            for p in knowledge["promise_tracker"]:
                lines.extend(
                    [
                        f"- **[{p['status'].upper()}]**（立项 `{p['made_in_period']}` / 目标窗 `{p['target_window']}`）：{p['commitment']}",
                        f"  - 核验情况：{p['verification_note']}",
                        *fmt_cits(p["citations"]),
                    ]
                )
        lines.extend(["", "---", "", "## 4. 下行风险与证伪红线（Red Team & Kill Criteria）", "### 核心下行路径"])
        for idx, fp in enumerate(rt["top_failure_paths"], start=1):
            lines.extend(
                [
                    f"{idx}. **{fp['scenario']}**",
                    f"   - 传导机制：{fp['mechanism']}",
                    f"   - 早期预警信号：{fp['early_warning_signal']}",
                ]
            )
        lines.extend(["", "### 证伪指标（Kill Criteria）"])
        for idx, kc in enumerate(rt["kill_criteria"], start=1):
            lines.extend(
                [
                    f"{idx}. **{kc['metric_or_event']}** — 阈值：`{kc['threshold']}`",
                    f"   - 逻辑说明：{kc['rationale']}",
                ]
            )
        lines.extend(["", "- **风险原文佐证**：", *fmt_cits(rt["citations"]), ""])
        return "\n".join(lines)

    lines = [
        f"# Qualitative Dossier: {knowledge['ticker']} (`{knowledge['archetype']}`)",
        "",
        f"- **Updated At**: `{knowledge['updated_at']}`",
        f"- **Extractor (`extractor`)**: `{meta.get('extracted_by_model', 'N/A')}` | **Risk Analyst (`auditor`)**: `{meta.get('audited_by_model', meta.get('extracted_by_model', 'N/A'))}` (Prompt v`{meta.get('prompt_version', PROMPT_VERSION)}`)",
        f"- **Verified Citations**: `{meta.get('verified_citations_count', 'N/A')}` (100% verified against Raw Vault filings)",
        "",
        "---",
        "",
        "## 1. Business Model, Moat & Governance Incentives (Profile)",
        f"- **Business Model**: {prof['business_model']}",
        "- **Revenue Drivers**: " + "; ".join(prof["revenue_drivers"]),
        "- **Moat Sources**: " + "; ".join(prof["moat_sources"]),
        "- **Moat Erosion Indicators**: " + ("; ".join(prof.get("moat_erosion_signs") or []) or "None noted"),
        f"- **Executive Incentives & Capital Allocation (DEF 14A)**: {prof['capital_allocation_incentives']}",
        "- **Supporting Citations**:",
        *fmt_cits(prof["citations"]),
        "",
        "---",
        "",
        "## 2. Cycle & Management Commentary Timeline (Append-Only)",
    ]

    for entry in knowledge["cycle_timeline"]:
        lines.extend(
            [
                f"### {entry['fiscal_period']} (Period End `{entry['period_end_date']}`)",
                f"- **Demand Commentary**: {entry['demand_tone']}",
                f"- **Pricing & Margin Commentary**: {entry['pricing_power_tone']}",
                f"- **Inventory / Capacity / Lead Times**: {entry['inventory_or_capacity_note']}",
                f"- **CapEx Guidance**: {entry['capex_guidance_note']}",
                f"- **Capital Return**: {entry.get('capital_return_note') or 'Not highlighted'}",
                f"- **Sequential Delta**: **{entry['delta_vs_prior_quarter']}**",
                "- **Supporting Citations**:",
                *fmt_cits(entry["citations"]),
                "",
            ]
        )

    lines.extend(["---", "", "## 3. Management Commitment Tracker (Promise Tracker)"])
    if not knowledge["promise_tracker"]:
        lines.append("- No trackable historical commitments recorded in this cycle.")
    else:
        for p in knowledge["promise_tracker"]:
            lines.extend(
                [
                    f"- **[{p['status'].upper()}]** (Made `{p['made_in_period']}` / Target `{p['target_window']}`): {p['commitment']}",
                    f"  - Verification: {p['verification_note']}",
                    *fmt_cits(p["citations"]),
                ]
            )

    lines.extend(["", "---", "", "## 4. Downside Scenarios & Falsification Criteria (Red Team)"])
    lines.append("### Primary Downside Pathways")
    for idx, fp in enumerate(rt["top_failure_paths"], start=1):
        lines.extend(
            [
                f"{idx}. **{fp['scenario']}**",
                f"   - Mechanism: {fp['mechanism']}",
                f"   - Early Warning Signal: {fp['early_warning_signal']}",
            ]
        )

    lines.extend(["", "### Falsification Thresholds (Kill Criteria)"])
    for idx, kc in enumerate(rt["kill_criteria"], start=1):
        lines.extend(
            [
                f"{idx}. **{kc['metric_or_event']}** — Threshold: `{kc['threshold']}`",
                f"   - Rationale: {kc['rationale']}",
            ]
        )
    lines.extend(["", "- **Supporting Risk Citations**:", *fmt_cits(rt["citations"]), ""])

    return "\n".join(lines)


def curate_ticker(
    config: AppConfig,
    ticker: str,
    *,
    llm_client: LlmClient | None = None,
    enable_fast_triage: bool = True,
    force_overwrite_timeline: bool = False,
    output_lang: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """抽取单家公司的结构化定性档案，经强制门禁校验后写入 Layer 3 Curated Knowledge。"""
    logger = get_logger("qualitative_curator")
    norm_ticker = validate_ticker(ticker)
    resolved_lang = resolve_output_lang(config, explicit=output_lang)
    init_workspace(config)

    if llm_client is None:
        req_tiers = ["LLM_EXTRACTOR", "LLM_AUDITOR", "LLM_REPAIR"]
        if enable_fast_triage:
            req_tiers.insert(0, "LLM_TRIAGE")
        config.require_credentials(req_tiers)
        llm_client = LlmClient(config)

    run_id = start_pipeline_run(config, "qualitative_curator", ticker=norm_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s: %s", norm_ticker, stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        # 提前读取并校验既有档案，防止损坏 JSON 在跑完昂贵 LLM 调用后才报错浪费费用
        kb_dir = config.curated_kb_dir / norm_ticker
        kb_json_path = kb_dir / "knowledge.json"
        existing: dict[str, Any] | None = None
        if kb_json_path.is_file():
            existing = json.loads(kb_json_path.read_text(encoding="utf-8"))

        metrics_ctx = _load_readonly_metrics_context(config, norm_ticker)
        archetype = str(metrics_ctx["company"]["archetype"])
        archetypes = load_archetypes(config)
        archetype_cfg = archetypes[archetype]

        ticker_vault = config.raw_vault_dir / norm_ticker
        manifest = load_manifest(config, norm_ticker)
        packet = build_source_packet(ticker_vault, manifest)
        if not packet:
            raise ValueError(
                f"{norm_ticker} 在 Raw Vault 中没有可用的 10-K/10-Q/DEF 14A/8-K/电话会底稿"
            )

        emit("slice", f"已装填 {len(packet)} 份原始底稿切片（archetype={archetype}）")

        responses: list[LlmResponse] = []
        fast_highlights: str | None = None
        fast_model_tag: str | None = None
        if enable_fast_triage:
            emit("triage", "Running triage model on 8-K and DEF 14A excerpts")
            fast_highlights, triage_resp = _fast_triage_optional(
                llm_client, norm_ticker, archetype, archetype_cfg, packet
            )
            if triage_resp is not None:
                fast_model_tag = triage_resp.model_tag
                responses.append(triage_resp)

        now_iso = utc_now_iso()

        # --- Step 1: 事实摘录（extractor -> 默认回落 fast，低成本消化大文档） ---
        ext_sys, ext_user = _build_extractor_prompts(
            ticker=norm_ticker,
            archetype=archetype,
            archetype_cfg=archetype_cfg,
            metrics_ctx=metrics_ctx,
            packet=packet,
            fast_highlights=fast_highlights,
            now_iso=now_iso,
            output_lang=resolved_lang,
        )
        emit("extractor", "Extracting profile / cycle_timeline / promise_tracker")
        facts_candidate, ext_resp = llm_client.chat_json(
            "extractor", ext_sys, ext_user, max_tokens=24576
        )
        responses.append(ext_resp)

        # --- Step 2: 红队设计（auditor -> 默认回落 curator，仅读精简事实与风险片段） ---
        aud_sys, aud_user = _build_auditor_prompts(
            ticker=norm_ticker,
            archetype=archetype,
            archetype_cfg=archetype_cfg,
            metrics_ctx=metrics_ctx,
            extracted_facts=facts_candidate,
            packet=packet,
            output_lang=resolved_lang,
        )
        emit("auditor", "Generating downside pathways and falsification criteria")
        aud_out, aud_resp = llm_client.chat_json("auditor", aud_sys, aud_user, max_tokens=16384)
        responses.append(aud_resp)

        red_team_obj = (
            aud_out.get("red_team") if isinstance(aud_out.get("red_team"), dict) else aud_out
        )
        candidate: dict[str, Any] = {
            "schema_version": "1.0.0",
            "ticker": norm_ticker,
            "archetype": archetype,
            "updated_at": now_iso,
            "profile": facts_candidate.get("profile"),
            "cycle_timeline": facts_candidate.get("cycle_timeline"),
            "promise_tracker": facts_candidate.get("promise_tracker"),
            "red_team": red_team_obj,
        }

        # --- ADR-006 强制入库校验门禁（含最多 1 次轻量局部纠错重试，路由至 repair -> fast） ---
        def run_gate(obj: dict[str, Any]) -> tuple[list[str], int]:
            schema_errs = validate_knowledge_schema(
                obj, expected_ticker=norm_ticker, expected_archetype=archetype
            )
            cit_errs, verified_cnt = verify_citations_against_vault(obj, ticker_vault, manifest)
            return schema_errs + cit_errs, verified_cnt

        gate_errors, verified_cnt = run_gate(candidate)
        repair_attempted = False
        repaired_by_model: str | None = None

        if gate_errors:
            repair_attempted = True
            failing_sections = _identify_failing_sections(gate_errors)
            err_preview = "; ".join(e.splitlines()[0] for e in gate_errors[:5])
            if len(gate_errors) > 5:
                err_preview += f" ... (+{len(gate_errors) - 5} more)"
            emit(
                "gate_repair",
                f"初版触发 {len(gate_errors)} 条门禁拦截（区块 {failing_sections}），"
                f"调用 Repair 模型发起 1 次局部修正 | 明细: {err_preview}",
            )
            rep_sys, rep_user = _build_localized_repair_prompts(
                candidate=candidate,
                failing_sections=failing_sections,
                gate_errors=gate_errors,
                packet=packet,
                output_lang=resolved_lang,
            )
            patched, rep_resp = llm_client.chat_json("repair", rep_sys, rep_user, max_tokens=16384)
            responses.append(rep_resp)
            repaired_by_model = rep_resp.model_tag
            repaired_candidate = _apply_repair_patch(candidate, patched, failing_sections)
            new_errors, new_verified_cnt = run_gate(repaired_candidate)
            if not new_errors or len(new_errors) <= len(gate_errors):
                candidate = repaired_candidate
                gate_errors, verified_cnt = new_errors, new_verified_cnt
            else:
                logger.warning(
                    "[%s] gate_repair 未能减少报错（修复前 %d 条 -> 修复后 %d 条），保留初版结果以防二次破坏",
                    norm_ticker,
                    len(gate_errors),
                    len(new_errors),
                )

        if gate_errors:
            raise ValidationGateError(gate_errors)

        merged = merge_append_only_knowledge(
            existing, candidate, force_overwrite_timeline=force_overwrite_timeline
        )
        llm_usage = summarize_llm_responses(responses)
        merged["updated_at"] = utc_now_iso()
        merged["curation_meta"] = {
            "extracted_by_model": ext_resp.model_tag,
            "audited_by_model": aud_resp.model_tag,
            "fast_tier_model": fast_model_tag,
            "repaired_by_model": repaired_by_model,
            "prompt_version": PROMPT_VERSION,
            "output_lang": resolved_lang,
            "source_docs_used": [p["source_doc"] for p in packet],
            "verified_citations_count": verified_cnt,
            "repair_attempted": repair_attempted,
            "llm_usage": llm_usage,
        }

        _atomic_write_text(
            kb_json_path, json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
        )
        kb_md_path = kb_dir / "knowledge_readable.md"
        _atomic_write_text(
            kb_md_path,
            render_readable_markdown(merged, output_lang=resolved_lang),
        )

        msg = (
            f"extractor={ext_resp.model_tag}, auditor={aud_resp.model_tag}, "
            f"timeline={len(merged['cycle_timeline'])}, "
            f"promises={len(merged['promise_tracker'])}, verified_cits={verified_cnt}, "
            f"repaired={repair_attempted}"
        )
        finish_pipeline_run(
            config,
            run_id,
            "success",
            records_written=len(merged["cycle_timeline"]) + len(merged["promise_tracker"]) + 2,
            message=msg,
        )
        emit("done", msg)
        return {
            "run_id": run_id,
            "ticker": norm_ticker,
            "archetype": archetype,
            "status": "success",
            "extracted_by_model": ext_resp.model_tag,
            "audited_by_model": aud_resp.model_tag,
            "fast_tier_model": fast_model_tag,
            "repaired_by_model": repaired_by_model,
            "timeline_entries": len(merged["cycle_timeline"]),
            "promises_tracked": len(merged["promise_tracker"]),
            "verified_citations_count": verified_cnt,
            "repair_attempted": repair_attempted,
            "llm_usage": llm_usage,
            "knowledge_json_path": str(kb_json_path),
            "knowledge_md_path": str(kb_md_path),
        }
    except Exception as exc:
        finish_pipeline_run(
            config,
            run_id,
            "failed",
            records_written=0,
            message=f"{type(exc).__name__}: {exc}",
        )
        raise


def curate_tickers(
    config: AppConfig,
    tickers: list[str],
    *,
    llm_client: LlmClient | None = None,
    enable_fast_triage: bool = True,
    force_overwrite_timeline: bool = False,
    output_lang: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """批量为多家公司执行定性知识抽取与门禁入库。"""
    if not tickers:
        raise ValueError("tickers 列表不能为空")

    succeeded: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []

    for raw_t in tickers:
        try:
            res = curate_ticker(
                config,
                raw_t,
                llm_client=llm_client,
                enable_fast_triage=enable_fast_triage,
                force_overwrite_timeline=force_overwrite_timeline,
                output_lang=output_lang,
                progress_cb=progress_cb,
            )
            succeeded.append(res)
        except Exception as exc:
            issues.append({"ticker": str(raw_t), "reason": f"{type(exc).__name__}: {exc}"})

    overall = "success"
    if issues and succeeded:
        overall = "partial"
    elif issues and not succeeded:
        overall = "failed"

    return {
        "overall_status": overall,
        "requested_count": len(tickers),
        "succeeded": succeeded,
        "issues": issues,
    }
