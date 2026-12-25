"""Unit tests for modules.cycle_lab.console_service (strict PoT & zero path leak)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.cycle_lab.config import build_lab_config
from modules.cycle_lab.console_service import get_cycle_lab_overview, get_cycle_lab_slice
from modules.cycle_lab.first_filed import LAB_FIRST_FILED_DDL


def _make_cfg(tmp: str):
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
    return app


class CycleLabConsoleServiceTest(unittest.TestCase):
    def test_pot_slice_excludes_future_filings_and_future_prices(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_cfg(tmp)
            lab = build_lab_config(app)
            init_workspace(lab)
            conn = sqlite3.connect(str(lab.metrics_db_path))
            conn.executescript(LAB_FIRST_FILED_DDL)
            conn.execute(
                "INSERT INTO companies (ticker, company_name, archetype, updated_at) VALUES ('NVDA','NVIDIA','compounder','2026-01-01')"
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source,
                    revenue, gross_margin, operating_margin, roic, dio, capex_to_dep, fcf_standard, updated_at
                ) VALUES ('NVDA','quarterly',2023,'Q4','2023-01-29','2024-02-21','sec_xbrl',6.05e9,0.633,0.208,0.25,110,1.2,1.7e9,'2026-01-01')
                """
            )
            conn.execute(
                """
                INSERT INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, source,
                    revenue, gross_margin, operating_margin, roic, dio, capex_to_dep, fcf_standard, updated_at
                ) VALUES ('NVDA','quarterly',2024,'Q1','2023-04-30','2023-05-29','sec_xbrl',7.19e9,0.646,0.298,0.32,95,1.1,2.6e9,'2026-01-01')
                """
            )
            # Recover true first-filed date for the older quarter
            conn.execute(
                "INSERT INTO lab_period_first_filed VALUES ('NVDA','quarterly','2023-01-29','2023-02-24','10-K','Revenues')"
            )
            conn.execute(
                "INSERT INTO lab_period_first_filed VALUES ('NVDA','quarterly','2023-04-30','2023-05-29','10-Q','Revenues')"
            )
            conn.commit()
            conn.close()

            mkt_dir = lab.raw_vault_dir / "NVDA" / "market"
            mkt_dir.mkdir(parents=True)
            (mkt_dir / "quote_history_10y.json").write_text(
                json.dumps({
                    "daily_bars": [
                        {"date": "2023-03-31", "close": 27.78},
                        {"date": "2023-05-30", "close": 40.11},
                    ]
                }),
                encoding="utf-8",
            )

            ov = get_cycle_lab_overview(app)
            self.assertTrue(ov["exists"])
            self.assertEqual(len(ov["checkpoints"]), 8)
            self.assertNotIn(str(lab.data_dir), json.dumps(ov))

            s_apr = get_cycle_lab_slice(app, as_of="2023-04-01", ticker="NVDA")
            row = s_apr["rows"][0]
            self.assertEqual(row["visible_periods"], 1)
            self.assertEqual(row["excluded_future_filed"], 1)
            self.assertEqual(row["latest_period_end_date"], "2023-01-29")
            self.assertEqual(row["latest_price_date"], "2023-03-31")
            self.assertAlmostEqual(row["latest_price"], 27.78, places=2)
            self.assertEqual(len(s_apr["detail"]["price_series"]), 1)
            self.assertEqual(len(s_apr["detail"]["quarterly_series"]), 1)

            with self.assertRaises(ValueError):
                get_cycle_lab_slice(app, as_of="2023-04-01", ticker="INVALID")


if __name__ == "__main__":
    unittest.main()
