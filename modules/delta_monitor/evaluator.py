"""按需 AI 证伪红线评估器：先由轻量 Triage 模型（默认 fast）初评，仅检出逼近/触发红线时按需升级 Auditor 复核。"""

from __future__ import annotations

import json
from typing import Any

from modules.qualitative_curator.llm_client import LlmClient, LlmResponse, summarize_llm_responses

ALLOWED_KILL_STATUSES = frozenset({"SAFE", "APPROACHING", "TRIGGERED", "INSUFFICIENT_DATA"})
ALERT_KILL_STATUSES = frozenset({"APPROACHING", "TRIGGERED"})


def _clean_kill_checks(raw_checks: Any) -> list[dict[str, str]]:
    cleaned: list[dict[str, str]] = []
    if not isinstance(raw_checks, list):
        return cleaned
    for item in raw_checks:
        if not isinstance(item, dict):
            continue
        st = str(item.get("status") or "INSUFFICIENT_DATA").strip().upper()
        if st not in ALLOWED_KILL_STATUSES:
            st = "INSUFFICIENT_DATA"
        cleaned.append(
            {
                "metric_or_event": str(item.get("metric_or_event") or ""),
                "threshold": str(item.get("threshold") or ""),
                "status": st,
                "evidence_note": str(item.get("evidence_note") or ""),
            }
        )
    return cleaned


