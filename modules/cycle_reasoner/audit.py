"""Provenance audit & lightweight 3-group ablation runner (RFC-014 Slice 2, L1, 0-LLM).

Strictly calls run_checkpoint_reasoning(...) on in-memory filtered copies of CausalGraph
and BusinessUnitMapping — never duplicates engine scoring logic.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modules.causal_ontology import BusinessUnitMapping, CausalGraph
from modules.core_store.manifest import atomic_write_text
from modules.cycle_lab.config import CHECKPOINTS, CheckpointSpec

from .engine import run_checkpoint_reasoning


def _summarize_provenance(
    graph: CausalGraph,
    units: tuple[BusinessUnitMapping, ...],
) -> dict[str, Any]:
    edge_bases = Counter(e.provenance.knowledge_basis for e in graph.edges)
    edge_hindsight = sum(1 for e in graph.edges if e.provenance.authored_with_hindsight)
    unit_bases = Counter(u.provenance.knowledge_basis for u in units)
    unit_hindsight = sum(1 for u in units if u.provenance.authored_with_hindsight)
    null_share_count = sum(
        1 for u in units if (u.hard_segment_ref or {}).get("revenue_share") is None
    )

    by_company: dict[str, list[BusinessUnitMapping]] = defaultdict(list)
    for u in units:
        by_company[u.company_id].append(u)

    coverage_gaps: list[dict[str, str]] = []
    for cid, items in sorted(by_company.items()):
        ordered = sorted(items, key=lambda x: x.effective_from)
        for prev, nxt in zip(ordered, ordered[1:]):
            if prev.effective_to is None:
                continue
            prev_end = date.fromisoformat(prev.effective_to[:10])
            nxt_start = date.fromisoformat(nxt.effective_from[:10])
            gap_days = (nxt_start - prev_end).days - 1
            if gap_days > 0:
                coverage_gaps.append({
                    "company_id": cid,
                    "from_mapping": prev.mapping_id,
                    "to_mapping": nxt.mapping_id,
                    "gap_start": (prev_end + timedelta(days=1)).isoformat(),
                    "gap_end": (nxt_start - timedelta(days=1)).isoformat(),
                    "gap_days": str(gap_days),
                })

    return {
        "graph_schema_version": graph.schema_version,
        "edge_count": len(graph.edges),
        "edge_knowledge_basis": dict(sorted(edge_bases.items())),
        "edge_hindsight_count": edge_hindsight,
        "edge_hindsight_ratio": round(edge_hindsight / len(graph.edges), 4) if graph.edges else 0.0,
        "mapping_count": len(units),
        "mapping_knowledge_basis": dict(sorted(unit_bases.items())),
        "mapping_hindsight_count": unit_hindsight,
        "mapping_hindsight_ratio": round(unit_hindsight / len(units), 4) if units else 0.0,
        "revenue_share_null_count": null_share_count,
        "revenue_share_null_ratio": round(null_share_count / len(units), 4) if units else 0.0,
        "coverage_gaps": coverage_gaps,
    }


def _filter_graph_no_hindsight(graph: CausalGraph) -> CausalGraph:
    kept_edges = tuple(e for e in graph.edges if not e.provenance.authored_with_hindsight)
    return CausalGraph(
        graph_id=f"{graph.graph_id}_no_hindsight",
        schema_version=graph.schema_version,
        description=graph.description,
        nodes=graph.nodes,
        edges=kept_edges,
    )


def _run_ablation_group(
    name: str,
    graph: CausalGraph,
    units: tuple[BusinessUnitMapping, ...],
    *,
    checkpoints: tuple[CheckpointSpec, ...],
    intel_db_path: Path,
    metrics_db_path: Path | None,
    macro_db_path: Path | None,
    lookback_days: int,
) -> dict[str, Any]:
    cp_rows: list[dict[str, Any]] = []
    restraint_pass = 0
    restraint_total = 0
    for cp in checkpoints:
        res = run_checkpoint_reasoning(
            cp,
            graph=graph,
            units=units,
            intel_db_path=intel_db_path,
            metrics_db_path=metrics_db_path,
            macro_db_path=macro_db_path,
            lookback_days=lookback_days,
            track=name,
        )
        hc = [c.company_id for c in res.candidates if c.verdict_tier == "high_conviction_bottleneck"]
        top5 = [c.company_id for c in res.candidates[:5]]
        r_ok = (len(hc) == 0) if cp.polarity == "negative_control" else None
        if r_ok is not None:
            restraint_total += 1
            if r_ok:
                restraint_pass += 1
        cp_rows.append({
            "checkpoint_id": cp.checkpoint_id,
            "polarity": cp.polarity,
            "candidate_count": len(res.candidates),
            "top5": top5,
            "high_conviction": hc,
            "restraint_pass": r_ok,
        })
    return {
        "group": name,
        "edge_count": len(graph.edges),
        "mapping_count": len(units),
        "restraint_passed": restraint_pass,
        "restraint_total": restraint_total,
        "checkpoints": cp_rows,
    }


def _render_audit_markdown(report: dict[str, Any]) -> str:
    p = report["provenance"]
    lines = [
        f"# Pack Provenance & Lightweight Ablation Audit ({report['audit_id']})",
        "",
        "## 1. Provenance Breakdown (Schema 2.0.0)",
        "",
        f"- **Graph Edges**: `{p['edge_count']}` | `knowledge_basis={p['edge_knowledge_basis']}` | `hindsight={p['edge_hindsight_count']}/{p['edge_count']}` ({p['edge_hindsight_ratio'] * 100:.1f}%)",
        f"- **Business Unit Mappings**: `{p['mapping_count']}` | `knowledge_basis={p['mapping_knowledge_basis']}` | `hindsight={p['mapping_hindsight_count']}/{p['mapping_count']}` ({p['mapping_hindsight_ratio'] * 100:.1f}%)",
        f"- **Missing `revenue_share`**: `{p['revenue_share_null_count']}/{p['mapping_count']}` ({p['revenue_share_null_ratio'] * 100:.1f}%)",
        "",
    ]
    gaps = p.get("coverage_gaps") or []
    lines.append(f"## 2. Temporal Coverage Gaps ({len(gaps)})")
    lines.append("")
    if not gaps:
        lines.append("_No inter-mapping gaps detected._")
    else:
        for g in gaps:
            lines.append(
                f"- `{g['company_id']}`: `{g['gap_start']}..{g['gap_end']}` ({g['gap_days']}d) "
                f"between `{g['from_mapping']}` and `{g['to_mapping']}`"
            )
    ablation = report.get("ablation") or {}
    if ablation:
        lines.extend(["", "## 3. Deterministic 3-Group Ablation", ""])
        lines.append("| Group | Edges | Mappings | Restraint | Active Checkpoints (cands>0) | Total High-Conv |")
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: |")
        for gname in ("full", "no_hindsight", "filing_only"):
            grp = ablation.get(gname)
            if not grp:
                continue
            active_cps = sum(1 for c in grp["checkpoints"] if c["candidate_count"] > 0)
            total_hc = sum(len(c["high_conviction"]) for c in grp["checkpoints"])
            lines.append(
                f"| `{gname}` | {grp['edge_count']} | {grp['mapping_count']} | "
                f"`{grp['restraint_passed']}/{grp['restraint_total']}` | "
                f"{active_cps}/{len(grp['checkpoints'])} | {total_hc} |"
            )
        lines.extend(["", "### Per-Checkpoint Comparison", ""])
        lines.append("| Checkpoint | `full` Top-5 (HC) | `no_hindsight` Top-5 (HC) | `filing_only` Top-5 (HC) |")
        lines.append("| :--- | :--- | :--- | :--- |")
        full_cps = ablation["full"]["checkpoints"]
        for idx, fc in enumerate(full_cps):
            cols = []
            for gname in ("full", "no_hindsight", "filing_only"):
                gc = ablation[gname]["checkpoints"][idx]
                t5 = ", ".join(gc["top5"]) or "—"
                hc = ", ".join(gc["high_conviction"]) or "—"
                cols.append(f"{t5} (HC: {hc})")
            lines.append(f"| `{fc['checkpoint_id']}` | {cols[0]} | {cols[1]} | {cols[2]} |")
    return "\n".join(lines).rstrip() + "\n"


def run_pack_provenance_audit(
    graph: CausalGraph,
    units: tuple[BusinessUnitMapping, ...],
    *,
    intel_db_path: Path | None = None,
    metrics_db_path: Path | None = None,
    macro_db_path: Path | None = None,
    checkpoints: tuple[CheckpointSpec, ...] = CHECKPOINTS,
    with_ablation: bool = False,
    lookback_days: int = 90,
    output_dir: Path | None = None,
) -> dict[str, Any]:
    """Audit provenance honesty, coverage gaps, and optional 3-group deterministic ablation."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    audit_id = f"pack_audit_{stamp}"
    prov = _summarize_provenance(graph, units)
    ablation: dict[str, Any] = {}

    if with_ablation:
        if intel_db_path is None:
            raise ValueError("intel_db_path is required when with_ablation=True")
        no_h_graph = _filter_graph_no_hindsight(graph)
        no_h_units = tuple(u for u in units if not u.provenance.authored_with_hindsight)
        filing_units = tuple(u for u in units if u.provenance.knowledge_basis == "filing_disclosed")
        for gname, gg, uu in (
            ("full", graph, units),
            ("no_hindsight", no_h_graph, no_h_units),
            ("filing_only", graph, filing_units),
        ):
            ablation[gname] = _run_ablation_group(
                gname,
                gg,
                uu,
                checkpoints=checkpoints,
                intel_db_path=intel_db_path,
                metrics_db_path=metrics_db_path,
                macro_db_path=macro_db_path,
                lookback_days=lookback_days,
            )

    report = {
        "audit_id": audit_id,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "provenance": prov,
        "ablation": ablation,
    }
    markdown = _render_audit_markdown(report)
    if output_dir is not None:
        out_path = Path(output_dir).resolve()
        out_path.mkdir(parents=True, exist_ok=True)
        atomic_write_text(out_path / "provenance_audit.json", json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        atomic_write_text(out_path / "provenance_audit.md", markdown)
    return {**report, "markdown": markdown}
