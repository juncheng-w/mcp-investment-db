"""Prompt builders for logic_distiller (SSOT vocab-driven, zero hardcoded enums)."""

from __future__ import annotations

import json
from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs.vocab import load_vocab


def _format_vocab_block(config: AppConfig) -> str:
    vocab = load_vocab(config)
    keys = (
        "stances",
        "confidence_levels",
        "holding_horizons",
        "claim_types",
        "horizon_precisions",
    )
    return "\n".join(f"- {k}: {', '.join(vocab[k])}" for k in keys if k in vocab)


def build_distill_prompts(
    config: AppConfig,
    *,
    source_mode: str,
    scope: str,
    target_id: str,
    source_text: str,
    metrics_menu_text: str,
    as_of: str,
    source_meta: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) for owner_note or external_article distillation."""
    vocab_block = _format_vocab_block(config)
    mode_desc = (
        "Owner 投资研究笔记瘦身迁移（输出瘦身 thesis/anchor + 三态 claims + 规则，保留全部独有审计事实）"
        if source_mode == "owner_note"
        else "外部文章/新闻稿/他人观点蒸馏（仅提取客观事实基线、观点主张与可验证规则，不改写 Owner 笔记）"
    )
    system_prompt = f"""你是严谨的美股投研结构化蒸馏助手。你的任务：{mode_desc}。
必须严格输出单个 JSON 对象（不要 markdown 代码块），严禁编造原文或菜单中不存在的数字，严禁给出买卖建议或目标价。

合法词表枚举（SSOT，必须严格使用）：
{vocab_block}

三态生命周期映射：
- standing（长期演进定性）：claim_type in [competitive_moat, industry_cycle, macro_regime], horizon_precision="open_ended", horizon_end_date=null
- guardrail（红线哨兵）：claim_type="kill_condition", horizon_precision="open_ended", horizon_end_date=null
- forecast（限时预期/下期财报必查窗口）：claim_type in [fundamental_metric, catalyst_event], 必须给明确的 YYYY-MM-DD horizon_end_date 且 horizon_precision in [quarter, month, event]

规则三通道（rule_kind）与单位铁律：
**极其重要：`op` 与 `threshold` 永远表达“触发红线/违约（BREACHED）的坏条件”，绝不是“安全达标条件”！**
  - 正确例：“增速跌破 8% 算坏” -> `"op": "<", "threshold": 0.08`（若当前 10.9%，评估为 safe！）
  - 正确例：“杠杆超过 3.5x 算坏” -> `"op": ">", "threshold": 3.5`（若当前 2.6x，评估为 safe！）
  - 错误例：把“安全要求 >= 8%”写成 `"op": ">=", "threshold": 0.08`（会导致 10.9% 被误判为红灯！）

1. metric_rule（仅限 metrics.sqlite 可用非 NULL 菜单里列出的指标！）：
   - rule_spec: {{"table": "financial_periods"|"valuation_snapshots", "metric": "...", "op": "<"|"<="|">"|">="|"=="|"!=", "threshold": number, "warn_threshold": optional number, "unit": "%"| "USD"| "x"| "天"}}
   - table="financial_periods" 时必须带 "period_type": "quarterly"|"annual", "aggregation": "single"|"ttm", "consecutive_periods": int(>=1)（仅流量指标如 fcf_ex_sbc/revenue/ocf/capex/sbc/net_income 允许 ttm）。
   - **百分比单位必须用小数**（28% 写 0.28，-5% 写 -0.05，绝不能写 28 或 -5！）；金额用美元（$1B 写 1000000000.0）。
   - **挂在 forecast 上的 metric_rule 必须带 "min_period_end_date": "YYYY-MM-DD"**，且严格晚于该标的当前最新已披露 period_end_date（避免拿上一季已知值判下一季假红灯！）。
2. filing_fact（菜单中不存在或为 NULL 的分部指标、表外承诺、RPO、Billings、收购/可转债/诉讼/减持等独有事实）：
   - rule_spec: {{"fact_name": "snake_case_key", "op": "<"|"<="|">"|">="|"=="|"!=", "threshold": number, "warn_threshold": optional number, "unit": "%"| "B"| "M"| "x"| "天"| "季", "cadence_days": 105, "search_keywords": ["..."]}}
   - 百分比同样用小数（77% 写 0.77）！
   - 必须把原文中独有的关键数字/条款细节完整保存进 `last_observed_value`（数字）、`last_observed_text`（精炼中文保留金额/日期/条款/对比基线）、`last_observed_period`、`last_observed_source`！
   - **挂在 forecast 上的 filing_fact**：`last_observed_value` 必须填 `null`（因为未来那期财报还没出！），把当前基线数字放进 `last_observed_text`，避免用旧财报值误判未来预测。
3. event_watch（突发事件/监管/并购/违约监控）：
   - rule_spec: {{"entities": ["..."], "keywords": ["..."], "trigger_pattern": "concise english trigger description"}}

