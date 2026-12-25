"""Read-only CLI for inspecting & validating RFC-009 causal graphs and business units (L0)."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from modules.macro_ingestor.registry import load_catalog

from .business_units import (
    find_exposed_companies_pit,
    load_business_units,
    query_company_units_pit,
)
from .graph import load_causal_graph


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m modules.causal_ontology")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("inspect-catalog", help="Show RFC-009 3-axis ontology summary of macro catalog")

    p_val = sub.add_parser("validate-graph", help="Validate a physical bottleneck CausalGraph JSON")
    p_val.add_argument("path", help="Path to graph JSON file")

    p_pit = sub.add_parser("pit-units", help="Query PoT company business units from JSON")
    p_pit.add_argument("path", help="Path to business-unit mappings JSON")
    p_pit.add_argument("--graph", help="Optional CausalGraph JSON to cross-check node IDs")
    p_pit.add_argument("--as-of", required=True, help="Point-in-Time cutoff YYYY-MM-DD")
    p_pit.add_argument("--company", help="Filter by Ticker or unlisted:<Name>")
    p_pit.add_argument("--node", help="Reverse-lookup by PhysicalNode ID")

    args = parser.parse_args(argv)
    domains = {cid: d.epistemic_domain for cid, d in load_catalog().items()}

    if args.cmd == "inspect-catalog":
        cat = load_catalog()
        summary = [
            {"canonical_id": cid, **defn.ontology_dict()}
            for cid, defn in cat.items()
        ]
        print(json.dumps({"count": len(summary), "series": summary}, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "validate-graph":
        graph = load_causal_graph(Path(args.path), macro_series_domains=domains)
        print(json.dumps({
            "status": "ok",
            "graph_id": graph.graph_id,
            "nodes": len(graph.nodes),
            "edges": len(graph.edges),
        }, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "pit-units":
        graph = load_causal_graph(Path(args.graph), macro_series_domains=domains) if args.graph else None
        units = load_business_units(Path(args.path), graph=graph)
        if args.company:
            hits = query_company_units_pit(units, args.company, args.as_of)
        elif args.node:
            hits = find_exposed_companies_pit(units, [args.node], args.as_of)
        else:
            hits = [u for u in units if u.disclosed_at <= args.as_of and u.effective_from <= args.as_of and (u.effective_to is None or u.effective_to >= args.as_of)]
        print(json.dumps({"as_of": args.as_of, "count": len(hits), "units": [u.to_dict() for u in hits]}, ensure_ascii=False, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
