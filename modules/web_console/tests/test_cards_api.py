"""Unit tests for RFC-015 Slice 4: web_console cards_api & XSS-safe frontend checks."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.live_cards import propose_card
from modules.mcp_server.config import McpServerConfig
from modules.mcp_server.jobs import JobManager
from modules.web_console.api import WebUiError, dispatch_ui_get_api, dispatch_ui_post_api
from modules.web_console.static_server import STATIC_DIR, serve_static_asset


def _make_mcp_cfg(root: Path) -> McpServerConfig:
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
    return McpServerConfig(
        app=app,
        host="127.0.0.1",
        port=0,
        api_token="t",
        public_base_url="http://127.0.0.1",
        oauth_client_id="cid",
        oauth_client_secret="csec",
        owner_password="pw",
        state_dir=app.data_dir / "_mcp_state",
    )


class WebCardsApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = _make_mcp_cfg(Path(self.tmp.name))
        self.jobs = JobManager(self.cfg.app.data_dir / "_mcp_state")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_cards_api_lifecycle_and_proposal_commit(self) -> None:
        listed = dispatch_ui_get_api("/api/ui/cards", {}, config=self.cfg, jobs=self.jobs)
        self.assertEqual(listed["cards"], [])
        self.assertIn("market_pulse", listed)

        schema = dispatch_ui_get_api("/api/ui/cards/schema", {}, config=self.cfg, jobs=self.jobs)
        self.assertIn("signal_matrix", schema["widget_types"])

        spec = {
            "card_id": "ui_card_1",
            "title": "UI Test Card",
            "card_kind": "tactical_playbook",
            "status": "active",
            "widgets": [{"type": "live_markdown", "auto_log_enabled": True}],
            "markdown_body": "See https://example.com/path/to/article and 2026/12/20 notes <script>alert(1)</script>",
        }
        prop = propose_card(self.cfg.app, spec, reason_summary="From AI")
        res = dispatch_ui_post_api(
            "/api/ui/cards/proposal/commit",
            {"proposal_id": prop["proposal_id"]},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(res["card"]["revision"], 1)
        # Ensure URLs and slash dates are NOT corrupted by error-message path scrubber
        got = dispatch_ui_get_api("/api/ui/cards/ui_card_1", {}, config=self.cfg, jobs=self.jobs)
        self.assertIn("https://example.com/path/to/article", got["card"]["markdown_body"])
        self.assertIn("2026/12/20", got["card"]["markdown_body"])

        spec["title"] = "UI Test Card v2"
        saved = dispatch_ui_post_api(
            "/api/ui/cards/save",
            {"spec": spec, "expected_revision": 1},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(saved["card"]["revision"], 2)
        self.assertEqual(len(saved["history"]), 1)

        # Revision conflict rejected
        with self.assertRaises(WebUiError):
            dispatch_ui_post_api(
                "/api/ui/cards/save",
                {"spec": spec, "expected_revision": 1},
                config=self.cfg,
                jobs=self.jobs,
            )

        rb = dispatch_ui_post_api(
            "/api/ui/cards/rollback",
            {"card_id": "ui_card_1", "snapshot_name": saved["history"][0]["snapshot_name"]},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(rb["card"]["title"], "UI Test Card")

        arch = dispatch_ui_post_api(
            "/api/ui/cards/archive",
            {"card_id": "ui_card_1"},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(arch["card"]["status"], "archived")

    def test_static_assets_served_and_markdown_escapes_html(self) -> None:
        for rel in ("styles/cards_view.css", "js/views/cards_view.js", "js/views/card_widgets.js"):
            code, _, body, _ = serve_static_asset(rel)
            self.assertEqual(code, 200, rel)
            self.assertGreater(len(body), 100)
        widgets_src = (STATIC_DIR / "js/views/card_widgets.js").read_text(encoding="utf-8")
        self.assertIn("escapeHtml(raw)", widgets_src)
        self.assertNotIn("innerHTML", widgets_src)


if __name__ == "__main__":
    unittest.main()
