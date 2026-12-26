"""Offline unit tests for RFC-012 Slice 1: L2 cycle_cockpit OHLCV & PoT 3-pane projection."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import init_workspace, load_config
from modules.cycle_cockpit import (
    CockpitError,
    CockpitNotFoundError,
    aggregate_ohlcv_bars,
    build_cockpit_catalog,
    build_cockpit_series,
    load_equity_daily_bars,
)
from modules.cycle_lab.first_filed import LAB_FIRST_FILED_DDL


class CycleCockpitProjectionTest(unittest.TestCase):
    def _make_app(self, tmp: str):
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
            }
        )
        init_workspace(app)
        return app

    def test_ohlcv_split_adjustment_and_weekly_monthly_aggregation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp)
            mkt_dir = app.data_dir / "_cycle_lab/01_raw_vault/NVDA/market"
            mkt_dir.mkdir(parents=True)
            (mkt_dir / "quote_history_10y.json").write_text(
                json.dumps({
                    "daily_bars": [
                        {"date": "2023-05-22", "open": 300, "high": 310, "low": 295, "close": 305, "adj_close": 30.5, "volume": 100},
                        {"date": "2023-05-26", "open": 380, "high": 400, "low": 370, "close": 390, "adj_close": 39.0, "volume": 200},
                        {"date": "2023-05-31", "open": 395, "high": 410, "low": 385, "close": 378, "adj_close": 37.8, "volume": 150},
                        {"date": "2023-06-05", "open": 400, "high": 420, "low": 390, "close": 415, "adj_close": 41.5, "volume": 100},
                        {"date": "2023-06-06", "open": -1, "high": 1, "low": 1, "close": 1, "adj_close": 1, "volume": 1},
                    ]
                }),
                encoding="utf-8",
            )
            daily, policy = load_equity_daily_bars(app.data_dir / "_cycle_lab/01_raw_vault", "NVDA", as_of="2023-05-31")
            self.assertEqual(policy, "split_div_adjusted")
            self.assertEqual(len(daily), 3)  # excludes 2023-06-05 future & bad row
            self.assertAlmostEqual(daily[0]["close"], 30.5, places=3)

            weekly = aggregate_ohlcv_bars(daily, "weekly")
            self.assertEqual(len(weekly), 2)
            # Week 1 last real trading date is 2023-05-26 (never weekend!)
            self.assertEqual(weekly[0]["time"], "2023-05-26")
            self.assertEqual(weekly[0]["volume"], 300.0)
            self.assertEqual(weekly[0]["high"], 40.0)

            monthly = aggregate_ohlcv_bars(daily, "monthly")
            self.assertEqual(len(monthly), 1)
            self.assertEqual(monthly[0]["time"], "2023-05-31")
            self.assertEqual(monthly[0]["volume"], 450.0)

    def test_lab_pot_no_lookahead_and_zero_logic_vcs_touch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp)
            lab_base = app.data_dir / "_cycle_lab"
            mkt_dir = lab_base / "01_raw_vault/NVDA/market"
            mkt_dir.mkdir(parents=True)
            (mkt_dir / "quote_history_10y.json").write_text(
                json.dumps({"daily_bars": [
                    {"date": "2023-05-15", "open": 28, "high": 30, "low": 27, "close": 29, "adj_close": 29, "volume": 10},
                    {"date": "2023-05-30", "open": 38, "high": 42, "low": 37, "close": 40, "adj_close": 40, "volume": 20},
                ]}),
                encoding="utf-8",
            )
            mdb = lab_base / "02_metrics_db/metrics.sqlite"
            mdb.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(str(mdb))
            c.executescript(LAB_FIRST_FILED_DDL)
            c.execute(
                """
                CREATE TABLE financial_periods (
                    ticker TEXT, period_type TEXT, period_end_date TEXT,
                    filing_date TEXT, revenue REAL, gross_margin REAL, dio REAL, roic REAL
                )
                """
            )
            for pe, fd, rev in (
                ("2022-04-30", "2022-05-27", 8.0),
                ("2022-07-31", "2022-08-29", 6.7),
                ("2022-10-30", "2022-11-21", 5.9),
                ("2023-01-29", "2023-02-24", 6.0),
                ("2023-04-30", "2023-05-26", 12.0),
            ):
                c.execute("INSERT INTO financial_periods VALUES ('NVDA','quarterly',?,?,?,0.65,90,0.2)", (pe, fd, rev))
                c.execute("INSERT INTO lab_period_first_filed VALUES ('NVDA','quarterly',?,?,'10-Q','Rev')", (pe, fd))
            c.commit()
            c.close()

            with mock.patch("modules.logic_vcs.build_bitemporal_horizon_view", side_effect=AssertionError("Lab MUST NOT call logic_vcs")):
                payload = build_cockpit_series(
                    app, mode="lab", instrument_type="equity", symbol="NVDA",
                    granularity="daily", fundamental_metric="revenue_yoy", as_of="2023-05-30",
                )
            pts = payload["pane_price"]["fundamental_overlay"]["points"]
            # On 2023-05-15, FY24Q1 (filed 2023-05-26) is NOT yet visible -> None (no lookahead, no 0!)
            self.assertIsNone(pts[0]["value"])
            # On 2023-05-30, FY24Q1 IS visible -> +50% YoY
            self.assertAlmostEqual(pts[1]["value"], 0.5, places=3)
            # Pre-2025 nvda_dc_scale_2025 business unit MUST NOT appear at 2023-05-30
            bu_ids = [b["mapping_id"] for b in payload["pane_timeline"]["business_units"]]
            self.assertNotIn("nvda_dc_scale_2025", bu_ids)
            self.assertNotIn(str(tmp), json.dumps(payload))

            cat = build_cockpit_catalog(app, mode="lab")
            self.assertEqual(len(cat["equities"]), 12)

            with self.assertRaises(CockpitError):
                build_cockpit_series(app, mode="invalid")
            with self.assertRaises(CockpitNotFoundError):
                build_cockpit_series(app, mode="lab", instrument_type="macro_series", symbol="no.such.series")


if __name__ == "__main__":
    unittest.main()
