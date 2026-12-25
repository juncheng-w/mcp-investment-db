"""Offline unit tests for modules/intel_hub/daily.py."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import load_config
from modules.intel_hub.adapters import build_manual_item
from modules.intel_hub.daily import run_intel_daily
from modules.intel_hub.models import AtomicFact
from modules.intel_hub.schema import apply_extraction_results, load_rolling_wind_states, resolve_intel_db_path, upsert_raw_items
from modules.qualitative_curator.llm_client import LlmResponse


class _OkAdapter:
    name = "techcrunch_wp"
    source_grade = "B"

    def fetch_window(self, start_date: str, end_date: str, *, max_items: int = 40) -> list[Any]:
        return [build_manual_item("Chip maker raises $80M", "Chip maker closed $80M Series B to scale datacenter silicon.", end_date, source_label=self.name)]


class _FailAdapter:
    name = "openalex"
    source_grade = "B"

    def fetch_window(self, start_date: str, end_date: str, *, max_items: int = 40) -> list[Any]:
        raise RuntimeError("simulated timeout at /opt/harness/secret/file.db")


class _MockDailyLlm:
    def chat_json(self, tier: str, system_prompt: str, user_prompt: str, *, max_tokens: int = 8192, privacy_scope: str | None = None) -> tuple[dict[str, Any], LlmResponse]:
        assert privacy_scope == "public"
        iid = re.findall(r'"item_id":\s*"([^"]+)"', user_prompt)[0]
        return {
            "results": [{
                "item_id": iid, "is_hard_signal": True,
                "one_line_fact": "Chip maker closed $80M Series B for datacenter silicon.",
                "entity_layer": "track", "wind_slug": "compute_logic_silicon", "affected_tracks": [],
                "signal_dimension": "vc_capital", "event_outcome": "positive_expansion",
                "direction_for_wind": "tailwind", "materiality_tier": "industry_moving",
                "impact_scope": "localized_or_isolated", "novelty_tier": "material_update",
                "event_key": "2026-12_chip_b", "entities": ["ChipMaker"],
            }]
        }, LlmResponse(tier=tier, provider="deepseek", model="deepseek-flash", content="{}", prompt_tokens=10, completion_tokens=10, cached_tokens=0)


class _ExplodingLlm:
    def chat_json(self, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("LLM down at /root/private/key.env")


class TestIntelDaily(unittest.TestCase):
    def _cfg(self, tmp: str) -> Any:
        env = Path(tmp) / ".env"
        env.write_text("", encoding="utf-8")
        return load_config(project_root=Path(tmp), env_file=env)

    def test_intel_daily_isolates_adapter_failure_redacts_paths_and_skips_dup_extract(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(tmp)
            res = run_intel_daily(
                cfg, as_of_date="2026-12-05", with_ai=True,
                adapters_override={"techcrunch_wp": _OkAdapter(), "openalex": _FailAdapter()},
                llm_client=_MockDailyLlm(),
            )
            self.assertEqual(res["status"], "partial")
            self.assertEqual(res["metrics"]["sources_ok"], 1)
            self.assertEqual(res["metrics"]["raw_inserted"], 1)
            self.assertEqual(res["metrics"]["facts_extracted"], 1)
            rep = json.loads((cfg.runs_dir / res["report_id"] / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["is_partial_month"], 1)
            self.assertEqual(rep["window"], "2026-11-29..2026-12-05")  # exactly 7 inclusive days
            self.assertNotIn("/opt/harness", json.dumps(rep))
            self.assertIn("<path>", rep["errors"][0])
            self.assertFalse((cfg.owner_notes_dir / "intel_hub.sqlite").exists())

            # Re-run same day: pending == 0 -> skips extract_window cleanly
            res2 = run_intel_daily(
                cfg, as_of_date="2026-12-05", with_ai=True,
                adapters_override={"techcrunch_wp": _OkAdapter()},
                llm_client=_ExplodingLlm(),
            )
            self.assertEqual(res2["status"], "ok")
            self.assertEqual(res2["metrics"]["facts_extracted"], 0)

    def test_intel_daily_all_fail_with_ai_false_and_multi_month_streak_continuity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = self._cfg(tmp)
            err_res = run_intel_daily(
                cfg, as_of_date="2026-12-05", with_ai=False,
                adapters_override={"openalex": _FailAdapter()},
            )
            self.assertEqual(err_res["status"], "error")

            # Seed 5 continuous months (2026-08..2026-12) so daily rolling must NOT reset streak at t-2!
            live_db = resolve_intel_db_path(cfg, mode="live")
            raws = []
            facts = []
            for idx, m in enumerate(("2026-08", "2026-09", "2026-10", "2026-11", "2026-12")):
                for j, prov in enumerate(("hn_algolia", "techcrunch_wp", "siliconangle_wp")):
                    it = build_manual_item(f"EV {m} {j}", "Body text " * 15, f"{m}-0{j+2}", source_label=prov)
                    raws.append(it)
                    facts.append(AtomicFact(
                        fact_id=f"ff_{idx}_{j}", item_id=it.item_id, source_provider=prov, source_grade="B",
                        published_at=f"{m}-0{j+2}", observed_at="2026-12-05",
                        one_line_fact=f"Vendor{idx}_{j} launched flagship chip {m}.", entity_layer="track",
                        signal_dimension="tech_spark", direction_for_wind="tailwind", materiality_tier="industry_moving",
                        event_outcome="positive_expansion", wind_slug="compute_logic_silicon", wind_label="Compute",
                        affected_tracks_json="[]", entities_json=f'["Vendor{idx}_{j}"]', novelty_tier="breakthrough",
                        engagement_score=None, cluster_key=f"ck_{idx}_{j}", url="", model_tag="m",
                        impact_scope="ecosystem_wide", event_key=f"ek_{idx}_{j}",
                    ))
            upsert_raw_items(live_db, raws)
            apply_extraction_results(live_db, facts=facts, status_updates=[])
            run_intel_daily(cfg, as_of_date="2026-12-10", with_ai=False, adapters_override={"techcrunch_wp": _OkAdapter()})
            dec = [r for r in load_rolling_wind_states(live_db, as_of_month="2026-12") if r["wind_slug"] == "compute_logic_silicon"][0]
            self.assertEqual(dec["window_count"], 5)
            self.assertGreaterEqual(dec["streak_months"], 4)


if __name__ == "__main__":
    unittest.main()
