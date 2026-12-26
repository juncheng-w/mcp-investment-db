"""L1 blind neutral buy-side synthesizer for cycle_reasoner (RFC-010, privacy_scope='public').

Follows docs/PROMPT_ENGINEERING.md strictly:
  - Zero real 2017-2026 company names, product names, tickers, or historical case years in prompt.
  - Paired intuitive fields (`verdict_tier` + `expected_cycle_posture`) must agree deterministically.
  - Every anchored_fact_id and anchored_node_id must be non-empty and exist in the PoT input sandbox.
  - Hard-blocks EN/ZH buy/sell/target-price investment advice words; rejected items fall back
    transparently to the deterministic baseline tier (`fallback_to_deterministic=True`).
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

from modules.core_store import AppConfig
from modules.intel_hub.clustering import effective_direction
from modules.qualitative_curator.llm_client import LlmClient

from .models import (
    CYCLE_POSTURES,
    VERDICT_TIERS,
    VERDICT_TO_POSTURE,
    CandidateScore,
    CheckpointReasoningResult,
)

_FORBIDDEN_ADVICE_RE = re.compile(
    r"(?:\b(?:strong\s+buy|strong\s+sell|buy\s+now|sell\s+now|buy\s+rating|sell\s+rating|"
    r"buy\s+(?:the\s+)?(?:stock|shares)|sell\s+(?:the\s+)?(?:stock|shares)|"
    r"target\s+price|price\s+target|price\s+objective|fair\s+value|overweight|underweight|"
    r"outperform|underperform|accumulate|add\s+position|trim\s+position|go\s+long|go\s+short|"
    r"short\s+sell|recommend\s+buying|recommend\s+selling|all[- ]in|load\s+up)\b|"
    r"买入|卖出|目标价|加仓|减仓|强烈推荐|抄底|做空)",
    re.IGNORECASE,
)


def build_synthesizer_system_prompt() -> str:
    tiers_txt = "|".join(VERDICT_TIERS)
    postures_txt = "|".join(CYCLE_POSTURES)
    return f"""You are a neutral buy-side industrial-cycle research analyst auditing a 4-hop Point-in-Time evidence packet.

Your job is strictly analytical (NEVER give buy/sell advice, position sizes, or price targets).
For each candidate entity in the packet, return a structured research-priority verdict grounded ONLY in the supplied physical nodes, atomic fact IDs, and disclosed financial snapshots.

Required pairing invariant (no exceptions):
- `high_conviction_bottleneck` <-> `expected_cycle_posture="advance"` (durable physical bottleneck + verified PoT financial strength/inflection + zero restraint triggers)
- `watch_inflection`           <-> `expected_cycle_posture="wait"` (early signal, incomplete disclosure, or mixed financial confirmation)
- `contested_stress`           <-> `expected_cycle_posture="stress_test"` (material two-sided shock or efficiency tension requiring red-team scrutiny)
- `restraint_avoid`            <-> `expected_cycle_posture="avoid"` (speculative demand distortion, severe inventory glut, or dominant negative headwind)

Output JSON schema:
{{
  "verdicts": [
    {{
      "company_id": "<exact input company_id>",
      "verdict_tier": "{tiers_txt}",
      "expected_cycle_posture": "{postures_txt}",
      "anchored_fact_ids": ["<at least one exact input fact_id>"],
      "anchored_node_ids": ["<at least one exact input node_id>"],
      "thesis_summary": "<1 concise neutral factual sentence, <= 240 chars, NO buy/sell/target-price language>"
    }}
  ]
}}

