"""Offline unit tests for RFC-010 Slice 2: deterministic 4-hop PoT engine & restraint gates."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.cycle_lab.config import CheckpointSpec, build_lab_config
from modules.cycle_lab.first_filed import LAB_FIRST_FILED_DDL
from modules.cycle_reasoner import load_default_business_units, load_default_causal_graph
from modules.cycle_reasoner.engine import run_checkpoint_reasoning
from modules.cycle_reasoner.financials import read_company_financial_signals_pit
from modules.intel_hub.models import RawIntelItem
from modules.intel_hub.schema import init_intel_db, upsert_raw_items


def _insert_fact(conn: sqlite3.Connection, fid: str, item_id: str, pub: str, slug: str, direction: str, text: str) -> None:
    conn.execute(
        """
        INSERT INTO atomic_facts (
            fact_id, item_id, source_provider, source_grade, published_at, observed_at,
            one_line_fact, entity_layer, signal_dimension, direction_for_wind,
            materiality_tier, event_outcome, wind_slug, wind_label, affected_tracks_json,
            entities_json, novelty_tier, cluster_key, impact_scope, emerging_theme_tag, url, model_tag
        ) VALUES (?,?, 'hn_algolia','A',?,?,?,'track','organic_pmf',?,'industry_moving',
                  'positive_expansion',?,'L','[]','[]','breakthrough',?,'ecosystem_wide','','','m1')
        """,
        (fid, item_id, pub, pub, text, direction, slug, f"ck_{fid}"),
    )


class CycleReasonerEngineTest(unittest.TestCase):
    def _build_fixture(self, tmp: str):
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
        init_workspace(lab)
        conn = sqlite3.connect(str(lab.metrics_db_path))
        conn.executescript(LAB_FIRST_FILED_DDL)
        for t in ("NVDA", "MU", "TSM", "INTC"):
            conn.execute(
                "INSERT INTO companies (ticker, company_name, archetype, updated_at) VALUES (?,?,'cyclical_compounder','2026-01-01')",
                (t, t),
            )
        # NVDA booming in 2023-Q1..Q2 (disclosed 2023-05-29)
        for fy, fp, pe, fd, rev, gm, dio, roic in (
            (2023, "Q1", "2022-05-01", "2022-05-27", 8.2e9, 0.65, 90, 0.25),
            (2023, "Q2", "2022-07-31", "2022-08-29", 6.7e9, 0.44, 120, 0.12),
            (2023, "Q3", "2022-10-30", "2022-11-21", 5.9e9, 0.54, 130, 0.15),
            (2023, "Q4", "2023-01-29", "2023-02-24", 6.0e9, 0.63, 125, 0.20),
            (2024, "Q1", "2023-04-30", "2023-05-29", 11.0e9, 0.68, 95, 0.35),
        ):
            conn.execute(
                "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, gross_margin, dio, roic, capex_to_dep, updated_at) VALUES ('NVDA','quarterly',?,?,?,?,'sec_xbrl',?,?,?,?,1.5,'2026-01-01')",
                (fy, fp, pe, fd, rev, gm, dio, roic),
            )
            conn.execute("INSERT INTO lab_period_first_filed VALUES ('NVDA','quarterly',?,?,'10-Q','Revenues')", (pe, fd))

        # MU in severe DRAM inventory glut in 2022-Q3 (5 visible quarters so YoY compares 2022-Q4 vs 2021-Q4)
        for fy, fp, pe, fd, rev, gm, dio in (
            (2021, "Q4", "2021-09-02", "2021-10-08", 8.3e9, 0.47, 94),
            (2022, "Q1", "2021-12-02", "2021-12-22", 7.7e9, 0.46, 100),
            (2022, "Q2", "2022-03-03", "2022-03-30", 7.8e9, 0.47, 108),
            (2022, "Q3", "2022-06-02", "2022-06-30", 8.6e9, 0.47, 109),
            (2022, "Q4", "2022-09-01", "2022-09-29", 6.6e9, 0.39, 139),
        ):
            conn.execute(
                "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, gross_margin, dio, roic, capex_to_dep, updated_at) VALUES ('MU','quarterly',?,?,?,?,'sec_xbrl',?,?,?,0.05,1.8,'2026-01-01')",
                (fy, fp, pe, fd, rev, gm, dio),
            )
            conn.execute("INSERT INTO lab_period_first_filed VALUES ('MU','quarterly',?,?,'10-Q','Revenues')", (pe, fd))
        # Company with only 2 quarterly filings must NOT mislabel QoQ as YoY
        for fy, fp, pe, fd, rev, gm, dio in (
            (2022, "Q1", "2022-03-31", "2022-04-28", 5.0e9, 0.50, 80),
            (2022, "Q2", "2022-06-30", "2022-07-28", 6.0e9, 0.52, 75),
        ):
            conn.execute(
                "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, gross_margin, dio, roic, capex_to_dep, updated_at) VALUES ('AMD','quarterly',?,?,?,?,'sec_xbrl',?,?,?,0.15,1.2,'2026-01-01')",
                (fy, fp, pe, fd, rev, gm, dio),
            )
            conn.execute("INSERT INTO lab_period_first_filed VALUES ('AMD','quarterly',?,?,'10-Q','Revenues')", (pe, fd))
        # TSM annual-only & INTC high early CapEx/Dep caveats
        conn.execute(
            "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, gross_margin, dio, roic, capex_to_dep, updated_at) VALUES ('TSM','annual',2022,'FY','2022-12-31','2023-04-20','sec_xbrl',75e9,0.59,80,0.32,2.1,'2026-01-01')"
        )
        conn.execute("INSERT INTO lab_period_first_filed VALUES ('TSM','annual','2022-12-31','2023-04-20','20-F','Revenues')")
        conn.execute(
            "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source, revenue, gross_margin, dio, roic, capex_to_dep, updated_at) VALUES ('INTC','annual',2018,'FY','2018-12-29','2019-02-01','sec_xbrl',70e9,0.61,70,0.20,45.0,'2026-01-01')"
        )
        conn.execute("INSERT INTO lab_period_first_filed VALUES ('INTC','annual','2018-12-29','2019-02-01','10-K','Revenues')")
        conn.commit()
        conn.close()

        intel_db = lab.data_dir / "intel_hub_v33.sqlite"
        init_intel_db(intel_db)
        items = [
            RawIntelItem("i1", "hn_algolia", "A", "2018-12-10", "2018-12-10T00:00:00Z", "", "Crypto", "Mining GPU demand crashes sharply."),
            RawIntelItem("i2", "hn_algolia", "A", "2022-09-15", "2022-09-15T00:00:00Z", "", "DRAM", "Severe DRAM oversupply and inventory glut force wafer cuts."),
            RawIntelItem("i3", "hn_algolia", "A", "2023-05-25", "2023-05-25T00:00:00Z", "", "Training", "Frontier model training cluster CapEx surges amid 2.5D packaging bottleneck."),
            RawIntelItem("i4", "hn_algolia", "A", "2023-05-26", "2023-05-26T00:00:00Z", "", "HBM", "Hyperscale data center buildout drives stacked HBM memory shortage."),
            RawIntelItem("i5", "hn_algolia", "A", "2025-01-27", "2025-01-27T00:00:00Z", "", "Efficiency", "Open-weight distillation efficiency breakthrough cuts training compute cost."),
            RawIntelItem("i6", "hn_algolia", "A", "2020-09-22", "2020-09-22T00:00:00Z", "", "Battery", "New structural battery cells aimed at lower cost and improved manufacturing efficiency."),
        ]
        upsert_raw_items(intel_db, items)
        ic = sqlite3.connect(str(intel_db))
        _insert_fact(ic, "f1", "i1", "2018-12-10", "digital_assets_ledgers", "headwind", "Crypto mining GPU demand collapses after hash price bust.")
        _insert_fact(ic, "f2", "i2", "2022-09-15", "memory_storage_foundry", "headwind", "DRAM memory oversupply and inventory glut trigger capex cuts.")
        _insert_fact(ic, "f3", "i3", "2023-05-25", "software_ai_analytics", "tailwind", "Frontier model training cluster capex surges against advanced packaging bottleneck.")
        _insert_fact(ic, "f4", "i4", "2023-05-26", "memory_storage_foundry", "tailwind", "Hyperscale data center buildout drives stacked HBM memory demand.")
        _insert_fact(ic, "f5", "i5", "2025-01-27", "software_ai_analytics", "headwind", "Open-weight distillation compute efficiency shock challenges training intensity.")
        _insert_fact(ic, "f6", "i6", "2020-09-22", "energy_power_utilities", "tailwind", "Structural battery pack cells target lower cost and higher pack efficiency.")
        ic.commit()
        ic.close()
        return lab, intel_db

    def test_four_hop_reasoning_restraint_and_caveats(self) -> None:
        g = load_default_causal_graph()
        units = load_default_business_units(g)
        with tempfile.TemporaryDirectory() as tmp:
            lab, intel_db = self._build_fixture(tmp)

            # 2018-12 crypto bust -> NVDA MUST be restraint_avoid (NO high_conviction!)
            r18 = run_checkpoint_reasoning(
                CheckpointSpec("2018-Q4", "2018-12-31", "crypto_bust", "negative_control", ""),
                graph=g, units=units, intel_db_path=intel_db, metrics_db_path=lab.metrics_db_path,
            )
            nv18 = next(c for c in r18.candidates if c.company_id == "NVDA")
            self.assertEqual(nv18.verdict_tier, "restraint_avoid")

            # 2022-09 DRAM inventory glut -> MU MUST be restraint_avoid
            r22 = run_checkpoint_reasoning(
                CheckpointSpec("2022-Q3", "2022-09-30", "dram_glut", "negative_control", ""),
                graph=g, units=units, intel_db_path=intel_db, metrics_db_path=lab.metrics_db_path,
            )
            mu22 = next(c for c in r22.candidates if c.company_id == "MU")
            self.assertEqual(mu22.verdict_tier, "restraint_avoid")
            self.assertTrue(mu22.financial_snapshot["is_inventory_glut"])

            # 2023-06 post-guidance inflection -> NVDA high_conviction_bottleneck
            r23 = run_checkpoint_reasoning(
                CheckpointSpec("2023-06", "2023-06-01", "inflection", "positive_test", ""),
                graph=g, units=units, intel_db_path=intel_db, metrics_db_path=lab.metrics_db_path,
            )
            nv23 = next(c for c in r23.candidates if c.company_id == "NVDA")
            self.assertEqual(nv23.verdict_tier, "high_conviction_bottleneck")
            self.assertGreater(nv23.composite_score, 30.0)

            # Unmatched / non-AI generic cost-efficiency fact must NOT fire open_weight_inference_efficiency_shock
            r20 = run_checkpoint_reasoning(
                CheckpointSpec("2020-Q3", "2020-09-30", "early_signal", "early_signal", ""),
                graph=g, units=units, intel_db_path=intel_db, metrics_db_path=lab.metrics_db_path,
            )
            eff20 = next(n for n in r20.node_activations if n.node_id == "open_weight_inference_efficiency_shock")
            self.assertEqual(eff20.fact_count, 0)
            self.assertEqual(eff20.direct_score, 0.0)

            # Caveats preserved for TSM (20-F annual only), INTC (early CapEx/Dep anomaly), unlisted:OpenAI
            tsm_fin = read_company_financial_signals_pit(lab.metrics_db_path, "TSM", "2023-06-01")
            self.assertEqual(tsm_fin["financial_status"], "ok_annual_only")
            self.assertTrue(any("20-F" in c for c in tsm_fin["data_caveats"]))

            intc_fin = read_company_financial_signals_pit(lab.metrics_db_path, "INTC", "2019-06-01")
            self.assertIsNone(intc_fin["capex_to_dep"])
            self.assertTrue(any("anomaly" in c for c in intc_fin["data_caveats"]))

            oai_fin = read_company_financial_signals_pit(lab.metrics_db_path, "unlisted:OpenAI", "2023-06-01")
            self.assertEqual(oai_fin["financial_status"], "unlisted_no_sec_filings")
            self.assertIsNone(oai_fin["revenue_yoy"])

            # Future filing leakage check: NVDA 2023-04-01 MUST NOT see 2023-05-29 filing!
            nv_apr = read_company_financial_signals_pit(lab.metrics_db_path, "NVDA", "2023-04-01")
            self.assertLessEqual(nv_apr["latest_filing_date"], "2023-04-01")

            # 2 quarterly filings must return revenue_yoy=None (never mislabel QoQ as YoY)
            amd_2q = read_company_financial_signals_pit(lab.metrics_db_path, "AMD", "2022-09-30")
            self.assertEqual(amd_2q["financial_status"], "ok_quarterly")
            self.assertIsNone(amd_2q["revenue_yoy"])


if __name__ == "__main__":
    unittest.main()
