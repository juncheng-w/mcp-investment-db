"""Offline unit tests for RFC-012 Slice 2: /api/ui/cockpit/* read-only routes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.web_console.api import WebUiError, WebUiNotFoundError, dispatch_ui_get_api
from test_pipelines_console import _make_server_cfg


class CockpitApiTest(unittest.TestCase):
    def test_cockpit_catalog_and_series_validation_and_no_path_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            mkt_dir = cfg.app.data_dir / "_cycle_lab/01_raw_vault/NVDA/market"
            mkt_dir.mkdir(parents=True)
            (mkt_dir / "quote_history_10y.json").write_text(
                json.dumps({"daily_bars": [
                    {"date": "2023-05-26", "open": 38, "high": 40, "low": 37, "close": 39, "adj_close": 39, "volume": 100},
                ]}),
                encoding="utf-8",
            )
            cat = dispatch_ui_get_api("/api/ui/cockpit/catalog", {"mode": "lab"}, config=cfg, jobs=jobs)
            self.assertEqual(len(cat["equities"]), 12)
            self.assertNotIn(str(tmp), json.dumps(cat))

            res = dispatch_ui_get_api(
                "/api/ui/cockpit/series",
                {"mode": "lab", "instrument_type": "equity", "symbol": "NVDA", "granularity": "weekly"},
                config=cfg,
                jobs=jobs,
            )
            self.assertEqual(res["meta"]["symbol"], "NVDA")
            self.assertEqual(len(res["pane_price"]["bars"]), 1)
            self.assertNotIn(str(tmp), json.dumps(res))

            with self.assertRaises(WebUiError):
                dispatch_ui_get_api("/api/ui/cockpit/catalog", {"mode": "bad"}, config=cfg, jobs=jobs)
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/cockpit/series",
                    {"mode": "lab", "instrument_type": "equity", "symbol": "../.env"},
                    config=cfg,
                    jobs=jobs,
                )
            with self.assertRaises(WebUiNotFoundError):
                dispatch_ui_get_api(
                    "/api/ui/cockpit/series",
                    {"mode": "lab", "instrument_type": "macro_series", "symbol": "missing.series"},
                    config=cfg,
                    jobs=jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/cockpit/series",
                    {"mode": "lab", "instrument_type": "equity", "symbol": "NVDA", "as_of": "bad-date"},
                    config=cfg,
                    jobs=jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/cockpit/series",
                    {"mode": "lab", "instrument_type": "equity", "symbol": "NVDA", "eval_run_id": "../bad"},
                    config=cfg,
                    jobs=jobs,
                )


if __name__ == "__main__":
    unittest.main()
