"""delta_monitor 前置零输出 Token 概率门控（基于 Google Decisions API / gemini-decision-2）。

职责边界（严守 ADR-011 L1 盲审与零误丢不变量）：
1. 仅接收公开财务快照、Layer 3 活假设包与待审市场事件，严禁读取 04_owner_notes/；
2. 仅当高置信度判定为 `NO_IMPACT` 且严重度为 `NONE` 时才快筛放行（0 生成输出 Token）；
3. 任何 `CHALLENGES`、`REINFORCES`、非 `NONE` 严重度或低置信度项全部透传给生成式 `triage`；
4. 未配置 `LLM_MODEL_DECISION` 或 Decisions 链路故障时，显式告警并无损降级回原有生成式 `triage`。
"""

from __future__ import annotations

import json
from typing import Any

from modules.core_store import AppConfig, ConfigError, get_logger
from modules.qualitative_curator.decisions_client import (
    DecisionQuestion,
    DecisionsClient,
    DecisionsClientError,
)
from modules.qualitative_curator.llm_client import LlmResponse

EVENT_FAST_DROP_MIN_PROB = 0.75
EVENT_FAST_DROP_MIN_CONFIDENCE = 0.75
KILL_SAFE_MIN_CONFIDENCE = 0.80
# 免费层 gemini-decision-2 上限为 50K TPM，单批按估算 <= 35K tokens 切分留足安全余量
MAX_EST_INPUT_TOKENS_PER_CALL = 35_000

_EVENT_VERDICT_CRITERIA: dict[str, str] = {
    "NO_IMPACT": (
        "Routine news, stock-price chatter, generic analyst commentary, procedural filings, "
        "or minor announcements that do not materially alter the fundamental business thesis, "
        "moat, failure pathways, or pending management commitments."
    ),
    "REINFORCES": (
        "Material fundamental evidence (major contract wins, demand acceleration, margin expansion, "
        "regulatory clearance, or fulfilled management commitments) that strengthens the thesis."
    ),
    "CHALLENGES": (
        "Material adverse fundamental evidence (demand deterioration, pricing/margin pressure, "
        "moat erosion, regulatory/legal sanctions, debt/liquidity stress, missed commitments, "
        "or facts approaching/triggering falsification kill criteria)."
    ),
}

_EVENT_SEVERITY_CRITERIA: dict[str, str] = {
    "NONE": "No material fundamental impact; safe to ignore.",
    "WATCH": "Noteworthy fundamental development worth tracking or citing in research notes.",
    "CRITICAL": "Major thesis-altering shock, severe guidance cut, or potential falsification trigger.",
}

_KILL_STATUS_CRITERIA: dict[str, str] = {
    "SAFE": "Current financial snapshot and signals clearly remain well within the safe side of the criterion.",
    "APPROACHING": "Metrics or signals are deteriorating toward the falsification threshold.",
    "TRIGGERED": "Current snapshot or signals clearly breach the stated falsification threshold.",
    "INSUFFICIENT_DATA": "The snapshot lacks the required metric or information to evaluate this criterion.",
}