Rules:
1. Return one entry per candidate entity using its EXACT `company_id`.
2. Cite non-empty `fact_id` and `node_id` values present in the input packet; never invent IDs.
3. Respect restraint flags (inventory glut, speculative-only demand, missing filings) — do NOT override a restraint trigger into `high_conviction_bottleneck`.
4. Zero hindsight: judge solely from the supplied snapshot."""


def _select_facts_for_prompt(
    result: CheckpointReasoningResult,
    facts_context: list[dict[str, Any]],
    limit: int = 40,
) -> list[dict[str, Any]]:
    anchored: set[str] = set()
    for c in result.candidates:
        anchored.update(c.anchored_fact_ids)
    mat_rank = {"industry_moving": 0, "company_material": 1, "micro_noise": 2}
    ordered = sorted(
        facts_context,
        key=lambda f: (
            0 if str(f.get("fact_id") or "") in anchored else 1,
            mat_rank.get(str(f.get("materiality_tier") or "company_material"), 1),
        ),
    )
    return ordered[:limit]


def _build_user_prompt(
    result: CheckpointReasoningResult,
    *,
    facts_context: list[dict[str, Any]],
    blind_mode: bool,
    include_baseline: bool = True,
) -> str:
    top_nodes = [
        {
            "node_id": n.node_id,
            "kind": n.node_kind,
            "label": n.label,
            "net_pressure": n.net_pressure,
            "direct_score": n.direct_score,
            "propagated_score": n.propagated_score,
            "drivers": list(n.drivers[:3]),
        }
        for n in result.node_activations[:12]
    ]
    cands: list[dict[str, Any]] = []
    for c in result.candidates:
        item: dict[str, Any] = {
            "company_id": c.company_id,
            "exposure_roles": list(c.exposure_roles),
            "mounted_node_ids": list(c.mounted_node_ids),
            "anchored_fact_ids": list(c.anchored_fact_ids),
            "financial_status": c.financial_status,
            "revenue_yoy": c.financial_snapshot.get("revenue_yoy"),
            "gross_margin_delta": c.financial_snapshot.get("gross_margin_delta"),
            "dio_yoy_delta": c.financial_snapshot.get("dio_yoy_delta"),
            "roic": c.financial_snapshot.get("roic"),
            "is_inventory_glut": c.financial_snapshot.get("is_inventory_glut"),
            "restraint_reasons": list(c.restraint_reasons),
        }
        if include_baseline:
            item["baseline_tier"] = c.verdict_tier
            item["baseline_posture"] = c.expected_cycle_posture
            item["composite_score"] = c.composite_score
            item["bottleneck_purity_score"] = c.bottleneck_purity_score
            item["financial_score"] = c.financial_score
        cands.append(item)
    chosen_facts = _select_facts_for_prompt(result, facts_context, limit=40)
    facts_slim = [
        {
            "fact_id": str(f.get("fact_id") or ""),
            "wind_slug": str(f.get("wind_slug") or ""),
            "direction": effective_direction(f),
            "materiality": str(f.get("materiality_tier") or ""),
            "text": str(f.get("one_line_fact") or "")[:220],
        }
        for f in chosen_facts
    ]
    header = (
        "Evaluation Window: RELATIVE_WINDOW (Q-1 to Q0)"
        if blind_mode
        else f"Evaluation Window: {result.window_start} to {result.window_end}"
    )
    return (
        f"{header}\n"
        f"Epistemic Filter: {result.epistemic_filter}\n\n"
        f"PHYSICAL_NODES:\n{json.dumps(top_nodes, ensure_ascii=False, indent=2)}\n\n"
        f"FACTS_SAMPLE:\n{json.dumps(facts_slim, ensure_ascii=False, indent=2)}\n\n"
        f"CANDIDATES:\n{json.dumps(cands, ensure_ascii=False, indent=2)}"
    )


def validate_llm_verdicts(
    result: CheckpointReasoningResult,
    raw_verdicts: list[dict[str, Any]],
    *,
    allowed_fact_ids: set[str],
) -> tuple[tuple[CandidateScore, ...], tuple[dict[str, Any], ...]]:
    """Deterministically validate LLM verdicts and fall back to baseline on any violation."""
    allowed_node_ids = {n.node_id for n in result.node_activations}
    known_companies = {c.company_id for c in result.candidates}
    by_company: dict[str, dict[str, Any]] = {}
    seen_companies: set[str] = set()
    rejected: list[dict[str, Any]] = []

    for entry in raw_verdicts:
        if not isinstance(entry, dict):
            rejected.append({"reason": "non_object_entry"})
            continue
        cid = str(entry.get("company_id") or "").strip()
        if cid not in known_companies:
            rejected.append({"company_id": cid, "reason": "unknown_company_id"})
            continue
        if cid in seen_companies:
            rejected.append({"company_id": cid, "reason": "duplicate_company_id"})
            continue
        seen_companies.add(cid)

        tier = str(entry.get("verdict_tier") or "").strip()
        posture = str(entry.get("expected_cycle_posture") or "").strip()
        summary = str(entry.get("thesis_summary") or "").strip()
        fids = [str(x).strip() for x in (entry.get("anchored_fact_ids") or []) if str(x).strip()]
        nids = [str(x).strip() for x in (entry.get("anchored_node_ids") or []) if str(x).strip()]

        if tier not in VERDICT_TIERS or posture not in CYCLE_POSTURES:
            rejected.append({"company_id": cid, "reason": f"invalid_enum:{tier}/{posture}"})
            continue
        if VERDICT_TO_POSTURE[tier] != posture:
            rejected.append({"company_id": cid, "reason": f"posture_mismatch:{tier}!={posture}"})
            continue
        if allowed_fact_ids and not fids:
            rejected.append({"company_id": cid, "reason": "missing_anchored_fact_ids"})
            continue
        if not nids:
            rejected.append({"company_id": cid, "reason": "missing_anchored_node_ids"})
            continue
        bad_fids = [f for f in fids if f not in allowed_fact_ids]
        if bad_fids:
            rejected.append({"company_id": cid, "reason": f"hallucinated_fact_ids:{bad_fids[:3]}"})
            continue
        bad_nids = [n for n in nids if n not in allowed_node_ids]
        if bad_nids:
            rejected.append({"company_id": cid, "reason": f"hallucinated_node_ids:{bad_nids[:3]}"})
            continue
        if _FORBIDDEN_ADVICE_RE.search(summary):
            rejected.append({"company_id": cid, "reason": "forbidden_investment_advice_language"})
            continue
        by_company[cid] = {
            "verdict_tier": tier,
            "expected_cycle_posture": posture,
            "anchored_fact_ids": tuple(fids[:8]),
            "anchored_node_ids": tuple(nids[:8]),
            "thesis_summary": summary[:260],
        }

    merged: list[CandidateScore] = []
    for cand in result.candidates:
        hit = by_company.get(cand.company_id)
        if hit is None:
            merged.append(cand)
            continue
        if hit["verdict_tier"] == "high_conviction_bottleneck" and cand.restraint_reasons:
            rejected.append({"company_id": cand.company_id, "reason": "attempted_restraint_override"})
            merged.append(cand)
            continue
        merged.append(replace(
            cand,
            verdict_tier=hit["verdict_tier"],
            expected_cycle_posture=hit["expected_cycle_posture"],
            anchored_fact_ids=hit["anchored_fact_ids"],
            mounted_node_ids=hit["anchored_node_ids"],
            thesis_summary=hit["thesis_summary"] or cand.thesis_summary,
            fallback_to_deterministic=False,
        ))
    return tuple(merged), tuple(rejected)


def synthesize_checkpoint_verdicts(
    config: AppConfig,
    result: CheckpointReasoningResult,
    *,
    facts_context: list[dict[str, Any]],
    blind_mode: bool = False,
    include_baseline: bool = True,
    tier: str = "auditor",
    llm_client: LlmClient | None = None,
) -> CheckpointReasoningResult:
    """Optionally refine deterministic 4-hop scores via L1 public LLM with strict gating."""
    if not result.candidates:
        return result
    client = llm_client or LlmClient(config)
    sys_prompt = build_synthesizer_system_prompt()
    user_prompt = _build_user_prompt(
        result,
        facts_context=facts_context,
        blind_mode=blind_mode,
        include_baseline=include_baseline,
    )
    parsed, _resp = client.chat_json(
        tier, sys_prompt, user_prompt, max_tokens=32768, privacy_scope="public"
    )
    raw_verdicts = parsed.get("verdicts") if isinstance(parsed, dict) and isinstance(parsed.get("verdicts"), list) else []
    allowed_fids = {str(f.get("fact_id") or "") for f in facts_context if f.get("fact_id")}
    for c in result.candidates:
        allowed_fids.update(c.anchored_fact_ids)
    merged, rejected = validate_llm_verdicts(result, raw_verdicts, allowed_fact_ids=allowed_fids)
    return replace(
        result,
        candidates=merged,
        llm_synthesis_used=True,
        rejected_llm_entries=rejected,
    )
