"""Unit tests for RFC-010 Slice 1: causal graph & 12+3 PoT business-unit packs."""

from __future__ import annotations

import unittest

from modules.causal_ontology import query_company_units_pit
from modules.cycle_lab.config import ALL_LAB_TICKERS, UNLISTED_INTEL_ENTITIES
from modules.cycle_reasoner import (
    audit_packs_across_checkpoints,
    load_default_business_units,
    load_default_causal_graph,
)
from modules.intel_hub.models import EXOGENOUS_RADARS, INVESTABLE_TRACKS


class CycleReasonerPacksTest(unittest.TestCase):
    def test_default_graph_passes_all_hard_gates_and_uses_valid_intel_slugs(self) -> None:
        g = load_default_causal_graph()
        self.assertGreaterEqual(len(g.nodes), 14)
        self.assertLessEqual(len(g.nodes), 20)
        self.assertGreaterEqual(len(g.edges), 15)
        valid_slugs = set(INVESTABLE_TRACKS) | set(EXOGENOUS_RADARS)
        for nid, node in g.nodes.items():
            self.assertEqual(node.epistemic_domain, "world")
            for slug in node.bound_intel_track_slugs:
                self.assertIn(slug, valid_slugs, f"Node {nid} references unknown intel slug {slug}")

    def test_business_units_cover_all_12_plus_3_and_respect_pot(self) -> None:
        g = load_default_causal_graph()
        units = load_default_business_units(g)
        covered = {u.company_id for u in units}
        expected = set(ALL_LAB_TICKERS) | {x["entity_id"] for x in UNLISTED_INTEL_ENTITIES}
        self.assertEqual(covered, expected)

        # NVDA 2018-12 sees crypto GPU exposure, NOT 2023 Compute & Networking scale mapping
        nv18 = [u.mapping_id for u in query_company_units_pit(units, "NVDA", "2018-12-31")]
        self.assertEqual(nv18, ["nvda_graphics_crypto_2017"])
        nv23_units = query_company_units_pit(units, "NVDA", "2023-04-01")
        self.assertEqual([u.mapping_id for u in nv23_units], ["nvda_dc_scale_2023"])
        self.assertIsNone(nv23_units[0].hard_segment_ref.get("revenue_share"))
        nv25_units = query_company_units_pit(units, "NVDA", "2025-03-31")
        self.assertEqual([u.mapping_id for u in nv25_units], ["nvda_dc_scale_2025"])
        self.assertEqual(nv25_units[0].hard_segment_ref.get("revenue_share"), 0.890)

        # Zero pre-2025 look-ahead revenue_share anywhere in pack
        for u in units:
            if u.disclosed_at < "2025-01-01":
                self.assertIsNone(
                    u.hard_segment_ref.get("revenue_share"),
                    f"Pre-2025 mapping {u.mapping_id} leaks revenue_share={u.hard_segment_ref.get('revenue_share')}",
                )

        # OpenAI invisible before 2020-07-01, commercial only from 2022-12-01
        self.assertEqual(query_company_units_pit(units, "unlisted:OpenAI", "2018-12-31"), [])
        self.assertEqual(
            [u.mapping_id for u in query_company_units_pit(units, "unlisted:OpenAI", "2020-09-30")],
            ["openai_research_2020"],
        )
        self.assertEqual(
            [u.mapping_id for u in query_company_units_pit(units, "unlisted:OpenAI", "2023-04-01")],
            ["openai_commercial_2022"],
        )

        # MU adds stacked HBM only after FY23 10-K filing (2023-10-06)
        mu22 = query_company_units_pit(units, "MU", "2022-09-30")
        self.assertNotIn("high_bandwidth_stacked_dram_capacity", mu22[0].mounted_node_ids)
        mu24 = query_company_units_pit(units, "MU", "2024-06-30")
        self.assertIn("high_bandwidth_stacked_dram_capacity", mu24[0].mounted_node_ids)

        # AVGO starts after US redomicile filing (2018-12-21)
        self.assertEqual(query_company_units_pit(units, "AVGO", "2017-12-31"), [])
        self.assertEqual(len(query_company_units_pit(units, "AVGO", "2018-12-31")), 1)

        audit = audit_packs_across_checkpoints(g, units)
        self.assertEqual(len(audit["checkpoints"]), 8)


if __name__ == "__main__":
    unittest.main()
