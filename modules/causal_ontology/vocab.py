"""Single Source of Truth (SSOT) for the 3-axis epistemic ontology vocabulary (RFC-009, L0).

All domain modules (`macro_ingestor`, `intel_hub`, `web_console`, future `quant_engine`)
must import controlled vocabularies and domain propagation rules from this file rather than
duplicating string whitelists or ad-hoc special cases (e.g. `if basis == "stat_world"`).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

# Axis 1: Epistemic Domain — governs causal eligibility and temporal/revision semantics.
EPISTEMIC_DOMAINS: tuple[str, ...] = ("world", "market", "mixed")

# Axis 2: Derivation Stage — governs engineering lineage & reproducibility requirements.
DERIVATION_STAGES: tuple[str, ...] = ("observed", "derived", "system_metric")

# Computation site distinguishes vendor-published math indices (e.g. VIX/OAS) from local formulas.
COMPUTATION_SITES: tuple[str, ...] = ("external", "local")

# Axis 3: Data Shape — governs capability-workshop routing and cross-asset reuse.
DATA_SHAPES: tuple[str, ...] = ("discrete_event", "scalar_ts", "ohlcv_bar", "structural_graph")

# Instrument kinds for market-domain assets (enables uniform index -> etf -> equity -> futures engines).
INSTRUMENT_KINDS: tuple[str, ...] = ("index", "etf", "equity", "futures", "spot_benchmark")

OHLCV_INSTRUMENT_KINDS: tuple[str, ...] = ("index", "etf", "equity", "futures")

ADJUSTMENT_POLICIES: tuple[str, ...] = ("split_div_adjusted", "unadjusted", "none")

CALENDAR_TYPES: tuple[str, ...] = (
    "macro_release",
    "market_trading",
    "mixed_release_and_trading",
    "event_timestamp",
    "ops_schedule",
)

# Physical bottleneck graph & company business-unit mapping vocabularies (V3.3).
NODE_KINDS: tuple[str, ...] = (
    "resource",
    "capacity",
    "process_step",
    "end_demand",
    "policy_constraint",
)

EDGE_RELATIONS: tuple[str, ...] = ("constrains", "amplifies", "substitutes", "lag_drives")

EXPOSURE_ROLES: tuple[str, ...] = (
    "beneficiary_bottleneck",
    "capacity_supplier",
    "input_cost_exposed",
    "downstream_demand",
)

# Only pure real-world facts may enter physical bottleneck causal graphs as upstream drivers.
CAUSAL_UPSTREAM_ALLOWED_DOMAINS: frozenset[str] = frozenset({"world"})

# RFC-014 provenance contract for causal graph edges & bitemporal business-unit mappings.
PACK_SCHEMA_VERSION = "2.0.0"
PROVENANCE_BASES: tuple[str, ...] = (
    "filing_disclosed",
    "contemporaneous_public",
    "analyst_inference",
)


def infer_epistemic_domain(input_domains: Iterable[str]) -> str:
    """Deterministically propagate epistemic_domain from upstream input domains.

    Rules:
      - {"world"} -> "world"
      - {"market"} -> "market"
      - Any combination containing "mixed" or both "world" and "market" -> "mixed"
    """
    normalized: set[str] = set()
    for raw in input_domains:
        dom = str(raw or "").strip().lower()
        if dom not in EPISTEMIC_DOMAINS:
            raise ValueError(
                f"Invalid input epistemic_domain {raw!r}; expected one of {EPISTEMIC_DOMAINS}"
            )
        normalized.add(dom)
    if not normalized:
        raise ValueError("input_domains must be non-empty when inferring epistemic_domain")
    if normalized == {"world"}:
        return "world"
    if normalized == {"market"}:
        return "market"
    return "mixed"


def derive_temporal_requirements(epistemic_domain: str) -> dict[str, Any]:
    """Return mandatory temporal/vintage semantics derived solely from epistemic_domain."""
    dom = str(epistemic_domain or "").strip().lower()
    if dom == "world":
        return {"requires_vintage": True, "calendar": "macro_release"}
    if dom == "market":
        return {"requires_vintage": False, "calendar": "market_trading"}
    if dom == "mixed":
        return {"requires_vintage": True, "calendar": "mixed_release_and_trading"}
    raise ValueError(
        f"Invalid epistemic_domain {epistemic_domain!r}; expected one of {EPISTEMIC_DOMAINS}"
    )
