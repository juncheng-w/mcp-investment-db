"""Offline unit tests for modules/intel_hub/blind_eval.py."""

from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import load_config
from modules.intel_hub.adapters import build_manual_item
from modules.intel_hub.blind_eval import BlindEvalLeakError, TextAnonymizer, _spearman, run_blind_eval
from modules.intel_hub.models import AtomicFact
from modules.intel_hub.schema import apply_extraction_results, get_hub_status, resolve_intel_db_path, upsert_raw_items
from modules.qualitative_curator.llm_client import LlmResponse


class _MockBlindLlm:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192, privacy_scope: str | None = None) -> tuple[dict[str, Any], LlmResponse]:
        assert privacy_scope == "public"
        self.prompts.append(user_prompt)
        ids = re.findall(r'"item_id":\s*"([^"]+)"', user_prompt)
        results = [
            {
                "item_id": iid, "is_hard_signal": True,
                "one_line_fact": "Entity_001 expanded commercial semiconductor capacity in Year_T0.",
                "entity_layer": "track", "wind_slug": "compute_logic_silicon", "affected_tracks": [],
                "signal_dimension": "incumbent_pivot", "event_outcome": "positive_expansion",
                "direction_for_wind": "tailwind", "materiality_tier": "industry_moving",
                "impact_scope": "ecosystem_wide", "novelty_tier": "material_update",
                "event_key": f"ev_{idx}", "entities": ["Entity_001"],
            }
            for idx, iid in enumerate(ids)
        ]
        return {"results": results}, LlmResponse(tier=tier, provider="deepseek", model="deepseek-flash", content="{}", prompt_tokens=10, completion_tokens=10, cached_tokens=0)


