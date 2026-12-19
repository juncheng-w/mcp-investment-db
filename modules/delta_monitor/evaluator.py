"""按需 AI 证伪红线评估器：先由轻量 Triage 模型（默认 fast）初评，仅检出逼近/触发红线时按需升级 Auditor 复核。"""

from __future__ import annotations

import json
from typing import Any

from modules.qualitative_curator.llm_client import LlmClient, LlmResponse, summarize_llm_responses
from modules.qualitative_curator.locale import (
    narrative_language_instruction,
    resolve_output_lang,
)

from .decision_gate import prescreen_kill_criteria_with_decisions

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
    output_lang: str | None = None,
    decisions_client: Any = None,
    use_decision_gate: bool = True,
) -> dict[str, Any]:
    """
    Two-stage falsification-criteria evaluation:
      1. Stage A (triage -> fast): evaluate snapshot against kill_criteria; early-exit if all SAFE/INSUFFICIENT_DATA.
      2. Stage B (auditor -> curator): escalate only on APPROACHING/TRIGGERED when escalate_on_alert=True.
    """
    resolved_lang = resolve_output_lang(getattr(llm_client, "config", None), explicit=output_lang)
    lang_directive = narrative_language_instruction(resolved_lang)
    kill_criteria = ((knowledge or {}).get("red_team") or {}).get("kill_criteria") or []
    promises = (knowledge or {}).get("promise_tracker") or []
    if not kill_criteria:
        return {
            "ticker": ticker,
            "model": None,
            "triage_model": None,
            "auditor_model": None,
            "escalated": False,
            "skipped_reason": "No curated kill criteria available for this ticker",
            "evaluations": [],
            "llm_usage": summarize_llm_responses([]),
        }

    triage_sys_prompt = (
        "You are a fundamental risk-monitoring triage analyst.\n"
        "Compare the latest deterministic financial snapshot and detected signals against each "
        "falsification criterion (`kill_criteria`) and assign its current status.\n\n"
        "Constraints:\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets. Never invent figures.\n"
        "2. Each criterion `status` must be strictly one of: `SAFE`, `APPROACHING`, `TRIGGERED`, or "
        "`INSUFFICIENT_DATA` (use `INSUFFICIENT_DATA` whenever the snapshot lacks the required metric).\n"
        "3. " + lang_directive + "\n"
        "4. Output strictly one valid JSON object."
    )

    template = {
        "overall_risk_note": "1-2 objective sentences summarizing the incremental impact on the investment thesis",
        "kill_criteria_checks": [
            {
                "metric_or_event": "Exact metric_or_event from kill_criteria",
                "threshold": "Exact threshold from kill_criteria",
                "status": "SAFE | APPROACHING | TRIGGERED | INSUFFICIENT_DATA",
                "evidence_note": "1 concise sentence citing snapshot numbers or specifying missing data",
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

    pending_promises = [p for p in promises if p.get("status") == "pending"]
    responses: list[LlmResponse] = []

    cfg = getattr(llm_client, "config", None)
    if use_decision_gate and cfg is not None and (
        decisions_client is not None or cfg.has_decision_model()
    ):
        kc_gate = prescreen_kill_criteria_with_decisions(
            cfg,
            ticker=ticker,
            archetype=archetype,
            compact_snapshot=compact_snapshot,
            detected_signals=delta_result["signals"],
            kill_criteria=kill_criteria,
            pending_promises=pending_promises,
            decisions_client=decisions_client,
        )
        responses.extend(kc_gate["responses"])
        if kc_gate["early_exit"]:
            return {
                "ticker": ticker,
                "model": kc_gate["model"],
                "triage_model": kc_gate["model"],
                "auditor_model": None,
                "escalated": False,
                "overall_risk_note": (
                    "All falsification criteria screened SAFE/INSUFFICIENT_DATA "
                    "at high confidence by Decisions pre-screen gate (0 generative tokens)."
                ),
                "evaluations": kc_gate["evaluations"],
                "llm_usage": summarize_llm_responses(responses),
            }

    triage_user_prompt = json.dumps(
        {
            "ticker": ticker,
            "archetype": archetype,
            "detected_signals": delta_result["signals"],
            "current_snapshot": compact_snapshot,
            "kill_criteria": kill_criteria,
            "pending_promises": pending_promises,
            "output_template": template,
        },
        ensure_ascii=False,
        indent=2,
    )

    triage_parsed, triage_resp = llm_client.chat_json(
        "triage", triage_sys_prompt, triage_user_prompt, max_tokens=16384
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
        "You are a senior fundamental risk review analyst.\n"
        "The triage tier flagged one or more falsification criteria as `APPROACHING` or `TRIGGERED`.\n"
        "Review the alert calmly against the financial snapshot and detected signals to determine "
        "whether it represents genuine thesis impairment or seasonality, accounting timing, or a false positive.\n\n"
        "Constraints:\n"
        "1. Never provide buy/sell recommendations, position sizing, or price targets. Never invent figures, "
        "and avoid unsubstantiated attribution of inventory or share-repurchase shifts.\n"
        "2. Each criterion `status` must be strictly one of: `SAFE`, `APPROACHING`, `TRIGGERED`, `INSUFFICIENT_DATA`.\n"
        "3. " + lang_directive + "\n"
        "4. Output strictly one valid JSON object."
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
        "auditor", auditor_sys_prompt, auditor_user_prompt, max_tokens=16384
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
