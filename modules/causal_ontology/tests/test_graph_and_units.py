"""Unit tests for RFC-009 Slice 4: CausalGraph hard gates & PoT BusinessUnitMapping."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.causal_ontology import (
    BusinessUnitMapping,
    CausalEdge,
    CausalGraph,
    OntologyValidationError,
    PhysicalNode,
    ProvenanceSpec,
    find_exposed_companies_pit,
    load_business_units,
    load_causal_graph,
    query_company_units_pit,
    trace_downstream_nodes,
    validate_business_unit_mapping,
    validate_causal_graph,
)

_INF_PROV = ProvenanceSpec(knowledge_basis="analyst_inference", authored_with_hindsight=True)
_FILE_PROV = ProvenanceSpec(
    knowledge_basis="filing_disclosed",
    authored_with_hindsight=False,
    evidence_ref="NVDA/sec/test_10k.txt",
    evidence_date="2023-02-24",
)


def _sample_graph() -> CausalGraph:
    nodes = {
        "training_compute_demand": PhysicalNode(
            node_id="training_compute_demand",
            node_kind="end_demand",
            label="Frontier Model Training Compute Demand",
            bound_series_ids=("macro.us_core_pce_yoy",),
        ),
        "advanced_packaging_capacity": PhysicalNode(
            node_id="advanced_packaging_capacity",
            node_kind="capacity",
            label="2.5D Interposer Packaging Capacity",
            unit="wafers_per_month",
        ),
        "grid_transformer_supply": PhysicalNode(
            node_id="grid_transformer_supply",
            node_kind="resource",
            label="High-Voltage Power Transformer Supply",
        ),
    }
    edges = (
        CausalEdge("e1", "training_compute_demand", "advanced_packaging_capacity", "constrains", _INF_PROV, 1, 2),
        CausalEdge("e2", "advanced_packaging_capacity", "grid_transformer_supply", "lag_drives", _INF_PROV, 1, 3),
    )
    return CausalGraph("generic_compute_chain", "2.0.0", nodes, edges)


class GraphAndBusinessUnitsTest(unittest.TestCase):
    def test_valid_dag_and_downstream_trace(self) -> None:
        domains = {"macro.us_core_pce_yoy": "world", "index.vix": "market", "commodity.brent_spot": "market"}
        g = validate_causal_graph(_sample_graph(), macro_series_domains=domains)
        trace = trace_downstream_nodes(g, "training_compute_demand")
        self.assertEqual([t["node_id"] for t in trace], ["advanced_packaging_capacity", "grid_transformer_supply"])
        self.assertEqual(trace[1]["cumulative_lag_quarters"], 5)

    def test_world_only_series_gate_blocks_market_and_unknown_series(self) -> None:
        domains = {"index.vix": "market", "commodity.brent_spot": "market"}
        for bad_sid in ("index.vix", "commodity.brent_spot", "missing.series"):
            g = CausalGraph(
                "bad", "1.0.0",
                {"cap_node": PhysicalNode("cap_node", "capacity", "Wafer Capacity", bound_series_ids=(bad_sid,))},
                (),
            )
            with self.assertRaises(OntologyValidationError):
                validate_causal_graph(g, macro_series_domains=domains)
        # Missing macro_series_domains when bound_series_ids non-empty MUST fail
        with self.assertRaises(OntologyValidationError):
            validate_causal_graph(
                CausalGraph("bad_none", "1.0.0", {"cap_node": PhysicalNode("cap_node", "capacity", "Cap", bound_series_ids=("index.vix",))}, ())
            )

    def test_anonymous_guard_blocks_obfuscation_and_avoids_false_positives(self) -> None:
        for bad_label in (
            "NVIDIA GPU Demand", "NVDA accelerator line", "OpenAI cluster buildout",
            "sk_hynix HBM", "N\u200bVDA chip", "\uff2e\uff36\uff24\uff21 wafer", "N.V.D.A. node",
            "skhynix packaging", "googlecloud infra", "nvidia2 server", "FIX backlog",
        ):
            g = CausalGraph("anon_fail", "1.0.0", {"cap_node": PhysicalNode("cap_node", "capacity", bad_label)}, ())
            with self.assertRaises(OntologyValidationError, msg=f"Should block: {bad_label!r}"):
                validate_causal_graph(g)
        # Edge mechanism_note scanned too
        g_edge = CausalGraph(
            "anon_edge", "2.0.0",
            {"node_alpha": PhysicalNode("node_alpha", "capacity", "Alpha"), "node_beta": PhysicalNode("node_beta", "capacity", "Beta")},
            (CausalEdge("e1", "node_alpha", "node_beta", "constrains", _INF_PROV, mechanism_note="Relies on NVDA allocation"),),
        )
        with self.assertRaises(OntologyValidationError):
            validate_causal_graph(g_edge)
        # Ordinary English words must NOT trigger false positives
        for ok_label in ("fix supply bottleneck", "meta analysis of yields", "mu factor scaling"):
            validate_causal_graph(CausalGraph("ok", "1.0.0", {"cap_node": PhysicalNode("cap_node", "capacity", ok_label)}, ()))

    def test_dag_gate_blocks_self_loop_and_cycles(self) -> None:
        n1 = PhysicalNode("node_alpha", "capacity", "Node Alpha")
        n2 = PhysicalNode("node_beta", "capacity", "Node Beta")
        n3 = PhysicalNode("node_gamma", "capacity", "Node Gamma")

        with self.assertRaises(OntologyValidationError):
            validate_causal_graph(CausalGraph("self", "2.0.0", {"node_alpha": n1}, (CausalEdge("e1", "node_alpha", "node_alpha", "constrains", _INF_PROV),)))
        with self.assertRaises(OntologyValidationError):
            validate_causal_graph(CausalGraph(
                "cyc2", "2.0.0", {"node_alpha": n1, "node_beta": n2},
                (CausalEdge("e1", "node_alpha", "node_beta", "constrains", _INF_PROV), CausalEdge("e2", "node_beta", "node_alpha", "amplifies", _INF_PROV)),
            ))
        with self.assertRaises(OntologyValidationError):
            validate_causal_graph(CausalGraph(
                "cyc3", "2.0.0", {"node_alpha": n1, "node_beta": n2, "node_gamma": n3},
                (
                    CausalEdge("e1", "node_alpha", "node_beta", "constrains", _INF_PROV),
                    CausalEdge("e2", "node_beta", "node_gamma", "constrains", _INF_PROV),
                    CausalEdge("e3", "node_gamma", "node_alpha", "constrains", _INF_PROV),
                ),
            ))

    def test_business_unit_pot_visibility_and_reverse_lookup(self) -> None:
        g = _sample_graph()
        u_old = BusinessUnitMapping(
            mapping_id="m_old",
            company_id="NVDA",
            unit_id="legacy_mining",
            unit_label="Legacy Crypto GPU",
            effective_from="2017-01-01",
            effective_to="2018-12-31",
            disclosed_at="2017-02-20",
            mounted_node_ids=("training_compute_demand",),
            exposure_role="downstream_demand",
            provenance=_INF_PROV,
            hard_segment_ref={"revenue_share": 0.25},
        )
        u_new = BusinessUnitMapping(
            mapping_id="m_new",
            company_id="NVDA",
            unit_id="dc_compute",
            unit_label="Datacenter Accelerated Compute",
            effective_from="2023-01-29",
            disclosed_at="2023-02-24",
            mounted_node_ids=("advanced_packaging_capacity",),
            exposure_role="beneficiary_bottleneck",
            provenance=_FILE_PROV,
            hard_segment_ref={"revenue_share": 0.56},
        )
        u_priv = BusinessUnitMapping(
            mapping_id="m_priv",
            company_id="unlisted:OpenAI",
            unit_id="frontier_labs",
            unit_label="Frontier Model Training",
            effective_from="2022-11-30",
            disclosed_at="2022-12-01",
            mounted_node_ids=("training_compute_demand",),
            exposure_role="downstream_demand",
            provenance=_INF_PROV,
        )
        for u in (u_old, u_new, u_priv):
            validate_business_unit_mapping(u, graph=g)

        # Before disclosure -> MUST NOT leak u_new
        self.assertEqual(query_company_units_pit([u_old, u_new, u_priv], "NVDA", "2023-02-20"), [])
        # After disclosure -> u_new visible, u_old expired
        self.assertEqual([x.mapping_id for x in query_company_units_pit([u_old, u_new, u_priv], "NVDA", "2023-03-01")], ["m_new"])
        # Unlisted entity works seamlessly
        self.assertEqual([x.company_id for x in query_company_units_pit([u_old, u_new, u_priv], "unlisted:OpenAI", "2023-03-01")], ["unlisted:OpenAI"])
        # Reverse lookup on bottleneck node respects as_of
        self.assertEqual(find_exposed_companies_pit([u_old, u_new, u_priv], ["advanced_packaging_capacity"], "2023-02-01"), [])
        self.assertEqual([x.company_id for x in find_exposed_companies_pit([u_old, u_new, u_priv], ["advanced_packaging_capacity"], "2023-04-01")], ["NVDA"])

        # Bad revenue share & unknown mounted node rejected
        with self.assertRaises(OntologyValidationError):
            validate_business_unit_mapping(
                BusinessUnitMapping("m_bad", "NVDA", "x", "X", "2023-01-01", "2023-02-01", ("unknown_node",), "beneficiary_bottleneck", _INF_PROV),
                graph=g,
            )
        with self.assertRaises(OntologyValidationError):
            validate_business_unit_mapping(
                BusinessUnitMapping("m_bad2", "NVDA", "x", "X", "2023-01-01", "2023-02-01", ("advanced_packaging_capacity",), "beneficiary_bottleneck", _INF_PROV, hard_segment_ref={"revenue_share": 1.5}),
                graph=g,
            )
        # Reject bool revenue_share & trailing garbage dates
        with self.assertRaises(OntologyValidationError):
            validate_business_unit_mapping(
                BusinessUnitMapping("m_bad3", "NVDA", "x", "X", "2023-01-01", "2023-02-01", ("advanced_packaging_capacity",), "beneficiary_bottleneck", _INF_PROV, hard_segment_ref={"revenue_share": True}),
                graph=g,
            )
        with self.assertRaises(OntologyValidationError):
            validate_business_unit_mapping(
                BusinessUnitMapping("m_bad4", "NVDA", "x", "X", "2023-01-01garbage", "2023-02-01", ("advanced_packaging_capacity",), "beneficiary_bottleneck", _INF_PROV),
                graph=g,
            )

    def test_provenance_schema_2_0_0_rejects_missing_or_lookahead(self) -> None:
        g = _sample_graph()
        # Look-ahead evidence_date > disclosed_at rejected
        bad_future = ProvenanceSpec("filing_disclosed", False, "NVDA/sec/f.txt", "2024-01-01")
        with self.assertRaises(OntologyValidationError):
            validate_business_unit_mapping(
                BusinessUnitMapping("m_fut", "NVDA", "x", "X", "2023-01-01", "2023-02-01", ("advanced_packaging_capacity",), "beneficiary_bottleneck", bad_future),
                graph=g,
            )
        # Non-inference without evidence_ref rejected
        bad_noref = ProvenanceSpec("contemporaneous_public", False, None, "2023-01-15")
        with self.assertRaises(OntologyValidationError):
            validate_business_unit_mapping(
                BusinessUnitMapping("m_noref", "NVDA", "x", "X", "2023-01-01", "2023-02-01", ("advanced_packaging_capacity",), "beneficiary_bottleneck", bad_noref),
                graph=g,
            )

        with tempfile.TemporaryDirectory() as tmp:
            # Pre-2.0.0 schema_version rejected
            old_g = Path(tmp) / "old_g.json"
            gd = g.to_dict()
            gd["schema_version"] = "1.0.0"
            old_g.write_text(json.dumps(gd), encoding="utf-8")
            with self.assertRaises(OntologyValidationError):
                load_causal_graph(old_g, macro_series_domains={"macro.us_core_pce_yoy": "world"})

            # Missing provenance object on mapping rejected
            bad_u = Path(tmp) / "bad_u.json"
            bad_u.write_text(json.dumps({
                "schema_version": "2.0.0",
                "mappings": [{
                    "mapping_id": "m1", "company_id": "TSM", "unit_id": "u1", "unit_label": "U1",
                    "effective_from": "2023-01-01", "disclosed_at": "2023-02-01",
                    "mounted_node_ids": ["advanced_packaging_capacity"], "exposure_role": "capacity_supplier",
                }],
            }), encoding="utf-8")
            with self.assertRaises(OntologyValidationError):
                load_business_units(bad_u, graph=g)

            # Pre-2.0.0 business units rejected
            old_u = Path(tmp) / "old_u.json"
            old_u.write_text(json.dumps({
                "schema_version": "1.1.0",
                "mappings": [],
            }), encoding="utf-8")
            with self.assertRaises(OntologyValidationError):
                load_business_units(old_u, graph=g)

    def test_json_roundtrip_loaders(self) -> None:
        g = _sample_graph()
        with tempfile.TemporaryDirectory() as tmp:
            gp = Path(tmp) / "graph.json"
            gp.write_text(json.dumps(g.to_dict()), encoding="utf-8")
            loaded_g = load_causal_graph(gp, macro_series_domains={"macro.us_core_pce_yoy": "world"})
            self.assertEqual(len(loaded_g.nodes), 3)

            up = Path(tmp) / "units.json"
            up.write_text(json.dumps({
                "schema_version": "2.0.0",
                "mappings": [
                    {
                        "mapping_id": "m1",
                        "company_id": "TSM",
                        "unit_id": "advanced_packaging",
                        "unit_label": "Advanced Packaging Foundry",
                        "effective_from": "2023-01-01",
                        "disclosed_at": "2023-02-01",
                        "mounted_node_ids": ["advanced_packaging_capacity"],
                        "exposure_role": "capacity_supplier",
                        "provenance": _INF_PROV.to_dict(),
                    }
                ],
            }), encoding="utf-8")
            loaded_u = load_business_units(up, graph=loaded_g)
            self.assertEqual(len(loaded_u), 1)
            self.assertEqual(loaded_u[0].company_id, "TSM")
            self.assertEqual(loaded_u[0].provenance.knowledge_basis, "analyst_inference")


if __name__ == "__main__":
    unittest.main()
