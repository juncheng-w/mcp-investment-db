"""Version-controlled pack loaders & PoT coverage auditor for modules/cycle_reasoner (L1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from modules.causal_ontology import (
    BusinessUnitMapping,
    CausalGraph,
    load_business_units,
    load_causal_graph,
    query_company_units_pit,
)
from modules.cycle_lab.config import ALL_LAB_TICKERS, CHECKPOINTS, UNLISTED_INTEL_ENTITIES
from modules.macro_ingestor.registry import load_catalog

PACKS_DIR = Path(__file__).resolve().parent / "packs"
DEFAULT_GRAPH_PATH = PACKS_DIR / "compute_cycle_graph.json"
DEFAULT_UNITS_PATH = PACKS_DIR / "ai_cycle_business_units.json"


def _macro_domains() -> dict[str, str]:
    return {cid: defn.epistemic_domain for cid, defn in load_catalog().items()}


def load_default_causal_graph(path: Path | None = None) -> CausalGraph:
    """Load and hard-validate the company-free physical bottleneck DAG pack."""
    target = Path(path) if path is not None else DEFAULT_GRAPH_PATH
    return load_causal_graph(target, macro_series_domains=_macro_domains())


def load_default_business_units(
    graph: CausalGraph | None = None,
    path: Path | None = None,
) -> tuple[BusinessUnitMapping, ...]:
    """Load and validate the 12+3 bitemporal business-unit mapping pack against CausalGraph."""
    eff_graph = graph if graph is not None else load_default_causal_graph()
    target = Path(path) if path is not None else DEFAULT_UNITS_PATH
    return load_business_units(target, graph=eff_graph)


def audit_packs_across_checkpoints(
    graph: CausalGraph | None = None,
    units: tuple[BusinessUnitMapping, ...] | None = None,
) -> dict[str, Any]:
    """Audit PoT visibility across all 8 Cycle Lab checkpoints & 12+3 entities."""
    g = graph if graph is not None else load_default_causal_graph()
    u = units if units is not None else load_default_business_units(g)
    all_ids = [*ALL_LAB_TICKERS, *(x["entity_id"] for x in UNLISTED_INTEL_ENTITIES)]

    cp_reports: list[dict[str, Any]] = []
    for cp in CHECKPOINTS:
        visible_companies: dict[str, list[str]] = {}
        for cid in all_ids:
            hits = query_company_units_pit(u, cid, cp.as_of)
            if hits:
                visible_companies[cid] = [h.mapping_id for h in hits]
        cp_reports.append({
            "checkpoint_id": cp.checkpoint_id,
            "as_of": cp.as_of,
            "polarity": cp.polarity,
            "visible_entity_count": len(visible_companies),
            "visible_entities": visible_companies,
        })
    return {
        "graph_id": g.graph_id,
        "node_count": len(g.nodes),
        "edge_count": len(g.edges),
        "mapping_count": len(u),
        "checkpoints": cp_reports,
    }
