"""Offline unit tests for RFC-014 Slice 3: MCP forward_ledger_tools (two-stage ADR-030)."""

from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path

from modules.core_store import get_db_connection, init_workspace, load_config, upsert_company
from modules.logic_vcs import list_claims
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.server import McpProtocolHandler
from modules.mcp_server.tools import McpToolRegistry


def _make_cfg(tmp: Path):
    repo_root = Path(__file__).resolve().parents[3]
    base = load_config(project_root=repo_root)
    return base.__class__(
        **{
            **base.__dict__,
            "project_root": tmp,
            "data_dir": tmp / "data",
            "raw_vault_dir": tmp / "data/01_raw_vault",
            "metrics_db_dir": tmp / "data/02_metrics_db",
            "metrics_db_path": tmp / "data/02_metrics_db/metrics.sqlite",
            "metrics_exports_dir": tmp / "data/02_metrics_db/exports",
            "curated_kb_dir": tmp / "data/03_curated_kb",
            "owner_notes_dir": tmp / "data/04_owner_notes",
            "mandates_dir": tmp / "data/04_owner_notes/mandates",
            "runs_dir": tmp / "runs",
            "llm_api_key": None,
        }
    )


class TestForwardLedgerMcpTools(unittest.TestCase):
    def test_neutral_schemas_and_two_stage_propose_commit_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            init_workspace(cfg)
            conn = get_db_connection(cfg)
            try:
                upsert_company(conn, cfg, "ACME", company_name="Acme Corp", archetype="compounder", archetype_confirmed_by_owner=1)
                conn.commit()
            finally:
                conn.close()

            reg_default = McpToolRegistry(cfg, JobManager(cfg.runs_dir / "jobs.json"))
            default_names = {t["name"] for t in reg_default.list_tools()}
            self.assertIn("get_forward_ledger_report", default_names)
            self.assertIn("propose_forward_claim", default_names)

            from modules.mcp_server import forward_ledger_tools
            from modules.mcp_server.tools import group_notes
            reg = McpToolRegistry(
                cfg,
                JobManager(cfg.runs_dir / "jobs.json"),
                tool_groups=(group_notes, forward_ledger_tools),
            )
            proto = McpProtocolHandler(reg)

            def _rpc(name: str, args: dict):
                resp = proto.handle_message(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
                )
                assert resp is not None
                return resp["result"]

            defs = forward_ledger_tools.list_tool_definitions(cfg)
            blob = json.dumps(defs, ensure_ascii=False)
            self.assertIsNone(re.search(r"[\u4e00-\u9fff]", blob))

            # Invalid claim draft MUST be rejected BEFORE freezing any snapshot file on disk
            from modules.forward_ledger import resolve_snapshots_dir
            bad_res = _rpc(
                "propose_forward_claim",
                {
                    "scope": "ticker",
                    "target_id": "ACME",
                    "short_label": "Bad advice",
                    "claim_text": "Strong buy now target price 200",
                    "claim_type": "fundamental_metric",
                    "prob_estimate": 0.62,
                    "observable_metric": "SEC 10-Q",
                    "falsification_rule": "Drops",
                    "horizon_end_date": "2027-08-15",
                    "reason_summary": "Should fail before snapshot",
                },
            )
            self.assertTrue(bad_res.get("isError"))
            self.assertFalse(resolve_snapshots_dir(cfg).exists())

            # Stage 1: propose_forward_claim creates pending proposal, NEVER writes logic_claims
            prop_res = _rpc(
                "propose_forward_claim",
                {
                    "scope": "ticker",
                    "target_id": "ACME",
                    "short_label": "ACME revenue >12% YoY",
                    "claim_text": "Trailing quarterly revenue growth remains above 12% YoY through 2027-Q2.",
                    "claim_type": "fundamental_metric",
                    "prob_estimate": 0.62,
                    "observable_metric": "SEC 10-Q revenue YoY",
                    "falsification_rule": "Quarterly revenue YoY drops below 8%",
                    "horizon_end_date": "2027-08-15",
                    "reason_summary": "Initial forward baseline claim",
                },
            )
            self.assertFalse(prop_res.get("isError"))
            prop_payload = json.loads(prop_res["content"][0]["text"])
            self.assertTrue(prop_payload["requires_confirmation"])
            self.assertTrue(prop_payload["proposal_id"].startswith("prop_"))
            self.assertEqual(list_claims(cfg, scope="ticker", target_id="ACME"), [])

            # Stage 2: explicit commit writes claim anchored to immutable snapshot
            commit_res = _rpc(
                "commit_owner_note_update",
                {"proposal_id": prop_payload["proposal_id"], "confirmed": True},
            )
            self.assertFalse(commit_res.get("isError"))
            claims = list_claims(cfg, scope="ticker", target_id="ACME")
            self.assertEqual(len(claims), 1)

            rep_res = _rpc("get_forward_ledger_report", {"scope": "ticker", "target_id": "ACME"})
            self.assertFalse(rep_res.get("isError"))
            rep_payload = json.loads(rep_res["content"][0]["text"])
            self.assertEqual(rep_payload["report"]["summary"]["total"], 1)
            self.assertEqual(rep_payload["report"]["summary"]["integrity_ok"], 1)
            self.assertEqual(rep_payload["report"]["summary"]["integrity_failed"], 0)


if __name__ == "__main__":
    unittest.main()
