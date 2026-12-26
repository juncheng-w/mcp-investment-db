"""Unit tests for RFC-015 Slice 3: MCP live_cards_tools two-stage workflow & schema."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.mcp_server import live_cards_tools
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.tools.common import ToolExecutionError
from modules.mcp_server.tools.registry import McpToolRegistry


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


class LiveCardsMcpToolsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = _make_cfg(Path(self.tmp.name))
        init_workspace(self.cfg)
        self.jobs = JobManager(self.cfg.data_dir / "_mcp_state")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_registry_registers_four_tools(self) -> None:
        reg = McpToolRegistry(self.cfg, self.jobs)
        names = {t["name"] for t in reg.list_tools()}
        self.assertTrue(live_cards_tools.TOOL_NAMES.issubset(names))
        self.assertEqual(len(live_cards_tools.TOOL_NAMES), 4)

    def test_schema_propose_confirm_gate_and_get(self) -> None:
        schema = live_cards_tools.handle_tool_call("get_live_card_schema", {}, config=self.cfg, jobs=self.jobs)
        self.assertIn("metric_strip", schema["widget_types"])
        self.assertGreaterEqual(len(schema["available_macro_series"]), 34)

        bad_spec = {"card_id": "bad", "title": "Bad", "widgets": [{"type": "signal_matrix", "signals": [{"signal_id": "s", "label": "X", "conditions": [{"label": "evil", "expr": "__import__('os')"}]}]}]}
        with self.assertRaises(ToolExecutionError):
            live_cards_tools.handle_tool_call("propose_live_card", {"spec": bad_spec}, config=self.cfg, jobs=self.jobs)

        spec = {
            "card_id": "mcp_test_card",
            "title": "MCP Test Card",
            "card_kind": "thesis_watchlist",
            "status": "active",
            "widgets": [{"type": "live_markdown", "auto_log_enabled": True}],
            "markdown_body": "Hello live card",
        }
        prop = live_cards_tools.handle_tool_call(
            "propose_live_card",
            {"spec": spec, "reason_summary": "Unit test"},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(prop["status"], "pending")
        self.assertTrue(prop["requires_confirmation"])

        # Cannot commit without explicit confirmation
        with self.assertRaises(ToolExecutionError):
            live_cards_tools.handle_tool_call(
                "commit_live_card",
                {"proposal_id": prop["proposal_id"], "owner_confirmed": False},
                config=self.cfg,
                jobs=self.jobs,
            )

        committed = live_cards_tools.handle_tool_call(
            "commit_live_card",
            {"proposal_id": prop["proposal_id"], "owner_confirmed": True},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(committed["revision"], 1)

        got = live_cards_tools.handle_tool_call(
            "get_live_cards",
            {"card_id": "mcp_test_card", "include_market_pulse": True, "include_pending_proposals": True},
            config=self.cfg,
            jobs=self.jobs,
        )
        self.assertEqual(got["count"], 1)
        self.assertIn("market_pulse", got)
        self.assertEqual(got["pending_proposals"], [])


if __name__ == "__main__":
    unittest.main()