JSON 输出 Schema：
{{
  "display_title": "10-20字简洁标题",
  "stance": "合法枚举之一（external_article 可为 null）",
  "confidence": "合法枚举之一（external_article 可为 null）",
  "holding_horizon": "合法枚举之一（external_article 可为 null）",
  "next_review_date": "YYYY-MM-DD",
  "thesis": "owner_note 模式填精炼慢变量 Markdown（不含 # 标题、不含易过期实时财务快照、不含重复红线长文）；external_article 模式填 3-5 句客观摘要",
  "anchor": "owner_note 模式填击球区估值纪律 Markdown 并以『证伪红线与下期必查项：已全部结构化迁入本实体 logic_claims 生命周期表统一追踪与到期预警。』收尾；external_article 模式填 null",
  "claims": [
    {{
      "short_label": "不超过40字的高信噪比短标题",
      "claim_text": "完整陈述（含原文独有关键上下文）",
      "claim_type": "合法枚举",
      "horizon_end_date": "YYYY-MM-DD 或 null",
      "horizon_precision": "合法枚举",
      "review_date": "YYYY-MM-DD",
      "observable_metric": "可观测指标说明",
      "falsification_rule": "证伪判定条件",
      "rules": [
        {{
          "rule_kind": "metric_rule|filing_fact|event_watch",
          "severity": "kill|warning",
          "label": "不超过80字短标签",
          "rule_spec": {{ ... }},
          "last_observed_value": null,
          "last_observed_text": null,
          "last_observed_period": null,
          "last_observed_source": null,
          "expected_verdict_now": "safe|approaching|breached|unverified"
        }}
      ]
    }}
  ]
}}

约束：
- claims 控制在 3-6 条（通常 1 条 standing + 2-4 条 guardrail + 0-1 条 forecast）。
- 所有原文中独有且不在 metrics.sqlite 的数字（如表外债务/可转债/并购对价/退税/RPO/Billings/分部增速/毛利/回购授权/减持金额等），务必落入 `claim_text` 或 `filing_fact.last_observed_text`，做到零信息丢失。
- 请为每条规则填写 `expected_verdict_now`（仅用于门禁对账、不入库）：按原文意思，该规则用当前已知值/菜单实算应该亮什么灯（无观测值、event_watch 暂无事件或未来财期 forecast 一律填 `unverified`）。
- 请简洁高效直接输出 JSON，避免冗长重复思考；保持字段精炼高信噪比。
- 今天日期 as_of={as_of}。"""

    meta_line = (
        f"外部来源元数据: {json.dumps(source_meta, ensure_ascii=False)}\n"
        if source_meta
        else ""
    )
    user_prompt = (
        f"目标实体: {scope}:{target_id}\n"
        f"模式: {source_mode}\n"
        f"{meta_line}\n"
        f"=== metrics.sqlite 可用非 NULL 菜单 ===\n{metrics_menu_text}\n\n"
        f"=== 待蒸馏原文 ===\n{source_text.strip()}\n"
    )
    return system_prompt, user_prompt


def build_repair_prompts(
    prev_payload: dict[str, Any],
    errors: list[str],
    metrics_menu_text: str,
    as_of: str,
    *,
    config: AppConfig | None = None,
) -> tuple[str, str]:
    """Build targeted repair prompts using exact deterministic gate errors and SSOT vocab."""
    vocab_hint = f"\n合法词表枚举（SSOT，严禁自造）：\n{_format_vocab_block(config)}\n" if config else ""
    system_prompt = (
        "你是严格的 JSON 修复助手。请仅修复报错列表中指出的问题，完整保留原 JSON 的全部 claims、rules 与独有事实数字，"
        "严禁删减或丢弃任何条目！严格输出单个完整 JSON 对象（不要 markdown 代码块）。\n"
        f"{vocab_hint}"
        "关键提醒：\n"
        "- unit='%' 时所有阈值和 last_observed_value 必须是小数（如 28% -> 0.28，-5% -> -0.05）；\n"
        "- 仅允许使用菜单中非 NULL 的 metric_rule 指标，否则改用 filing_fact 或 event_watch；\n"
        "- 挂在 forecast 上的 metric_rule 必须填写严格晚于最新已披露 period_end_date 的 min_period_end_date；\n"
        "- 挂在 forecast 上的 filing_fact 的 last_observed_value 必须为 null；\n"
        "- 若报错提示 expected_verdict_now 与引擎实算不一致，请核查 op/threshold 是否把“安全达标条件”写反成“违约条件”，修正后保留正确的 expected_verdict_now；\n"
        f"- 今天日期 as_of={as_of}。"
    )
    err_lines = "\n".join(f"- {e}" for e in errors)
    user_prompt = (
        f"=== 门禁硬错误 ===\n{err_lines}\n\n"
        f"=== metrics.sqlite 可用非 NULL 菜单 ===\n{metrics_menu_text}\n\n"
        f"=== 待修复 JSON ===\n{json.dumps(prev_payload, ensure_ascii=False, indent=2)}\n"
    )
    return system_prompt, user_prompt
