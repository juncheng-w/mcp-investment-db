"""briefing_engine 主流程：横评矩阵 + Tier 3 强推理久期核查、言行对撞与双链决策简报。"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.core_store import (
    AppConfig,
    create_run_dir,
    finish_pipeline_run,
    get_db_connection,
    get_logger,
    init_workspace,
    load_archetypes,
    start_pipeline_run,
)
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text
from modules.qualitative_curator.llm_client import LlmClient, LlmResponse, summarize_llm_responses
from modules.qualitative_curator.locale import (
    ALLOWED_RISK_TRAITS,
    infer_deterministic_risk_traits,
    merge_archetype_and_trait_guidance,
    narrative_language_instruction,
    normalize_output_lang,
    resolve_output_lang,
)

from .confidence import (
    build_anchor_catalog,
    build_confidence_audit,
    build_theme_hub_catalog,
    evaluate_hard_exclusions,
    gather_ticker_dossier_inputs,
    load_layered_owner_notes,
)
from .links import (
    load_evidence_links,
    merge_and_save_evidence_links,
    query_links_for_ticker,
    save_evidence_links,
    validate_and_merge_links,
)
from .mandate import save_mandate_if_missing, validate_mandate

BRIEFING_PROMPT_VERSION = "2.0.0"
BRIEFING_MAP_REDUCE_THRESHOLD = 3
BRIEFING_MAP_BATCH_SIZE = 2
ProgressCallback = Callable[[str, str], None]
_DUP_PREFIX_RE = re.compile(
    r"^\s*(?:"
    r"【(?:一区|二区|三区|确定性财务事实|管理层口头口径|管理层口径|红队反证与证伪红线|下行风险与证伪红线)[^】]*】"
    r"|\[(?:Zone\s*[ABC]|Section\s*[123]|Deterministic Financial Facts|Management Commentary|Downside Risks|Red-Team)[^\]]*\]"
    r"|(?:Zone\s*[ABC]|Section\s*[123]|Deterministic Financial Facts|Management Commentary|Red-Team Counter-Evidence|Downside Risks & Falsification)"
    r")\s*[:：]?\s*",
    re.IGNORECASE,
)


def _clean_zone_prefix(text: Any) -> str:
    """Strip duplicated section/zone prefixes from model responses."""
    s = str(text or "").strip()
    return _DUP_PREFIX_RE.sub("", s)

HORIZON_RULES: dict[str, dict[str, str]] = {
    "short": {
        "label_en": "Short Horizon (3–12 months)",
        "focus_en": "Near-term inflection points, expectations gap, quarterly margin/inventory trends, guidance shifts, and short-term liquidity.",
        "mismatch_warning_en": "Flag [HORIZON MISMATCH] if the thesis relies primarily on 3–5 year TAM expansion or long-duration compounding.",
        "label_zh": "短周期（3–12 个月）",
        "focus": "边际变化、预期差、季度毛利/库存拐点、管理层指引口径转向与短期债务流动性。",
        "focus_zh": "边际变化、预期差、季度毛利/库存拐点、管理层指引口径转向与短期债务流动性。",
        "mismatch_warning": "若逻辑主要依赖 3–5 年后的远期空间或长周期复利，须明确标示【久期错配】。",
        "mismatch_warning_zh": "若逻辑主要依赖 3–5 年后的远期空间或长周期复利，须明确标示【久期错配】。",
    },
    "medium": {
        "label_en": "Medium Horizon (1–3 years)",
        "focus_en": "Supply-demand balance, CapEx-to-depreciation discipline, FCF inflection, through-cycle valuation percentiles, and backlog conversion.",
        "mismatch_warning_en": "Flag [HORIZON MISMATCH] if the thesis depends solely on single-quarter beats or requires 5+ years of compounding to justify current multiples.",
        "label_zh": "中周期（1–3 年）",
        "focus": "行业供需与资本开支周期（CapEx/折旧）、供给出清纪律、FCF 拐点、历史周期估值分位与 RPO 兑现度。",
        "focus_zh": "行业供需与资本开支周期（CapEx/折旧）、供给出清纪律、FCF 拐点、历史周期估值分位与 RPO 兑现度。",
        "mismatch_warning": "若仅依赖单季财报波动，或需 5 年以上超长复利才能消化当前估值，须明确标示【久期错配】。",
        "mismatch_warning_zh": "若仅依赖单季财报波动，或需 5 年以上超长复利才能消化当前估值，须明确标示【久期错配】。",
    },
    "long": {
        "label_en": "Long Horizon (3–5+ years)",
        "focus_en": "ROIC durability, ex-SBC free cash flow conversion, competitive moat longevity, and multi-year capital allocation discipline.",
        "mismatch_warning_en": "Flag [HORIZON MISMATCH] if current earnings reflect peak-cycle margins or elevated cyclical valuation percentiles.",
        "label_zh": "长周期（3–5 年+）",
        "focus": "ROIC 长期稳定性、扣 SBC 真实自由现金流转化、护城河耐久度与管理层资本配置历史纪律。",
        "focus_zh": "ROIC 长期稳定性、扣 SBC 真实自由现金流转化、护城河耐久度与管理层资本配置历史纪律。",
        "mismatch_warning": "若盈利高度依赖周期顶点短期景气（如高分位 P/B 周期股），须明确标示【久期与周期错配】。",
        "mismatch_warning_zh": "若盈利高度依赖周期顶点短期景气（如高分位 P/B 周期股），须明确标示【久期与周期错配】。",
    },
}


def _fmt_b(val: float | None) -> str:
    return "" if val is None else f"{val / 1e9:.2f}"


def _fmt_m(val: float | None) -> str:
    return "" if val is None else f"{val / 1e6:.1f}"


def _fmt_pct(val: float | None) -> str:
    return "" if val is None else f"{val * 100:.2f}%"


def _fmt_x(val: float | None) -> str:
    return "" if val is None else f"{val:.2f}"


def export_peer_matrix_csv(
    out_path: Path,
    ticker_packets: list[dict[str, Any]],
) -> None:
    """导出本次委托单的 Excel 友好横评矩阵（含硬排雷状态、信源覆盖度与核心硬指标）。"""
    headers = [
        "ticker",
        "company_name",
        "archetype",
        "fy_end_month",
        "ttm_basis",
        "market_cap_basis",
        "exclusion_status",
        "coverage_grade",
        "price_usd",
        "market_cap_usd_b",
        "ev_usd_b",
        "pe_ttm",
        "pb",
        "pb_pctile",
        "ev_sales",
        "ev_sales_pctile",
        "ev_ebitda",
        "ev_ebitda_pctile",
        "ttm_fcf_ex_sbc_usd_m",
        "ttm_fcf_yield_ex_sbc_pct",
        "net_buyback_yield_pct",
        "fy_roic_pct",
        "fy_gross_margin_pct",
        "fy_capex_to_dep",
        "latest_q_label",
        "latest_q_capex_usd_m",
        "latest_q_capex_to_dep",
        "latest_q_dio_days",
        "fy_net_debt_to_ebitda",
        "fy_interest_coverage",
        "latest_rpo_usd_m",
        "form4_auto_buys",
        "form4_auto_sells",
        "form4_10b5_1_sells",
        "history_years",
        "exclusion_flags",
    ]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(headers)
        for p in ticker_packets:
            b = p["bundle"]
            comp = b["company"]
            snap = b.get("valuation_snapshot") or {}
            ann = (b.get("annuals") or [{}])[0]
            pa = b.get("period_alignment") or {}
            rpo = b.get("latest_rpo") or {}
            conf = p["confidence"]
            ins = conf["insider_summary"]
            ex = p["exclusion"]
            w.writerow(
                [
                    b["ticker"],
                    comp.get("company_name") or "",
                    comp.get("archetype") or "",
                    pa.get("fy_end_month") or "",
                    pa.get("ttm_basis_label") or "",
                    pa.get("market_cap_basis") or "",
                    ex["status"],
                    conf["overall_coverage"],
                    _fmt_x(snap.get("price")),
                    _fmt_b(snap.get("market_cap")),
                    _fmt_b(snap.get("enterprise_value")),
                    _fmt_x(snap.get("pe_ttm")),
                    _fmt_x(snap.get("pb")),
                    _fmt_pct(snap.get("pb_hist_percentile")),
                    _fmt_x(snap.get("ev_sales")),
                    _fmt_pct(snap.get("ev_sales_hist_percentile")),
                    _fmt_x(snap.get("ev_ebitda")),
                    _fmt_pct(snap.get("ev_ebitda_hist_percentile")),
                    _fmt_m(pa.get("ttm_fcf_ex_sbc")),
                    _fmt_pct(snap.get("fcf_yield_ex_sbc")),
                    _fmt_pct(snap.get("net_buyback_yield")),
                    _fmt_pct(ann.get("roic")),
                    _fmt_pct(ann.get("gross_margin")),
                    _fmt_x(ann.get("capex_to_dep")),
                    pa.get("latest_q_label") or "",
                    _fmt_m(pa.get("latest_q_capex")),
                    _fmt_x(pa.get("latest_q_capex_to_dep")),
                    "" if pa.get("latest_q_dio") is None else f"{pa['latest_q_dio']:.1f}",
                    _fmt_x(ann.get("net_debt_to_ebitda")),
                    _fmt_x(ann.get("interest_coverage")),
                    _fmt_m(rpo.get("rpo_backlog")),
                    ins["autonomous_buys_count"],
                    ins["autonomous_sells_count"],
                    ins["planned_10b5_1_sells_count"],
                    "" if snap.get("history_years_used") is None else int(snap["history_years_used"]),
                    "; ".join(ex["flags"]),
                ]
            )


def _extract_risk_traits_from_note(note_md: str | None) -> list[str]:
    if not note_md:
        return []
    m = re.search(r"(?m)^-\s*\*\*辅助风控标签（Risk Traits）\*\*：(.+)$", note_md)
    if not m:
        return []
    found: set[str] = set()
    for tok in re.findall(r"[A-Za-z0-9_]+", m.group(1)):
        low = tok.lower()
        if low in ALLOWED_RISK_TRAITS:
            found.add(low)
    return sorted(found)


def _build_compact_company_entry(
    p: dict[str, Any],
    archetypes: dict[str, Any],
) -> dict[str, Any]:
    b = p["bundle"]
    arch_name = b["company"].get("archetype")
    kb = b.get("knowledge") or {}
    combined_traits = sorted(
        set(infer_deterministic_risk_traits(b))
        | set(_extract_risk_traits_from_note(b.get("owner_note")))
    )
    raw_playbook = dict(archetypes.get(arch_name, {})) if arch_name else {}
    if arch_name:
        guidance = merge_archetype_and_trait_guidance(arch_name, raw_playbook, combined_traits)
        raw_playbook["label"] = guidance["label"]
        raw_playbook["qualitative_focus"] = guidance["qualitative_focus"]
        raw_playbook["red_team_themes"] = guidance["red_team_themes"]
        raw_playbook["active_risk_traits"] = guidance["active_risk_traits"]
        raw_playbook.pop("label_zh", None)
    return {
        "ticker": b["ticker"],
        "company_name": b["company"].get("company_name"),
        "archetype": arch_name,
        "risk_traits": combined_traits,
        "archetype_playbook": raw_playbook,
        "exclusion_check": p["exclusion"],
        "confidence_audit": p["confidence"],
        "period_alignment_grade_a": b.get("period_alignment"),
        "valuation_snapshot_grade_a": b.get("valuation_snapshot"),
        "recent_annuals_grade_a": [
            {
                k: r.get(k)
                for k in (
                    "fiscal_year",
                    "period_end_date",
                    "revenue",
                    "gross_margin",
                    "operating_margin",
                    "roic",
                    "ocf",
                    "capex",
                    "sbc",
                    "fcf_standard",
                    "fcf_ex_sbc",
                    "capex_to_dep",
                    "ocf_to_capex",
                    "net_debt_to_ebitda",
                    "interest_coverage",
                    "dio",
                    "rpo_backlog",
                )
            }
            for r in (b.get("annuals") or [])[:4]
        ],
        "latest_rpo_grade_a": b.get("latest_rpo"),
        "curated_knowledge_grade_bc": {
            "profile": kb.get("profile"),
            "cycle_timeline": kb.get("cycle_timeline"),
            "promise_tracker": kb.get("promise_tracker"),
            "red_team": kb.get("red_team"),
        }
        if kb
        else None,
        "owner_notes_readonly": b.get("owner_note"),
    }


def _format_owner_top_lines(layered_owner_context: dict[str, Any] | None) -> list[str]:
    owner_top_lines: list[str] = []
    if layered_owner_context:
        macro_md = layered_owner_context.get("market_macro")
        theme_notes = layered_owner_context.get("relevant_theme_notes") or {}
        if macro_md or theme_notes:
            owner_top_lines.append(
                "\n=== Read-Only Macro & Sector Theme Notes (Layered Inheritance) ==="
            )
            if macro_md:
                owner_top_lines.append("[Market Macro (_macro/MARKET.md)]\n" + macro_md)
            if theme_notes:
                for tid, tmd in theme_notes.items():
                    owner_top_lines.append(f"[Sector / Theme Note ({tid})]\n{tmd}")
    return owner_top_lines


def _build_reasoner_prompts(
    mandate: dict[str, Any],
    ticker_packets: list[dict[str, Any]],
    anchor_catalog: dict[str, dict[str, str]],
    archetypes: dict[str, Any],
    layered_owner_context: dict[str, Any] | None = None,
    *,
    output_lang: str = "en",
) -> tuple[str, str]:
    h_rule = HORIZON_RULES[mandate["holding_horizon"]]
    sample_ticker = mandate["tickers"][0] if mandate.get("tickers") else "TICKER"
    lang_directive = narrative_language_instruction(output_lang)

    system_prompt = (
        "You are an institutional equity research synthesis and risk analyst.\n"
        "Given a user-defined research mandate (domain, holding horizon, and core thesis), synthesize "
        "deterministic financial metrics, citation-verified qualitative dossiers, and read-only research "
        "notes into a structured, evidence-grounded reference briefing.\n\n"
        "Constraints:\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets. Present only "
        "verified facts, horizon alignment, management-vs-financials reconciliations, mitigating factors, "
        "and falsification criteria.\n"
        "2. Strictly distinguish `TTM`, `FY` (latest fiscal year), and `Latest Q` (latest interim "
        "quarter) accounting bases. Attach an explicit period label to every figure cited. Prefer "
        "`latest_q_dio` for inventory turnover days and note sequential acceleration or deceleration "
        "when newer interim quarters exist.\n"
        "3. Avoid unsubstantiated attribution of management intent. When observing negative net buybacks, "
        "rising DIO, or higher leverage, first verify whether the source filings disclose statutory or "
        "regulatory restrictions, debt covenants, or intentional working-capital builds. If undisclosed, "
        "explicitly mark as `[Reason unverified: requires transcript or footnote review]`.\n"
        "4. Present balanced evidence: include structural downside risks (e.g., geographic, customer, or "
        "supply-chain concentration) alongside documented mitigating buffers (e.g., long-term customer "
        "prepayments, committed financing, or remaining buyback authorizations).\n"
        "5. Evidence Graph (`evidence_links`): output 8–12 high-value links:\n"
        "   - Intra-company: link the company's own narrative, metric, and insider-activity Anchor IDs.\n"
        "   - Cross-company: route exclusively through `Theme:<ThemeSlug>` hub nodes (e.g., "
        "`<TICKER>:metric:<name> --supports--> Theme:<ThemeSlug>`). Do not create direct company-to-company links.\n"
        "   - Every `source_id` and `target_id` must match an exact entry in the Allowed Anchor ID Catalog.\n"
        "6. Write plain body prose directly inside `zone_a_hard_facts`, `zone_b_management_narrative`, "
        "and `zone_c_red_team_and_kill_switch` without leading section headers.\n"
        "7. " + lang_directive + "\n"
        "8. Output strictly one valid JSON object, escaping literal double quotes inside strings as `\\\"`."
    )

    output_template = {
        "executive_summary": "3-5 sentences summarizing cycle positioning, key divergences, and core monitoring items across the mandate (no investment advice)",
        "horizon_consistency_check": [
            {
                "ticker": sample_ticker,
                "alignment": "MATCHED | PARTIAL | MISMATCH",
                "assessment": "Explain how current cycle position and valuation align or mismatch with the stated holding horizon",
            }
        ],
        "words_vs_numbers_audit": [
            {
                "ticker": sample_ticker,
                "verdict": "CONFIRMED | MIXED | CONFLICT",
                "management_claim_grade_bc": "Concise summary of management commentary",
                "hard_fact_grade_a": "Corresponding deterministic Metrics DB / Form 4 facts",
                "audit_note": "Objective reconciliation conclusion",
            }
        ],
        "cross_company_synthesis": [
            "Cross-company value-chain or business-model comparison insight 1",
            "Cross-company valuation margin-of-safety and risk/return trade-off insight 2",
        ],
        "evidence_links": [
            {
                "source_id": "Exact Anchor ID from Allowed Anchor ID Catalog",
                "relation": "supports | contradicts | depends_on | falsifies",
                "target_id": "Exact Anchor ID from Allowed Anchor ID Catalog",
                "rationale": "One concise sentence explaining the evidentiary relationship",
            }
        ],
        "focus_question_answers": [
            {
                "question": "Verbatim focus question from the mandate",
                "answer": "Direct, evidence-grounded answer citing exact periods, metrics, and risk boundaries",
            }
        ],
        "per_ticker_briefs": [
            {
                "ticker": sample_ticker,
                "zone_a_hard_facts": "Deterministic metrics, through-cycle percentiles, and open-market insider flow",
                "zone_b_management_narrative": "Sequential timeline deltas and management commitment follow-through",
                "zone_c_red_team_and_kill_switch": "Two primary downside pathways over the holding horizon and measurable falsification thresholds",
            }
        ],
    }

    # 压缩每家标的上下文，确保高密度无冗余
    compact_companies = [_build_compact_company_entry(p, archetypes) for p in ticker_packets]

    anchor_lines = [
        f"- `{aid}` [Grade {meta['grade']}] ({meta['ticker']}): {meta['label']}"
        for aid, meta in sorted(anchor_catalog.items())
    ]

    owner_top_lines = _format_owner_top_lines(layered_owner_context)

    user_prompt = "\n".join(
        [
            "=== Research Mandate ===",
            json.dumps(mandate, ensure_ascii=False, indent=2),
            f"\n=== Holding Horizon Rules ({h_rule['label_en']}) ===",
            f"- Analytical focus: {h_rule['focus_en']}",
            f"- Horizon mismatch rule: {h_rule['mismatch_warning_en']}",
            *owner_top_lines,
            "\n=== Company Dossier Inputs ===",
            json.dumps(compact_companies, ensure_ascii=False, indent=2),
            "\n=== Allowed Anchor ID Catalog (`evidence_links` must use exact IDs below) ===",
            "\n".join(anchor_lines),
            "\n=== Strict JSON Output Template ===",
            json.dumps(output_template, ensure_ascii=False, indent=2),
        ]
    )
    return system_prompt, user_prompt


def _briefing_checkpoint_path(
    config: AppConfig,
    mandate: dict[str, Any],
    ticker_packets: list[dict[str, Any]],
    *,
    output_lang: str = "en",
) -> Path:
    """生成带数据版本指纹的 Map-Reduce 断点文件路径（底层数据或语言版本更新时自动失效）。"""
    fp_payload = {
        "prompt_version": BRIEFING_PROMPT_VERSION,
        "output_lang": normalize_output_lang(output_lang),
        "mandate_id": mandate["mandate_id"],
        "tickers": sorted(mandate["tickers"]),
        "holding_horizon": mandate["holding_horizon"],
        "cycle_thesis": mandate["cycle_thesis"],
        "focus_questions": mandate.get("focus_questions") or [],
        "versions": [
            {
                "t": p["ticker"],
                "c_upd": (p["bundle"].get("company") or {}).get("updated_at"),
                "v_upd": (p["bundle"].get("valuation_snapshot") or {}).get("updated_at"),
                "kb_upd": (p["bundle"].get("knowledge") or {}).get("updated_at"),
            }
            for p in ticker_packets
        ],
    }
    digest = hashlib.sha256(
        json.dumps(fp_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:12]
    safe_mid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(mandate["mandate_id"])).strip("_") or "mandate"
    return config.data_dir / "_mcp_state" / "briefing_checkpoints" / f"{safe_mid}_{digest}.json"


def _load_briefing_checkpoint(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"tickers": {}}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("tickers"), dict):
            valid_tickers = {
                str(t).upper(): v
                for t, v in raw["tickers"].items()
                if isinstance(v, dict) and isinstance(v.get("per_ticker_brief"), dict)
            }
            return {**raw, "tickers": valid_tickers}
    except (OSError, json.JSONDecodeError) as exc:
        get_logger("briefing_engine").warning("损坏或不可读的简报断点文件已忽略 (%s): %s", path, exc)
    return {"tickers": {}}


def _build_map_batch_prompts(
    mandate: dict[str, Any],
    batch_packets: list[dict[str, Any]],
    batch_anchors: dict[str, dict[str, str]],
    archetypes: dict[str, Any],
    layered_owner_context: dict[str, Any] | None = None,
    *,
    output_lang: str = "en",
) -> tuple[str, str]:
    """Map-Reduce Stage A：由 Auditor 对小批次（1-2家）标的做单公司深度初审与局部双链提取。"""
    h_rule = HORIZON_RULES[mandate["holding_horizon"]]
    batch_tickers = [p["ticker"] for p in batch_packets]
    sample_ticker = batch_tickers[0] if batch_tickers else "TICKER"
    lang_directive = narrative_language_instruction(output_lang)

    system_prompt = (
        "You are a single-company equity research analyst executing Map Stage synthesis.\n"
        "For every company in this batch, produce a horizon-consistency assessment, a management-vs-financials "
        "reconciliation, three-section dossier summaries, and local evidence links.\n\n"
        "Constraints:\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets.\n"
        "2. Strictly distinguish `TTM`, `FY`, and `Latest Q` bases on every cited metric; prefer `latest_q_dio`.\n"
        "3. Avoid unsubstantiated attribution of management intent: when observing negative net buybacks, "
        "rising DIO, or higher debt, check for disclosed legal/regulatory restrictions, covenants, or working-capital "
        "factors first; if undisclosed, mark as `[Reason unverified]`.\n"
        "4. Present both structural downside risks and documented mitigating buffers objectively.\n"
        "5. Output 2–4 `evidence_links` per company (intra-company or connected via `Theme:<ThemeSlug>` hubs; "
        "never link two companies directly). Every ID must match the Allowed Anchor ID Catalog verbatim.\n"
        "6. Write plain body prose inside `zone_a_hard_facts`, `zone_b_management_narrative`, and "
        "`zone_c_red_team_and_kill_switch` without leading section prefixes.\n"
        "7. " + lang_directive + "\n"
        "8. Output strictly one valid JSON object."
    )
    template = {
        "horizon_consistency_check": [
            {
                "ticker": sample_ticker,
                "alignment": "MATCHED | PARTIAL | MISMATCH",
                "assessment": "Explain horizon alignment or mismatch based on cycle position and valuation",
            }
        ],
        "words_vs_numbers_audit": [
            {
                "ticker": sample_ticker,
                "verdict": "CONFIRMED | MIXED | CONFLICT",
                "management_claim_grade_bc": "Summary of management narrative",
                "hard_fact_grade_a": "Corresponding Metrics DB / Form 4 facts",
                "audit_note": "Objective reconciliation conclusion",
            }
        ],
        "per_ticker_briefs": [
            {
                "ticker": sample_ticker,
                "zone_a_hard_facts": "Core financial metrics, through-cycle percentiles, and insider activity",
                "zone_b_management_narrative": "Sequential timeline deltas and commitment follow-through",
                "zone_c_red_team_and_kill_switch": "Two primary downside pathways and measurable falsification thresholds",
            }
        ],
        "evidence_links": [
            {
                "source_id": "Exact Anchor ID from Allowed Anchor ID Catalog",
                "relation": "supports | contradicts | depends_on | falsifies",
                "target_id": "Exact Anchor ID from Allowed Anchor ID Catalog",
                "rationale": "One concise sentence explaining the link",
            }
        ],
    }
    compact_batch = [_build_compact_company_entry(p, archetypes) for p in batch_packets]
    anchor_lines = [
        f"- `{aid}` [Grade {meta['grade']}] ({meta['ticker']}): {meta['label']}"
        for aid, meta in sorted(batch_anchors.items())
    ]
    owner_top_lines = _format_owner_top_lines(layered_owner_context)
    user_prompt = "\n".join(
        [
            f"=== Current Batch Tickers (all required): {', '.join(batch_tickers)} ===",
            f"- Mandate ID: {mandate['mandate_id']} | Domain: {mandate['domain']}",
            f"- Holding Horizon: {h_rule['label_en']} (Focus: {h_rule['focus_en']}; Mismatch rule: {h_rule['mismatch_warning_en']})",
            f"- Core Cycle Thesis: {mandate['cycle_thesis']}",
            *owner_top_lines,
            "\n=== Batch Company Dossier Inputs ===",
            json.dumps(compact_batch, ensure_ascii=False, indent=2),
            "\n=== Allowed Anchor ID Catalog (exact IDs only) ===",
            "\n".join(anchor_lines),
            "\n=== Strict JSON Output Template ===",
            json.dumps(template, ensure_ascii=False, indent=2),
        ]
    )
    return system_prompt, user_prompt


def _build_reduce_prompts(
    mandate: dict[str, Any],
    ticker_packets: list[dict[str, Any]],
    stage_a_by_ticker: dict[str, dict[str, Any]],
    stage_a_links: list[dict[str, Any]],
    anchor_catalog: dict[str, dict[str, str]],
    layered_owner_context: dict[str, Any] | None = None,
    *,
    output_lang: str = "en",
) -> tuple[str, str]:
    """Map-Reduce Stage B：由 Tier 3 Reasoner 基于 Stage A 精炼底稿执行跨公司全局总装推演。"""
    h_rule = HORIZON_RULES[mandate["holding_horizon"]]
    lang_directive = narrative_language_instruction(output_lang)

    system_prompt = (
        "You are an institutional equity research synthesis lead executing Reduce Stage assembly.\n"
        "Single-company assessments have been completed in Stage A. Focus exclusively on high-leverage "
        "cross-company synthesis: distill sector-wide positioning, compare relative valuation margins of "
        "safety, answer the mandate focus questions directly, and add cross-company `Theme:` hub links.\n\n"
        "Constraints:\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets.\n"
        "2. Strictly distinguish `TTM`, `FY`, and `Latest Q` bases; rely strictly on the peer snapshot numbers.\n"
        "3. In `evidence_links`, add only 4–8 high-signal cross-company links routed through `Theme:<ThemeSlug>` "
        "hub nodes (avoid duplicating Stage A links and never link two companies directly). Every ID must match "
        "the Allowed Anchor ID Catalog verbatim.\n"
        "4. " + lang_directive + "\n"
        "5. Output strictly one valid JSON object."
    )
    template = {
        "executive_summary": "4-6 sentences summarizing sector cycle position, relative trade-offs, key divergences, and monitoring points (no investment advice)",
        "cross_company_synthesis": [
            "Cross-company value-chain or business-model comparison insight 1",
            "Cross-company valuation margin-of-safety and risk/return trade-off insight 2",
            "Shared sector risks and primary leading falsification indicators 3",
        ],
        "focus_question_answers": [
            {
                "question": "Verbatim focus question from the mandate",
                "answer": "Direct cross-company answer grounded in the peer metrics and Stage A findings",
            }
        ],
        "evidence_links": [
            {
                "source_id": "Exact Anchor ID from Allowed Anchor ID Catalog",
                "relation": "supports | contradicts | depends_on | falsifies",
                "target_id": "Exact Anchor ID from Allowed Anchor ID Catalog",
                "rationale": "One concise sentence explaining the cross-company link",
            }
        ],
    }

    # 紧凑 Grade A 横评快照，供 Reasoner 直接横向比对
    peer_compact = []
    for p in ticker_packets:
        b = p["bundle"]
        snap = b.get("valuation_snapshot") or {}
        ann = (b.get("annuals") or [{}])[0]
        pa = b.get("period_alignment") or {}
        raw_stage_a = stage_a_by_ticker.get(b["ticker"])
        # evidence_links 已在下方单独段集中汇总，此处剔除以避免 Reduce 上下文重复膨胀
        compact_stage_a = (
            {k: v for k, v in raw_stage_a.items() if k != "evidence_links"}
            if isinstance(raw_stage_a, dict)
            else raw_stage_a
        )
        peer_compact.append(
            {
                "ticker": b["ticker"],
                "archetype": b["company"].get("archetype"),
                "coverage": p["confidence"].get("overall_coverage"),
                "exclusion_status": p["exclusion"].get("status"),
                "price": snap.get("price"),
                "market_cap": snap.get("market_cap"),
                "pe_ttm": snap.get("pe_ttm"),
                "pb": snap.get("pb"),
                "pb_pctile": snap.get("pb_hist_percentile"),
                "ev_sales": snap.get("ev_sales"),
                "ev_ebitda": snap.get("ev_ebitda"),
                "fcf_yield_ex_sbc_ttm": snap.get("fcf_yield_ex_sbc"),
                "net_buyback_yield": snap.get("net_buyback_yield"),
                "fy_roic": ann.get("roic"),
                "fy_gross_margin": ann.get("gross_margin"),
                "fy_net_debt_to_ebitda": ann.get("net_debt_to_ebitda"),
                "latest_q_dio": pa.get("latest_q_dio"),
                "latest_q_capex_to_dep": pa.get("latest_q_capex_to_dep"),
                "stage_a_audit": compact_stage_a,
            }
        )

    anchor_lines = [
        f"- `{aid}` [Grade {meta['grade']}] ({meta['ticker']}): {meta['label']}"
        for aid, meta in sorted(anchor_catalog.items())
    ]
    owner_top_lines = _format_owner_top_lines(layered_owner_context)

    user_prompt = "\n".join(
        [
            "=== Research Mandate ===",
            json.dumps(mandate, ensure_ascii=False, indent=2),
            f"\n=== Holding Horizon Rules ({h_rule['label_en']}) ===",
            f"- Analytical focus: {h_rule['focus_en']}",
            f"- Horizon mismatch rule: {h_rule['mismatch_warning_en']}",
            *owner_top_lines,
            "\n=== Peer Quantitative Snapshot + Stage A Single-Company Findings ===",
            json.dumps(peer_compact, ensure_ascii=False, indent=2),
            "\n=== Stage A Links Already Extracted (do not duplicate) ===",
            json.dumps(stage_a_links, ensure_ascii=False, indent=2),
            "\n=== Allowed Anchor ID Catalog (exact IDs only) ===",
            "\n".join(anchor_lines),
            "\n=== Strict JSON Output Template ===",
            json.dumps(template, ensure_ascii=False, indent=2),
        ]
    )
    return system_prompt, user_prompt


def _validate_reasoner_payload(payload: Any, tickers: list[str]) -> list[str]:
    errs: list[str] = []
    if not isinstance(payload, dict):
        return ["顶层返回必须为 JSON 对象"]
    req = (
        "executive_summary",
        "horizon_consistency_check",
        "words_vs_numbers_audit",
        "cross_company_synthesis",
        "evidence_links",
        "per_ticker_briefs",
    )
    for k in req:
        if k not in payload or not payload[k]:
            errs.append(f"缺少必填非空字段: {k}")

    if payload.get("executive_summary") is not None and not (
        isinstance(payload["executive_summary"], str) and payload["executive_summary"].strip()
    ):
        errs.append("executive_summary 必须为非空字符串")
    for list_k in ("horizon_consistency_check", "words_vs_numbers_audit", "cross_company_synthesis", "evidence_links"):
        if list_k in payload and payload[list_k] is not None and not isinstance(payload[list_k], list):
            errs.append(f"{list_k} 必须为列表")

    raw_briefs = payload.get("per_ticker_briefs")
    if raw_briefs is not None and not isinstance(raw_briefs, list):
        errs.append("per_ticker_briefs 必须为列表")
        raw_briefs = []

    brief_tickers: set[str] = set()
    for idx, b in enumerate(raw_briefs or []):
        if not isinstance(b, dict):
            errs.append(f"per_ticker_briefs[{idx}] 必须为对象")
            continue
        bt = str(b.get("ticker") or "").strip().upper()
        if not bt:
            errs.append(f"per_ticker_briefs[{idx}] 缺少 ticker")
            continue
        brief_tickers.add(bt)
        for z in ("zone_a_hard_facts", "zone_b_management_narrative", "zone_c_red_team_and_kill_switch"):
            zv = b.get(z)
            if not isinstance(zv, str) or not zv.strip():
                errs.append(f"per_ticker_briefs[{bt}] 缺少非空文本字段 {z}")

    missing_t = [t for t in tickers if t not in brief_tickers]
    if missing_t:
        errs.append(f"per_ticker_briefs 遗漏了标的: {', '.join(missing_t)}")
    return errs


def render_briefing_markdown(
    *,
    mandate: dict[str, Any],
    ticker_packets: list[dict[str, Any]],
    reasoner_out: dict[str, Any],
    accepted_links: list[dict[str, Any]],
    links_doc: dict[str, Any],
    reasoner_model_tag: str,
    generated_at: str,
    output_lang: str = "en",
) -> str:
    """Render structured reference briefing in Markdown (supports en/zh)."""
    lang = normalize_output_lang(output_lang)
    h_rule = HORIZON_RULES[mandate["holding_horizon"]]

    all_catalysts: list[dict[str, Any]] = []
    for p in ticker_packets:
        all_catalysts.extend(p["confidence"].get("upcoming_catalysts") or [])
    all_catalysts.sort(key=lambda e: e["days_until"])

    def _val_pct(v: float | None, pct: float | None) -> str:
        if v is None:
            return "-"
        return f"{v:.2f}x ({pct*100:.0f}%)" if pct is not None else f"{v:.2f}x"

    if lang == "zh":
        lines = [
            f"# 投研决策参考简报：{mandate['domain']}",
            "",
            "> **免责与定位声明**：本简报由本地私有投研数据库生成，仅用于信息压缩、置信度体检与风险核查，**不含任何买卖推荐、仓位建议或目标价**，最终投资决策由使用者独立做出。",
            "",
            f"- **委托单编号**：`{mandate['mandate_id']}` | **生成时间**：`{generated_at}` | **推演模型**：`{reasoner_model_tag}`",
            f"- **覆盖标的**：{', '.join(f'`{t}`' for t in mandate['tickers'])}",
            f"- **预期持有周期**：**{h_rule['label_zh']}**（焦点：{h_rule['focus_zh']}）",
            f"- **核心周期假设**：{mandate['cycle_thesis']}",
            "",
            "---",
            "",
            "## 1. 核心摘要（Executive Summary）",
            reasoner_out["executive_summary"],
            "",
            "---",
            "",
            "## 1.5 近 30 天财报与事件窗口预警（Upcoming 30-Day Catalyst Window）",
        ]
        if not all_catalysts:
            lines.append("- 基于 SEC 历史同季报节奏推算，未来 30 天内暂无预期财报窗口（仍建议留意 8-K 突发公告与回购解禁日）。")
        else:
            for ev in all_catalysts:
                if ev["urgency"] == "AWAITING_FILING":
                    tag = "⏳ 待交表"
                elif ev["urgency"] == "IMMINENT":
                    tag = "🚨 极近窗口"
                else:
                    tag = "📅 近期关注"
                day_desc = (
                    f"{ev['days_until']} 天后"
                    if ev["days_until"] > 0
                    else ("今日/已临近" if ev["days_until"] == 0 else f"预计已进入窗口（偏差 {abs(ev['days_until'])} 天）")
                )
                lines.append(
                    f"- **{tag} `{ev['ticker']}`**：{ev['event_type']} — 预计 `{ev['estimated_date']}`（**{day_desc}**；{ev['basis']}）"
                )

        lines.extend(
            [
                "",
                "---",
                "",
                "## 2. 信源置信度体检与硬性排除看板（确定性审计）",
                "",
                "| 标的 | 原型 | 排除项检查 | 数据覆盖度 | 估值分位年限 | 8-K附件 / 电话会 | 门禁引文 | Form 4 自主买/卖 (10b5-1卖) | 透明数据缺口 |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
            ]
        )
        for p in ticker_packets:
            b = p["bundle"]
            c = p["confidence"]
            ins = c["insider_summary"]
            ex = p["exclusion"]
            hist_s = f"{int(c['history_years_used'])}年" if c["history_years_used"] is not None else "缺"
            ex_tr_s = f"{c.get('ex99_1_count', 0)}份 / {'有' if c['has_manual_transcripts'] else '无'}"
            f4_s = f"{ins['autonomous_buys_count']}买 / {ins['autonomous_sells_count']}卖 ({ins['planned_10b5_1_sells_count']}计划)"
            gap_s = "；".join(c["gaps"]) if c["gaps"] else "完整"
            lines.append(
                f"| **{b['ticker']}** | `{b['company'].get('archetype')}` | `{ex['status']}` | `{c['overall_coverage']}` | "
                f"{hist_s} | {ex_tr_s} | {c['verified_citations_count']}条 | {f4_s} | {gap_s} |"
            )

        lines.extend(
            [
                "",
                "## 3. 行业横向硬指标矩阵（严格区分 TTM / 最新财年 FY / 最新单季 Q）",
                "",
                "> **口径对齐提示**：各公司财年截止月份不同（见下表 `财年末` 列）。估值倍数与扣 SBC FCF Yield 严格对应 `TTM` 口径；库存天数 `DIO` 与单季资本开支严格展示**最新单季（Latest Q）**。",
                "",
                "| 标的 | 原型 | 财年末 | 市值($B) | PE(TTM) | P/B(分位) | EV/Sales(分位) | EV/EBITDA(分位) | TTM扣SBC FCF($M) | TTM FCF Yield | FY ROIC | 最新单季 CapEx($M) / CapEx折旧 | 最新单季 DIO | FY NetDebt/EBITDA | 最新RPO($M) |",
                "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
            ]
        )
        for p in ticker_packets:
            b = p["bundle"]
            s = b.get("valuation_snapshot") or {}
            a = (b.get("annuals") or [{}])[0]
            pa = b.get("period_alignment") or {}
            rpo = b.get("latest_rpo") or {}
            q_cap_s = (
                f"{_fmt_m(pa.get('latest_q_capex'))} ({_fmt_x(pa.get('latest_q_capex_to_dep'))}x)"
                if pa.get("latest_q_capex") is not None
                else "-"
            )
            q_dio_s = f"{pa['latest_q_dio']:.1f}天" if pa.get("latest_q_dio") is not None else "-"
            mcap_note = (
                " *"
                if pa.get("uses_10k_share_fallback")
                or "多类别" in str(pa.get("market_cap_basis") or "")
                or "10-K" in str(pa.get("market_cap_basis") or "")
                else ""
            )
            lines.append(
                f"| **{b['ticker']}** | `{b['company'].get('archetype')}` | {pa.get('fy_end_month') or '-'} | "
                f"{(_fmt_b(s.get('market_cap')) or '-') + mcap_note} | "
                f"{_fmt_x(s.get('pe_ttm')) or '-'} | {_val_pct(s.get('pb'), s.get('pb_hist_percentile'))} | "
                f"{_val_pct(s.get('ev_sales'), s.get('ev_sales_hist_percentile'))} | "
                f"{_val_pct(s.get('ev_ebitda'), s.get('ev_ebitda_hist_percentile'))} | "
                f"{_fmt_m(pa.get('ttm_fcf_ex_sbc')) or '-'} | "
                f"{_fmt_pct(s.get('fcf_yield_ex_sbc')) or '-'} | {_fmt_pct(a.get('roic')) or '-'} | "
                f"{q_cap_s} | {q_dio_s} | {_fmt_x(a.get('net_debt_to_ebitda')) or '-'} | "
                f"{_fmt_m(rpo.get('rpo_backlog')) or '-'} |"
            )

        lines.append(
            "\n> *注：带 `*` 的市值按 10-K 全稀释等效普通股股本（含多类别股转股稀释）计算；TTM 指标已纳入各自最新披露的季报数据。*"
        )
        lines.extend(["", "---", "", "## 4. 久期一致性核查（Horizon Consistency Check）"])
        for item in reasoner_out.get("horizon_consistency_check") or []:
            align = str(item.get("alignment") or "").upper()
            badge = "⚠️ 久期错配" if align == "MISMATCH" else ("⚡ 部分匹配" if align == "PARTIAL" else "✅ 匹配")
            lines.append(f"- **`{item.get('ticker')}` [{badge} · {align}]**：{item.get('assessment')}")

        lines.extend(["", "---", "", "## 5. 管理层口径与财务事实核对（Management Commentary vs. Financials）"])
        for item in reasoner_out.get("words_vs_numbers_audit") or []:
            verdict = str(item.get("verdict") or "").upper()
            badge = "⚠️ 冲突背离" if verdict == "CONFLICT" else ("⚡ 存在分歧" if verdict == "MIXED" else "✅ 一致印证")
            lines.extend(
                [
                    f"### `{item.get('ticker')}` — {badge} (`{verdict}`)",
                    f"- **[管理层表述]**：{item.get('management_claim_grade_bc')}",
                    f"- **[确定性财务事实]**：{item.get('hard_fact_grade_a')}",
                    f"- **核对结论**：{item.get('audit_note')}",
                    "",
                ]
            )

        lines.extend(["---", "", "## 6. 跨公司洞察与双链证据网（Bi-directional Evidence Links）"])
        for syn in reasoner_out.get("cross_company_synthesis") or []:
            lines.append(f"- {syn}")
        lines.append("")
        lines.append(f"### 本次核验入库的双向证据链（共 `{len(accepted_links)}` 条，100% 通过 Anchor ID 校验）")
        for l in accepted_links:
            prefix = "⚠️ " if l["relation"] in ("contradicts", "falsifies") else ""
            lines.append(
                f"- {prefix}`[{l['source_grade']}] {l['source_id']}` —**{l['relation']}**→ "
                f"`[{l['target_grade']}] {l['target_id']}`：{l['rationale']}"
            )

        if reasoner_out.get("focus_question_answers"):
            lines.extend(["", "---", "", "## 7. 重点问题解答（Focus Questions）"])
            for idx, qa in enumerate(reasoner_out["focus_question_answers"], start=1):
                lines.extend([f"### Q{idx}: {qa.get('question')}", f"{qa.get('answer')}", ""])

        lines.extend(["---", "", "## 8. 单公司三分区档案与反向链接（Company Dossiers）"])
        for br in reasoner_out.get("per_ticker_briefs") or []:
            t = str(br.get("ticker") or "").upper()
            q_links = query_links_for_ticker(links_doc, t)
            lines.extend(
                [
                    f"### [[04_owner_notes/{t}|{t}]]（[[03_curated_kb/{t}/knowledge_readable|定性档案]] · [[03_curated_kb/{t}/backlinks|证据双链]]）",
                    f"- **【确定性财务事实】**：{_clean_zone_prefix(br.get('zone_a_hard_facts'))}",
                    f"- **【管理层口径与进展】**：{_clean_zone_prefix(br.get('zone_b_management_narrative'))}",
                    f"- **【下行风险与证伪红线】**：{_clean_zone_prefix(br.get('zone_c_red_team_and_kill_switch'))}",
                    f"- **双链关联统计**：正向 `{len(q_links['outgoing'])}` 条 / 反向溯源 `{len(q_links['incoming'])}` 条 / 跨公司 `{len(q_links['cross_company'])}` 条（详见 [[03_curated_kb/evidence_links_readable|全局双链索引]]）",
                    "",
                ]
            )
        return "\n".join(lines)

    # --- Default English Institutional Briefing ---
    lines = [
        f"# Equity Research Reference Briefing: {mandate['domain']}",
        "",
        "> **Disclaimer**: Generated by a local research database for information compression, source auditing, and risk analysis. This report does **not** provide investment advice, buy/sell recommendations, position sizing, or price targets.",
        "",
        f"- **Mandate ID**: `{mandate['mandate_id']}` | **Generated At**: `{generated_at}` | **Model**: `{reasoner_model_tag}`",
        f"- **Covered Tickers**: {', '.join(f'`{t}`' for t in mandate['tickers'])}",
        f"- **Holding Horizon**: **{h_rule['label_en']}** (Focus: {h_rule['focus_en']})",
        f"- **Core Cycle Thesis**: {mandate['cycle_thesis']}",
        "",
        "---",
        "",
        "## 1. Executive Summary",
        reasoner_out["executive_summary"],
        "",
        "---",
        "",
        "## 1.5 Upcoming 30-Day Catalyst Window",
    ]
    if not all_catalysts:
        lines.append("- No upcoming earnings window projected in the next 30 days based on historical SEC cadence (continue monitoring 8-K/6-K filings).")
    else:
        for ev in all_catalysts:
            if ev["urgency"] == "AWAITING_FILING":
                tag = "AWAITING_FILING"
            elif ev["urgency"] == "IMMINENT":
                tag = "IMMINENT"
            else:
                tag = "UPCOMING"
            day_desc = (
                f"in {ev['days_until']}d"
                if ev["days_until"] > 0
                else ("today/imminent" if ev["days_until"] == 0 else f"within window ({abs(ev['days_until'])}d)")
            )
            lines.append(
                f"- **[{tag}] `{ev['ticker']}`**: {ev['event_type']} — est. `{ev['estimated_date']}` (**{day_desc}**; {ev['basis']})"
            )

    lines.extend(
        [
            "",
            "---",
            "",
            "## 2. Source Coverage & Hard Exclusion Audit",
            "",
            "| Ticker | Archetype | Exclusion | Coverage | Valuation History | 8-K Ex99.1 / Transcripts | Verified Citations | Form 4 Buys/Sells (10b5-1) | Data Gaps |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |",
        ]
    )

    for p in ticker_packets:
        b = p["bundle"]
        c = p["confidence"]
        ins = c["insider_summary"]
        ex = p["exclusion"]
        hist_s = f"{int(c['history_years_used'])}y" if c["history_years_used"] is not None else "Missing"
        ex_tr_s = f"{c.get('ex99_1_count', 0)} / {'Yes' if c['has_manual_transcripts'] else 'No'}"
        f4_s = f"{ins['autonomous_buys_count']}B / {ins['autonomous_sells_count']}S ({ins['planned_10b5_1_sells_count']} plan)"
        gap_s = "; ".join(c["gaps"]) if c["gaps"] else "Complete"
        lines.append(
            f"| **{b['ticker']}** | `{b['company'].get('archetype')}` | `{ex['status']}` | `{c['overall_coverage']}` | "
            f"{hist_s} | {ex_tr_s} | {c['verified_citations_count']} | {f4_s} | {gap_s} |"
        )

    lines.extend(
        [
            "",
            "## 3. Quantitative Peer Matrix (TTM / Latest FY / Latest Quarter Aligned)",
            "",
            "> **Basis Note**: Fiscal year-end months differ across companies (see `FY End`). Multiples and FCF Yield are strictly aligned to `TTM` ex-SBC FCF; `DIO` and quarterly `CapEx` reflect the **Latest Quarter**.",
            "",
            "| Ticker | Archetype | FY End | Mkt Cap ($B) | PE (TTM) | P/B (Pctile) | EV/Sales (Pctile) | EV/EBITDA (Pctile) | TTM ex-SBC FCF ($M) | TTM FCF Yield | FY ROIC | Latest Q CapEx ($M) / CapEx-to-Dep | Latest Q DIO | FY NetDebt/EBITDA | Latest RPO ($M) |",
            "| :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for p in ticker_packets:
        b = p["bundle"]
        s = b.get("valuation_snapshot") or {}
        a = (b.get("annuals") or [{}])[0]
        pa = b.get("period_alignment") or {}
        rpo = b.get("latest_rpo") or {}

        q_cap_s = (
            f"{_fmt_m(pa.get('latest_q_capex'))} ({_fmt_x(pa.get('latest_q_capex_to_dep'))}x)"
            if pa.get("latest_q_capex") is not None
            else "-"
        )
        q_dio_s = f"{pa['latest_q_dio']:.1f}d" if pa.get("latest_q_dio") is not None else "-"
        mcap_note = (
            " *"
            if pa.get("uses_10k_share_fallback")
            or "多类别" in str(pa.get("market_cap_basis") or "")
            or "10-K" in str(pa.get("market_cap_basis") or "")
            or "multi" in str(pa.get("market_cap_basis") or "").lower()
            else ""
        )
        lines.append(
            f"| **{b['ticker']}** | `{b['company'].get('archetype')}` | {pa.get('fy_end_month') or '-'} | "
            f"{(_fmt_b(s.get('market_cap')) or '-') + mcap_note} | "
            f"{_fmt_x(s.get('pe_ttm')) or '-'} | {_val_pct(s.get('pb'), s.get('pb_hist_percentile'))} | "
            f"{_val_pct(s.get('ev_sales'), s.get('ev_sales_hist_percentile'))} | "
            f"{_val_pct(s.get('ev_ebitda'), s.get('ev_ebitda_hist_percentile'))} | "
            f"{_fmt_m(pa.get('ttm_fcf_ex_sbc')) or '-'} | "
            f"{_fmt_pct(s.get('fcf_yield_ex_sbc')) or '-'} | {_fmt_pct(a.get('roic')) or '-'} | "
            f"{q_cap_s} | {q_dio_s} | {_fmt_x(a.get('net_debt_to_ebitda')) or '-'} | "
            f"{_fmt_m(rpo.get('rpo_backlog')) or '-'} |"
        )

    lines.append(
        "\n> *Note: Market caps marked with `*` use fully diluted equivalent common shares across multi-class share structures per 10-K filings; TTM figures incorporate the latest available interim quarters.*"
    )

    lines.extend(["", "---", "", "## 4. Horizon Consistency Check"])
    for item in reasoner_out.get("horizon_consistency_check") or []:
        align = str(item.get("alignment") or "").upper()
        lines.append(f"- **`{item.get('ticker')}` [{align}]**: {item.get('assessment')}")

    lines.extend(["", "---", "", "## 5. Management Commentary vs. Financial Facts"])
    for item in reasoner_out.get("words_vs_numbers_audit") or []:
        verdict = str(item.get("verdict") or "").upper()
        lines.extend(
            [
                f"### `{item.get('ticker')}` — `{verdict}`",
                f"- **Management Commentary**: {item.get('management_claim_grade_bc')}",
                f"- **Financial Facts**: {item.get('hard_fact_grade_a')}",
                f"- **Reconciliation Note**: {item.get('audit_note')}",
                "",
            ]
        )

    lines.extend(["---", "", "## 6. Cross-Company Synthesis & Evidence Links"])
    for syn in reasoner_out.get("cross_company_synthesis") or []:
        lines.append(f"- {syn}")
    lines.append("")
    lines.append(f"### Verified Evidence Links (`{len(accepted_links)}` accepted, 100% Anchor ID validated)")
    for l in accepted_links:
        prefix = "[WARN] " if l["relation"] in ("contradicts", "falsifies") else ""
        lines.append(
            f"- {prefix}`[{l['source_grade']}] {l['source_id']}` —**{l['relation']}**→ "
            f"`[{l['target_grade']}] {l['target_id']}`: {l['rationale']}"
        )

    if reasoner_out.get("focus_question_answers"):
        lines.extend(["", "---", "", "## 7. Focus Question Answers"])
        for idx, qa in enumerate(reasoner_out["focus_question_answers"], start=1):
            lines.extend([f"### Q{idx}: {qa.get('question')}", f"{qa.get('answer')}", ""])

    lines.extend(["---", "", "## 8. Company Dossiers & Backlinks"])
    for br in reasoner_out.get("per_ticker_briefs") or []:
        t = str(br.get("ticker") or "").upper()
        q_links = query_links_for_ticker(links_doc, t)
        lines.extend(
            [
                f"### [[04_owner_notes/{t}|{t}]] ([[03_curated_kb/{t}/knowledge_readable|Qualitative]] · [[03_curated_kb/{t}/backlinks|Backlinks]])",
                f"- **Deterministic Financial Facts**: {_clean_zone_prefix(br.get('zone_a_hard_facts'))}",
                f"- **Management Commentary & Execution**: {_clean_zone_prefix(br.get('zone_b_management_narrative'))}",
                f"- **Downside Risks & Falsification Criteria**: {_clean_zone_prefix(br.get('zone_c_red_team_and_kill_switch'))}",
                f"- **Evidence Link Summary**: `{len(q_links['outgoing'])}` outgoing / `{len(q_links['incoming'])}` incoming / `{len(q_links['cross_company'])}` cross-company (see [[03_curated_kb/evidence_links_readable|Evidence Graph Index]])",
                "",
            ]
        )

    return "\n".join(lines)


def _atomic_write_text(path: Path, text: str) -> None:
    atomic_write_text(path, text)


def _upgrade_briefing_wikilinks(text: str, tickers: list[str]) -> str:
    """兼容升级历史简报文本中的裸 [[TICKER]] 标题，使其在 Obsidian Vault 中零歧义跳转。"""
    out = text
    for t in tickers:
        old_hdr = f"### [[{t}]]"
        new_hdr = (
            f"### [[04_owner_notes/{t}|{t}]]"
            f"（[[03_curated_kb/{t}/knowledge_readable|定性档案]] · [[03_curated_kb/{t}/backlinks|证据双链]]）"
        )
        out = out.replace(old_hdr, new_hdr)
    return out.replace(
        "`data/03_curated_kb/evidence_links_readable.md`",
        "[[03_curated_kb/evidence_links_readable|全局双链索引]]",
    )


def _collect_briefing_ids_by_ticker(briefings_dir: Path) -> dict[str, list[str]]:
    """扫描已同步简报，为每个标的建立简报反链。"""
    mapping: dict[str, list[str]] = {}
    if not briefings_dir.is_dir():
        return mapping
    for md_file in sorted(briefings_dir.glob("*.md")):
        bid = md_file.stem
        text = md_file.read_text(encoding="utf-8", errors="replace")
        for line in text.splitlines():
            if line.startswith(("- **Covered Tickers**:", "- **覆盖标的**：")):
                for token in line.split("`"):
                    tok = token.strip().upper()
                    if tok and re.fullmatch(r"[A-Z0-9](?:[A-Z0-9.-]*[A-Z0-9])?", tok):
                        mapping.setdefault(tok, []).append(bid)
                break
    return mapping


def _update_obsidian_vault_home(
    config: AppConfig,
    *,
    output_lang: str | None = None,
) -> Path:
    """Maintain Obsidian Vault index at data/README.md (never modifies Layer 4 notes)."""
    lang = resolve_output_lang(config, explicit=output_lang)
    briefings_dir = config.data_dir / "05_briefings"
    briefing_files = sorted(briefings_dir.glob("*.md")) if briefings_dir.is_dir() else []

    conn = get_db_connection(config)
    try:
        companies = [
            dict(r)
            for r in conn.execute(
                "SELECT ticker, company_name, archetype FROM companies ORDER BY ticker"
            ).fetchall()
        ]
    finally:
        conn.close()

    if lang == "zh":
        lines = [
            "# 美股价值与周期投研数据库（Obsidian Vault 首页）",
            "",
            "- **全局双链证据网**：[[03_curated_kb/evidence_links_readable|evidence_links_readable（正反链与冲突总索引）]]",
            "- **建议在 Obsidian 排除目录**：`01_raw_vault/`（大体积原始 SEC 底稿与 JSON）",
            "",
            "---",
            "",
            "## 1. 公司档案导航（Owner 笔记 · AI 定性库 · 证据双链）",
            "",
            "| 代码 | 公司 | 原型 | Owner 笔记 | AI 定性档案 | 证据双链与反链 |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for c in companies:
            t = c["ticker"]
            kb_exists = (config.curated_kb_dir / t / "knowledge_readable.md").is_file()
            bl_exists = (config.curated_kb_dir / t / "backlinks.md").is_file()
            note_cell = f"[[04_owner_notes/{t}|{t}.md]]"
            kb_cell = f"[[03_curated_kb/{t}/knowledge_readable|定性档案]]" if kb_exists else "待抽取"
            bl_cell = f"[[03_curated_kb/{t}/backlinks|证据双链]]" if bl_exists else "待生成"
            lines.append(
                f"| **{t}** | {c.get('company_name') or ''} | `{c.get('archetype') or '未定'}` | {note_cell} | {kb_cell} | {bl_cell} |"
            )

        lines.extend(["", "---", "", "## 2. 决策参考简报（05_briefings）"])
        if not briefing_files:
            lines.append("- 暂无已生成简报。")
        else:
            for bf in reversed(briefing_files):
                lines.append(f"- [[05_briefings/{bf.stem}|{bf.stem}]]")
        lines.append("")
    else:
        lines = [
            "# US Equity Value & Cycle Research Vault",
            "",
            "- **Evidence Graph Index**: [[03_curated_kb/evidence_links_readable|evidence_links_readable]]",
            "- **Recommended Obsidian Excluded Folder**: `01_raw_vault/` (large raw SEC filings and JSON)",
            "",
            "---",
            "",
            "## 1. Company Directory (Research Notes · Qualitative Dossiers · Backlinks)",
            "",
            "| Ticker | Company | Archetype | Research Notes | Qualitative Dossier | Evidence Links |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        for c in companies:
            t = c["ticker"]
            kb_exists = (config.curated_kb_dir / t / "knowledge_readable.md").is_file()
            bl_exists = (config.curated_kb_dir / t / "backlinks.md").is_file()
            note_cell = f"[[04_owner_notes/{t}|{t}.md]]"
            kb_cell = f"[[03_curated_kb/{t}/knowledge_readable|Qualitative]]" if kb_exists else "Pending"
            bl_cell = f"[[03_curated_kb/{t}/backlinks|Backlinks]]" if bl_exists else "Pending"
            lines.append(
                f"| **{t}** | {c.get('company_name') or ''} | `{c.get('archetype') or 'Unassigned'}` | {note_cell} | {kb_cell} | {bl_cell} |"
            )

        lines.extend(["", "---", "", "## 2. Reference Briefings (05_briefings)"])
        if not briefing_files:
            lines.append("- No briefings generated yet.")
        else:
            for bf in reversed(briefing_files):
                lines.append(f"- [[05_briefings/{bf.stem}|{bf.stem}]]")
        lines.append("")

    home_path = config.data_dir / "README.md"
    _atomic_write_text(home_path, "\n".join(lines))
    return home_path


def sync_obsidian_views(
    config: AppConfig,
    *,
    output_lang: str | None = None,
) -> dict[str, Any]:
    """
    零 LLM 成本同步 Obsidian 视图：
      1. 扫描 runs/*_briefing_*/briefing_report.md，将各 mandate 最新版同步到 data/05_briefings/<mandate_id>.md；
      2. 更新 data/03_curated_kb/evidence_links_readable.md 与每家公司 backlinks.md；
      3. 更新 data/README.md 首页导航。
    """
    init_workspace(config)
    resolved_lang = resolve_output_lang(config, explicit=output_lang)
    briefings_dir = config.data_dir / "05_briefings"
    briefings_dir.mkdir(parents=True, exist_ok=True)

    synced_briefings: list[str] = []
    if config.runs_dir.is_dir():
        for run_dir in sorted(config.runs_dir.glob("*_briefing_*")):
            data_json = run_dir / "briefing_data.json"
            report_md = run_dir / "briefing_report.md"
            if not (data_json.is_file() and report_md.is_file()):
                continue
            try:
                bdata = json.loads(data_json.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                get_logger("briefing_engine").warning(
                    "跳过损坏的历史简报数据 %s: %s", data_json, exc
                )
                continue
            mandate = bdata.get("mandate") or {}
            mandate_id = str(mandate.get("mandate_id") or run_dir.name)
            tickers = [str(t).upper() for t in (mandate.get("tickers") or [])]
            dest = briefings_dir / f"{mandate_id}.md"
            upgraded = _upgrade_briefing_wikilinks(
                report_md.read_text(encoding="utf-8"), tickers
            )
            _atomic_write_text(dest, upgraded)
            if str(dest) not in synced_briefings:
                synced_briefings.append(str(dest))

    links_doc = load_evidence_links(config)
    b_map = _collect_briefing_ids_by_ticker(briefings_dir)
    _, links_md = save_evidence_links(config, links_doc, briefing_ids_by_ticker=b_map)
    home_path = _update_obsidian_vault_home(config, output_lang=resolved_lang)

    return {
        "status": "success",
        "vault_root": str(config.data_dir),
        "vault_home_md": str(home_path),
        "evidence_links_md": str(links_md),
        "synced_briefings": synced_briefings,
    }


def generate_briefing(
    config: AppConfig,
    mandate_input: dict[str, Any],
    *,
    llm_client: LlmClient | None = None,
    output_lang: str | None = None,
    progress_cb: ProgressCallback | None = None,
    map_reduce_threshold: int = BRIEFING_MAP_REDUCE_THRESHOLD,
    map_batch_size: int = BRIEFING_MAP_BATCH_SIZE,
) -> dict[str, Any]:
    """执行完整 Stage 5 决策简报与双链证据网生成流程（标的数 > map_reduce_threshold 自动启用 Map-Reduce 与断点复用）。"""
    logger = get_logger("briefing_engine")
    resolved_lang = resolve_output_lang(config, explicit=output_lang)
    init_workspace(config)
    mandate = validate_mandate(mandate_input)
    save_mandate_if_missing(config, mandate)

    use_map_reduce = len(mandate["tickers"]) > max(int(map_reduce_threshold), 1)
    if llm_client is None:
        req_tiers = (
            ["LLM_AUDITOR", "LLM_REASONER", "LLM_REPAIR"]
            if use_map_reduce
            else ["LLM_REASONER", "LLM_REPAIR"]
        )
        config.require_credentials(req_tiers, privacy_scope="private")
        # L2 简报含私有 04_owner_notes/，强制锁定 private 隐私作用域，代码级阻断 google_free
        llm_client = LlmClient(
            config, timeout_sec=360.0, default_privacy_scope="private"
        )
    elif type(llm_client) is LlmClient and llm_client.default_privacy_scope != "private":
        llm_client = llm_client.with_privacy_scope("private")

    run_ticker = mandate["tickers"][0] if len(mandate["tickers"]) == 1 else None
    run_id = start_pipeline_run(config, "briefing_engine", ticker=run_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s: %s", mandate["mandate_id"], stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        archetypes = load_archetypes(config)
        ticker_packets: list[dict[str, Any]] = []
        # ADR-010/016: 预装载标准 + Owner 自定义 Theme 中继枢纽节点，支持 O(N) 跨公司星型双链
        combined_catalog: dict[str, dict[str, str]] = build_theme_hub_catalog(config)
        existing_links_doc = load_evidence_links(config)

        emit("gather", f"聚合 {len(mandate['tickers'])} 家标的的四层数据库与信源覆盖度体检")
        for ticker in mandate["tickers"]:
            bundle = gather_ticker_dossier_inputs(config, ticker)
            exclusion = evaluate_hard_exclusions(bundle, mandate["hard_exclusions"])
            confidence = build_confidence_audit(bundle)
            cat = build_anchor_catalog(bundle)
            combined_catalog.update(cat)
            ticker_packets.append(
                {
                    "ticker": ticker,
                    "bundle": bundle,
                    "exclusion": exclusion,
                    "confidence": confidence,
                    "anchors_count": len(cat),
                }
            )

        layered_owner_ctx = load_layered_owner_notes(
            config,
            tickers=mandate["tickers"],
            evidence_links_doc=existing_links_doc,
            extra_text=str(mandate.get("cycle_thesis") or ""),
        )

        responses: list[LlmResponse] = []
        auditor_model_tag: str | None = None
        checkpoint_reused_tickers: list[str] = []
        ckpt_path: Path | None = None

        if use_map_reduce:
            execution_mode = "map_reduce"
            ckpt_path = _briefing_checkpoint_path(
                config, mandate, ticker_packets, output_lang=resolved_lang
            )
            ckpt_doc = _load_briefing_checkpoint(ckpt_path)
            if isinstance(ckpt_doc.get("auditor_model"), str) and ckpt_doc.get("auditor_model"):
                auditor_model_tag = ckpt_doc["auditor_model"]
            cached_map: dict[str, dict[str, Any]] = dict(ckpt_doc.get("tickers") or {})
            checkpoint_reused_tickers = [
                p["ticker"] for p in ticker_packets if p["ticker"] in cached_map
            ]
            if checkpoint_reused_tickers:
                emit(
                    "map_checkpoint",
                    f"Reusing checkpoint cache for {len(checkpoint_reused_tickers)} tickers: {', '.join(checkpoint_reused_tickers)}",
                )

            pending_packets = [p for p in ticker_packets if p["ticker"] not in cached_map]
            bs = max(int(map_batch_size), 1)
            batches = [pending_packets[i : i + bs] for i in range(0, len(pending_packets), bs)]

            for b_idx, batch in enumerate(batches, start=1):
                batch_tickers = [p["ticker"] for p in batch]
                emit(
                    "map_batch",
                    f"[{b_idx}/{len(batches)}] Running Map stage analysis for {', '.join(batch_tickers)}",
                )
                batch_anchors = {
                    aid: meta
                    for aid, meta in combined_catalog.items()
                    if aid.startswith("Theme:") or meta.get("ticker") in batch_tickers
                }
                m_sys, m_user = _build_map_batch_prompts(
                    mandate,
                    batch,
                    batch_anchors,
                    archetypes,
                    layered_owner_context=layered_owner_ctx,
                    output_lang=resolved_lang,
                )
                batch_out, m_resp = llm_client.chat_json(
                    "auditor", m_sys, m_user, max_tokens=16384
                )
                responses.append(m_resp)
                auditor_model_tag = m_resp.model_tag

                hc_by_t = {
                    str(x.get("ticker") or "").upper(): x
                    for x in (batch_out.get("horizon_consistency_check") or [])
                    if isinstance(x, dict)
                }
                wn_by_t = {
                    str(x.get("ticker") or "").upper(): x
                    for x in (batch_out.get("words_vs_numbers_audit") or [])
                    if isinstance(x, dict)
                }
                pb_by_t = {
                    str(x.get("ticker") or "").upper(): x
                    for x in (batch_out.get("per_ticker_briefs") or [])
                    if isinstance(x, dict)
                }
                missing_bt = [t for t in batch_tickers if t not in pb_by_t]
                if missing_bt:
                    raise ValueError(
                        f"Map-Reduce 分批初审遗漏了标的 per_ticker_briefs: {', '.join(missing_bt)}"
                    )

                batch_links = [
                    lk for lk in (batch_out.get("evidence_links") or []) if isinstance(lk, dict)
                ]
                links_by_t: dict[str, list[dict[str, Any]]] = {t: [] for t in batch_tickers}
                for lk in batch_links:
                    src = str(lk.get("source_id") or "")
                    tgt = str(lk.get("target_id") or "")
                    owner_t = next(
                        (
                            t
                            for t in batch_tickers
                            if src.startswith(f"{t}:") or tgt.startswith(f"{t}:")
                        ),
                        batch_tickers[0],
                    )
                    links_by_t[owner_t].append(lk)

                for t in batch_tickers:
                    cached_map[t] = {
                        "horizon_consistency_check": hc_by_t.get(t)
                        or {
                            "ticker": t,
                            "alignment": "PARTIAL",
                            "assessment": "分批初审未单列久期结论，请结合三分区正文复核。",
                        },
                        "words_vs_numbers_audit": wn_by_t.get(t)
                        or {
                            "ticker": t,
                            "verdict": "MIXED",
                            "management_claim_grade_bc": "详见单公司定性摘要",
                            "hard_fact_grade_a": "详见横评硬指标矩阵",
                            "audit_note": "分批初审未单列对撞条目，请结合三分区正文复核。",
                        },
                        "per_ticker_brief": pb_by_t[t],
                        "evidence_links": links_by_t[t],
                    }

                ckpt_payload = {
                    "schema_version": "1.0.0",
                    "mandate_id": mandate["mandate_id"],
                    "updated_at": utc_now_iso(),
                    "auditor_model": auditor_model_tag,
                    "tickers": cached_map,
                }
                _atomic_write_text(
                    ckpt_path,
                    json.dumps(ckpt_payload, ensure_ascii=False, indent=2) + "\n",
                )

            stage_a_by_ticker = {t: cached_map[t] for t in mandate["tickers"]}
            stage_a_horizon = [cached_map[t]["horizon_consistency_check"] for t in mandate["tickers"]]
            stage_a_audit = [cached_map[t]["words_vs_numbers_audit"] for t in mandate["tickers"]]
            stage_a_briefs = [cached_map[t]["per_ticker_brief"] for t in mandate["tickers"]]
            stage_a_links: list[dict[str, Any]] = []
            for t in mandate["tickers"]:
                stage_a_links.extend(cached_map[t].get("evidence_links") or [])

            emit(
                "reduce_reasoner",
                f"Synthesizing peer comparison and cross-company links for {len(mandate['tickers'])} tickers",
            )
            r_sys, r_user = _build_reduce_prompts(
                mandate,
                ticker_packets,
                stage_a_by_ticker,
                stage_a_links,
                combined_catalog,
                layered_owner_context=layered_owner_ctx,
                output_lang=resolved_lang,
            )
            reduce_out, reasoner_resp = llm_client.chat_json(
                "reasoner", r_sys, r_user, max_tokens=32768
            )
            responses.append(reasoner_resp)

            merged_raw_links: list[dict[str, Any]] = []
            seen_lk: set[tuple[str, str, str]] = set()
            for lk in stage_a_links + list(reduce_out.get("evidence_links") or []):
                if not isinstance(lk, dict):
                    continue
                key = (
                    str(lk.get("source_id") or ""),
                    str(lk.get("relation") or ""),
                    str(lk.get("target_id") or ""),
                )
                if key in seen_lk:
                    continue
                seen_lk.add(key)
                merged_raw_links.append(lk)

            reasoner_out = {
                "executive_summary": reduce_out.get("executive_summary"),
                "horizon_consistency_check": stage_a_horizon,
                "words_vs_numbers_audit": stage_a_audit,
                "cross_company_synthesis": reduce_out.get("cross_company_synthesis") or [],
                "focus_question_answers": reduce_out.get("focus_question_answers") or [],
                "evidence_links": merged_raw_links,
                "per_ticker_briefs": stage_a_briefs,
            }
        else:
            execution_mode = "single_pass"
            sys_prompt, user_prompt = _build_reasoner_prompts(
                mandate,
                ticker_packets,
                combined_catalog,
                archetypes,
                layered_owner_context=layered_owner_ctx,
                output_lang=resolved_lang,
            )
            emit("tier3_reasoner", "Synthesizing briefing, horizon check, and evidence graph")
            reasoner_out, reasoner_resp = llm_client.chat_json(
                "reasoner", sys_prompt, user_prompt, max_tokens=32768
            )
            responses.append(reasoner_resp)

        struct_errs = _validate_reasoner_payload(reasoner_out, mandate["tickers"])
        merged_links_doc, accepted_links, rejected_links = validate_and_merge_links(
            existing_links_doc,
            reasoner_out.get("evidence_links") or [],
            combined_catalog,
            mandate_id=mandate["mandate_id"],
        )

        repair_attempted = False
        repaired_by_model: str | None = None
        if not struct_errs and (not accepted_links and rejected_links):
            # 仅 evidence_links 的 Anchor ID 报错时，绝不让高阶 reasoner 重写整份简报，只让 repair(fast) 局部修边
            repair_attempted = True
            emit(
                "repair_links",
                f"Body validated; repairing {len(rejected_links)} invalid Anchor IDs",
            )
            link_repair_sys = (
                "You are an Anchor ID repair specialist.\n"
                "Replace invalid `source_id` / `target_id` values in the rejected `evidence_links` "
                "below with exact matching entries from the Allowed Anchor ID list. Preserve the "
                "original `relation` and `rationale` text and never invent node IDs.\n"
                'Output strictly one JSON object: {"evidence_links": [...]}.'
            )
            link_repair_user = (
                "Evidence link validation errors:\n"
                + "\n".join(f"- {e}" for e in rejected_links)
                + "\n\nAllowed Anchor IDs (exact match required):\n"
                + "\n".join(sorted(combined_catalog.keys()))
                + "\n\n`evidence_links` to repair:\n"
                + json.dumps(reasoner_out.get("evidence_links") or [], ensure_ascii=False, indent=2)
            )
            patched_links_obj, rep_resp = llm_client.chat_json(
                "repair", link_repair_sys, link_repair_user, max_tokens=16384
            )
            responses.append(rep_resp)
            repaired_by_model = rep_resp.model_tag
            if isinstance(patched_links_obj.get("evidence_links"), list):
                reasoner_out["evidence_links"] = patched_links_obj["evidence_links"]
            merged_links_doc, accepted_links, rejected_links = validate_and_merge_links(
                existing_links_doc,
                reasoner_out.get("evidence_links") or [],
                combined_catalog,
                mandate_id=mandate["mandate_id"],
            )
        elif struct_errs:
            repair_attempted = True
            all_errs = struct_errs + rejected_links
            emit(
                "repair",
                f"Repairing {len(all_errs)} schema/link validation issues",
            )
            repair_lang_dir = narrative_language_instruction(resolved_lang)
            repair_sys = (
                "You are a briefing JSON structure repair specialist.\n"
                "Preserve all valid analytical prose from the draft below, fixing only the missing "
                "schema fields and invalid Anchor IDs listed in the error report.\n"
                f"{repair_lang_dir}\n"
                "Output strictly one complete, valid JSON object."
            )
            repair_prompt = (
                "The draft briefing JSON failed the following validation checks:\n"
                + "\n".join(f"- {e}" for e in all_errs)
                + "\n\nFix only the listed issues (ensuring every `source_id` and `target_id` in "
                "`evidence_links` matches an exact ID in the Allowed Anchor ID list below) and "
                "return the complete JSON object:\n\n"
                + "Allowed Anchor IDs:\n"
                + "\n".join(sorted(combined_catalog.keys()))
                + "\n\nDraft JSON:\n"
                + json.dumps(reasoner_out, ensure_ascii=False)
            )
            reasoner_out, rep_resp = llm_client.chat_json(
                "repair", repair_sys, repair_prompt, max_tokens=32768
            )
            responses.append(rep_resp)
            repaired_by_model = rep_resp.model_tag
            struct_errs = _validate_reasoner_payload(reasoner_out, mandate["tickers"])
            merged_links_doc, accepted_links, rejected_links = validate_and_merge_links(
                existing_links_doc,
                reasoner_out.get("evidence_links") or [],
                combined_catalog,
                mandate_id=mandate["mandate_id"],
            )
            if struct_errs:
                raise ValueError(f"Tier 3 简报结构校验失败: {'; '.join(struct_errs)}")

        llm_usage = summarize_llm_responses(responses)

        # 暂不提前写 links_md，待简报同步写入 05_briefings 后统一刷新关联索引
        # 生成隔离的本次运行产物目录 runs/<ts>_briefing_<mandate_id>/
        run_dir = create_run_dir(config, f"briefing_{mandate['mandate_id']}")
        generated_at = utc_now_iso()

        matrix_csv_path = run_dir / "peer_matrix.csv"
        export_peer_matrix_csv(matrix_csv_path, ticker_packets)

        report_md = render_briefing_markdown(
            mandate=mandate,
            ticker_packets=ticker_packets,
            reasoner_out=reasoner_out,
            accepted_links=accepted_links,
            links_doc=merged_links_doc,
            reasoner_model_tag=reasoner_resp.model_tag,
            generated_at=generated_at,
            output_lang=resolved_lang,
        )
        report_md_path = run_dir / "briefing_report.md"
        report_md_path.write_text(report_md, encoding="utf-8")

        briefing_data = {
            "schema_version": "1.0.0",
            "generated_at": generated_at,
            "execution_mode": execution_mode,
            "auditor_model": auditor_model_tag,
            "reasoner_model": reasoner_resp.model_tag,
            "repaired_by_model": repaired_by_model,
            "checkpoint_reused_tickers": checkpoint_reused_tickers,
            "llm_usage": llm_usage,
            "prompt_version": BRIEFING_PROMPT_VERSION,
            "output_lang": resolved_lang,
            "mandate": mandate,
            "confidence_audits": [p["confidence"] for p in ticker_packets],
            "exclusions": {p["ticker"]: p["exclusion"] for p in ticker_packets},
            "reasoner_output": reasoner_out,
            "accepted_links": accepted_links,
            "rejected_links": rejected_links,
        }
        data_json_path = run_dir / "briefing_data.json"
        data_json_path.write_text(
            json.dumps(briefing_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        # 简报最终落盘成功后清理该委托单的全部临时断点文件（含旧指纹残留）
        if ckpt_path is not None and ckpt_path.parent.is_dir():
            safe_mid = re.sub(r"[^A-Za-z0-9_-]+", "_", str(mandate["mandate_id"])).strip("_") or "mandate"
            for stale in ckpt_path.parent.glob(f"{safe_mid}_*.json"):
                stale.unlink(missing_ok=True)
            ckpt_path.unlink(missing_ok=True)

        # 同步 Obsidian 视图：写入 data/05_briefings/<mandate_id>.md、在锁内重载合并 evidence_links.json 与 Vault 首页
        briefings_dir = config.data_dir / "05_briefings"
        obsidian_briefing_path = briefings_dir / f"{mandate['mandate_id']}.md"
        _atomic_write_text(obsidian_briefing_path, report_md)
        b_map = _collect_briefing_ids_by_ticker(briefings_dir)
        merged_links_doc, links_json, links_md = merge_and_save_evidence_links(
            config,
            accepted_links,
            combined_catalog,
            mandate_id=mandate["mandate_id"],
            briefing_ids_by_ticker=b_map,
        )
        vault_home_path = _update_obsidian_vault_home(config, output_lang=resolved_lang)

        msg = (
            f"mode={execution_mode}, model={reasoner_resp.model_tag}, tickers={len(mandate['tickers'])}, "
            f"links_accepted={len(accepted_links)}, links_rejected={len(rejected_links)}"
        )
        finish_pipeline_run(
            config, run_id, "success", records_written=len(accepted_links) + 1, message=msg
        )
        emit("done", msg)
        return {
            "run_id": run_id,
            "mandate_id": mandate["mandate_id"],
            "status": "success",
            "execution_mode": execution_mode,
            "auditor_model": auditor_model_tag,
            "reasoner_model": reasoner_resp.model_tag,
            "repaired_by_model": repaired_by_model,
            "checkpoint_reused_tickers": checkpoint_reused_tickers,
            "llm_usage": llm_usage,
            "tickers": mandate["tickers"],
            "accepted_links_count": len(accepted_links),
            "rejected_links_count": len(rejected_links),
            "repair_attempted": repair_attempted,
            "run_dir": str(run_dir),
            "briefing_report_md": str(report_md_path),
            "obsidian_briefing_md": str(obsidian_briefing_path),
            "obsidian_vault_home_md": str(vault_home_path),
            "peer_matrix_csv": str(matrix_csv_path),
            "briefing_data_json": str(data_json_path),
            "evidence_links_json": str(links_json),
            "evidence_links_md": str(links_md),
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