class TestBlindEval(unittest.TestCase):
    def test_anonymizer_single_pass_tickers_leap_day_and_spearman(self) -> None:
        anon = TextAnonymizer(2024, ["Acme", "Acme Cloud", "MU", "ON", "C++", "Entity_999"])
        src = "In 2023 and FY2024, Acme Cloud outperformed Acme on MU chips; targeting 2025. Also C++ runs on servers."
        masked = anon.anonymize(src)
        self.assertNotIn("Acme", masked)
        self.assertNotIn("2023", masked)
        self.assertNotIn("2024", masked)
        self.assertNotIn("2025", masked)
        self.assertNotIn("MU", masked)
        self.assertIn(" on servers", masked)  # lowercase 'on' NOT corrupted by ticker 'ON'!
        self.assertIn("Year_T-1", masked)
        self.assertIn("Year_T0", masked)
        self.assertIn("Year_T+1", masked)
        self.assertEqual(anon.scan_for_leaks(masked), [])
        # Decimal financial ratios must NOT false-positive as years; real years after dots stay blocked
        self.assertEqual(anon.scan_for_leaks('{"revenue_yoy": 0.2068, "roic": 0.1938, "drop": -0.2083}'), [])
        for leak_txt in ("Dec.2023 report", "12.2023 report", "end.2024 start", "v2.2023"):
            self.assertTrue(any(x.startswith("year:") for x in anon.scan_for_leaks(leak_txt)), leak_txt)
        self.assertTrue(any("ticker:MU" in x for x in anon.scan_for_leaks("Still mentions MU.")))
        self.assertTrue(any("year:2088" in x for x in anon.scan_for_leaks("Leaked shift year 2088.")))
        self.assertEqual(anon.shift_iso_date("2024-02-29"), "2088-02-29")  # leap day preserved!
        self.assertEqual(anon.shift_iso_date("2023-12-31"), "2087-12-31")
        self.assertGreater(anon.measure_residual_proper_noun_rate("Entity_001 Nvidia launched server platform."), 0.0)

        with self.assertRaises(ValueError):
            TextAnonymizer(2088, ["Foo"])

        self.assertIsNone(_spearman({"a": 10.0, "b": 10.0}, {"a": 5.0, "b": 8.0}))
        self.assertEqual(_spearman({"a": 50.0, "b": -10.0}, {"a": 40.0, "b": -20.0}), 1.0)
        self.assertEqual(_spearman({"a": 50.0, "b": -10.0}, {"a": -20.0, "b": 40.0}), -1.0)

        # Common English UI/function words MUST NOT be over-masked, URLs stripped, & corporate stems masked
        anon2 = TextAnonymizer(2024, ["ApexCorp", "Helix Sciences"])
        anon2.harvest_from_texts(["HN discussion: How For Years Since Comments appeared with ApexCorp."])
        out2 = anon2.anonymize("Helix announced results. How For Years Since Comments at ApexCorp https://www.apexcorp.com/2024/secret-product")
        for keep_word in ("How", "For", "Years", "Since", "Comments", "[URL]"):
            self.assertIn(keep_word, out2)
        self.assertNotIn("helix", out2.lower())
        self.assertNotIn("apexcorp", out2.lower())
        self.assertNotIn("secret-product", out2.lower())

    def test_run_blind_eval_masks_prompt_dates_guards_outdir_and_raises_on_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("", encoding="utf-8")
            cfg = load_config(project_root=Path(tmp), env_file=env)
            db = resolve_intel_db_path(cfg, mode="lab")
            items = [
                build_manual_item("AlphaCorp expands chips", "In 2024, AlphaCorp announced a $2B processor expansion with Venture Capital backing.", "2024-06-05", source_label="techcrunch_wp"),
                build_manual_item("BetaSemi launches chip", "In 2024, BetaSemi unveiled a server processor competing with AlphaCorp.", "2024-06-12", source_label="siliconangle_wp"),
            ]
            # Force a hex-like item_id containing a year substring '2042' to ensure it is NEVER mangled
            from dataclasses import replace
            items[0] = replace(items[0], item_id="hn_6ccda4cad7fd2042")
            upsert_raw_items(db, items)
            apply_extraction_results(
                db,
                facts=[
                    AtomicFact(fact_id="f1", item_id=items[0].item_id, source_provider="techcrunch_wp", source_grade="B", published_at="2024-06-05", observed_at="2026-12-25", one_line_fact="AlphaCorp announced $2B processor expansion.", entity_layer="track", signal_dimension="incumbent_pivot", direction_for_wind="tailwind", materiality_tier="industry_moving", event_outcome="positive_expansion", wind_slug="compute_logic_silicon", wind_label="Compute", affected_tracks_json="[]", entities_json='["AlphaCorp"]', novelty_tier="material_update", engagement_score=None, cluster_key="c1", url="", model_tag="m", impact_scope="ecosystem_wide", event_key="e1"),
                    AtomicFact(fact_id="f2", item_id=items[1].item_id, source_provider="siliconangle_wp", source_grade="B", published_at="2024-06-12", observed_at="2026-12-25", one_line_fact="BetaSemi unveiled server processor.", entity_layer="track", signal_dimension="tech_spark", direction_for_wind="tailwind", materiality_tier="industry_moving", event_outcome="positive_expansion", wind_slug="compute_logic_silicon", wind_label="Compute", affected_tracks_json="[]", entities_json='["BetaSemi"]', novelty_tier="material_update", engagement_score=None, cluster_key="c2", url="", model_tag="m", impact_scope="ecosystem_wide", event_key="e2"),
                ],
                status_updates=[],
            )
            with self.assertRaises(ValueError):
                run_blind_eval(cfg, db, "2024-06-01", "2024-06-30", llm_client=_MockBlindLlm(), out_dir=Path(tmp) / "outside")

            mock_llm = _MockBlindLlm()
            before_status = get_hub_status(db)
            summary = run_blind_eval(cfg, db, "2024-06-01", "2024-06-30", llm_client=mock_llm)
            self.assertEqual(before_status["facts_total"], get_hub_status(db)["facts_total"])
            self.assertTrue(mock_llm.prompts)
            self.assertIn("hn_6ccda4cad7fd2042", mock_llm.prompts[0])
            for p in mock_llm.prompts:
                self.assertNotIn("2024", p)
                self.assertNotIn("2088", p)
                self.assertNotIn("AlphaCorp", p)
                self.assertIn("Year_T0", p)
            self.assertEqual(summary["direction_agreement"], 1.0)
            run_dir = Path(summary["run_dir"])
            self.assertIn(cfg.runs_dir.resolve(), run_dir.parents)
            self.assertTrue((run_dir / "mapping.json").is_file())

            # Inject a raw leak via monkeypatched anonymize -> MUST abort with BlindEvalLeakError
            orig_fn = TextAnonymizer.anonymize
            try:
                TextAnonymizer.anonymize = lambda self, text: text  # type: ignore[method-assign]
                with self.assertRaises(BlindEvalLeakError):
                    run_blind_eval(cfg, db, "2024-06-01", "2024-06-30", llm_client=_MockBlindLlm())
            finally:
                TextAnonymizer.anonymize = orig_fn  # type: ignore[method-assign]


if __name__ == "__main__":
    unittest.main()
