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
import unicodedata
from collections import defaultdict, deque
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .models import (
    OntologyValidationError,
    ProvenanceSpec,
    parse_provenance_dict,
    validate_provenance_spec,
)
from .vocab import (
    CAUSAL_UPSTREAM_ALLOWED_DOMAINS,
    EDGE_RELATIONS,
    NODE_KINDS,
    PACK_SCHEMA_VERSION,
)

_NODE_ID_RE = re.compile(r"^[a-z][a-z0-9_]{2,80}$")
_DOTTED_ACRONYM_RE = re.compile(r"(?<![a-z0-9])(?:[a-z]\.){2,}[a-z]?\.?(?![a-z0-9])", re.IGNORECASE)

DEFAULT_FORBIDDEN_COMPANY_TOKENS: tuple[str, ...] = (
    "nvda", "nvidia",
    "tsmc", "taiwan semiconductor",
    "amd", "advanced micro devices",
    "intc", "intel",
    "avgo", "broadcom",
    "micron",
    "googl", "goog", "google", "alphabet",
    "msft", "microsoft",
    "orcl", "oracle",
    "klac",
    "eaton",
    "comfort systems",
    "asml",
    "aapl", "apple",
    "amzn", "amazon",
    "openai", "anthropic", "sk hynix", "skhynix", "hynix", "samsung",
)

# Short tickers that collide with ordinary lowercase English words ('fix', 'mu', 'meta', 'etn', 'tsm').
_CASE_SENSITIVE_SHORT_TICKERS: tuple[str, ...] = ("FIX", "MU", "ETN", "TSM", "KLA", "META")
_SUBSTRING_BRAND_TOKENS: frozenset[str] = frozenset({
    "nvidia", "nvda", "tsmc", "google", "alphabet", "microsoft",
    "broadcom", "anthropic", "openai", "skhynix", "hynix", "samsung", "asml",
})


def _strip_invisible(raw: str) -> str:
    nfkc = unicodedata.normalize("NFKC", str(raw or ""))
    return "".join(ch for ch in nfkc if unicodedata.category(ch) != "Cf")


def _normalize_text(raw: str) -> str:
    cleaned = _strip_invisible(raw).lower()
    cleaned = _DOTTED_ACRONYM_RE.sub(lambda m: m.group(0).replace(".", ""), cleaned)
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def _compile_forbidden_patterns(
    extra_tokens: Iterable[str] | None = None,
) -> tuple[list[tuple[str, re.Pattern[str]]], list[tuple[str, re.Pattern[str]]]]:
    tokens = list(DEFAULT_FORBIDDEN_COMPANY_TOKENS) + list(extra_tokens or ())
    ci_pats: list[tuple[str, re.Pattern[str]]] = []
    seen: set[str] = set()
    for raw in tokens:
        norm = _normalize_text(raw)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        escaped = re.escape(norm)
        pat_str = escaped if norm in _SUBSTRING_BRAND_TOKENS else rf"(?<![a-z0-9]){escaped}(?:s|\d+)?(?![a-z0-9])"
        ci_pats.append((norm, re.compile(pat_str)))
    cs_pats = [
        (t, re.compile(rf"(?<![A-Za-z0-9]){re.escape(t)}(?![A-Za-z0-9])"))
        for t in _CASE_SENSITIVE_SHORT_TICKERS
    ]
    return ci_pats, cs_pats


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
    provenance: ProvenanceSpec
    polarity: int = 1
    typical_lag_quarters: int = 0
    mechanism_note: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["provenance"] = self.provenance.to_dict()
        return d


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


