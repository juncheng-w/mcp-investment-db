"""Offline unit tests for modules/intel_hub/rolling.py (causal 3-tier EWMA engine)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.core_store import load_config
from modules.intel_hub import (
    AtomicFact,
    compute_rolling_series,
    iter_months,
    load_rolling_wind_states,
    render_rolling_series_markdown,
    resolve_intel_db_path,
    step_ewma_state,
    upsert_raw_items,
)
from modules.intel_hub.adapters import build_manual_item
from modules.intel_hub.schema import apply_extraction_results


def _fact(fid: str, item_id: str, prov: str, pub: str, slug: str, direction: str, dim: str, outcome: str, *, grade: str = "B", text: str = "Concrete fact.") -> AtomicFact:
    return AtomicFact(
        fact_id=fid,
        item_id=item_id,
        source_provider=prov,
        source_grade=grade,
        published_at=pub,
        observed_at="2026-12-25",
        one_line_fact=text,
        entity_layer="track",
        signal_dimension=dim,
        direction_for_wind=direction,
        materiality_tier="industry_moving",
        event_outcome=outcome,
        wind_slug=slug,
        wind_label=slug,
        affected_tracks_json="[]",
        entities_json='["VendorA"]',
        novelty_tier="material_update",
        engagement_score=None,
        cluster_key=fid,
        impact_scope="ecosystem_wide",
        event_key=fid,
        emerging_theme_tag="",
        url="https://example.com",
        model_tag="m",
    )


class TestRollingMomentum(unittest.TestCase):
    def test_iter_months_and_validation(self) -> None:
        ms = iter_months("2022-11", "2023-02")
        self.assertEqual([m[0] for m in ms], ["2022-11", "2022-12", "2023-01", "2023-02"])
        self.assertEqual(ms[3][2], "2023-02-28")
        with self.assertRaises(ValueError):
            iter_months("2023-03", "2023-01")

    def test_three_tier_ewma_gap_decay_and_partial_month(self) -> None:
        s1 = step_ewma_state(
            None,
            {"tailwind_score": 60.0, "headwind_alert": 0.0, "unique_directional_events": 3},
            as_of_month="2023-01",
            wind_slug="software_ai_analytics",
            rolling_sources_3m=2,
        )
        self.assertEqual(s1["ewma_tw"], 60.0)
        self.assertEqual(s1["ewma_net"], 60.0)
        self.assertEqual(s1["ewma_tier"], "A")
        self.assertEqual(s1["streak_months"], 1)
        self.assertEqual(s1["coverage_gap"], 0)

        # Sparse single-event month uses alpha_sparse=0.30 (does not collapse as if gap or full alpha)
        s2 = step_ewma_state(
            s1,
            {"tailwind_score": 20.0, "headwind_alert": 0.0, "unique_directional_events": 1},
            as_of_month="2023-02",
            wind_slug="software_ai_analytics",
            rolling_sources_3m=2,
        )
        self.assertAlmostEqual(s2["ewma_tw"], 48.0, places=1)
        self.assertEqual(s2["decay_alpha"], 0.30)
        self.assertEqual(s2["coverage_gap"], 0)
        self.assertEqual(s2["streak_months"], 2)

        # True zero-coverage gap month: raw_* MUST be None, coverage_gap == 1, pure decay (1 - 0.45)
        s3 = step_ewma_state(
            s2,
            None,
            as_of_month="2023-03",
            wind_slug="software_ai_analytics",
            rolling_sources_3m=2,
        )
        self.assertIsNone(s3["raw_tw"])
        self.assertIsNone(s3["raw_hw"])
        self.assertIsNone(s3["raw_net"])
        self.assertEqual(s3["coverage_gap"], 1)
        self.assertAlmostEqual(s3["ewma_tw"], round(0.55 * 48.0, 1), places=1)
        self.assertEqual(s3["ewma_net"], round(s3["ewma_tw"] - 0.70 * s3["ewma_hw"], 1))

        # Partial month (day 2 of 31 -> clamped_ratio=0.15) avoids cliff drop for BOTH observation and gap
        sp = step_ewma_state(
            s1,
            {"tailwind_score": 10.0, "headwind_alert": 0.0, "unique_directional_events": 2},
            as_of_month="2023-02",
            wind_slug="software_ai_analytics",
            elapsed_ratio=2.0 / 31.0,
            rolling_sources_3m=2,
        )
        self.assertEqual(sp["is_partial_month"], 1)
        self.assertGreater(sp["ewma_tw"], 54.0)

        sp_gap = step_ewma_state(
            s1,
            None,
            as_of_month="2023-02",
            wind_slug="software_ai_analytics",
            elapsed_ratio=1.0 / 31.0,
            rolling_sources_3m=2,
        )
        self.assertEqual(sp_gap["coverage_gap"], 1)
        self.assertEqual(sp_gap["is_partial_month"], 1)
        self.assertGreater(sp_gap["ewma_tw"], 55.0)  # scaled gap decay ~6.75%, NOT 45%!

        # Neutral-only first month MUST NOT drag down first real observation in month 2
        s_neu = step_ewma_state(
            None,
            {"tailwind_score": 0.0, "headwind_alert": 0.0, "unique_directional_events": 0},
            as_of_month="2023-01",
            wind_slug="energy_power_utilities",
        )
        self.assertEqual(s_neu["window_count"], 0)
        s_first_real = step_ewma_state(
            s_neu,
            {"tailwind_score": 52.0, "headwind_alert": 0.0, "unique_directional_events": 2},
            as_of_month="2023-02",
            wind_slug="energy_power_utilities",
            rolling_sources_3m=2,
        )
        self.assertEqual(s_first_real["ewma_tw"], 52.0)
        self.assertEqual(s_first_real["decay_alpha"], 1.0)
        self.assertEqual(s_first_real["momentum_delta"], 0.0)
        self.assertEqual(s_first_real["window_count"], 1)

        # Risk-Alert and negative streak preserved across month-2 gap via 3m Grade-A wide HW memory
        sh = step_ewma_state(
            None,
            {"tailwind_score": 5.0, "headwind_alert": 80.0, "unique_directional_events": 2},
            as_of_month="2023-01",
            wind_slug="fintech_financial_infra",
            rolling_sources_3m=1,
            has_grade_a_wide_hw=True,
        )
        self.assertEqual(sh["ewma_tier"], "Risk-Alert")
        self.assertEqual(sh["streak_months"], -1)
        sh_gap = step_ewma_state(
            sh,
            None,
            as_of_month="2023-02",
            wind_slug="fintech_financial_infra",
            rolling_sources_3m=1,
            has_grade_a_wide_hw=True,
        )
        self.assertEqual(sh_gap["ewma_tier"], "Risk-Alert")
        self.assertEqual(sh_gap["streak_months"], -2)
        self.assertEqual(sh_gap["ewma_net"], round(sh_gap["ewma_tw"] - 0.70 * sh_gap["ewma_hw"], 1))

    def test_as_of_date_future_guard_and_partial_to_complete_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("", encoding="utf-8")
            cfg = load_config(project_root=Path(tmp), env_file=env)
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [build_manual_item(f"X{k}", "Body " * 20, f"2023-02-0{k+1}") for k in range(2)]
            upsert_raw_items(db, raws)
            apply_extraction_results(
                db,
                facts=[
                    _fact("x1", raws[0].item_id, "hn_algolia", "2023-02-01", "cloud_network_infra", "tailwind", "tech_spark", "positive_expansion"),
                    _fact("x2", raws[1].item_id, "techcrunch_wp", "2023-02-02", "cloud_network_infra", "tailwind", "vc_capital", "positive_expansion"),
                ],
                status_updates=[],
            )
            with self.assertRaises(ValueError):
                compute_rolling_series(db, "2023-01", "2023-03", as_of_date="2023-02-10")
            p_res = compute_rolling_series(db, "2023-02", "2023-02", save=True, as_of_date="2023-02-10")
            self.assertEqual(p_res["latest_tracks"][0]["is_partial_month"], 1)
            f_res = compute_rolling_series(db, "2023-02", "2023-02", save=True)
            self.assertEqual(f_res["latest_tracks"][0]["is_partial_month"], 0)
            self.assertEqual(load_rolling_wind_states(db, as_of_month="2023-02")[0]["is_partial_month"], 0)

    def test_causal_pot_and_sqlite_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("", encoding="utf-8")
            cfg = load_config(project_root=Path(tmp), env_file=env)
            db = resolve_intel_db_path(cfg, mode="lab")
            raws = [
                build_manual_item("M1a", "Body " * 20, "2023-01-05"),
                build_manual_item("M1b", "Body " * 20, "2023-01-12"),
                build_manual_item("M1c", "Body " * 20, "2023-01-18"),
                build_manual_item("M3a", "Body " * 20, "2023-03-10"),
            ]
            upsert_raw_items(db, raws)
            apply_extraction_results(
                db,
                facts=[
                    _fact("f1", raws[0].item_id, "hn_algolia", "2023-01-05", "compute_logic_silicon", "tailwind", "tech_spark", "positive_expansion", text="Vendor launched flagship accelerator chip."),
                    _fact("f2", raws[1].item_id, "techcrunch_wp", "2023-01-12", "compute_logic_silicon", "tailwind", "vc_capital", "positive_expansion", text="Chip startup raised $150M Series C."),
                    _fact("f3", raws[2].item_id, "servethehome_wp", "2023-01-18", "compute_logic_silicon", "tailwind", "organic_pmf", "positive_expansion", text="Hyperscaler deployed next-gen rack cluster."),
                ],
                status_updates=[],
            )
            before = compute_rolling_series(db, "2023-01", "2023-02", save=True)
            jan_before = [r for r in before["rows"] if r["as_of_month"] == "2023-01"][0]
            feb_before = [r for r in before["rows"] if r["as_of_month"] == "2023-02"][0]
            self.assertEqual(feb_before["coverage_gap"], 1)
            self.assertIsNone(feb_before["raw_tw"])
            self.assertEqual(len(load_rolling_wind_states(db)), 2)

            # Append future month (2023-03) headwind; Jan and Feb MUST remain bit-identical (strict causal PoT)
            apply_extraction_results(
                db,
                facts=[
                    _fact("f4", raws[3].item_id, "federal_register", "2023-03-10", "compute_logic_silicon", "headwind", "supply_policy", "negative_setback", grade="A", text="Agency banned export of advanced processor."),
                ],
                status_updates=[],
            )
            after = compute_rolling_series(db, "2023-01", "2023-03", save=True)
            jan_after = [r for r in after["rows"] if r["as_of_month"] == "2023-01"][0]
            feb_after = [r for r in after["rows"] if r["as_of_month"] == "2023-02"][0]
            self.assertEqual(jan_before["ewma_net"], jan_after["ewma_net"])
            self.assertEqual(feb_before["ewma_net"], feb_after["ewma_net"])
            md = render_rolling_series_markdown(after)
            self.assertIn("EWMA Rolling Momentum", md)
            self.assertIn("`compute_logic_silicon`", md)


if __name__ == "__main__":
    unittest.main()
