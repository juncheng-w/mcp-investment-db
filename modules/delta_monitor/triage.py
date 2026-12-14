"""动态事件轻量假设撞针（Triage -> fast）与预算门控下的局部高阶裁决（Auditor -> curator）。"""

from __future__ import annotations

import json
from typing import Any

from modules.core_store import AppConfig, validate_ticker
from modules.core_store.logging_utils import utc_now_iso
from modules.qualitative_curator.llm_client import (
    LlmClient,
    LlmResponse,
    summarize_llm_responses,
)

from .events import load_event_inbox, save_event_inbox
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
) -> dict[str, Any]:
    """
    单家标的的动态事件批量撞针与局部高阶裁决：
      1. 无 pending 事件时 0 Token 跳过；
      2. Stage A（triage -> 默认 fast）：把本批新事件与活假设包批量撞针，输出 NO_IMPACT / REINFORCES / CHALLENGES；
      3. 立即将结果写回 event_inbox.jsonl 标记为 triaged（防重复计费）；
      4. Stage B（auditor -> 默认 curator）：仅当出现 CHALLENGES 且标的通过预算门控（core / 击球区）时，
         才唤醒高阶模型只对被挑战假设做局部裁决。
    """
    norm_t = validate_ticker(ticker)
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
            "escalation_gate_reason": "无待审事件（0 Token）",
            "auditor_verdict": None,
            "llm_usage": summarize_llm_responses([]),
        }

    pending_before = sum(1 for r in all_records if r.get("status") == "pending")
    thesis_packet = build_living_thesis_packet(bundle)

    if llm_client is None:
        config.require_credentials(["LLM_TRIAGE"])
        llm_client = LlmClient(config)

    triage_sys = (
        "你是美股价值投资私有数据库的动态事件撞针员（Triage）。\n"
        "你的唯一职责：把下方【本批新市场事件】逐条对照该公司的【活假设包（红队失败路径、证伪红线、未兑现承诺与硬指标）】，"
        "判断每条事件是否实质性冲击了既有投资逻辑。\n"
        "【铁律】：\n"
        "1. 严禁给出买卖建议或目标价；严禁编造事件原文或快照中不存在的数字。\n"
        "2. 绝大多数常规新闻、程序性公告、市场情绪评论应果断判为 `NO_IMPACT`，绝不夸大噪音。\n"
        "3. `verdict` 严格三选一：`NO_IMPACT`（无关/噪音）、`REINFORCES`（实质印证既有逻辑或承诺进展）、`CHALLENGES`（实质动摇假设、逼近红线或暴露新重大风险）。\n"
        "4. `severity` 严格三选一：`NONE`（无冲击）、`WATCH`（值得跟踪观察）、`CRITICAL`（重大基本面/信用/监管/客户或指引冲击）。\n"
        "5. 只输出一个合法 JSON 对象。"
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
        for r in batch
    ]
    triage_user = json.dumps(
        {
            "living_thesis_packet": thesis_packet,
            "pending_events": events_input,
            "output_template": {
                "event_assessments": [
                    {
                        "event_id": "原样返回事件 event_id",
                        "verdict": "NO_IMPACT | REINFORCES | CHALLENGES",
                        "severity": "NONE | WATCH | CRITICAL",
                        "matched_criterion": "命中的红线/失败路径/承诺关键词（无则空字符串）",
                        "rationale": "1-2 句客观中文依据",
                    }
                ]
            },
        },
        ensure_ascii=False,
        indent=2,
    )

    responses: list[LlmResponse] = []
    parsed, triage_resp = llm_client.chat_json("triage", triage_sys, triage_user, max_tokens=4096)
    responses.append(triage_resp)

    by_id: dict[str, dict[str, Any]] = {}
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
        by_id[eid] = {
            "verdict": verdict,
            "severity": severity,
            "matched_criterion": str(item.get("matched_criterion") or "").strip(),
            "rationale": str(item.get("rationale") or "").strip(),
        }

    now_iso = utc_now_iso()
    batch_ids = {r["event_id"] for r in batch}
    verdict_counts = {"NO_IMPACT": 0, "REINFORCES": 0, "CHALLENGES": 0}
    challenges: list[dict[str, Any]] = []
    reinforces: list[dict[str, Any]] = []

    for rec in all_records:
        eid = rec.get("event_id")
        if eid not in batch_ids:
            continue
        res_info = by_id.get(
            str(eid),
            {
                "verdict": "NO_IMPACT",
                "severity": "NONE",
                "matched_criterion": "",
                "rationale": "批量撞针未标记实质冲击，归档处理。",
            },
        )
        rec["status"] = "triaged"
        rec["triage_result"] = {
            **res_info,
            "triage_model": triage_resp.model_tag,
            "triaged_at": now_iso,
        }
        v = res_info["verdict"]
        verdict_counts[v] = verdict_counts.get(v, 0) + 1
        if v == "CHALLENGES":
            challenges.append(rec)
        elif v == "REINFORCES":
            reinforces.append(rec)

    save_event_inbox(config, norm_t, all_records)
    remaining_pending = sum(1 for r in all_records if r.get("status") == "pending")

    # Stage B：严格按预算门控决定是否升级高阶 Auditor（只审被挑战的假设，绝不重读历史全文）
    escalated = False
    auditor_verdict: dict[str, Any] | None = None
    if not challenges:
        gate_reason = "本批事件未触发 CHALLENGES（0 高阶调用）"
    elif force_no_escalate:
        gate_reason = "已指定 --no-escalate，停留在轻量 Triage 层"
    else:
        allowed, gate_reason = should_escalate_ticker(
            policy_entry, bundle.get("valuation_snapshot")
        )
        if allowed:
            # 确认高阶凭据有效（注入 mock client 时跳过真实密钥检查）
            if type(llm_client) is LlmClient:
                config.require_credentials(["LLM_AUDITOR"])
            aud_sys = (
                "你是美股价值投资私有数据库的首席假设复核官（Auditor）。\n"
                "轻量 Triage 模型在动态跟踪中发现下方新事件可能挑战了该公司的既有投资假设或证伪红线。\n"
                "你的唯一职责：基于【精简活假设包】与【被标记的挑战事件】，做出冷静、防过度反应的局部增量裁决。\n"
                "【铁律】：\n"
                "1. 严禁给出买卖建议、仓位建议或目标价；严禁编造数字。\n"
                "2. `thesis_impact_level` 严格四选一：`FALSE_ALARM`（虚惊一场/短线噪音）、`MONITOR`（需持续观察但尚未证伪）、`THESIS_IMPAIRED`（核心假设已实质削弱）、`KILL_TRIGGERED`（已实质触及证伪红线）。\n"
                "3. 只输出一个合法 JSON 对象。"
            )
            aud_user = json.dumps(
                {
                    "living_thesis_packet": thesis_packet,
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
                        "summary": "2-3 句客观中文裁决，阐明为何构成/不构成实质性逻辑损伤",
                        "affected_criteria": ["受影响的证伪红线或失败路径名称"],
                        "suggested_next_check": "1 句建议人类 Owner 下一步核查的具体一手证据或财报口径（严禁给买卖指令）",
                    },
                },
                ensure_ascii=False,
                indent=2,
            )
            aud_parsed, aud_resp = llm_client.chat_json(
                "auditor", aud_sys, aud_user, max_tokens=4096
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
        "llm_usage": summarize_llm_responses(responses),
    }
