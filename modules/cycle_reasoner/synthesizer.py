"""L1 blind neutral buy-side synthesizer for cycle_reasoner (RFC-010, privacy_scope='public').

Follows docs/PROMPT_ENGINEERING.md strictly:
  - Zero real 2017-2026 company names, product names, tickers, or historical case years in prompt.
  - Paired intuitive fields (`verdict_tier` + `expected_cycle_posture`) must agree deterministically.
  - Every anchored_fact_id and anchored_node_id must exist in the supplied PoT input sandbox.
  - Hard-blocks buy/sell/target-price investment advice words; rejected items fall back transparently
    to the deterministic baseline tier (`fallback_to_deterministic=True`).
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from typing import Any

from modules.core_store import AppConfig
from modules.qualitative_curator.llm_client import LlmClient

from .models import (
    CYCLE_POSTURES,
    VERDICT_TIERS,
    VERDICT_TO_POSTURE,
    CandidateScore,
    CheckpointReasoningResult,
)

_FORBIDDEN_ADVICE_RE = re.compile(
    r"\b(?:strong\s+buy|strong\s+sell|buy\s+(?:the\s+)?(?:stock|shares)|sell\s+(?:the\s+)?(?:stock|shares)|"
    r"target\s+price|price\s+target|overweight|underweight|accumulate|short\s+sell|recommend\s+buying|"
    r"recommend\s+selling|all[- ]in|load\s+up)\b",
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
      "anchored_fact_ids": ["<exact input fact_id>"],
      "anchored_node_ids": ["<exact input node_id>"],
      "thesis_summary": "<1 concise neutral factual sentence, <= 240 chars, NO buy/sell/target-price language>"
    }}
  ]
}}

Rules:
1. Return one entry per candidate entity using its EXACT `company_id`.
2. Cite ONLY `fact_id` and `node_id` values present in the input packet; never invent IDs.
3. Respect restraint flags (inventory glut, speculative-only demand, missing filings) — do NOT override a restraint trigger into `high_conviction_bottleneck`.
4. Zero hindsight: judge solely from the supplied snapshot."""


def _build_user_prompt(
    result: CheckpointReasoningResult,
    *,
    facts_context: list[dict[str, Any]],
    blind_mode: bool,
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
    cands = [
        {
            "company_id": c.company_id,
            "baseline_tier": c.verdict_tier,
            "baseline_posture": c.expected_cycle_posture,
            "composite_score": c.composite_score,
            "bottleneck_purity_score": c.bottleneck_purity_score,
            "financial_score": c.financial_score,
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
        for c in result.candidates
    ]
    facts_slim = [
        {
            "fact_id": str(f.get("fact_id") or ""),
            "wind_slug": str(f.get("wind_slug") or ""),
            "direction": str(f.get("direction_for_wind") or ""),
            "materiality": str(f.get("materiality_tier") or ""),
            "text": str(f.get("one_line_fact") or "")[:220],
        }
        for f in facts_context[:40]
    ]
    header = "Evaluation Window: RELATIVE_WINDOW (Q-1 to Q0)" if blind_mode else f"Evaluation Window: {result.window_start} to {result.window_end}"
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
    by_company: dict[str, dict[str, Any]] = {}
    rejected: list[dict[str, Any]] = []

    for entry in raw_verdicts:
        if not isinstance(entry, dict):
            rejected.append({"reason": "non_object_entry"})
            continue
        cid = str(entry.get("company_id") or "").strip()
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
        # Never allow LLM to override a deterministic restraint trigger into high_conviction_bottleneck
        if hit["verdict_tier"] == "high_conviction_bottleneck" and cand.restraint_reasons:
            rejected.append({"company_id": cand.company_id, "reason": "attempted_restraint_override"})
            merged.append(cand)
            continue
        merged.append(replace(
            cand,
            verdict_tier=hit["verdict_tier"],
            expected_cycle_posture=hit["expected_cycle_posture"],
            anchored_fact_ids=hit["anchored_fact_ids"] or cand.anchored_fact_ids,
            mounted_node_ids=hit["anchored_node_ids"] or cand.mounted_node_ids,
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
    tier: str = "auditor",
    llm_client: LlmClient | None = None,
) -> CheckpointReasoningResult:
    """Optionally refine deterministic 4-hop scores via L1 public LLM with strict gating."""
    if not result.candidates:
        return result
    client = llm_client or LlmClient(config)
    sys_prompt = build_synthesizer_system_prompt()
    user_prompt = _build_user_prompt(result, facts_context=facts_context, blind_mode=blind_mode)
    parsed, _resp = client.chat_json(
        tier, sys_prompt, user_prompt, max_tokens=8192, privacy_scope="public"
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
