"""Offline unit tests for RFC-013 Slice 1: overlays contract, PoT validator & multi-fundamental."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.cycle_cockpit import (
    CockpitError,
    CockpitOverlayRegistry,
    LocalJsonOverlayProvider,
    build_cockpit_series,
    validate_and_filter_overlays,
)
from modules.cycle_lab.first_filed import LAB_FIRST_FILED_DDL


class CockpitOverlaysTest(unittest.TestCase):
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

    def test_validate_filters_pot_rejects_world_and_trading_cmds_and_forces_sub_pane(self) -> None:
        raw = {
            "price_levels": [
                {
                    "overlay_id": "ok_res",
                    "kind": "resistance",
                    "label": "Resistance 165",
                    "price": 165.0,
                    "start_date": "2026-10-01",
                    "end_date": "2027-03-01",
                    "known_at": "2026-12-10",
                    "epistemic_domain": "market",
                    "derivation_stage": "system_metric",
                    "source_system": "ext_q",
                    "line_style": "dashed",
                },
                {
                    "overlay_id": "future_lvl",
                    "kind": "support",
                    "label": "Future Support",
                    "price": 120.0,
                    "known_at": "2026-12-28",
                    "epistemic_domain": "market",
                    "derivation_stage": "system_metric",
                    "source_system": "ext_q",
                },
                {
                    "overlay_id": "bad_world",
                    "kind": "pivot",
                    "label": "Fake World",
                    "price": 100.0,
                    "known_at": "2026-12-01",
                    "epistemic_domain": "world",
                    "derivation_stage": "derived",
                    "source_system": "ext_q",
                },
                {
                    "overlay_id": "bad_cmd",
                    "kind": "buy_target",
                    "label": "Forbidden",
                    "price": 90.0,
                    "known_at": "2026-12-01",
                    "epistemic_domain": "market",
                    "derivation_stage": "derived",
                    "source_system": "ext_q",
                },
                {
                    "overlay_id": "bad_price",
                    "kind": "support",
                    "label": "Neg",
                    "price": -5.0,
                    "known_at": "2026-12-01",
                    "epistemic_domain": "market",
                    "derivation_stage": "derived",
                    "source_system": "ext_q",
                },
            ],
            "price_zones": [
                {
                    "overlay_id": "ok_zone",
                    "kind": "support_zone",
                    "label": "Support Zone",
                    "price_low": 118.0,
                    "price_high": 126.0,
                    "start_date": "2026-08-01",
                    "end_date": "2027-01-15",
                    "known_at": "2026-12-05",
                    "epistemic_domain": "mixed",
                    "derivation_stage": "system_metric",
                    "source_system": "ext_q",
                },
                {
                    "overlay_id": "bad_zone",
                    "kind": "resistance_zone",
                    "label": "Inverted",
                    "price_low": 150.0,
                    "price_high": 140.0,
                    "known_at": "2026-12-05",
                    "epistemic_domain": "market",
                    "derivation_stage": "derived",
                    "source_system": "ext_q",
                },
            ],
            "custom_series": [
                {
                    "series_id": "ma_price",
                    "label": "VWMA 60",
                    "pane": "main",
                    "unit": "price",
                    "epistemic_domain": "market",
                    "derivation_stage": "derived",
                    "source_system": "ext_q",
                    "points": [
                        {"time": "2026-12-10", "value": 135.2, "known_at": "2026-12-10"},
                        {"time": "2026-12-28", "value": 140.0, "known_at": "2026-12-28"},
                    ],
                },
                {
                    "series_id": "pct_osc",
                    "label": "Mom Pct",
                    "pane": "main",
                    "unit": "percent",
                    "epistemic_domain": "market",
                    "derivation_stage": "derived",
                    "source_system": "ext_q",
                    "points": [{"time": "2026-12-10", "value": 0.12, "known_at": "2026-12-10"}],
                },
            ],
        }
        cleaned, caveats = validate_and_filter_overlays(raw, as_of="2026-12-20", source_hint="NVDA.json")
        self.assertEqual([x["overlay_id"] for x in cleaned["price_levels"]], ["ok_res"])
        self.assertEqual(cleaned["price_levels"][0]["end_date"], "2026-12-20")
        self.assertTrue(cleaned["price_levels"][0]["locked"])
        self.assertEqual([x["overlay_id"] for x in cleaned["price_zones"]], ["ok_zone"])
        self.assertEqual(cleaned["price_zones"][0]["end_date"], "2026-12-20")
        series_map = {s["series_id"]: s for s in cleaned["custom_series"]}
        self.assertEqual(series_map["ma_price"]["pane"], "main")
        self.assertEqual(len(series_map["ma_price"]["points"]), 1)
        # Non-price unit MUST be forced into independent sub-pane
        self.assertEqual(series_map["pct_osc"]["pane"], "sub")
        self.assertTrue(any("已跳过 4 条" in c for c in caveats))
        self.assertTrue(any("强制归入独立副图" in c for c in caveats))

    def test_lab_isolation_malformed_json_and_multi_fundamentals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp)
            # Put a valid overlay JSON in LIVE curated_kb/chart_overlays/
            live_ov = app.curated_kb_dir / "chart_overlays"
            live_ov.mkdir(parents=True, exist_ok=True)
            (live_ov / "NVDA.json").write_text(
                json.dumps({
                    "price_levels": [{
                        "overlay_id": "live_only",
                        "kind": "resistance",
                        "label": "Live R",
                        "price": 200.0,
                        "known_at": "2023-05-01",
                        "epistemic_domain": "market",
                        "derivation_stage": "system_metric",
                        "source_system": "live_q",
                    }]
                }),
                encoding="utf-8",
            )
            # Setup Lab bars + financials
            lab_base = app.data_dir / "_cycle_lab"
            mkt_dir = lab_base / "01_raw_vault/NVDA/market"
            mkt_dir.mkdir(parents=True)
            (mkt_dir / "quote_history_10y.json").write_text(
                json.dumps({"daily_bars": [
                    {"date": "2023-05-30", "open": 38, "high": 42, "low": 37, "close": 40, "adj_close": 40, "volume": 20},
                ]}),
                encoding="utf-8",
            )
            mdb = lab_base / "02_metrics_db/metrics.sqlite"
            mdb.parent.mkdir(parents=True, exist_ok=True)
            c = sqlite3.connect(str(mdb))
            c.executescript(LAB_FIRST_FILED_DDL)
            c.execute(
                "CREATE TABLE financial_periods (ticker TEXT, period_type TEXT, period_end_date TEXT, filing_date TEXT, revenue REAL, gross_margin REAL, dio REAL, roic REAL)"
            )
            for pe, fd, rev in (
                ("2022-04-30", "2022-05-27", 8.0),
                ("2023-04-30", "2023-05-26", 12.0),
            ):
                c.execute("INSERT INTO financial_periods VALUES ('NVDA','quarterly',?,?,?,0.65,90,0.2)", (pe, fd, rev))
                c.execute("INSERT INTO lab_period_first_filed VALUES ('NVDA','quarterly',?,?,'10-Q','Rev')", (pe, fd))
            c.commit()
            c.close()

            # Lab mode MUST NOT read live chart_overlays/
            lab_res = build_cockpit_series(
                app, mode="lab", instrument_type="equity", symbol="NVDA",
                granularity="daily", fundamental_metrics=["revenue_yoy", "gross_margin"], as_of="2023-05-30",
            )
            self.assertEqual(lab_res["pane_overlays"]["price_levels"], [])
            ov_list = lab_res["pane_price"]["fundamental_overlays"]
            self.assertEqual([x["metric"] for x in ov_list], ["revenue_yoy", "gross_margin"])
            self.assertEqual(ov_list[0]["unit"], "percent")
            self.assertTrue(ov_list[0]["zero_line"])
            self.assertFalse(ov_list[1]["zero_line"])
            self.assertEqual(lab_res["pane_price"]["fundamental_overlay"]["metric"], "revenue_yoy")

            # > 2 fundamental_metrics rejected
            with self.assertRaises(CockpitError):
                build_cockpit_series(
                    app, mode="lab", symbol="NVDA",
                    fundamental_metrics=["revenue_yoy", "gross_margin", "dio"],
                )

            # Malformed JSON surfaces caveat with zero absolute path leak
            bad_dir = Path(tmp) / "bad_overlays"
            bad_dir.mkdir()
            (bad_dir / "NVDA.json").write_text("{broken json", encoding="utf-8")
            reg = CockpitOverlayRegistry()
            reg.register(LocalJsonOverlayProvider(overlay_dir=bad_dir))
            chunk, cavs = reg.collect(app, mode="live", instrument_type="equity", symbol="NVDA", as_of="2023-05-30")
            self.assertEqual(chunk["price_levels"], [])
            self.assertTrue(any("JSONDecodeError" in x for x in cavs))
            self.assertNotIn(str(tmp), json.dumps(cavs))

            # Explicit Live load picks up live overlay JSON
            live_mkt = app.raw_vault_dir / "NVDA/market"
            live_mkt.mkdir(parents=True, exist_ok=True)
            (live_mkt / "quote_history_10y.json").write_text(
                json.dumps({"daily_bars": [
                    {"date": "2023-05-30", "open": 38, "high": 42, "low": 37, "close": 40, "adj_close": 40, "volume": 20},
                ]}),
                encoding="utf-8",
            )
            bad_res = build_cockpit_series(
                app, mode="live", symbol="NVDA", granularity="daily",
                fundamental_metrics=[], overlay_registry=reg, as_of="2023-05-30",
            )
            self.assertTrue(any("JSONDecodeError" in x for x in bad_res["meta"]["data_caveats"]))
            self.assertNotIn(str(tmp), json.dumps(bad_res))

            live_res = build_cockpit_series(
                app, mode="live", symbol="NVDA", granularity="daily", fundamental_metrics=[], as_of="2023-05-30",
            )
            self.assertEqual([x["overlay_id"] for x in live_res["pane_overlays"]["price_levels"]], ["live_only"])
            self.assertEqual(live_res["pane_overlays"]["providers"], ["local_json_overlays"])
            self.assertEqual(live_res["pane_price"]["fundamental_overlays"], [])
            self.assertIsNone(live_res["pane_price"]["fundamental_overlay"])


if __name__ == "__main__":
    unittest.main()
