"""Offline unit tests for RFC-010 Slice 3: L1 synthesizer gates & dual-track blind runner."""

from __future__ import annotations

import re
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.cycle_lab.config import CheckpointSpec, build_lab_config
from modules.cycle_lab.first_filed import LAB_FIRST_FILED_DDL
from modules.cycle_reasoner import load_default_business_units, load_default_causal_graph
from modules.cycle_reasoner.blind_runner import _scan_for_leaks, run_cycle_dual_track_eval
from modules.cycle_reasoner.models import CandidateScore, CheckpointReasoningResult, NodeActivation
from modules.cycle_reasoner.synthesizer import (
    build_synthesizer_system_prompt,
    synthesize_checkpoint_verdicts,
    validate_llm_verdicts,
)
from modules.intel_hub.blind_eval import BlindEvalLeakError
from modules.intel_hub.models import RawIntelItem
from modules.intel_hub.schema import init_intel_db, upsert_raw_items


class _FakeLlm:
    def __init__(self, payload):
        self._payload = payload
        self.calls = 0
        self.user_prompts: list[str] = []

    def chat_json(self, tier, sys_prompt, user_prompt, max_tokens=8192, privacy_scope="public"):
        self.calls += 1
        self.user_prompts.append(user_prompt)
        assert privacy_scope == "public"
        return self._payload, type("Resp", (), {"model_tag": "fake"})()


