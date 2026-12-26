"""End-to-end integration tests for RFC-001 owner_notes VCS hooks and MCP VCS tools."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from modules.core_store import get_db_connection, init_workspace, load_config, upsert_company
from modules.logic_vcs import get_commit_detail, get_commit_log, verify_chain
from modules.mcp_server.owner_notes import (
    OwnerNotesError,
    commit_owner_note_update,
    propose_owner_note_update,
    rollback_owner_note,
)
from modules.mcp_server.server import McpProtocolHandler
from modules.mcp_server.tools import McpToolRegistry
from modules.mcp_server.jobs import JobManager


def _make_cfg(tmp: Path):
    repo_root = Path(__file__).resolve().parents[3]
    cfg = load_config(project_root=repo_root)
    return cfg.__class__(
        **{
            **cfg.__dict__,
            "data_dir": tmp / "data",
            "raw_vault_dir": tmp / "data/01_raw_vault",
            "metrics_db_dir": tmp / "data/02_metrics_db",
            "metrics_db_path": tmp / "data/02_metrics_db/metrics.sqlite",
            "metrics_exports_dir": tmp / "data/02_metrics_db/exports",
            "curated_kb_dir": tmp / "data/03_curated_kb",
            "owner_notes_dir": tmp / "data/04_owner_notes",
            "mandates_dir": tmp / "data/04_owner_notes/mandates",
            "runs_dir": tmp / "runs",
        }
    )


class TestOwnerNotesVcsIntegration(unittest.TestCase):
    def _seed_company(self, cfg, ticker: str = "ACME", archetype: str = "compounder") -> None:
        init_workspace(cfg)
        conn = get_db_connection(cfg)
        try:
            upsert_company(
                conn, cfg, ticker, company_name="Acme Corp", archetype=archetype, archetype_confirmed_by_owner=1
            )
        finally:
            conn.close()

    def test_propose_commit_auto_sync_and_non_destructive_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            self._seed_company(cfg, "ACME", "compounder")

            # Invalid vocab rejected loudly in propose phase
            with self.assertRaises(OwnerNotesError):
                propose_owner_note_update(
                    cfg,
                    ticker="ACME",
                    action_type="add",
                    reason_summary="bad stance",
                    investment_thesis_and_horizon="Test",
                    stance="invalid_stance",
                )

            # Backward-compatible propose/commit WITHOUT metadata
            p1 = propose_owner_note_update(
                cfg,
                ticker="ACME",
                action_type="add",
                reason_summary="Initial thesis",
                investment_thesis_and_horizon="Durable cash flows.",
                archetype="compounder",
            )
            c1 = commit_owner_note_update(cfg, proposal_id=p1["proposal_id"], confirmed=True)
            self.assertIn("logic_commit_id", c1)
            self.assertIn("upstream_refs", c1)
            cid1 = c1["logic_commit_id"]

            # Simulate out-of-band manual Obsidian edit between MCP commits
            note_path = cfg.owner_notes_dir / "ACME.md"
            manual_txt = note_path.read_text(encoding="utf-8") + "\n<!-- manual note -->\n"
            note_path.write_text(manual_txt, encoding="utf-8")

            # Next MCP commit with full metadata must auto-sync manual edit first (3 commits total!)
            p2 = propose_owner_note_update(
                cfg,
                ticker="ACME",
                action_type="revise",
                reason_summary="Archetype shift after capex cycle",
                investment_thesis_and_horizon="Heavy capex transition.",
                archetype="transition_capex",
                driver_category="earnings_or_filing",
                stance="neutral_watch",
                confidence="medium",
                holding_horizon="medium",
                next_review_date="2027-06-30",
                display_title="ACME capex transition",
            )
            c2 = commit_owner_note_update(cfg, proposal_id=p2["proposal_id"], confirmed=True)
            cid2 = c2["logic_commit_id"]

            logs = get_commit_log(cfg, scope="ticker", target_id="ACME")
            self.assertEqual(len(logs), 3)
            self.assertEqual([x["source_channel"] for x in logs], ["mcp_commit", "manual_sync", "mcp_commit"])
            detail2 = get_commit_detail(cfg, cid2)
            assert detail2 is not None
            self.assertEqual(detail2["stance"], "neutral_watch")
            self.assertEqual(detail2["driver_category"], "earnings_or_filing")
            self.assertEqual(detail2["holding_horizon"], "medium")
            self.assertEqual(detail2["next_review_date"], "2027-06-30")
            self.assertEqual(detail2["display_title"], "ACME capex transition")

            # Dry-run rollback exposes available_commits alongside snapshots
            rb_dry = rollback_owner_note(cfg, ticker="ACME", confirmed=False)
            self.assertEqual(len(rb_dry["available_commits"]), 3)

            # Non-destructive rollback by commit_id restores text + archetype & appends 4th revert commit
            rb = rollback_owner_note(cfg, ticker="ACME", commit_id=cid1, confirmed=True)
            self.assertEqual(rb["status"], "rolled_back")
            self.assertIn("logic_commit_id", rb)
            self.assertEqual(len(get_commit_log(cfg, scope="ticker", target_id="ACME")), 4)
            rev_detail = get_commit_detail(cfg, rb["logic_commit_id"])
            assert rev_detail is not None
            self.assertEqual(rev_detail["action_type"], "revert")
            self.assertEqual(rev_detail["reverted_commit_id"], cid1)

            conn = get_db_connection(cfg)
            try:
                arch = conn.execute("SELECT archetype FROM companies WHERE ticker='ACME'").fetchone()["archetype"]
            finally:
                conn.close()
            self.assertEqual(arch, "compounder")

            # Also verify rollback by legacy snapshot_filename keeps history append-only
            snap_name = rb_dry["available_snapshots"][0]["filename"]
            rb_legacy = rollback_owner_note(cfg, ticker="ACME", snapshot_filename=snap_name, confirmed=True)
            self.assertEqual(rb_legacy["restored_from"], snap_name)
            self.assertEqual(len(get_commit_log(cfg, scope="ticker", target_id="ACME")), 5)
            self.assertTrue(verify_chain(cfg)["ok"])

    def test_mcp_protocol_vcs_tools_and_error_boundaries(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            self._seed_company(cfg, "ACME", "compounder")
            reg = McpToolRegistry(cfg, JobManager(cfg.runs_dir / "jobs.json"))
            proto = McpProtocolHandler(reg)

            def _rpc(tool_name: str, args: dict):
                resp = proto.handle_message(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {"name": tool_name, "arguments": args},
                    }
                )
                assert resp is not None
                return resp["result"]

            # Verify neutral English tool schemas and annotations
            listed = proto.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            assert listed is not None
            tools = listed["result"]["tools"]
            self.assertEqual(len(tools), 34)
            tools_blob = json.dumps(tools, ensure_ascii=False)
            self.assertIsNone(re.search(r"[\u4e00-\u9fff]", tools_blob))

            # Commit two versions via MCP propose -> commit
            p1 = json.loads(
                _rpc(
                    "propose_owner_note_update",
                    {
                        "ticker": "ACME",
                        "action_type": "add",
                        "reason_summary": "Initial view",
                        "investment_thesis_and_horizon": " Thesis v1",
                        "driver_category": "initial_thesis",
                        "stance": "constructive",
                    },
                )["content"][0]["text"]
            )
            c1 = json.loads(
                _rpc("commit_owner_note_update", {"proposal_id": p1["proposal_id"], "confirmed": True})[
                    "content"
                ][0]["text"]
            )
            cid1 = c1["logic_commit_id"]

            # Out-of-band manual edit detected by sync_manual_logic_notes(dry_run=True), committed when False
            note_path = cfg.owner_notes_dir / "ACME.md"
            note_path.write_text(note_path.read_text(encoding="utf-8") + "\nManual tweak\n", encoding="utf-8")
            sync_dry = json.loads(_rpc("sync_manual_logic_notes", {"dry_run": True})["content"][0]["text"])
            self.assertTrue(sync_dry["dry_run"])
            self.assertEqual(sync_dry["modified_count"], 1)
            sync_apply = json.loads(
                _rpc("sync_manual_logic_notes", {"dry_run": False, "commit_message": "Sync tweak"})["content"][0][
                    "text"
                ]
            )
            self.assertEqual(sync_apply["committed_count"], 1)
            cid2 = sync_apply["committed"][0]["commit_id"]

            # get_logic_history
            hist = json.loads(
                _rpc("get_logic_history", {"scope": "ticker", "target_id": "ACME"})["content"][0]["text"]
            )
            self.assertEqual(hist["count"], 2)

            # diff_logic_commits
            diff_res = json.loads(
                _rpc("diff_logic_commits", {"commit_a": cid1, "commit_b": cid2})["content"][0]["text"]
            )
            self.assertIn("+Manual tweak", diff_res["text_diff"])

            # time_travel_logic
            today_iso = hist["commits"][0]["effective_date"]
            tt = json.loads(_rpc("time_travel_logic", {"as_of": today_iso})["content"][0]["text"])
            self.assertEqual(len(tt["tickers"]), 1)

            # tag_logic_state (global + duplicate error)
            tag_ok = json.loads(
                _rpc("tag_logic_state", {"tag_name": "review-v1", "note": "Baseline"})["content"][0]["text"]
            )
            self.assertEqual(tag_ok["tag_type"], "global_snapshot")
            tag_dup = _rpc("tag_logic_state", {"tag_name": "review-v1"})
            self.assertTrue(tag_dup.get("isError"))

            # Boundary errors: invalid commit_id & invalid date
            self.assertTrue(_rpc("diff_logic_commits", {"commit_a": "missing", "commit_b": cid1}).get("isError"))
            self.assertTrue(_rpc("time_travel_logic", {"as_of": "2026-99-99"}).get("isError"))


if __name__ == "__main__":
    unittest.main()
