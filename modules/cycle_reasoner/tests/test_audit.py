"""Offline unit tests for RFC-014 Slice 2: provenance audit & 3-group deterministic ablation."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.cycle_lab.config import CheckpointSpec
from modules.cycle_reasoner import load_default_business_units, load_default_causal_graph
from modules.cycle_reasoner.audit import run_pack_provenance_audit
from modules.intel_hub.schema import init_intel_db


class PackProvenanceAuditTest(unittest.TestCase):
    def test_provenance_summary_gaps_and_three_ablation_groups(self) -> None:
        g = load_default_causal_graph()
        u = load_default_business_units(g)
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            intel_db = root / "intel.sqlite"
            init_intel_db(intel_db)
            out_dir = root / "audit_out"

            rep = run_pack_provenance_audit(
                g,
                u,
                intel_db_path=intel_db,
                metrics_db_path=None,
                checkpoints=(
                    CheckpointSpec("2018-Q4", "2018-12-31", "bust", "negative_control", ""),
                    CheckpointSpec("2025-Q1", "2025-03-31", "shock", "red_team", ""),
                ),
                with_ablation=True,
                output_dir=out_dir,
            )
            prov = rep["provenance"]
            self.assertEqual(prov["graph_schema_version"], "2.0.0")
            self.assertEqual(prov["edge_count"], 17)
            self.assertEqual(prov["mapping_count"], 31)
            self.assertEqual(prov["revenue_share_null_count"], 20)
            self.assertEqual(prov["mapping_knowledge_basis"]["filing_disclosed"], 11)
            self.assertEqual(prov["mapping_knowledge_basis"]["analyst_inference"], 20)
            self.assertTrue(any(gap["company_id"] == "NVDA" for gap in prov["coverage_gaps"]))

            ab = rep["ablation"]
            self.assertEqual(set(ab.keys()), {"full", "no_hindsight", "filing_only"})
            self.assertEqual(ab["no_hindsight"]["mapping_count"], 0)
            self.assertEqual(ab["no_hindsight"]["edge_count"], 0)
            self.assertEqual(ab["filing_only"]["mapping_count"], 11)
            self.assertTrue((out_dir / "provenance_audit.json").is_file())
            self.assertTrue((out_dir / "provenance_audit.md").is_file())


if __name__ == "__main__":
    unittest.main()
