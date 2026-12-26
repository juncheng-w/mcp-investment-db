"""Structural, line-ceiling, ToolGroup conflict, and backward-compatibility tests for RFC-005."""

from __future__ import annotations

import importlib
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, load_config
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.tools import McpToolRegistry, ToolExecutionError


class _StubGroup:
    def __init__(self, names: frozenset[str]) -> None:
        self.TOOL_NAMES = names

    def list_tool_definitions(self, config: AppConfig) -> list[dict[str, Any]]:
        _ = config
        return [
            {
                "name": n,
                "description": f"Stub {n}",
                "annotations": {
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": True,
                    "openWorldHint": False,
                },
                "inputSchema": {"type": "object", "properties": {}},
            }
            for n in sorted(self.TOOL_NAMES)
        ]

    def dispatch_tool(
        self, name: str, args: dict[str, Any], *, config: AppConfig, jobs: JobManager
    ) -> dict[str, Any]:
        _ = (args, config, jobs)
        return {"tool": name}


class TestRfc005Modularization(unittest.TestCase):
    def test_owner_notes_package_exports_and_line_limits(self) -> None:
        pkg_dir = Path(__file__).resolve().parents[1] / "owner_notes"
        self.assertTrue(pkg_dir.is_dir())
        self.assertFalse((pkg_dir.parent / "owner_notes.py").exists())

        for py_file in sorted(pkg_dir.glob("*.py")):
            lines = len(py_file.read_text(encoding="utf-8").splitlines())
            self.assertLess(lines, 450, f"{py_file.name} exceeds 450-line RFC-005 limit ({lines}L)")

        mod = importlib.import_module("modules.mcp_server.owner_notes")
        for sym in (
            "OwnerNotesError",
            "ALLOWED_SCOPES",
            "ALLOWED_ACTION_TYPES",
            "ALLOWED_PATCH_MODES",
            "read_owner_notes",
            "propose_owner_note_update",
            "commit_owner_note_update",
            "rollback_owner_note",
            "find_affected_tickers_for_scope",
            "build_theme_notes_summary",
            "_extract_section_body",
            "_extract_existing_risk_traits",
        ):
            self.assertTrue(hasattr(mod, sym), f"Missing backward-compat symbol: {sym}")

    def test_tools_package_exports_line_limits_and_canonical_order(self) -> None:
        pkg_dir = Path(__file__).resolve().parents[1] / "tools"
        self.assertTrue(pkg_dir.is_dir())
        self.assertFalse((pkg_dir.parent / "tools.py").exists())

        for py_file in sorted(pkg_dir.glob("*.py")):
            lines = len(py_file.read_text(encoding="utf-8").splitlines())
            self.assertLess(lines, 500, f"{py_file.name} exceeds 500-line RFC-005 limit ({lines}L)")

        tools_mod = importlib.import_module("modules.mcp_server.tools")
        for sym in (
            "McpToolRegistry",
            "ToolExecutionError",
            "_search_raw_filings",
            "curate_ticker",
            "generate_briefing",
            "ingest_ticker",
            "ingest_market_ticker",
            "compute_ticker_metrics",
            "run_delta_monitor",
            "run_tracking_cycle",
        ):
            self.assertTrue(hasattr(tools_mod, sym), f"Missing backward-compat symbol: {sym}")

        expected_order = [
            "list_companies",
            "get_decision_dossier",
            "get_owner_notes",
            "search_raw_filings",
            "get_evidence_links",
            "get_latest_briefing",
            "check_deltas",
            "propose_owner_note_update",
            "commit_owner_note_update",
            "rollback_owner_note",
            "dispatch_ingest_and_metrics",
            "dispatch_curate",
            "dispatch_briefing",
            "get_job_status",
            "manage_tracking_policy",
            "ingest_market_event",
            "dispatch_tracking_cycle",
            "get_api_cost_summary",
            "get_logic_history",
            "diff_logic_commits",
            "time_travel_logic",
            "tag_logic_state",
            "sync_manual_logic_notes",
            "get_logic_health_tick",
            "list_logic_claims",
            "link_event_to_claims",
            "evaluate_entity_rules",
            "manage_claim_rules",
            "get_forward_ledger_report",
            "propose_forward_claim",
            "get_live_card_schema",
            "get_live_cards",
            "propose_live_card",
            "commit_live_card",
        ]
        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            reg = McpToolRegistry(cfg, JobManager(Path(td) / "jobs.json"))
            actual_order = [t["name"] for t in reg.list_tools()]
            self.assertEqual(actual_order, expected_order)
            with self.assertRaises(ToolExecutionError):
                reg.call_tool("nonexistent_tool", {})

    def test_tool_group_duplicate_collision_and_extension_append(self) -> None:
        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            jm = JobManager(Path(td) / "jobs.json")
            g1 = _StubGroup(frozenset({"alpha", "beta"}))
            g2_dup = _StubGroup(frozenset({"beta", "gamma"}))
            with self.assertRaises(ValueError):
                McpToolRegistry(cfg, jm, tool_groups=(g1, g2_dup))

            g3_extra = _StubGroup(frozenset({"future_clock_tool"}))
            reg = McpToolRegistry(cfg, jm, tool_groups=(g1, g3_extra))
            names = [t["name"] for t in reg.list_tools()]
            self.assertEqual(names, ["alpha", "beta", "future_clock_tool"])
            self.assertEqual(reg.call_tool("future_clock_tool", {}), {"tool": "future_clock_tool"})

            # Canonical + appended ordering invariant with real default ToolGroups
            from modules.mcp_server.tools.registry import _TOOL_GROUPS

            reg_ext = McpToolRegistry(cfg, jm, tool_groups=(*_TOOL_GROUPS, g3_extra))
            ext_names = [t["name"] for t in reg_ext.list_tools()]
            self.assertEqual(len(ext_names), 35)
            self.assertEqual(ext_names[-1], "future_clock_tool")
            self.assertEqual(ext_names[0], "list_companies")
            self.assertEqual(ext_names[-2], "commit_live_card")

    def test_registry_list_tools_consistency_guards_and_mock_patch(self) -> None:
        from unittest import mock

        class _BadGroup:
            def __init__(self, names: frozenset[str], defs: list[dict[str, Any]]) -> None:
                self.TOOL_NAMES = names
                self._defs = defs

            def list_tool_definitions(self, config: AppConfig) -> list[dict[str, Any]]:
                _ = config
                return list(self._defs)

            def dispatch_tool(
                self, name: str, args: dict[str, Any], *, config: AppConfig, jobs: JobManager
            ) -> dict[str, Any]:
                _ = (name, args, config, jobs)
                return {}

        cfg = load_config()
        with tempfile.TemporaryDirectory() as td:
            jm = JobManager(Path(td) / "jobs.json")
            # 1. Missing definition for declared TOOL_NAMES
            with self.assertRaises(ValueError):
                McpToolRegistry(cfg, jm, tool_groups=(_BadGroup(frozenset({"a"}), []),)).list_tools()
            # 2. Definition returned that is absent from TOOL_NAMES
            with self.assertRaises(ValueError):
                McpToolRegistry(
                    cfg, jm, tool_groups=(_BadGroup(frozenset({"a"}), [{"name": "a"}, {"name": "b"}]),)
                ).list_tools()
            # 3. Duplicate definition returned by a single group
            with self.assertRaises(ValueError):
                McpToolRegistry(
                    cfg, jm, tool_groups=(_BadGroup(frozenset({"a"}), [{"name": "a"}, {"name": "a"}]),)
                ).list_tools()
            # 4. Empty tool name in definition
            with self.assertRaises(ValueError):
                McpToolRegistry(
                    cfg, jm, tool_groups=(_BadGroup(frozenset({"a"}), [{"name": ""}]),)
                ).list_tools()

            # 5. mock.patch("modules.mcp_server.tools.<fn>") intercepts dispatch cleanly
            reg = McpToolRegistry(cfg, jm)
            with mock.patch(
                "modules.mcp_server.tools.run_delta_monitor",
                return_value={"status": "mocked_ok"},
            ) as patched:
                out = reg.call_tool("check_deltas", {"tickers": ["V"]})
                self.assertEqual(out, {"status": "mocked_ok"})
                patched.assert_called_once()

            # 6. Submodules import cleanly without circular errors
            for mod_name in (
                "modules.mcp_server.owner_notes.common",
                "modules.mcp_server.owner_notes.render",
                "modules.mcp_server.owner_notes.reader",
                "modules.mcp_server.owner_notes.proposals",
                "modules.mcp_server.owner_notes.lifecycle",
                "modules.mcp_server.tools.common",
                "modules.mcp_server.tools.filing_search",
                "modules.mcp_server.tools.dossier",
                "modules.mcp_server.tools.group_query",
                "modules.mcp_server.tools.group_notes",
                "modules.mcp_server.tools.group_dispatch",
                "modules.mcp_server.tools.group_tracking",
                "modules.mcp_server.tools.registry",
            ):
                self.assertIsNotNone(importlib.import_module(mod_name))


if __name__ == "__main__":
    unittest.main()