class SynthesizerAndBlindTest(unittest.TestCase):
    def test_system_prompt_has_zero_case_or_company_leaks(self) -> None:
        prompt = build_synthesizer_system_prompt()
        for bad in ("NVIDIA", "NVDA", "Micron", "TSMC", "OpenAI", "DeepSeek", "GPT-4", "2023", "2018", "CoWoS"):
            self.assertIsNone(re.search(rf"\b{re.escape(bad)}\b", prompt, re.I), f"Prompt leaked {bad!r}")

    def test_verdict_validation_gates_reject_bad_outputs(self) -> None:
        res = CheckpointReasoningResult(
            checkpoint_id="2023-06", as_of="2023-06-01", polarity="positive_test",
            phase="p", track="named", window_start="2023-03-04", window_end="2023-06-01",
            facts_considered=1, epistemic_filter="world_only",
            node_activations=(NodeActivation("n1", "capacity", "Node 1", 40.0, 0.0, 40.0, 1, ("f1",)),),
            candidates=(
                CandidateScore(
                    "Company_A", "watch_inflection", "wait", 20.0, 20.0, 0.0,
                    ("capacity_supplier",), ("n1",), ("f1",), "ok_quarterly", {},
                    restraint_reasons=("Inventory glut",),
                ),
            ),
        )
        # Each bad case verified individually against its exact rejection reason
        cases = [
            (
                [{"company_id": "Company_A", "verdict_tier": "watch_inflection", "expected_cycle_posture": "advance", "anchored_fact_ids": ["f1"], "anchored_node_ids": ["n1"], "thesis_summary": "ok"}],
                "posture_mismatch",
            ),
            (
                [{"company_id": "Company_A", "verdict_tier": "watch_inflection", "expected_cycle_posture": "wait", "anchored_fact_ids": ["f_fake"], "anchored_node_ids": ["n1"], "thesis_summary": "ok"}],
                "hallucinated_fact_ids",
            ),
            (
                [{"company_id": "Company_A", "verdict_tier": "watch_inflection", "expected_cycle_posture": "wait", "anchored_fact_ids": ["f1"], "anchored_node_ids": ["n1"], "thesis_summary": "Strong buy target price 500"}],
                "forbidden_investment_advice_language",
            ),
            (
                [{"company_id": "Company_A", "verdict_tier": "high_conviction_bottleneck", "expected_cycle_posture": "advance", "anchored_fact_ids": ["f1"], "anchored_node_ids": ["n1"], "thesis_summary": "Override"}],
                "attempted_restraint_override",
            ),
            (
                [{"company_id": "Company_A", "verdict_tier": "watch_inflection", "expected_cycle_posture": "wait", "anchored_fact_ids": [], "anchored_node_ids": ["n1"], "thesis_summary": "ok"}],
                "missing_anchored_fact_ids",
            ),
            (
                [
                    {"company_id": "Company_A", "verdict_tier": "watch_inflection", "expected_cycle_posture": "wait", "anchored_fact_ids": ["f1"], "anchored_node_ids": ["n1"], "thesis_summary": "ok"},
                    {"company_id": "Company_A", "verdict_tier": "restraint_avoid", "expected_cycle_posture": "avoid", "anchored_fact_ids": ["f1"], "anchored_node_ids": ["n1"], "thesis_summary": "dup"},
                ],
                "duplicate_company_id",
            ),
            (
                [{"company_id": "Company_Z", "verdict_tier": "watch_inflection", "expected_cycle_posture": "wait", "anchored_fact_ids": ["f1"], "anchored_node_ids": ["n1"], "thesis_summary": "unknown"}],
                "unknown_company_id",
            ),
        ]
        for payload, expected_prefix in cases:
            merged, rejected = validate_llm_verdicts(res, payload, allowed_fact_ids={"f1"})
            self.assertEqual(len(rejected), 1, f"Expected 1 rejection for {expected_prefix}, got {rejected}")
            self.assertTrue(
                str(rejected[0]["reason"]).startswith(expected_prefix),
                f"Expected reason starting with {expected_prefix!r}, got {rejected[0]['reason']!r}",
            )
            if expected_prefix != "duplicate_company_id":
                self.assertTrue(merged[0].fallback_to_deterministic)
                self.assertEqual(merged[0].verdict_tier, "watch_inflection")

    def test_leak_scanner_hard_aborts(self) -> None:
        with self.assertRaises(BlindEvalLeakError):
            _scan_for_leaks("In 2023 demand surged", {"NVDA": "Company_A"})
        with self.assertRaises(BlindEvalLeakError):
            _scan_for_leaks("NVIDIA packaging tight", {"NVDA": "Company_A"})
        _scan_for_leaks("In Year_T0 Company_A saw tight packaging", {"NVDA": "Company_A"})
        # Decimal financial ratios (e.g. revenue_yoy=0.2068, roic=0.1938) must NOT false-positive as years
        _scan_for_leaks('{"revenue_yoy": 0.2068, "roic": 0.1938, "drop": -0.2083}', {"NVDA": "Company_A"})
        # Real years preceded by dots/words/versions MUST STILL be caught as leaks
        for leak_txt in ("Dec.2023 report", "12.2023 report", "end.2024 start", "v2.2023"):
            with self.assertRaises(BlindEvalLeakError, msg=f"Should catch year leak in {leak_txt!r}"):
                _scan_for_leaks(leak_txt, {"NVDA": "Company_A"})
        # Macro fact IDs embedding years MUST be blocked if unmasked
        with self.assertRaises(BlindEvalLeakError):
            _scan_for_leaks('{"fact_id": "macro_world_inflation_2017-12"}', {"NVDA": "Company_A"})

    def test_dual_track_eval_end_to_end_with_fake_llm(self) -> None:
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
            lab = build_lab_config(app)
            init_workspace(app)
            init_workspace(lab)
            conn = sqlite3.connect(str(lab.metrics_db_path))
            conn.executescript(LAB_FIRST_FILED_DDL)
            conn.commit()
            conn.close()

            intel_db = lab.data_dir / "intel_hub_v33.sqlite"
            init_intel_db(intel_db)
            upsert_raw_items(intel_db, [
                RawIntelItem("i1", "hn_algolia", "A", "2023-05-20", "2023-05-20T00:00:00Z", "", "T", "NVIDIA frontier model training cluster demand spikes in 2023.")
            ])
            ic = sqlite3.connect(str(intel_db))
            ic.execute(
                """
                INSERT INTO atomic_facts (
                    fact_id, item_id, source_provider, source_grade, published_at, observed_at,
                    one_line_fact, entity_layer, signal_dimension, direction_for_wind,
                    materiality_tier, event_outcome, wind_slug, wind_label, affected_tracks_json,
                    entities_json, novelty_tier, cluster_key, impact_scope, emerging_theme_tag, url, model_tag
                ) VALUES (
                    'f1','i1','hn_algolia','A','2023-05-20','2023-05-20',
                    'NVIDIA frontier model training cluster demand spikes in 2023.',
                    'track','organic_pmf','tailwind','industry_moving','positive_expansion',
                    'software_ai_analytics','SW','[]','["NVIDIA"]','breakthrough','c1','ecosystem_wide','','','m1'
                )
                """
            )
            ic.commit()
            ic.close()

            fake_llm = _FakeLlm({"verdicts": []})
            summary = run_cycle_dual_track_eval(
                app,
                intel_db_path=intel_db,
                metrics_db_path=lab.metrics_db_path,
                checkpoints=(CheckpointSpec("2023-06", "2023-06-01", "inflection", "positive_test", ""),),
                with_ai=True,
                llm_client=fake_llm,
            )
            self.assertTrue(summary["prod_data_untouched"])
            self.assertEqual(summary["leak_count"], 0)
            self.assertEqual(summary["eval_mode"], "llm_refinement")
            self.assertTrue(summary["baseline_anchored"])
            self.assertEqual(summary["spearman_interpretation"], "deterministic_composite_score_identity")
            self.assertEqual(summary["avg_tier_agreement"], 1.0)
            self.assertEqual(summary["checkpoints"][0]["top5_overlap"], 5)
            self.assertEqual(fake_llm.calls, 2)
            # Default llm_refinement keeps baseline fields
            self.assertIn("baseline_tier", fake_llm.user_prompts[0])

            # Independent blind mode strips all baseline tiers/scores and keeps zero-leak guard
            indep_llm = _FakeLlm({"verdicts": []})
            indep_summary = run_cycle_dual_track_eval(
                app,
                intel_db_path=intel_db,
                metrics_db_path=lab.metrics_db_path,
                checkpoints=(CheckpointSpec("2023-06", "2023-06-01", "inflection", "positive_test", ""),),
                independent_blind=True,
                llm_tier="extractor",
                llm_client=indep_llm,
            )
            self.assertEqual(indep_summary["eval_mode"], "llm_independent_blind")
            self.assertFalse(indep_summary["baseline_anchored"])
            self.assertEqual(indep_summary["llm_tier"], "extractor")
            self.assertTrue(indep_summary["with_ai"])
            self.assertEqual(indep_llm.calls, 2)
            for up in indep_llm.user_prompts:
                for forbidden_key in (
                    "baseline_tier",
                    "baseline_posture",
                    "composite_score",
                    "bottleneck_purity_score",
                    "financial_score",
                ):
                    self.assertNotIn(forbidden_key, up)

            # 0-LLM mode is explicitly tagged as plumbing identity check
            plumb_summary = run_cycle_dual_track_eval(
                app,
                intel_db_path=intel_db,
                metrics_db_path=lab.metrics_db_path,
                checkpoints=(CheckpointSpec("2023-06", "2023-06-01", "inflection", "positive_test", ""),),
                with_ai=False,
            )
            self.assertEqual(plumb_summary["eval_mode"], "plumbing_check_0llm")
            self.assertTrue(plumb_summary["baseline_anchored"])
            self.assertEqual(plumb_summary["spearman_interpretation"], "deterministic_composite_score_identity")
            self.assertIsNone(plumb_summary["llm_tier"])
            md_text = (app.runs_dir / plumb_summary["run_id"] / "report.md").read_text(encoding="utf-8")
            self.assertIn("plumbing check", md_text)

    def test_foundation_label_word_does_not_false_positive_leak_scanner(self) -> None:
        from modules.cycle_reasoner.blind_runner import _build_anonymizer, _scan_for_leaks
        g = load_default_causal_graph()
        facts = [
            {
                "one_line_fact": "The Linux Foundation announced a new open specification.",
                "entities_json": '["Linux Foundation", "Foundation"]',
            }
        ]
        anon = _build_anonymizer(facts, base_year=2023, graph=g)
        masked = anon.anonymize(facts[0]["one_line_fact"])
        self.assertNotIn("Linux Foundation", masked)
        # Company-free physical node label containing "Foundation" MUST pass leak scan cleanly
        _scan_for_leaks(
            "Frontier Foundation Model Training Compute Demand",
            {"NVDA": "Company_A"},
            anon=anon,
        )

    def test_independent_blind_prompt_guard_still_blocks_leaks(self) -> None:
        from modules.cycle_reasoner.blind_runner import _BlindPromptGuardClient
        fake = _FakeLlm({"verdicts": []})
        guarded = _BlindPromptGuardClient(fake, {"NVDA": "Company_A"}, type("A", (), {"scan_for_leaks": lambda self, t: []})())
        with self.assertRaises(BlindEvalLeakError):
            guarded.chat_json("auditor", "sys", "NVIDIA GPU demand in 2023", privacy_scope="public")
        self.assertEqual(fake.calls, 0)


if __name__ == "__main__":
    unittest.main()
