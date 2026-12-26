"""Unit tests for RFC-015 Slice 3: LiveCardsOverlayProvider Lab isolation & Live projection."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.cycle_cockpit.overlays import default_overlay_registry
from modules.live_cards import save_card_direct
from modules.live_cards.overlay_provider import LiveCardsOverlayProvider
from modules.virtual_clock.clock import ResearchClock


def _make_cfg(root: Path):
    base = load_config(project_root=Path(__file__).resolve().parents[3])
    return base.__class__(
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


class OverlayProviderTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = _make_cfg(Path(self.tmp.name))
        init_workspace(self.cfg)
        self.clk = ResearchClock(real_now_override=datetime.fromisoformat("2026-12-26T08:00:00+00:00"))
        save_card_direct(
            self.cfg,
            {
                "card_id": "proj_card",
                "title": "Projection Card",
                "card_kind": "tactical_playbook",
                "status": "active",
                "widgets": [{"type": "live_markdown"}],
                "chart_projection": {
                    "symbols": ["FTNT", "NDX"],
                    "price_levels": [
                        {"symbol": "FTNT", "kind": "reference_level", "price": 175.0, "label": "Ref Anchor"},
                        {"symbol": "FTNT", "kind": "buy_now_bad", "price": 160.0, "label": "Invalid"},
                    ],
                    "price_zones": [
                        {"symbol": "FTNT", "kind": "resistance_zone", "price_low": 195.0, "price_high": 205.0, "label": "High Zone"},
                    ],
                },
            },
            clock=self.clk,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_lab_mode_strictly_isolated(self) -> None:
        prov = LiveCardsOverlayProvider()
        res, _ = prov.fetch(self.cfg, mode="lab", instrument_type="equity", symbol="FTNT", as_of="2026-12-26")
        self.assertEqual(res["price_levels"], [])
        self.assertEqual(res["price_zones"], [])

    def test_live_mode_projects_valid_overlays_only(self) -> None:
        prov = LiveCardsOverlayProvider()
        res, _ = prov.fetch(self.cfg, mode="live", instrument_type="equity", symbol="FTNT", as_of="2026-12-26")
        self.assertEqual(len(res["price_levels"]), 1)
        self.assertEqual(res["price_levels"][0]["price"], 175.0)
        self.assertEqual(res["price_levels"][0]["epistemic_domain"], "mixed")
        self.assertEqual(len(res["price_zones"]), 1)

        # Registered in default_overlay_registry
        reg = default_overlay_registry()
        merged, _ = reg.collect(self.cfg, mode="live", instrument_type="equity", symbol="FTNT", as_of="2026-12-26")
        self.assertIn("live_cards", merged["providers"])


if __name__ == "__main__":
    unittest.main()
