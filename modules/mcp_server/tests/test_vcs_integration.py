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


if __name__ == "__main__":
    unittest.main()
