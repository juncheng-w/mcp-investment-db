"""Company-free physical bottleneck DAG loader & three hard validation gates (RFC-009, L0).

Hard gates enforced on every graph:
  1. `world`-only gate: every PhysicalNode must have `epistemic_domain == 'world'`, and every
     bound series_id must exist in macro_catalog with `epistemic_domain == 'world'`.
  2. Anonymous guard: node_id / label / description may NOT mention registered company names
     or stock tickers (checked with delimiter-normalized word boundaries).
  3. Strict DAG acyclicity: Kahn topological sort rejects self-loops and directed cycles.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .models import OntologyValidationError
from .vocab import CAUSAL_UPSTREAM_ALLOWED_DOMAINS, EDGE_RELATIONS, NODE_KINDS

_NODE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,80}$")

DEFAULT_FORBIDDEN_COMPANY_TOKENS: tuple[str, ...] = (
    "nvda", "nvidia",
    "tsm", "tsmc", "taiwan semiconductor",
    "amd", "advanced micro devices",
    "intc", "intel",
    "avgo", "broadcom",
    "mu", "micron",
    "googl", "goog", "google", "alphabet",
    "msft", "microsoft",
    "orcl", "oracle",
    "klac", "kla",
    "etn", "eaton",
    "fix", "comfort systems",
    "asml",
    "aapl", "apple",
    "amzn", "amazon",
    "meta",
    "openai", "anthropic", "sk hynix", "hynix", "samsung",
)


def _normalize_text(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(raw or "").lower()).strip()


def _compile_forbidden_patterns(extra_tokens: Iterable[str] | None = None) -> list[tuple[str, re.Pattern[str]]]:
    tokens = list(DEFAULT_FORBIDDEN_COMPANY_TOKENS)
    if extra_tokens:
        tokens.extend(extra_tokens)
    patterns: list[tuple[str, re.Pattern[str]]] = []
    seen: set[str] = set()
    for raw in tokens:
        norm = _normalize_text(raw)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        escaped = re.escape(norm)
        patterns.append((norm, re.compile(rf"(?<![a-z0-9]){escaped}(?:s)?(?![a-z0-9])")))
    return patterns


@dataclass(frozen=True)
class PhysicalNode:
    """Anonymous real-world physical/policy bottleneck node (strictly world domain)."""

    node_id: str
    node_kind: str
    label: str
    unit: str = ""
    epistemic_domain: str = "world"
    data_shape: str = "structural_graph"
    bound_series_ids: tuple[str, ...] = ()
    bound_intel_track_slugs: tuple[str, ...] = ()
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["bound_series_ids"] = list(self.bound_series_ids)
        d["bound_intel_track_slugs"] = list(self.bound_intel_track_slugs)
        return d


@dataclass(frozen=True)
class CausalEdge:
    """Directed physical causal propagation edge between two PhysicalNodes."""

    edge_id: str
    from_node_id: str
    to_node_id: str
    relation: str
    polarity: int = 1
    typical_lag_quarters: int = 0
    mechanism_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CausalGraph:
    """Validated company-free physical bottleneck DAG pack."""

    graph_id: str
    schema_version: str
    nodes: dict[str, PhysicalNode]
    edges: tuple[CausalEdge, ...]
    description: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "graph_id": self.graph_id,
            "schema_version": self.schema_version,
            "description": self.description,
            "nodes": [n.to_dict() for n in self.nodes.values()],
            "edges": [e.to_dict() for e in self.edges],
        }


def _check_node_anonymity(node: PhysicalNode, patterns: list[tuple[str, re.Pattern[str]]]) -> None:
    fields = (
        ("node_id", node.node_id),
        ("label", node.label),
        ("description", node.description),
    )
    for fname, raw in fields:
        norm = _normalize_text(raw)
        if not norm:
            continue
        for token, pat in patterns:
            if pat.search(norm):
                raise OntologyValidationError(
                    f"PhysicalNode {node.node_id!r} field {fname!r} violates anonymous guard: "
                    f"forbidden company/ticker token {token!r}"
                )


def validate_causal_graph(
    graph: CausalGraph,
    *,
    macro_series_domains: Mapping[str, str] | None = None,
    forbidden_company_tokens: Iterable[str] | None = None,
) -> CausalGraph:
    """Enforce world-only series binding, company anonymity, and strict DAG acyclicity."""
    if not str(graph.graph_id or "").strip():
        raise OntologyValidationError("CausalGraph.graph_id must be non-empty")
    if not graph.nodes:
        raise OntologyValidationError("CausalGraph must contain at least one PhysicalNode")

    patterns = _compile_forbidden_patterns(forbidden_company_tokens)
    for nid, node in graph.nodes.items():
        if nid != node.node_id or not _NODE_ID_RE.fullmatch(node.node_id):
            raise OntologyValidationError(f"Invalid PhysicalNode.node_id: {node.node_id!r}")
        if node.node_kind not in NODE_KINDS:
            raise OntologyValidationError(
                f"PhysicalNode {nid!r} invalid node_kind={node.node_kind!r}; expected {NODE_KINDS}"
            )
        if node.epistemic_domain not in CAUSAL_UPSTREAM_ALLOWED_DOMAINS:
            raise OntologyValidationError(
                f"PhysicalNode {nid!r} epistemic_domain={node.epistemic_domain!r} disallowed; "
                f"only {sorted(CAUSAL_UPSTREAM_ALLOWED_DOMAINS)} permitted in physical causal graphs"
            )
        if node.data_shape != "structural_graph":
            raise OntologyValidationError(
                f"PhysicalNode {nid!r} data_shape must be 'structural_graph', got {node.data_shape!r}"
            )
        if not str(node.label or "").strip():
            raise OntologyValidationError(f"PhysicalNode {nid!r} label must be non-empty")

        _check_node_anonymity(node, patterns)

        if macro_series_domains is not None:
            for sid in node.bound_series_ids:
                if sid not in macro_series_domains:
                    raise OntologyValidationError(
                        f"PhysicalNode {nid!r} binds unknown macro series_id {sid!r}"
                    )
                s_dom = macro_series_domains[sid]
                if s_dom not in CAUSAL_UPSTREAM_ALLOWED_DOMAINS:
                    raise OntologyValidationError(
                        f"PhysicalNode {nid!r} binds non-world series {sid!r} "
                        f"(epistemic_domain={s_dom!r}); physical causal graphs accept only 'world'"
                    )

    edge_ids: set[str] = set()
    indegree: dict[str, int] = {nid: 0 for nid in graph.nodes}
    adj: dict[str, list[str]] = defaultdict(list)

    for edge in graph.edges:
        if not str(edge.edge_id or "").strip() or edge.edge_id in edge_ids:
            raise OntologyValidationError(f"Invalid or duplicate CausalEdge.edge_id: {edge.edge_id!r}")
        edge_ids.add(edge.edge_id)
        if edge.from_node_id not in graph.nodes:
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} unknown from_node_id={edge.from_node_id!r}")
        if edge.to_node_id not in graph.nodes:
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} unknown to_node_id={edge.to_node_id!r}")
        if edge.from_node_id == edge.to_node_id:
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} self-loop rejected on {edge.from_node_id!r}")
        if edge.relation not in EDGE_RELATIONS:
            raise OntologyValidationError(
                f"CausalEdge {edge.edge_id!r} invalid relation={edge.relation!r}; expected {EDGE_RELATIONS}"
            )
        if edge.polarity not in (-1, 1):
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} polarity must be -1 or 1")
        if edge.typical_lag_quarters < 0:
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} typical_lag_quarters must be >= 0")
        adj[edge.from_node_id].append(edge.to_node_id)
        indegree[edge.to_node_id] += 1

    # Kahn topological sort to guarantee strict DAG (no cycles of any length).
    queue: deque[str] = deque(nid for nid, deg in indegree.items() if deg == 0)
    visited = 0
    while queue:
        cur = queue.popleft()
        visited += 1
        for nxt in adj[cur]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited != len(graph.nodes):
        raise OntologyValidationError(
            f"CausalGraph {graph.graph_id!r} contains a directed cycle (must be a strict DAG)"
        )
    return graph


def load_causal_graph(
    path: Path,
    *,
    macro_series_domains: Mapping[str, str] | None = None,
    forbidden_company_tokens: Iterable[str] | None = None,
) -> CausalGraph:
    """Load and validate a CausalGraph JSON pack from disk."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise OntologyValidationError("CausalGraph JSON root must be an object")
    nodes: dict[str, PhysicalNode] = {}
    for item in raw.get("nodes") or []:
        nid = str(item.get("node_id") or "").strip()
        if nid in nodes:
            raise OntologyValidationError(f"Duplicate node_id in graph pack: {nid!r}")
        nodes[nid] = PhysicalNode(
            node_id=nid,
            node_kind=str(item.get("node_kind") or "").strip(),
            label=str(item.get("label") or "").strip(),
            unit=str(item.get("unit") or "").strip(),
            epistemic_domain=str(item.get("epistemic_domain") or "world").strip(),
            data_shape=str(item.get("data_shape") or "structural_graph").strip(),
            bound_series_ids=tuple(str(x).strip() for x in (item.get("bound_series_ids") or []) if str(x).strip()),
            bound_intel_track_slugs=tuple(
                str(x).strip() for x in (item.get("bound_intel_track_slugs") or []) if str(x).strip()
            ),
            description=str(item.get("description") or "").strip(),
        )
    edges = tuple(
        CausalEdge(
            edge_id=str(e.get("edge_id") or "").strip(),
            from_node_id=str(e.get("from_node_id") or "").strip(),
            to_node_id=str(e.get("to_node_id") or "").strip(),
            relation=str(e.get("relation") or "").strip(),
            polarity=int(e.get("polarity", 1)),
            typical_lag_quarters=int(e.get("typical_lag_quarters", 0)),
            mechanism_note=str(e.get("mechanism_note") or "").strip(),
        )
        for e in (raw.get("edges") or [])
    )
    graph = CausalGraph(
        graph_id=str(raw.get("graph_id") or "").strip(),
        schema_version=str(raw.get("schema_version") or "1.0.0").strip(),
        description=str(raw.get("description") or "").strip(),
        nodes=nodes,
        edges=edges,
    )
    return validate_causal_graph(
        graph,
        macro_series_domains=macro_series_domains,
        forbidden_company_tokens=forbidden_company_tokens,
    )


