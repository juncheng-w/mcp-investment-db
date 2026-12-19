"""动态事件轻量假设撞针（Triage -> fast）与预算门控下的局部高阶裁决（Auditor -> curator）。"""

from __future__ import annotations

import json
from typing import Any

from modules.core_store import AppConfig, get_logger, validate_ticker
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import file_lock
from modules.qualitative_curator.llm_client import (
    LlmClient,
    LlmResponse,
    summarize_llm_responses,
)
from modules.qualitative_curator.locale import (
    narrative_language_instruction,
    resolve_output_lang,
)

from .decision_gate import prescreen_events_with_decisions
from .events import inbox_lock_path, load_event_inbox, save_event_inbox_unlocked
from .policy import should_escalate_ticker

ALLOWED_EVENT_VERDICTS = frozenset({"NO_IMPACT", "REINFORCES", "CHALLENGES"})
ALLOWED_EVENT_SEVERITIES = frozenset({"NONE", "WATCH", "CRITICAL"})
ALLOWED_IMPACT_LEVELS = frozenset(
    {"FALSE_ALARM", "MONITOR", "THESIS_IMPAIRED", "KILL_TRIGGERED"}
)


def build_living_thesis_packet(bundle: dict[str, Any]) -> dict[str, Any]:
    """
    构建极简“活假设包”（仅含 Layer 2 硬快照与 Layer 3 既定红队/承诺/最新周期节点）。
    严格遵循 ADR-011 L1 盲审隔离：绝不读取 04_owner_notes/。
    """
    kb = bundle.get("knowledge") or {}
    prof = kb.get("profile") or {}
    rt = kb.get("red_team") or {}
    tl = kb.get("cycle_timeline") or []
    latest_tl = tl[-1] if tl else None
    pending_promises = [
        {
            "made_in_period": p.get("made_in_period"),
            "commitment": p.get("commitment"),
            "target_window": p.get("target_window"),
        }
        for p in (kb.get("promise_tracker") or [])
        if p.get("status") == "pending"
    ]

    snap = bundle.get("valuation_snapshot") or {}
    ann = (bundle.get("annuals") or [None])[0] or {}
    qtr = (bundle.get("quarterlies") or [None])[0] or {}

    return {
        "ticker": bundle["ticker"],
        "archetype": (bundle.get("company") or {}).get("archetype"),
        "business_model": prof.get("business_model"),
        "moat_erosion_signs": prof.get("moat_erosion_signs") or [],
        "latest_cycle_node": {
            "fiscal_period": latest_tl.get("fiscal_period"),
            "demand_tone": latest_tl.get("demand_tone"),
            "pricing_power_tone": latest_tl.get("pricing_power_tone"),
            "capex_guidance_note": latest_tl.get("capex_guidance_note"),
        }
        if isinstance(latest_tl, dict)
        else None,
        "pending_promises": pending_promises,
        "top_failure_paths": rt.get("top_failure_paths") or [],
        "kill_criteria": rt.get("kill_criteria") or [],
        "compact_hard_metrics": {
            "latest_annual_end": ann.get("period_end_date"),
            "roic": ann.get("roic"),
            "net_debt_to_ebitda": ann.get("net_debt_to_ebitda"),
            "interest_coverage": ann.get("interest_coverage"),
            "latest_quarter_period": (
                f"{qtr.get('fiscal_year')}{qtr.get('fiscal_period')}"
                if qtr.get("fiscal_year")
                else None
            ),
            "q_gross_margin": qtr.get("gross_margin"),
            "q_dio": qtr.get("dio"),
            "q_capex_to_dep": qtr.get("capex_to_dep"),
            "price": snap.get("price"),
            "pb_hist_percentile": snap.get("pb_hist_percentile"),
            "ev_ebitda_hist_percentile": snap.get("ev_ebitda_hist_percentile"),
        },
    }


