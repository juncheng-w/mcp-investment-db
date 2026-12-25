"""Unit tests for modules.macro_ingestor.console_service (bitemporal PoT views)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.macro_ingestor.console_service import get_macro_series_points, list_macro_series_summary
from modules.macro_ingestor.models import RawObservation
from modules.macro_ingestor.schema import init_macro_db, insert_observations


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


class MacroConsoleServiceTest(unittest.TestCase):
    def test_bitemporal_vintage_cutoff_and_unknown_series_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_cfg(tmp)
            db_path = init_macro_db(app)
            conn = sqlite3.connect(str(db_path))
            insert_observations(
                conn,
                "credit.us_hy_oas",
                "fred_csv",
                "BAMLH0A0HYM2",
                [
                    RawObservation(obs_date="2022-09-30", vintage_date="2022-10-01", value=5.43, vintage_precision="exact"),
                    RawObservation(obs_date="2022-09-30", vintage_date="2023-01-15", value=5.61, vintage_precision="exact"),
                    RawObservation(obs_date="2023-06-30", vintage_date="2023-07-01", value=4.05, vintage_precision="exact"),
                ],
                "2023-07-02T00:00:00Z",
            )
            conn.commit()
            conn.close()

            s_old = list_macro_series_summary(app, as_of="2022-10-15")
            hy = next(x for x in s_old["series"] if x["canonical_id"] == "credit.us_hy_oas")
            self.assertAlmostEqual(hy["latest_value"], 5.43, places=2)
            self.assertEqual(hy["revision_rows"], 0)
            self.assertNotIn(str(app.data_dir), json.dumps(s_old))

            p_new = get_macro_series_points(app, "credit.us_hy_oas", as_of="2023-12-31")
            self.assertEqual(p_new["stats"]["count"], 2)
            self.assertEqual(p_new["stats"]["revision_rows"], 1)
            self.assertAlmostEqual(p_new["chart_points"][0]["value"], 5.61, places=2)

            p_win = get_macro_series_points(
                app, "credit.us_hy_oas", as_of="2023-12-31", start_date="2023-01-01", end_date="2023-12-31"
            )
            self.assertEqual(p_win["stats"]["count"], 1)
            self.assertEqual(p_win["stats"]["revision_rows"], 0)

            s_stale = list_macro_series_summary(app, as_of="2025-01-01")
            hy_stale = next(x for x in s_stale["series"] if x["canonical_id"] == "credit.us_hy_oas")
            self.assertTrue(hy_stale["stale"])

            with self.assertRaises(ValueError):
                get_macro_series_points(app, "does_not_exist")

    def test_missing_db_returns_exists_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_cfg(tmp)
            p = get_macro_series_points(app, "credit.us_hy_oas", as_of="2023-12-31")
            self.assertFalse(p["exists"])
            self.assertEqual(p["chart_points"], [])


if __name__ == "__main__":
    unittest.main()