def _check_text_anonymity(
    owner: str,
    fields: Iterable[tuple[str, str]],
    compiled: tuple[list[tuple[str, re.Pattern[str]]], list[tuple[str, re.Pattern[str]]]],
) -> None:
    ci_pats, cs_pats = compiled
    for fname, raw in fields:
        stripped = _strip_invisible(raw)
        norm = _normalize_text(raw)
        if not norm:
            continue
        for token, pat in ci_pats:
            if pat.search(norm):
                raise OntologyValidationError(
                    f"{owner} field {fname!r} violates anonymous guard: forbidden token {token!r}"
                )
        for token, pat in cs_pats:
            if pat.search(stripped):
                raise OntologyValidationError(
                    f"{owner} field {fname!r} violates anonymous guard: forbidden ticker {token!r}"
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

        _check_text_anonymity(
            f"PhysicalNode {node.node_id!r}",
            (("node_id", node.node_id), ("label", node.label), ("unit", node.unit), ("description", node.description)),
            patterns,
        )

        if node.bound_series_ids:
            if macro_series_domains is None:
                raise OntologyValidationError(
                    f"PhysicalNode {nid!r} binds series_ids {list(node.bound_series_ids)} "
                    "but macro_series_domains was not provided for world-only verification"
                )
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
    edge_keys: set[tuple[str, str, str]] = set()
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
        ekey = (edge.from_node_id, edge.to_node_id, edge.relation)
        if ekey in edge_keys:
            raise OntologyValidationError(f"Duplicate parallel CausalEdge rejected: {ekey}")
        edge_keys.add(ekey)
        if isinstance(edge.polarity, bool) or edge.polarity not in (-1, 1):
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} polarity must be -1 or 1")
        if isinstance(edge.typical_lag_quarters, bool) or not isinstance(edge.typical_lag_quarters, int) or edge.typical_lag_quarters < 0:
            raise OntologyValidationError(f"CausalEdge {edge.edge_id!r} typical_lag_quarters must be non-negative int")
        validate_provenance_spec(f"CausalEdge {edge.edge_id!r}", edge.provenance)
        _check_text_anonymity(
            f"CausalEdge {edge.edge_id!r}",
            (("edge_id", edge.edge_id), ("mechanism_note", edge.mechanism_note)),
            patterns,
        )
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
    schema_version = str(raw.get("schema_version") or "").strip()
    if schema_version != PACK_SCHEMA_VERSION:
        raise OntologyValidationError(
            f"CausalGraph schema_version must be {PACK_SCHEMA_VERSION!r}, got {schema_version!r} "
            "(pre-2.0.0 packs without mandatory provenance are rejected)"
        )
    raw_nodes = raw.get("nodes")
    raw_edges = raw.get("edges") or []
    if not isinstance(raw_nodes, list) or not isinstance(raw_edges, list):
        raise OntologyValidationError("CausalGraph JSON 'nodes' and 'edges' must be arrays")
    nodes: dict[str, PhysicalNode] = {}
    for item in raw_nodes:
        if not isinstance(item, dict):
            raise OntologyValidationError("Each PhysicalNode entry must be an object")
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
    edge_list: list[CausalEdge] = []
    for e in raw_edges:
        if not isinstance(e, dict):
            raise OntologyValidationError("Each CausalEdge entry must be an object")
        pol = e.get("polarity", 1)
        lag = e.get("typical_lag_quarters", 0)
        if isinstance(pol, bool) or not isinstance(pol, int):
            raise OntologyValidationError(f"CausalEdge polarity must be integer -1 or 1, got {pol!r}")
        if isinstance(lag, bool) or not isinstance(lag, int):
            raise OntologyValidationError(f"CausalEdge typical_lag_quarters must be integer, got {lag!r}")
        edge_id = str(e.get("edge_id") or "").strip()
        prov = parse_provenance_dict(f"CausalEdge {edge_id!r}", e.get("provenance"))
        edge_list.append(CausalEdge(
            edge_id=edge_id,
            from_node_id=str(e.get("from_node_id") or "").strip(),
            to_node_id=str(e.get("to_node_id") or "").strip(),
            relation=str(e.get("relation") or "").strip(),
            provenance=prov,
            polarity=pol,
            typical_lag_quarters=lag,
            mechanism_note=str(e.get("mechanism_note") or "").strip(),
        ))
    edges = tuple(edge_list)
    graph = CausalGraph(
        graph_id=str(raw.get("graph_id") or "").strip(),
        schema_version=schema_version,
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