def trace_downstream_nodes(
    graph: CausalGraph, start_node_id: str, *, max_depth: int = 4
) -> list[dict[str, Any]]:
    """Breadth-first trace of downstream bottleneck nodes with cumulative polarity and lag."""
    if start_node_id not in graph.nodes:
        raise OntologyValidationError(f"Unknown start_node_id: {start_node_id!r}")
    out_edges: dict[str, list[CausalEdge]] = defaultdict(list)
    for e in graph.edges:
        out_edges[e.from_node_id].append(e)

    results: list[dict[str, Any]] = []
    q: deque[tuple[str, int, int, int, list[str]]] = deque([(start_node_id, 0, 1, 0, [start_node_id])])
    while q:
        cur, depth, pol, lag_q, trail = q.popleft()
        if depth >= max_depth:
            continue
        for edge in out_edges.get(cur, ()):
            nxt_pol = pol * edge.polarity
            nxt_lag = lag_q + edge.typical_lag_quarters
            nxt_trail = [*trail, edge.to_node_id]
            results.append({
                "node_id": edge.to_node_id,
                "depth": depth + 1,
                "relation": edge.relation,
                "cumulative_polarity": nxt_pol,
                "cumulative_lag_quarters": nxt_lag,
                "path": nxt_trail,
            })
            q.append((edge.to_node_id, depth + 1, nxt_pol, nxt_lag, nxt_trail))
    return results
