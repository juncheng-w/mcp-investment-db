"""Unit tests for modules.cycle_reasoner.console_service (traversal & zero path leak)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.cycle_reasoner.console_service import get_cycle_eval_detail, list_cycle_eval_runs


class CycleReasonerConsoleServiceTest(unittest.TestCase):
    def test_lists_and_sanitizes_cycle_eval_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            base = load_config(project_root=Path(__file__).resolve().parents[3])
            app = base.__class__(
                **{
                    **base.__dict__,
                    "project_root": root,
                    "data_dir": root / "data",
                    "raw_vault_dir": root / "data/01_raw_vault",
                    "metrics_db_dir": root / "data/02_metrics_db",
                    "metrics_db_path": root / "data/02_metrics_db/metrics.sqlite",
                    "metrics_exports_dir": root / "data/02_metrics_db/exports",
                    "curated_kb_dir": root / "data/03_curated_kb",
                    "owner_notes_dir": root / "data/04_owner_notes",
                    "mandates_dir": root / "data/04_owner_notes/mandates",
                    "runs_dir": root / "runs",
                    "llm_api_key": None,
                }
            )
            init_workspace(app)
            rdir = app.runs_dir / "cycle_eval_20261225_140000"
            rdir.mkdir(parents=True)
            (rdir / "summary.json").write_text(json.dumps({
                "run_id": rdir.name,
                "with_ai": True,
                "prod_data_untouched": True,
                "leak_count": 0,
                "restraint_passed": 3,
                "restraint_total": 3,
                "avg_top5_overlap": 4.5,
                "avg_spearman": 0.91,
                "intel_db": "/opt/harness/data/_cycle_lab/intel_hub_v33.sqlite",
                "checkpoints": [{"checkpoint_id": "2023-06", "note": "path /opt/harness/secret"}],
            }), encoding="utf-8")
            (rdir / "report.md").write_text("See /opt/harness/runs/x\n", encoding="utf-8")

            runs = list_cycle_eval_runs(app)
            self.assertEqual(len(runs), 1)
            self.assertNotIn("/opt/harness", json.dumps(runs))
            # Legacy summary.json without eval_mode falls back gracefully
            self.assertEqual(runs[0]["eval_mode"], "llm_refinement")
            self.assertTrue(runs[0]["baseline_anchored"])
            self.assertEqual(runs[0]["spearman_interpretation"], "deterministic_composite_score_identity")

            # Legacy 0-LLM summary.json maps to plumbing_check_0llm and computes avg_tier_agreement
            rdir0 = app.runs_dir / "cycle_eval_20261224_120000"
            rdir0.mkdir(parents=True)
            (rdir0 / "summary.json").write_text(json.dumps({
                "run_id": rdir0.name,
                "with_ai": False,
                "prod_data_untouched": True,
                "leak_count": 0,
                "checkpoints": [
                    {"verdict_tier_agreement": 0.75},
                    {"verdict_tier_agreement": 0.85},
                ],
            }), encoding="utf-8")
            runs2 = list_cycle_eval_runs(app)
            legacy_0 = next(r for r in runs2 if r["run_id"] == rdir0.name)
            self.assertEqual(legacy_0["eval_mode"], "plumbing_check_0llm")
            self.assertEqual(legacy_0["spearman_interpretation"], "deterministic_composite_score_identity")
            self.assertEqual(legacy_0["avg_tier_agreement"], 0.8)

            detail = get_cycle_eval_detail(app, rdir.name)
            dumped = json.dumps(detail)
            self.assertNotIn("/opt/harness", dumped)
            self.assertIn("<path>", detail["summary"]["checkpoints"][0]["note"])

            with self.assertRaises(ValueError):
                get_cycle_eval_detail(app, "../etc")


if __name__ == "__main__":
    unittest.main()
