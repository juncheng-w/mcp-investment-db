"""qualitative_curator 主流程：分层调用 LLM 抽取定性档案 -> 过门禁 -> 落盘 JSON & 可读 MD。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from modules.core_store import (
    AppConfig,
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
from .slicer import build_source_packet

PROMPT_VERSION = "2.0.0"
ProgressCallback = Callable[[str, str], None]


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_readonly_metrics_context(config: AppConfig, ticker: str) -> dict[str, Any]:
    """只读方式从 Metrics DB 读取确定性数字摘要，防止 LLM 自行心算或猜数字。"""
    conn = get_db_connection(config)
    try:
        comp = conn.execute("SELECT * FROM companies WHERE ticker = ?", (ticker,)).fetchone()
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
                   ocf, capex, sbc, fcf_standard, fcf_ex_sbc, roic, capex_to_dep,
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
                   operating_margin, capex, fcf_ex_sbc, dio, rpo_backlog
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

    blocks = []
    for d in aux_docs:
        blocks.append(
            f"=== FILE: {d['source_doc']} (type={d['doc_type']}, filing={d['filing_date']}) ===\n"
            f"{d['excerpt'][:7000]}"
        )
    sys_prompt = (
        "你是美股投研文档初筛员（Triage）。只负责从 8-K 与 DEF 14A 切片中挑选出对价值投资与资本配置"
        "最关键的 3-5 条信息点，并原样抄录对应的英文短句（Verbatim Quote，不得改写）。"
        "输出严格为 JSON: {\"highlights\": [{\"source_doc\": \"...\", \"topic\": \"...\", \"verbatim_quote\": \"...\"}]}"
    )
    user_prompt = (
        f"公司: {ticker} | 研究原型关注点: {json.dumps(archetype_cfg['qualitative_focus'], ensure_ascii=False)}\n\n"
        + "\n\n".join(blocks)
    )
    try:
        parsed, resp = llm.chat_json("triage", sys_prompt, user_prompt, max_tokens=4096)
        return json.dumps(parsed, ensure_ascii=False, indent=2), resp
    except Exception:
        # 初筛为可选增强，失败不阻断后续抽取直接读原始切片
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
) -> tuple[str, str]:
    """第 1 步（extractor -> 默认回落 fast）：忠实摘录 profile / cycle_timeline / promise_tracker。"""
    system_prompt = (
        "你是美股价值投资私有数据库的定性事实摘录员（Extractor）。\n"
        "你的唯一职责是从原始 SEC 财报/公告/电话会底稿中，严格按给定 JSON 模板忠实抽取事实档案"
        "（仅抽取 `profile`、`cycle_timeline`、`promise_tracker` 三块，不需要设计红队反证）。\n\n"
        "【最高铁律（违反任何一条都将被程序门禁直接拦截）】：\n"
        "1. 绝不给出买卖建议或目标价；绝不编造任何财报中未出现的数字（硬数字以提供的 Metrics DB 只读事实为准）。\n"
        "2. 所有分析描述请使用**简洁、专业的中文**；但每一条 `citations[].quote_snippet` **必须原封不动逐字复制自下方提供文档中的英文原文短句**（建议 8–25 个英文词，不要翻译、不要改写、不要拼接不存在的词），以便程序在原始文件中精确验证！\n"
        "3. `citations[].source_doc` 必须精确填写下方标注的 `SOURCE_DOC` 相对路径（例如 `sec/10-K/...txt`）。\n"
        "4. `cycle_timeline` 必须至少覆盖最近 2–3 个有底稿支撑的报告期（按时间由旧到新排列），并在 `delta_vs_prior_quarter` 中具体说明相比上期的口径变化。\n"
        "5. 每个字段表述务必凝练高密度（每项 1–2 句，引文每块 1–2 条即可），字符串内如出现英文双引号必须严格转义为 `\\\"`。\n"
        "6. 只输出一个合法 JSON 对象，严禁输出任何 JSON 之外的多余文字。"
    )

    schema_example = {
        "schema_version": "1.0.0",
        "ticker": ticker,
        "archetype": archetype,
        "updated_at": now_iso,
        "profile": {
            "business_model": "中文概括商业模式与盈利核心",
            "revenue_drivers": ["驱动因素1", "驱动因素2"],
            "moat_sources": ["护城河来源1", "护城河来源2"],
            "moat_erosion_signs": ["当前观察到的潜在侵蚀迹象（若无则写明观察焦点）"],
            "capital_allocation_incentives": "来自 DEF 14A 的高管年度/长期考核挂钩指标与资本配置纪律评价",
            "citations": [
                {
                    "source_doc": "必须精确匹配提供的 SOURCE_DOC",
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
                "demand_tone": "中文总结管理层对需求口径",
                "pricing_power_tone": "中文总结定价/毛利口径",
                "inventory_or_capacity_note": "中文总结库存/产能/交付口径",
                "capex_guidance_note": "中文总结资本开支口径",
                "capital_return_note": "中文总结回购/分红/偿债动作",
                "delta_vs_prior_quarter": "中文总结相比上一期的关键变化点",
                "citations": [
                    {
                        "source_doc": "必须精确匹配提供的 SOURCE_DOC",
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
                "commitment": "管理层在财报/公告中给出的具体战略、CapEx、回购或业务目标",
                "target_window": "FY2026",
                "status": "kept | partially_kept | missed | pending | withdrawn 五选一",
                "verification_note": "结合最新财报事实说明兑现或进展情况",
                "citations": [
                    {
                        "source_doc": "必须精确匹配提供的 SOURCE_DOC",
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
        f"目标公司: {ticker} ({metrics_ctx['company'].get('company_name')})",
        f"已确认原型 (Archetype): {archetype} ({archetype_cfg.get('label_zh')})",
        f"该原型定性抽取重点: {json.dumps(archetype_cfg['qualitative_focus'], ensure_ascii=False)}",
        "\n【只读硬数据参考（来自确定性 Metrics DB，仅供背景核对，严禁篡改）】：\n"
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
        parts.append(f"\n【Triage 初筛线索（8-K / DEF 14A 重点提示）】：\n{fast_highlights}")

    parts.append(
        "\n【严格输出 JSON 模板（字段名不可增删改拼写）】：\n"
        + json.dumps(schema_example, ensure_ascii=False, indent=2)
    )
    parts.append("\n【原始一手底稿（引文 quote_snippet 必须逐字复制自以下文本）】：\n" + "\n".join(doc_sections))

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
) -> tuple[str, str]:
    """第 2 步（auditor -> 默认回落 curator）：基于精简事实与风险片段专注设计红队与证伪阈值。"""
    system_prompt = (
        "你是美股价值投资私有数据库的首席红队审计官（Auditor）。\n"
        "上游 Extractor 已完成基础事实摘录，你的唯一职责是结合硬指标、已摘录档案与下方精简风险原文，"
        "为该公司设计高锐度的 `red_team`（最可能亏大钱的失败路径 + 可量化证伪红线 Kill Criteria）。\n\n"
        "【铁律】：\n"
        "1. 绝不给出买卖建议或目标价；严禁编造硬数字。\n"
        "2. `red_team.top_failure_paths` 至少 2 条、`red_team.kill_criteria` 至少 2 条，必须紧扣该公司所属 `archetype` 的核心风险与可量化阈值。\n"
        "3. `red_team.citations` 至少 1 条，其中 `source_doc` 必须精确匹配下方提供的 `SOURCE_DOC`，`quote_snippet` 必须一字不差逐字复制自下方原文片段中的英文短句（8–25 词）。\n"
        "4. 只输出一个合法 JSON 对象，顶层包含 `red_team` 键，严禁输出任何多余文字。"
    )

    schema_example = {
        "red_team": {
            "top_failure_paths": [
                {
                    "scenario": "具体亏钱情景名称",
                    "mechanism": "传导机制（结合公司原型与财务结构）",
                    "early_warning_signal": "提前可观察到的先兆信号",
                },
                {
                    "scenario": "第二条失败路径",
                    "mechanism": "传导机制",
                    "early_warning_signal": "先兆信号",
                },
            ],
            "kill_criteria": [
                {
                    "metric_or_event": "可跟踪指标或事件",
                    "threshold": "明确量化阈值或触发条件",
                    "rationale": "一旦触发为何意味着原投资逻辑证伪",
                },
                {
                    "metric_or_event": "第二条证伪指标",
                    "threshold": "量化阈值",
                    "rationale": "逻辑说明",
                },
            ],
            "citations": [
                {
                    "source_doc": "必须精确匹配提供的 SOURCE_DOC",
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
        f"目标公司: {ticker} ({metrics_ctx['company'].get('company_name')})",
        f"已确认原型 (Archetype): {archetype} ({archetype_cfg.get('label_zh')})",
        f"该原型红队唱空主题: {json.dumps(archetype_cfg['red_team_themes'], ensure_ascii=False)}",
        "\n【只读硬数据摘要（Metrics DB）】：\n"
        + json.dumps(
            {
                "valuation_snapshot": metrics_ctx["valuation_snapshot"],
                "recent_annuals": metrics_ctx["recent_annuals"][:3],
                "recent_quarters": metrics_ctx["recent_quarters"][:2],
            },
            ensure_ascii=False,
            indent=2,
        ),
        "\n【已抽取结构化事实摘要（由 Extractor 生成）】：\n"
        + json.dumps(compact_facts, ensure_ascii=False, indent=2),
        "\n【严格输出 JSON 模板】：\n" + json.dumps(schema_example, ensure_ascii=False, indent=2),
        "\n【精简风险与关键词原文片段（red_team.citations.quote_snippet 必须逐字复制自此处）】：\n"
        + "\n\n".join(risk_blocks),
    ]
    return system_prompt, "\n".join(parts)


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


def _build_localized_repair_prompts(
    *,
    candidate: dict[str, Any],
    failing_sections: list[str],
    gate_errors: list[str],
    packet: list[dict[str, Any]],
) -> tuple[str, str]:
    """构造仅包含出错区块与必要底稿片段的轻量修复 Prompt（路由至 repair -> fast）。"""
    sys_prompt = (
        "你是 JSON 入库门禁修复专员（Repair）。\n"
        "你的唯一职责是严格按照错误清单修正下方指定的 JSON 区块（尤其是把 `quote_snippet` 替换为底稿中一字不差的英文原句，"
        "确保 `source_doc` 精确来自允许列表），绝不改动其它无关内容。\n"
        "只输出包含待修区块键名的合法 JSON 对象，严禁输出任何多余文字。"
    )
    failing_subset = {sec: candidate.get(sec) for sec in failing_sections}
    valid_docs = [str(p["source_doc"]) for p in packet]
    doc_refs = "\n\n".join(
        f"=== SOURCE_DOC: {p['source_doc']} ===\n{str(p['excerpt'])[:6000]}"
        for p in packet
    )
    user_prompt = (
        "以下区块未通过严格入库校验门禁，错误清单如下：\n"
        + "\n".join(f"- {e}" for e in gate_errors)
        + f"\n\n允许的 SOURCE_DOC 精确路径列表: {json.dumps(valid_docs, ensure_ascii=False)}"
        + f"\n\n请只返回修正后的这几个顶层键 {json.dumps(failing_sections, ensure_ascii=False)} 组成的 JSON 对象：\n"
        + json.dumps(failing_subset, ensure_ascii=False, indent=2)
        + "\n\n【原始底稿复核参考（quote_snippet 必须逐字复制）】：\n"
        + doc_refs
    )
    return sys_prompt, user_prompt


def render_readable_markdown(knowledge: dict[str, Any]) -> str:
    """将结构化定性 JSON 渲染为人类 Owner 易读的 Markdown 档案视图。"""
    meta = knowledge.get("curation_meta") or {}
    prof = knowledge["profile"]
    rt = knowledge["red_team"]

    def fmt_cits(cits: list[dict[str, Any]]) -> list[str]:
        out = []
        for c in cits:
            out.append(
                f"  - 来源: `{c['source_doc']}` ({c['period']} | {c['location']})  \n"
                f"    > \"{c['quote_snippet']}\""
            )
        return out

    lines = [
        f"# 定性知识档案：{knowledge['ticker']} (`{knowledge['archetype']}`)",
        "",
        f"- **更新时间**：`{knowledge['updated_at']}`",
        f"- **事实摘录模型 (`extractor`)**：`{meta.get('extracted_by_model', 'N/A')}` | **红队审计模型 (`auditor`)**：`{meta.get('audited_by_model', meta.get('extracted_by_model', 'N/A'))}`（Prompt v`{meta.get('prompt_version', PROMPT_VERSION)}`）",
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

    lines.extend(["", "---", "", "## 4. 红队唱空与证伪红线（Red Team & Kill Criteria）", "### 核心失败路径"])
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
    lines.extend(["", "- **红队原文佐证**：", *fmt_cits(rt["citations"]), ""])

    return "\n".join(lines)


def curate_ticker(
    config: AppConfig,
    ticker: str,
    *,
    llm_client: LlmClient | None = None,
    enable_fast_triage: bool = True,
    force_overwrite_timeline: bool = False,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """抽取单家公司的结构化定性档案，经强制门禁校验后写入 Layer 3 Curated Knowledge。"""
    logger = get_logger("qualitative_curator")
    norm_ticker = validate_ticker(ticker)
    init_workspace(config)

    if llm_client is None:
        config.require_credentials(["LLM_EXTRACTOR", "LLM_AUDITOR", "LLM_REPAIR"])
        llm_client = LlmClient(config)

    run_id = start_pipeline_run(config, "qualitative_curator", ticker=norm_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s: %s", norm_ticker, stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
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
            emit("triage", "调用轻量 Triage 模型初筛 8-K 与 DEF 14A 重点线索")
            fast_highlights, triage_resp = _fast_triage_optional(
                llm_client, norm_ticker, archetype_cfg, packet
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
        )
        emit("extractor", "调用 Extractor 模型摘录 profile / cycle_timeline / promise_tracker")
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
        )
        emit("auditor", "调用 Auditor 模型基于精简事实设计红队失败路径与证伪红线")
        aud_out, aud_resp = llm_client.chat_json("auditor", aud_sys, aud_user, max_tokens=8192)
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
            emit(
                "gate_repair",
                f"初版触发 {len(gate_errors)} 条门禁拦截（区块 {failing_sections}），"
                f"调用 Repair 模型发起 1 次局部修正",
            )
            rep_sys, rep_user = _build_localized_repair_prompts(
                candidate=candidate,
                failing_sections=failing_sections,
                gate_errors=gate_errors,
                packet=packet,
            )
            patched, rep_resp = llm_client.chat_json("repair", rep_sys, rep_user, max_tokens=16384)
            responses.append(rep_resp)
            repaired_by_model = rep_resp.model_tag
            for sec in failing_sections:
                if sec in patched:
                    candidate[sec] = patched[sec]
            gate_errors, verified_cnt = run_gate(candidate)

        if gate_errors:
            raise ValidationGateError(gate_errors)

        # 读取已有档案并执行 Append-Only 历史保护合并
        kb_dir = config.curated_kb_dir / norm_ticker
        kb_json_path = kb_dir / "knowledge.json"
        existing: dict[str, Any] | None = None
        if kb_json_path.is_file():
            existing = json.loads(kb_json_path.read_text(encoding="utf-8"))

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
            "source_docs_used": [p["source_doc"] for p in packet],
            "verified_citations_count": verified_cnt,
            "repair_attempted": repair_attempted,
            "llm_usage": llm_usage,
        }

        _atomic_write_text(
            kb_json_path, json.dumps(merged, ensure_ascii=False, indent=2) + "\n"
        )
        kb_md_path = kb_dir / "knowledge_readable.md"
        _atomic_write_text(kb_md_path, render_readable_markdown(merged))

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