def _estimate_tokens(text: str) -> int:
    # 保守按 ~3 字符/token 估算，兼容中英文混合文本
    return max(1, len(text) // 3)


def _chunk_events_for_tpm(
    thesis_packet: dict[str, Any],
    events_input: list[dict[str, Any]],
    *,
    max_tokens: int = MAX_EST_INPUT_TOKENS_PER_CALL,
) -> list[list[dict[str, Any]]]:
    base_toks = _estimate_tokens(json.dumps(thesis_packet, ensure_ascii=False))
    budget = max(max_tokens - base_toks - 1500, 4000)
    chunks: list[list[dict[str, Any]]] = []
    cur: list[dict[str, Any]] = []
    cur_toks = 0
    for ev in events_input:
        ev_toks = _estimate_tokens(json.dumps(ev, ensure_ascii=False)) + 80
        if cur and cur_toks + ev_toks > budget:
            chunks.append(cur)
            cur = [ev]
            cur_toks = ev_toks
        else:
            cur.append(ev)
            cur_toks += ev_toks
    if cur:
        chunks.append(cur)
    return chunks


def prescreen_events_with_decisions(
    config: AppConfig,
    *,
    ticker: str,
    thesis_packet: dict[str, Any],
    batch: list[dict[str, Any]],
    decisions_client: DecisionsClient | None = None,
    min_no_impact_prob: float = EVENT_FAST_DROP_MIN_PROB,
    min_confidence: float = EVENT_FAST_DROP_MIN_CONFIDENCE,
) -> dict[str, Any]:
    """
    对单只标的的待审事件批次执行 Decisions API 零输出概率预筛。
    返回:
      - enabled: bool
      - fast_dropped: dict[event_id, triage_result_fields]
      - passthrough: list[raw_event_record]
      - passthrough_meta: dict[event_id, decision_audit_fields]
      - responses: list[LlmResponse]
      - gate_stats: dict[str, Any]
      - degraded_reason: str | None
    """
    if not batch:
        return {
            "enabled": False,
            "fast_dropped": {},
            "passthrough": [],
            "passthrough_meta": {},
            "responses": [],
            "gate_stats": {"enabled": False, "fast_dropped": 0, "passed_through": 0},
            "degraded_reason": None,
        }

    if decisions_client is None and not config.has_decision_model():
        return {
            "enabled": False,
            "fast_dropped": {},
            "passthrough": list(batch),
            "passthrough_meta": {},
            "responses": [],
            "gate_stats": {
                "enabled": False,
                "reason": "LLM_MODEL_DECISION not configured",
                "fast_dropped": 0,
                "passed_through": len(batch),
            },
            "degraded_reason": None,
        }

    client = decisions_client or DecisionsClient(config, default_privacy_scope="public")
    events_compact = [
        {
            "idx": idx,
            "event_id": r["event_id"],
            "source": r.get("source"),
            "published_at": r.get("published_at"),
            "high_signal": bool(r.get("high_signal")),
            "title": r.get("title"),
            "summary": r.get("summary"),
        }
        for idx, r in enumerate(batch)
    ]
    rec_by_id = {str(r["event_id"]): r for r in batch}
    chunks = _chunk_events_for_tpm(thesis_packet, events_compact)

    fast_dropped: dict[str, dict[str, Any]] = {}
    passthrough: list[dict[str, Any]] = []
    passthrough_meta: dict[str, dict[str, Any]] = {}
    responses: list[LlmResponse] = []
    decision_model_tag: str | None = None

    try:
        for chunk in chunks:
            shared_input = json.dumps(
                {
                    "active_thesis_context": thesis_packet,
                    "pending_events": chunk,
                },
                ensure_ascii=False,
            )
            questions: dict[str, DecisionQuestion] = {}
            for ev in chunk:
                i = ev["idx"]
                eid = ev["event_id"]
                title = str(ev.get("title") or "")[:160]
                questions[f"ev_{i}_verdict"] = DecisionQuestion(
                    question_id=f"ev_{i}_verdict",
                    qtype="choice",
                    instructions=(
                        f"Evaluate pending event idx={i} (event_id={eid!r}, title={title!r}) "
                        f"against {ticker}'s active_thesis_context. Classify its fundamental thesis impact."
                    ),
                    criteria=_EVENT_VERDICT_CRITERIA,
                )
                questions[f"ev_{i}_severity"] = DecisionQuestion(
                    question_id=f"ev_{i}_severity",
                    qtype="choice",
                    instructions=(
                        f"Rate the fundamental severity of pending event idx={i} "
                        f"(event_id={eid!r}, title={title!r}) for {ticker}'s investment thesis."
                    ),
                    criteria=_EVENT_SEVERITY_CRITERIA,
                )

            dec_resp = client.evaluate(
                shared_input, questions, tier="decision", privacy_scope="public"
            )
            decision_model_tag = dec_resp.model_tag
            responses.append(dec_resp.to_llm_response())

            for ev in chunk:
                i = ev["idx"]
                eid = str(ev["event_id"])
                v_ans = dec_resp.answers.get(f"ev_{i}_verdict")
                s_ans = dec_resp.answers.get(f"ev_{i}_severity")
                if v_ans is None or s_ans is None:
                    passthrough.append(rec_by_id[eid])
                    passthrough_meta[eid] = {
                        "gate_action": "escalated_to_triage",
                        "decision_model": dec_resp.model_tag,
                        "decision_probabilities": None,
                        "decision_confidence": None,
                    }
                    continue

                v_choice = str(v_ans.choice or "").strip().upper()
                s_choice = str(s_ans.choice or "").strip().upper()
                p_no_impact = float(v_ans.probabilities.get("NO_IMPACT", 0.0))
                conf = float(v_ans.confidence)
                s_p_none = float(s_ans.probabilities.get("NONE", 0.0)) if s_ans.probabilities else 1.0
                s_conf = float(s_ans.confidence)
                probs_rounded = {k: round(float(v), 4) for k, v in v_ans.probabilities.items()}
                src_name = str(ev.get("source") or "").strip().lower()
                is_auto_rss = src_name in ("yahoo_rss", "rss_auto", "")

                can_fast_drop = (
                    is_auto_rss
                    and v_choice == "NO_IMPACT"
                    and s_choice == "NONE"
                    and p_no_impact >= min_no_impact_prob
                    and conf >= min_confidence
                    and s_p_none >= min_no_impact_prob
                    and s_conf >= min_confidence
                )
                if can_fast_drop:
                    fast_dropped[eid] = {
                        "verdict": "NO_IMPACT",
                        "severity": "NONE",
                        "matched_criterion": "",
                        "rationale": (
                            f"Screened as routine/no fundamental thesis impact by Decisions gate "
                            f"(P(NO_IMPACT)={p_no_impact:.2f}, confidence={conf:.2f})."
                        ),
                        "triage_model": dec_resp.model_tag,
                        "gate_action": "fast_dropped",
                        "decision_model": dec_resp.model_tag,
                        "decision_probabilities": probs_rounded,
                        "decision_confidence": round(conf, 4),
                    }
                else:
                    passthrough.append(rec_by_id[eid])
                    passthrough_meta[eid] = {
                        "gate_action": "escalated_to_triage",
                        "decision_model": dec_resp.model_tag,
                        "decision_probabilities": probs_rounded,
                        "decision_confidence": round(conf, 4),
                    }
    except (DecisionsClientError, ConfigError, ValueError) as exc:
        reason = f"{type(exc).__name__}: {exc}"
        get_logger("delta_monitor").warning(
            "[%s] Decisions 预筛门控不可用，无损降级至生成式 triage: %s",
            ticker,
            reason,
        )
        return {
            "enabled": False,
            "fast_dropped": {},
            "passthrough": list(batch),
            "passthrough_meta": {},
            "responses": responses,
            "gate_stats": {
                "enabled": False,
                "degraded_reason": reason,
                "fast_dropped": 0,
                "passed_through": len(batch),
            },
            "degraded_reason": reason,
        }

    return {
        "enabled": True,
        "fast_dropped": fast_dropped,
        "passthrough": passthrough,
        "passthrough_meta": passthrough_meta,
        "responses": responses,
        "gate_stats": {
            "enabled": True,
            "model": decision_model_tag,
            "chunks": len(chunks),
            "fast_dropped": len(fast_dropped),
            "passed_through": len(passthrough),
        },
        "degraded_reason": None,
    }


def prescreen_kill_criteria_with_decisions(
    config: AppConfig,
    *,
    ticker: str,
    archetype: str | None,
    compact_snapshot: dict[str, Any],
    detected_signals: list[dict[str, Any]],
    kill_criteria: list[dict[str, Any]],
    pending_promises: list[dict[str, Any]],
    decisions_client: DecisionsClient | None = None,
    min_confidence: float = KILL_SAFE_MIN_CONFIDENCE,
) -> dict[str, Any]:
    """
    对证伪红线清单执行 Decisions 零输出预筛：
    仅当全部红线均以高置信度判为 SAFE 或 INSUFFICIENT_DATA 时才提前早停；
    否则返回 early_exit=False 交由既有生成式 triage/auditor 深入核查。
    """
    if not kill_criteria or (decisions_client is None and not config.has_decision_model()):
        return {"early_exit": False, "responses": [], "evaluations": [], "model": None}

    client = decisions_client or DecisionsClient(config, default_privacy_scope="public")
    shared_input = json.dumps(
        {
            "ticker": ticker,
            "archetype": archetype,
            "detected_signals": detected_signals,
            "current_snapshot": compact_snapshot,
            "kill_criteria": kill_criteria,
            "pending_promises": pending_promises,
        },
        ensure_ascii=False,
    )
    questions: dict[str, DecisionQuestion] = {}
    for idx, crit in enumerate(kill_criteria):
        metric = str(crit.get("metric_or_event") or "")
        thresh = str(crit.get("threshold") or "")
        questions[f"kc_{idx}"] = DecisionQuestion(
            question_id=f"kc_{idx}",
            qtype="choice",
            instructions=(
                f"Evaluate falsification criterion #{idx} for {ticker}: "
                f"metric_or_event={metric!r}, threshold={thresh!r}. "
                "Classify its current status strictly from the snapshot and signals."
            ),
            criteria=_KILL_STATUS_CRITERIA,
        )

    try:
        dec_resp = client.evaluate(
            shared_input, questions, tier="decision", privacy_scope="public"
        )
    except (DecisionsClientError, ConfigError, ValueError) as exc:
        get_logger("delta_monitor").warning(
            "[%s] 红线 Decisions 预筛不可用，降级回生成式 triage: %s",
            ticker,
            exc,
        )
        return {"early_exit": False, "responses": [], "evaluations": [], "model": None}

    responses = [dec_resp.to_llm_response()]
    evaluations: list[dict[str, Any]] = []
    all_safe = True
    for idx, crit in enumerate(kill_criteria):
        ans = dec_resp.answers.get(f"kc_{idx}")
        if ans is None:
            all_safe = False
            break
        status = str(ans.choice or "").strip().upper()
        conf = float(ans.confidence)
        status_prob = float(ans.probabilities.get(status, 0.0)) if ans.probabilities else conf
        if status not in ("SAFE", "INSUFFICIENT_DATA") or conf < min_confidence or status_prob < min_confidence:
            all_safe = False
            break
        evaluations.append(
            {
                "metric_or_event": str(crit.get("metric_or_event") or ""),
                "threshold": str(crit.get("threshold") or ""),
                "status": status,
                "evidence_note": (
                    f"Decisions pre-screen confirmed {status} "
                    f"(confidence={conf:.2f}, model={dec_resp.model_tag})."
                ),
            }
        )

    return {
        "early_exit": all_safe and len(evaluations) == len(kill_criteria),
        "responses": responses,
        "evaluations": evaluations if all_safe else [],
        "model": dec_resp.model_tag,
    }