def evaluate_kill_criteria_with_llm(
    llm_client: LlmClient,
    *,
    ticker: str,
    archetype: str | None,
    delta_result: dict[str, Any],
    knowledge: dict[str, Any] | None,
    escalate_on_alert: bool = True,
) -> dict[str, Any]:
    """
    两阶段节能证伪红线评估：
      1. Stage A（triage -> 默认回落 fast）：逐条比对快照与 kill_criteria；
         若全部为 SAFE / INSUFFICIENT_DATA，直接早停（0 高阶模型调用）。
      2. Stage B（auditor -> 默认回落 curator）：仅当 Stage A 判出 APPROACHING / TRIGGERED
         且 escalate_on_alert=True 时，升级高阶模型复核是否构成实质性逻辑损伤。
    严禁编造数据或给出买卖建议。
    """
    kill_criteria = ((knowledge or {}).get("red_team") or {}).get("kill_criteria") or []
    promises = (knowledge or {}).get("promise_tracker") or []
    if not kill_criteria:
        return {
            "ticker": ticker,
            "model": None,
            "triage_model": None,
            "auditor_model": None,
            "escalated": False,
            "skipped_reason": "该标的尚未建立 Curated Knowledge 红队证伪红线",
            "evaluations": [],
            "llm_usage": summarize_llm_responses([]),
        }

    triage_sys_prompt = (
        "你是美股价值投资私有数据库的持有期风控初筛员（Triage）。\n"
        "你的唯一职责：对照下方【最新确定性财务快照与异动信号】，逐条评估该公司既定的【证伪红线 (Kill Criteria)】目前处于哪种状态。\n"
        "【铁律】：\n"
        "1. 严禁给出买卖建议或目标价；严禁编造快照中不存在的数字。\n"
        "2. 每条红线状态严格四选一：`SAFE`（距离红线仍安全）、`APPROACHING`（已逼近预警区间）、`TRIGGERED`（硬事实已触及红线）、`INSUFFICIENT_DATA`（当前快照缺少对应数据，如缺少电话会/ASP/外部评级，绝不瞎猜）。\n"
        "3. 只输出一个合法 JSON 对象。"
    )

    template = {
        "overall_risk_note": "1-2 句总结本次增量变化对原有投资假设的实质影响",
        "kill_criteria_checks": [
            {
                "metric_or_event": "原样复述红线指标名称",
                "threshold": "原样复述阈值",
                "status": "SAFE | APPROACHING | TRIGGERED | INSUFFICIENT_DATA",
                "evidence_note": "1 句基于快照与异动信号的客观依据（无数据则说明缺什么）",
            }
        ],
    }

    compact_snapshot = {
        "latest_annual_metrics": delta_result["current_snapshot"].get("latest_annual_metrics"),
        "latest_quarter": delta_result["current_snapshot"].get("latest_quarter"),
        "prior_quarter": delta_result["current_snapshot"].get("prior_quarter"),
        "ttm_fcf_ex_sbc": delta_result["current_snapshot"].get("ttm_fcf_ex_sbc"),
        "latest_rpo": delta_result["current_snapshot"].get("latest_rpo"),
        "valuation": delta_result["current_snapshot"].get("valuation"),
    }

    triage_user_prompt = json.dumps(
        {
            "ticker": ticker,
            "archetype": archetype,
            "detected_signals": delta_result["signals"],
            "current_snapshot": compact_snapshot,
            "kill_criteria": kill_criteria,
            "pending_promises": [p for p in promises if p.get("status") == "pending"],
            "output_template": template,
        },
        ensure_ascii=False,
        indent=2,
    )

    responses: list[LlmResponse] = []
    triage_parsed, triage_resp = llm_client.chat_json(
        "triage", triage_sys_prompt, triage_user_prompt, max_tokens=4096
    )
    responses.append(triage_resp)
    cleaned_checks = _clean_kill_checks(triage_parsed.get("kill_criteria_checks"))
    overall_note = str(triage_parsed.get("overall_risk_note") or "")

    has_alert = any(c["status"] in ALERT_KILL_STATUSES for c in cleaned_checks)
    if not has_alert or not escalate_on_alert:
        return {
            "ticker": ticker,
            "model": triage_resp.model_tag,
            "triage_model": triage_resp.model_tag,
            "auditor_model": None,
            "escalated": False,
            "overall_risk_note": overall_note,
            "evaluations": cleaned_checks,
            "llm_usage": summarize_llm_responses(responses),
        }

    # Stage B：仅在初筛检出 APPROACHING/TRIGGERED 时，升级 Auditor 做高阶复核
    auditor_sys_prompt = (
        "你是美股价值投资私有数据库的首席风控复核官（Auditor）。\n"
        "轻量 Triage 模型刚刚对下方标的亮起了红线预警（APPROACHING 或 TRIGGERED）。\n"
        "你的职责是复核该预警：确认是真正的投资假设受损，还是季节性/会计口径/误报造成的虚惊一场，并给出最终裁决。\n"
        "【铁律】：\n"
        "1. 严禁给出买卖建议或目标价；严禁编造快照中不存在的数字；切忌对库存/回购变化做机械归因。\n"
        "2. 每条红线状态严格四选一：`SAFE` / `APPROACHING` / `TRIGGERED` / `INSUFFICIENT_DATA`。\n"
        "3. 只输出一个合法 JSON 对象。"
    )
    auditor_user_prompt = json.dumps(
        {
            "ticker": ticker,
            "archetype": archetype,
            "detected_signals": delta_result["signals"],
            "current_snapshot": compact_snapshot,
            "kill_criteria": kill_criteria,
            "triage_initial_assessment": {
                "overall_risk_note": overall_note,
                "kill_criteria_checks": cleaned_checks,
            },
            "output_template": template,
        },
        ensure_ascii=False,
        indent=2,
    )
    aud_parsed, aud_resp = llm_client.chat_json(
        "auditor", auditor_sys_prompt, auditor_user_prompt, max_tokens=4096
    )
    responses.append(aud_resp)
    aud_checks = _clean_kill_checks(aud_parsed.get("kill_criteria_checks")) or cleaned_checks
    aud_note = str(aud_parsed.get("overall_risk_note") or overall_note)

    return {
        "ticker": ticker,
        "model": f"{triage_resp.model_tag} -> {aud_resp.model_tag}",
        "triage_model": triage_resp.model_tag,
        "auditor_model": aud_resp.model_tag,
        "escalated": True,
        "overall_risk_note": aud_note,
        "evaluations": aud_checks,
        "llm_usage": summarize_llm_responses(responses),
    }