def _select_pending_batch(
    records: list[dict[str, Any]], *, max_batch_size: int
) -> list[dict[str, Any]]:
    pending = [r for r in records if r.get("status") == "pending"]
    # 高权重硬事件优先入批，同优先级按时间由新到旧
    pending.sort(
        key=lambda r: (
            1 if r.get("high_signal") else 0,
            str(r.get("published_at") or ""),
        ),
        reverse=True,
    )
    return pending[:max_batch_size]


def triage_pending_events_for_ticker(
    config: AppConfig,
    llm_client: LlmClient | None,
    *,
    ticker: str,
    bundle: dict[str, Any],
    policy_entry: dict[str, Any],
    max_batch_size: int = 12,
    force_no_escalate: bool = False,
    output_lang: str | None = None,
    decisions_client: Any = None,
    use_decision_gate: bool = True,
) -> dict[str, Any]:
    """
    Single-ticker batch event triage and budget-gated escalation review.
    """
    norm_t = validate_ticker(ticker)
    resolved_lang = resolve_output_lang(config, explicit=output_lang)
    lang_directive = narrative_language_instruction(resolved_lang)
    all_records = load_event_inbox(config, norm_t)
    batch = _select_pending_batch(all_records, max_batch_size=max_batch_size)

    if not batch:
        return {
            "ticker": norm_t,
            "tier": policy_entry.get("tier", "watchlist"),
            "pending_before": 0,
            "triaged_count": 0,
            "remaining_pending": 0,
            "verdict_counts": {"NO_IMPACT": 0, "REINFORCES": 0, "CHALLENGES": 0},
            "challenges": [],
            "reinforces": [],
            "escalated": False,
            "escalation_gate_reason": "No pending events (0 tokens)",
            "auditor_verdict": None,
            "decision_gate": {"enabled": False, "fast_dropped": 0, "passed_through": 0},
            "llm_usage": summarize_llm_responses([]),
        }

    pending_before = sum(1 for r in all_records if r.get("status") == "pending")
    thesis_packet = build_living_thesis_packet(bundle)

    responses: list[LlmResponse] = []
    by_id: dict[str, dict[str, Any]] = {}
    passthrough_batch: list[dict[str, Any]] = list(batch)
    passthrough_meta: dict[str, dict[str, Any]] = {}
    decision_gate_stats: dict[str, Any] = {
        "enabled": False,
        "fast_dropped": 0,
        "passed_through": len(batch),
    }

    if use_decision_gate and (decisions_client is not None or config.has_decision_model()):
        gate_res = prescreen_events_with_decisions(
            config,
            ticker=norm_t,
            thesis_packet=thesis_packet,
            batch=batch,
            decisions_client=decisions_client,
        )
        responses.extend(gate_res["responses"])
        by_id.update(gate_res["fast_dropped"])
        passthrough_batch = gate_res["passthrough"]
        passthrough_meta = gate_res["passthrough_meta"]
        decision_gate_stats = gate_res["gate_stats"]

    triage_model_tag: str | None = decision_gate_stats.get("model")
    if passthrough_batch:
        if llm_client is None:
            config.require_credentials(["LLM_TRIAGE"])
            llm_client = LlmClient(config)

        triage_sys = (
            "You are a market-event thesis triage analyst.\n"
            "Evaluate each pending market event below against the company's active thesis context "
            "(downside pathways, falsification criteria, pending commitments, and financial snapshot) to "
            "determine whether the event materially alters the fundamental thesis.\n\n"
            "Constraints:\n"
            "1. Never provide buy/sell recommendations, position sizing, or price targets. Never invent figures.\n"
            "2. Classify routine news, procedural filings, and market commentary as `NO_IMPACT`; avoid exaggerating noise.\n"
            "3. `verdict` must be exactly one of: `NO_IMPACT`, `REINFORCES`, `CHALLENGES`.\n"
            "4. `severity` must be exactly one of: `NONE`, `WATCH`, `CRITICAL`.\n"
            "5. " + lang_directive + "\n"
            "6. Output strictly one valid JSON object."
        )

        events_input = [
            {
                "event_id": r["event_id"],
                "source": r.get("source"),
                "published_at": r.get("published_at"),
                "high_signal": bool(r.get("high_signal")),
                "title": r.get("title"),
                "summary": r.get("summary"),
            }
            for r in passthrough_batch
        ]
        triage_user = json.dumps(
            {
                "active_thesis_context": thesis_packet,
                "pending_events": events_input,
                "output_template": {
                    "event_assessments": [
                        {
                            "event_id": "Exact event_id from pending_events",
                            "verdict": "NO_IMPACT | REINFORCES | CHALLENGES",
                            "severity": "NONE | WATCH | CRITICAL",
                            "matched_criterion": "Matched falsification criterion, downside pathway, or commitment (empty string if none)",
                            "rationale": "1-2 concise, objective sentences explaining the assessment",
                        }
                    ]
                },
            },
            ensure_ascii=False,
            indent=2,
        )

        parsed, triage_resp = llm_client.chat_json("triage", triage_sys, triage_user, max_tokens=16384)
        responses.append(triage_resp)
        triage_model_tag = triage_resp.model_tag

        for item in parsed.get("event_assessments") or []:
            if not isinstance(item, dict):
                continue
            eid = str(item.get("event_id") or "").strip()
            if not eid:
                continue
            verdict = str(item.get("verdict") or "NO_IMPACT").strip().upper()
            if verdict not in ALLOWED_EVENT_VERDICTS:
                verdict = "NO_IMPACT"
            severity = str(item.get("severity") or "NONE").strip().upper()
            if severity not in ALLOWED_EVENT_SEVERITIES:
                severity = "WATCH" if verdict == "CHALLENGES" else "NONE"
            entry_info: dict[str, Any] = {
                "verdict": verdict,
                "severity": severity,
                "matched_criterion": str(item.get("matched_criterion") or "").strip(),
                "rationale": str(item.get("rationale") or "").strip(),
                "triage_model": triage_resp.model_tag,
            }
            if eid in passthrough_meta:
                entry_info.update(passthrough_meta[eid])
            by_id[eid] = entry_info

    now_iso = utc_now_iso()
    batch_ids = {r["event_id"] for r in batch}
    verdict_counts = {"NO_IMPACT": 0, "REINFORCES": 0, "CHALLENGES": 0}
    challenges: list[dict[str, Any]] = []
    reinforces: list[dict[str, Any]] = []

    for rec in all_records:
        eid = rec.get("event_id")
        if eid not in batch_ids:
            continue
        res_info = by_id.get(str(eid))
        if res_info is None:
            res_info = {
                "verdict": "NO_IMPACT",
                "severity": "NONE",
                "matched_criterion": "",
                "rationale": "No material thesis impact flagged during batch triage.",
                **(passthrough_meta.get(str(eid)) or {}),
            }
        rec["status"] = "triaged"
        rec["triage_result"] = {
            **res_info,
            "triage_model": res_info.get("triage_model") or triage_model_tag,
            "triaged_at": now_iso,
        }
        v = res_info["verdict"]
        verdict_counts[v] = verdict_counts.get(v, 0) + 1
        if v == "CHALLENGES":
            challenges.append(rec)
        elif v == "REINFORCES":
            reinforces.append(rec)

    updated_by_id = {
        str(r.get("event_id")): r for r in all_records if r.get("event_id") in batch_ids
    }
    with file_lock(inbox_lock_path(config, norm_t)):
        fresh_records = load_event_inbox(config, norm_t)
        merged_records = [updated_by_id.get(str(r.get("event_id")), r) for r in fresh_records]
        save_event_inbox_unlocked(config, norm_t, merged_records)
        remaining_pending = sum(1 for r in merged_records if r.get("status") == "pending")

    # Stage B：严格按预算门控决定是否升级高阶 Auditor（只审被挑战的假设，绝不重读历史全文）
    escalated = False
    auditor_verdict: dict[str, Any] | None = None
    auditor_error: str | None = None
    if not challenges:
        gate_reason = "No CHALLENGES verdicts in batch (0 escalation calls)"
    elif force_no_escalate:
        gate_reason = "Escalation disabled via --no-escalate (triage tier only)"
    else:
        allowed, gate_reason = should_escalate_ticker(
            policy_entry, bundle.get("valuation_snapshot")
        )
        if allowed:
            try:
                # 确认高阶凭据有效（注入 mock client 时跳过真实密钥检查）
                if type(llm_client) is LlmClient:
                    config.require_credentials(["LLM_AUDITOR"])
                aud_sys = (
                    "You are a senior fundamental thesis review analyst.\n"
                    "The triage tier flagged the events below as potential challenges to the company's "
                    "investment thesis or falsification criteria. Using the active thesis context and the "
                    "flagged events, render a calm, measured incremental assessment that avoids overreacting "
                    "to short-term market noise.\n\n"
                    "Constraints:\n"
                    "1. Never provide buy/sell recommendations, position sizing, or price targets. Never invent figures.\n"
                    "2. `thesis_impact_level` must be one of: `FALSE_ALARM`, `MONITOR`, `THESIS_IMPAIRED`, `KILL_TRIGGERED`.\n"
                    "3. " + lang_directive + "\n"
                    "4. Output strictly one valid JSON object."
                )
                aud_user = json.dumps(
                    {
                        "active_thesis_context": thesis_packet,
                        "challenged_events": [
                            {
                                "event_id": c["event_id"],
                                "source": c.get("source"),
                                "published_at": c.get("published_at"),
                                "title": c.get("title"),
                                "summary": c.get("summary"),
                                "triage_result": c.get("triage_result"),
                            }
                            for c in challenges
                        ],
                        "output_template": {
                            "thesis_impact_level": "FALSE_ALARM | MONITOR | THESIS_IMPAIRED | KILL_TRIGGERED",
                            "summary": "2-3 objective sentences explaining whether the events materially impair the thesis",
                            "affected_criteria": ["Names of impacted falsification criteria or downside pathways"],
                            "suggested_next_check": "One concrete primary-source filing or financial metric to verify next (no trading advice)",
                        },
                    },
                    ensure_ascii=False,
                    indent=2,
                )
                aud_parsed, aud_resp = llm_client.chat_json(
                    "auditor", aud_sys, aud_user, max_tokens=16384
                )
                responses.append(aud_resp)
                escalated = True
                lvl = str(aud_parsed.get("thesis_impact_level") or "MONITOR").strip().upper()
                if lvl not in ALLOWED_IMPACT_LEVELS:
                    lvl = "MONITOR"
                auditor_verdict = {
                    "model": aud_resp.model_tag,
                    "thesis_impact_level": lvl,
                    "summary": str(aud_parsed.get("summary") or "").strip(),
                    "affected_criteria": [
                        str(x).strip()
                        for x in (aud_parsed.get("affected_criteria") or [])
                        if str(x).strip()
                    ],
                    "suggested_next_check": str(aud_parsed.get("suggested_next_check") or "").strip(),
                }
            except Exception as exc:
                auditor_error = f"{type(exc).__name__}: {exc}"
                gate_reason = f"Auditor failed (Stage A preserved): {auditor_error}"
                get_logger("delta_monitor").warning(
                    "[%s] Stage B auditor failed (preserving Stage A triage results): %s",
                    norm_t,
                    auditor_error,
                )

    return {
        "ticker": norm_t,
        "tier": policy_entry.get("tier", "watchlist"),
        "pending_before": pending_before,
        "triaged_count": len(batch),
        "remaining_pending": remaining_pending,
        "verdict_counts": verdict_counts,
        "challenges": challenges,
        "reinforces": reinforces,
        "escalated": escalated,
        "escalation_gate_reason": gate_reason,
        "auditor_verdict": auditor_verdict,
        "auditor_error": auditor_error,
        "decision_gate": decision_gate_stats,
        "llm_usage": summarize_llm_responses(responses),
    }
