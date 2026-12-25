"""Data models and SSOT enums for L1 cycle_reasoner (RFC-010, V3.3)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

VERDICT_TIERS: tuple[str, ...] = (
    "high_conviction_bottleneck",
    "watch_inflection",
    "contested_stress",
    "restraint_avoid",
)

CYCLE_POSTURES: tuple[str, ...] = ("advance", "wait", "stress_test", "avoid")

VERDICT_TO_POSTURE: dict[str, str] = {
    "high_conviction_bottleneck": "advance",
    "watch_inflection": "wait",
    "contested_stress": "stress_test",
    "restraint_avoid": "avoid",
}


@dataclass(frozen=True)
class NodeActivation:
    """Hop 1 + Hop 2 physical bottleneck node score state at one PoT checkpoint."""

    node_id: str
    node_kind: str
    label: str
    direct_score: float
    propagated_score: float
    net_pressure: float
    fact_count: int
    anchored_fact_ids: tuple[str, ...] = ()
    drivers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["anchored_fact_ids"] = list(self.anchored_fact_ids)
        d["drivers"] = list(self.drivers)
        return d


@dataclass(frozen=True)
class CandidateScore:
    """Hop 3 + Hop 4 company reasoning card anchored strictly to PoT facts, nodes & filings."""

    company_id: str
    verdict_tier: str
    expected_cycle_posture: str
    composite_score: float
    bottleneck_purity_score: float
    financial_score: float
    exposure_roles: tuple[str, ...]
    mounted_node_ids: tuple[str, ...]
    anchored_fact_ids: tuple[str, ...]
    financial_status: str
    financial_snapshot: dict[str, Any]
    restraint_reasons: tuple[str, ...] = ()
    data_caveats: tuple[str, ...] = ()
    thesis_summary: str = ""
    fallback_to_deterministic: bool = True

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("exposure_roles", "mounted_node_ids", "anchored_fact_ids", "restraint_reasons", "data_caveats"):
            d[k] = list(d[k])
        return d


@dataclass(frozen=True)
class CheckpointReasoningResult:
    """Complete auditable 4-hop output for a single historical checkpoint."""

    checkpoint_id: str
    as_of: str
    polarity: str
    phase: str
    track: str  # "named" | "blind"
    window_start: str
    window_end: str
    facts_considered: int
    epistemic_filter: str
    node_activations: tuple[NodeActivation, ...]
    candidates: tuple[CandidateScore, ...]
    llm_synthesis_used: bool = False
    rejected_llm_entries: tuple[dict[str, Any], ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "checkpoint_id": self.checkpoint_id,
            "as_of": self.as_of,
            "polarity": self.polarity,
            "phase": self.phase,
            "track": self.track,
            "window_start": self.window_start,
            "window_end": self.window_end,
            "facts_considered": self.facts_considered,
            "epistemic_filter": self.epistemic_filter,
            "node_activations": [n.to_dict() for n in self.node_activations],
            "candidates": [c.to_dict() for c in self.candidates],
            "llm_synthesis_used": self.llm_synthesis_used,
            "rejected_llm_entries": list(self.rejected_llm_entries),
        }
