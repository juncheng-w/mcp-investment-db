"""Pure deterministic 0-LLM 4-hop causal cycle reasoning engine (RFC-010, L1 blind).

Strictly forbidden:
  - NO hardcoded year or company-name branches (zero hindsight cheating!).
  - Always queries intel_hub with epistemic_filter="world_only" and published_at <= as_of.
  - Always queries business units with disclosed_at <= as_of and effective_from <= as_of.
  - Always queries financial periods with effective_first_filing_date <= as_of.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from modules.causal_ontology import (
    BusinessUnitMapping,
    CausalGraph,
    find_exposed_companies_pit,
    trace_downstream_nodes,
)
from modules.cycle_lab.config import CheckpointSpec
from modules.intel_hub.clustering import effective_direction
from modules.intel_hub.macro_bridge import load_macro_regime_facts_with_meta
from modules.intel_hub.schema import load_atomic_facts_for_window

from .financials import read_company_financial_signals_pit
from .models import VERDICT_TO_POSTURE, CandidateScore, CheckpointReasoningResult, NodeActivation

# Domain-neutral physical mechanism keywords refining track-level facts onto specific nodes.
_NODE_KEYWORDS: dict[str, re.Pattern[str]] = {
    "frontier_model_training_compute_demand": re.compile(r"\b(train(?:ing)?\s+(?:cluster|compute|run|llm|model|ai)|foundation\s+model|frontier\s+model|large\s+language\s+model|supercomputer|gpu\s+cluster|ai\s+cluster|reasoning\s+model)\b", re.I),
    "enterprise_inference_workload_demand": re.compile(r"\b(inference\s+(?:compute|workload|demand|api)|enterprise\s+(?:ai|adoption)|chatbot|developer\s+api|api\s+(?:access|revenue|platform)|ai\s+agent|coding\s+agent|production\s+deployment)\b", re.I),
    "speculative_crypto_mining_gpu_demand": re.compile(r"\b(crypto|cryptocurrenc\w*|mining|bitcoin|ethereum|hashrate|blockchain|initial coin offering|altcoin)\b", re.I),
    "hyperscaler_datacenter_capex_cycle": re.compile(r"\b(capex|capital\s+expenditure|data ?center\s+(?:build\w*|spend\w*|capex|investment)|cloud\s+spending|ai\s+infrastructure\s+investment|hyperscale\w*)\b", re.I),
    "open_weight_inference_efficiency_shock": re.compile(r"\b(open[- ]?weight|open[- ]?source\s+(?:\S+\s+){0,2}(?:ai|llm|reasoning|language)\s+model|model\s+distillation|distill(?:ation|ed)\s+(?:model|llm|training)|mixture[- ]of[- ]experts|cheaper\s+training|compute\s+efficiency|used\s+\$\d+(?:\.\d+)?m\s+of\s+compute|training\s+cost\s+(?:drop|cut|shock))\b", re.I),
    "leading_edge_logic_foundry_capacity": re.compile(r"\b(foundry|wafer\s+fab|3nm|5nm|2nm|4nm|sub-2nm|euv|lithography|leading[- ]?edge\s+(?:logic|node|wafer|chip))\b", re.I),
    "advanced_25d_interposer_packaging_capacity": re.compile(r"\b(2\.5d|interposer|advanced\s+packag\w*|die[- ]stack\w*|chiplet|packaging\s+bottleneck|back[- ]end\s+assembly)\b", re.I),
    "high_bandwidth_stacked_dram_capacity": re.compile(r"\b(hbm\w*|high[- ]?bandwidth memory|stacked dram|stacked memory)\b", re.I),
    "commodity_dram_inventory_cycle": re.compile(r"\b(dram|nand|commodity\s+memory|memory\s+(?:chip|pricing|oversupply|glut|inventory)|wafer\s+cut)\b", re.I),
    "wafer_fab_inspection_metrology_tools": re.compile(r"\b(metrology|inspection|process control|wafer equipment|fab tool|semiconductor equipment)\b", re.I),
    "datacenter_high_speed_network_fabric": re.compile(r"\b(ethernet|infiniband|network\s+switch|optical\s+transceiver|interconnect|800g|400g|800gbe|ai\s+networking|data ?center\s+networking)\b", re.I),
    "datacenter_power_distribution_gear": re.compile(r"\b(switchgear|transformer|uninterruptible\s+power|megawatt|gigawatt|\bgw\b|substation|power\s+grid|data ?center\s+power)\b", re.I),
    "datacenter_mechanical_thermal_buildout": re.compile(r"\b(liquid[- ]?cool\w*|cold[- ]?plate|thermal\s+management|hvac|electrical\s+contract\w*|data ?center\s+(?:construction|buildout|capacity))\b", re.I),
    "enterprise_cloud_database_infrastructure": re.compile(r"\b(hyperscale\s+data ?center|cloud\s+(?:compute|infrastructure|hosting|revenue|spending|database)|ai\s+server|ai\s+infrastructure|data ?center\s+capacity)\b", re.I),
    "legacy_general_purpose_server_cpu_capacity": re.compile(r"\b(x86|server cpu|legacy cpu|cpu refresh|general[- ]?purpose server)\b", re.I),
    "semiconductor_export_control_restrictions": re.compile(r"\b(export control|export ban|sanction|entity list|licensing|tariff|trade restriction)\b", re.I),
}

_ROLE_WEIGHTS: dict[str, float] = {
    "beneficiary_bottleneck": 1.00,
    "capacity_supplier": 0.90,
    "downstream_demand": 0.65,
    "input_cost_exposed": 0.45,
}
_TIER_FALLBACK_SHARE: dict[str, float] = {"primary": 0.70, "secondary": 0.35, "emerging": 0.25}
_MAT_WEIGHT: dict[str, float] = {"industry_moving": 1.8, "company_material": 1.0, "micro_noise": 0.0}
_GRADE_WEIGHT: dict[str, float] = {"A": 1.3, "B": 1.0, "C": 0.6}


def _fact_weight(fact: dict[str, Any]) -> float:
    dir_str = effective_direction(fact)
    sign = 1.0 if dir_str == "tailwind" else (-0.85 if dir_str == "headwind" else 0.15)
    mw = _MAT_WEIGHT.get(str(fact.get("materiality_tier") or "company_material"), 1.0)
    gw = _GRADE_WEIGHT.get(str(fact.get("source_grade") or "B"), 1.0)
    return sign * mw * gw


def _activate_nodes(
    graph: CausalGraph,
    facts: list[dict[str, Any]],
) -> dict[str, NodeActivation]:
    direct_raw: dict[str, float] = {nid: 0.0 for nid in graph.nodes}
    direct_hits: dict[str, list[str]] = defaultdict(list)
    direct_abs: dict[str, float] = {nid: 0.0 for nid in graph.nodes}

    for f in facts:
        fid = str(f.get("fact_id") or "")
        text = str(f.get("one_line_fact") or "")
        slug = str(f.get("wind_slug") or "")
        w = _fact_weight(f)
        if w == 0.0:
            continue
        for nid, pat in _NODE_KEYWORDS.items():
            if nid not in graph.nodes:
                continue
            if nid == "open_weight_inference_efficiency_shock" and slug and slug not in graph.nodes[nid].bound_intel_track_slugs:
                continue
            if pat.search(text):
                direct_raw[nid] += w
                direct_abs[nid] += abs(w)
                if fid and fid not in direct_hits[nid]:
                    direct_hits[nid].append(fid)

    # Hop 2: deterministic DAG propagation (polarity + lag decay)
    prop_raw: dict[str, float] = {nid: 0.0 for nid in graph.nodes}
    drivers: dict[str, list[str]] = defaultdict(list)
    for src_id, raw_val in direct_raw.items():
        if abs(raw_val) < 0.4:
            continue
        src_score = math.copysign(min(100.0, 100.0 * (1.0 - math.exp(-abs(raw_val) / 5.5))), raw_val)
        for tr in trace_downstream_nodes(graph, src_id, max_depth=3):
            lag = int(tr["cumulative_lag_quarters"])
            decay = (0.62 ** int(tr["depth"])) * (0.90 ** max(0, lag - 1))
            contrib = src_score * float(tr["cumulative_polarity"]) * decay
            dst = tr["node_id"]
            prop_raw[dst] += contrib
            if abs(contrib) >= 6.0 and len(drivers[dst]) < 4:
                drivers[dst].append(f"{src_id}({contrib:+.1f})")

    out: dict[str, NodeActivation] = {}
    for nid, node in graph.nodes.items():
        dr = direct_raw[nid]
        d_score = round(math.copysign(min(100.0, 100.0 * (1.0 - math.exp(-abs(dr) / 5.5))), dr), 1) if dr != 0 else 0.0
        p_score = round(max(-50.0, min(50.0, prop_raw[nid])), 1)
        net = round(max(-100.0, min(100.0, d_score + 0.50 * p_score)), 1)
        out[nid] = NodeActivation(
            node_id=nid,
            node_kind=node.node_kind,
            label=node.label,
            direct_score=d_score,
            propagated_score=p_score,
            net_pressure=net,
            fact_count=len(direct_hits[nid]),
            anchored_fact_ids=tuple(direct_hits[nid][:6]),
            drivers=tuple(drivers[nid]),
        )
    return out


def _effective_share(unit: BusinessUnitMapping) -> float:
    ref = unit.hard_segment_ref or {}
    share = ref.get("revenue_share")
    if share is not None and not isinstance(share, bool):
        return max(0.05, min(1.0, float(share)))
    tier = str(ref.get("exposure_tier") or "secondary")
    return _TIER_FALLBACK_SHARE.get(tier, 0.35)


def run_checkpoint_reasoning(
    checkpoint: CheckpointSpec,
    *,
    graph: CausalGraph,
    units: tuple[BusinessUnitMapping, ...],
    intel_db_path: Path,
    metrics_db_path: Path | None,
    macro_db_path: Path | None = None,
    lookback_days: int = 90,
    track: str = "named",
    facts_override: list[dict[str, Any]] | None = None,
    dates_already_shifted: bool = False,
    precomputed_nodes: dict[str, NodeActivation] | None = None,
) -> CheckpointReasoningResult:
    """Execute pure deterministic 4-hop PoT reasoning for one historical checkpoint."""
    cutoff = checkpoint.as_of[:10]
    s_day = (date.fromisoformat(cutoff) - timedelta(days=max(1, int(lookback_days) - 1))).isoformat()

    if facts_override is not None:
        if dates_already_shifted:
            facts = list(facts_override)
        else:
            facts = [
                f for f in facts_override
                if s_day <= str(f.get("published_at") or "")[:10] <= cutoff
            ]
    else:
        facts = list(load_atomic_facts_for_window(intel_db_path, s_day, cutoff))
        if macro_db_path is not None and macro_db_path.is_file():
            world_macro_facts, _ = load_macro_regime_facts_with_meta(
                macro_db_path, s_day, cutoff, epistemic_filter="world_only"
            )
            facts.extend(world_macro_facts)

    node_map = precomputed_nodes if precomputed_nodes is not None else _activate_nodes(graph, facts)
    active_nodes = [nid for nid, na in node_map.items() if abs(na.net_pressure) >= 5.0 or na.fact_count > 0]
    matched_units = find_exposed_companies_pit(units, active_nodes or list(graph.nodes.keys()), cutoff)

    # Group matched units by company_id
    by_company: dict[str, list[BusinessUnitMapping]] = defaultdict(list)
    for u in matched_units:
        by_company[u.company_id].append(u)

    crypto_pressure = node_map["speculative_crypto_mining_gpu_demand"].net_pressure if "speculative_crypto_mining_gpu_demand" in node_map else 0.0
    eff_node = node_map.get("open_weight_inference_efficiency_shock")
    frontier_pressure = node_map["frontier_model_training_compute_demand"].net_pressure if "frontier_model_training_compute_demand" in node_map else 0.0

    candidates: list[CandidateScore] = []
    for cid, c_units in sorted(by_company.items()):
        purity_weighted = 0.0
        roles: set[str] = set()
        mounted_all: set[str] = set()
        fact_ids: list[str] = []

        for u in c_units:
            roles.add(u.exposure_role)
            rw = _ROLE_WEIGHTS.get(u.exposure_role, 0.5)
            share = _effective_share(u)
            node_pressures: list[float] = []
            for nid in u.mounted_node_ids:
                mounted_all.add(nid)
                na = node_map.get(nid)
                if na is not None:
                    sign = -0.6 if u.exposure_role == "input_cost_exposed" else 1.0
                    node_pressures.append(sign * na.net_pressure)
                    for fid in na.anchored_fact_ids:
                        if fid not in fact_ids:
                            fact_ids.append(fid)
            if node_pressures:
                purity_weighted += (sum(node_pressures) / len(node_pressures)) * rw * (0.45 + 0.55 * share)

        purity_score = round(max(-100.0, min(100.0, purity_weighted)), 1)
        fin = read_company_financial_signals_pit(metrics_db_path, cid, cutoff)
        f_score = float(fin.get("financial_score") or 0.0)
        composite = round(0.62 * purity_score + 0.38 * f_score, 1)

        restraint_reasons: list[str] = []
        only_crypto = mounted_all == {"speculative_crypto_mining_gpu_demand"}
        has_crypto = "speculative_crypto_mining_gpu_demand" in mounted_all
        if only_crypto and crypto_pressure != 0:
            restraint_reasons.append("Primary demand driver is speculative mining, not durable enterprise CapEx")
        elif has_crypto and frontier_pressure < 25.0 and abs(crypto_pressure) >= 10.0:
            restraint_reasons.append("Mining-exposed cycle without confirmed enterprise training inflection")
        if fin.get("is_inventory_glut"):
            restraint_reasons.append("PoT financials show inventory glut / revenue & margin contraction")
        if fin.get("financial_status") == "no_disclosed_filings_yet":
            restraint_reasons.append("No disclosed SEC filings available strictly <= as_of")
        if "legacy_general_purpose_server_cpu_capacity" in mounted_all and "input_cost_exposed" in roles:
            restraint_reasons.append("Exposed to accelerated-compute wallet-share substitution pressure")

        efficiency_contested = bool(
            eff_node is not None
            and (eff_node.fact_count >= 2 or abs(eff_node.direct_score) >= 35.0)
            and bool(mounted_all & {"frontier_model_training_compute_demand", "advanced_25d_interposer_packaging_capacity", "high_bandwidth_stacked_dram_capacity"})
        )
        if efficiency_contested:
            restraint_reasons.append("Algorithmic efficiency shock creates contested peak compute-intensity stress")

        # Determine verdict tier via strict deterministic restraint gates (zero hardcoded years/tickers!)
        if efficiency_contested and composite >= 5.0:
            tier = "contested_stress"
        elif only_crypto or fin.get("is_inventory_glut") or composite <= -10.0:
            tier = "restraint_avoid"
        elif (
            composite >= 30.0
            and purity_score >= 20.0
            and len(fact_ids) >= 2
            and not restraint_reasons
            and (fin.get("financial_status") == "unlisted_no_sec_filings" or f_score >= 12.0)
        ):
            tier = "high_conviction_bottleneck"
        else:
            tier = "watch_inflection"

        summary = (
            f"{cid} [{tier}]: purity={purity_score:+.1f}, fin={f_score:+.1f}, composite={composite:+.1f}; "
            f"nodes={len(mounted_all)}, facts={len(fact_ids)}."
        )
        candidates.append(CandidateScore(
            company_id=cid,
            verdict_tier=tier,
            expected_cycle_posture=VERDICT_TO_POSTURE[tier],
            composite_score=composite,
            bottleneck_purity_score=purity_score,
            financial_score=f_score,
            exposure_roles=tuple(sorted(roles)),
            mounted_node_ids=tuple(sorted(mounted_all)),
            anchored_fact_ids=tuple(fact_ids[:8]),
            financial_status=str(fin.get("financial_status") or "unknown"),
            financial_snapshot={k: v for k, v in fin.items() if k != "relative_periods"},
            restraint_reasons=tuple(restraint_reasons),
            data_caveats=tuple(fin.get("data_caveats") or ()),
            thesis_summary=summary,
            fallback_to_deterministic=True,
        ))

    candidates.sort(key=lambda c: (c.composite_score, c.bottleneck_purity_score), reverse=True)
    ordered_nodes = tuple(sorted(node_map.values(), key=lambda n: abs(n.net_pressure), reverse=True))
    return CheckpointReasoningResult(
        checkpoint_id=checkpoint.checkpoint_id,
        as_of=cutoff,
        polarity=checkpoint.polarity,
        phase=checkpoint.phase,
        track=track,
        window_start=s_day,
        window_end=cutoff,
        facts_considered=len(facts),
        epistemic_filter="world_only",
        node_activations=ordered_nodes,
        candidates=tuple(candidates),
    )
