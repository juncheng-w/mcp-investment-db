"""RFC-002 Slice 4 tests: MCP clock_tools protocol, claims_ops two-phase flow, and virtual_clock CLI."""

from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from modules.core_store import get_db_connection, init_workspace, load_config, upsert_company
from modules.logic_vcs import verify_chain
from modules.mcp_server.jobs import JobManager
from modules.mcp_server.server import McpProtocolHandler
from modules.mcp_server.tools import McpToolRegistry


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


class TestClockToolsAndCli(unittest.TestCase):
    def _seed_company(self, cfg, ticker: str = "ACME") -> None:
        init_workspace(cfg)
        conn = get_db_connection(cfg)
        try:
            upsert_company(
                conn, cfg, ticker, company_name="Acme Corp", archetype="compounder", archetype_confirmed_by_owner=1
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period,
                    period_end_date, filing_date, revenue, source, updated_at
                ) VALUES (?, 'quarterly', 2025, 'Q3', '2025-09-30', '2025-11-05', 100.0, 'sec_edgar', '2026-03-01T00:00:00Z')
                """,
                (ticker,),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO financial_periods (
                    ticker, period_type, fiscal_year, fiscal_period,
                    period_end_date, filing_date, revenue, source, updated_at
                ) VALUES (?, 'annual', 2025, 'FY', '2025-12-31', '2026-02-15', 450.0, 'sec_edgar', '2026-03-01T00:00:00Z')
                """,
                (ticker,),
            )
            conn.commit()
        finally:
            conn.close()

    def test_mcp_clock_tools_and_two_phase_claims_ops(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            self._seed_company(cfg, "ACME")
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

            # Verify neutral English on clock_tools definitions
            tools = proto.handle_message({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})[
                "result"
            ]["tools"]
            clock_defs = [t for t in tools if t["name"] in {"get_logic_health_tick", "list_logic_claims", "link_event_to_claims"}]
            self.assertEqual(len(clock_defs), 3)
            blob = json.dumps(clock_defs, ensure_ascii=False)
            self.assertIsNone(re.search(r"[\u4e00-\u9fff]", blob))
            for bad in ("QQ", "CHIPS", "Taiwan", "ORCL", "MU"):
                self.assertNotIn(bad, blob)

            # Invalid claims_ops rejected in propose phase (nothing written)
            bad_prop = _rpc(
                "propose_owner_note_update",
                {
                    "ticker": "ACME",
                    "action_type": "add",
                    "reason_summary": "Bad claim prob",
                    "investment_thesis_and_horizon": "Test",
                    "claims_ops": [
                        {
                            "op": "create",
                            "short_label": "Bad prob",
                            "claim_text": "Out of range",
                            "claim_type": "catalyst_event",
                            "review_date": "2027-01-15",
                            "prob_estimate": 1.5,
                        }
                    ],
                },
            )
            self.assertTrue(bad_prop.get("isError"))

            # Phase 1 propose with claims_ops must NOT create claims until confirmed
            p1 = json.loads(
                _rpc(
                    "propose_owner_note_update",
                    {
                        "ticker": "ACME",
                        "action_type": "add",
                        "reason_summary": "Add initial thesis and FY27 claim",
                        "investment_thesis_and_horizon": "Durable margins.",
                        "claims_ops": [
                            {
                                "op": "create",
                                "short_label": "FY27 FCF margin >= 25%",
                                "claim_text": "FCF margin remains >= 25% in FY27.",
                                "claim_type": "fundamental_metric",
                                "horizon_end_date": "2027-12-31",
                                "horizon_precision": "quarter",
                                "review_date": "2027-06-30",
                                "prob_estimate": 0.70,
                                "uncertainty_band": "medium",
                            }
                        ],
                    },
                )["content"][0]["text"]
            )
            listed_before = json.loads(_rpc("list_logic_claims", {})["content"][0]["text"])
            self.assertEqual(listed_before["count"], 0)

            # Phase 2 commit applies both note commit & claim atomically
            c1 = json.loads(
                _rpc("commit_owner_note_update", {"proposal_id": p1["proposal_id"], "confirmed": True})[
                    "content"
                ][0]["text"]
            )
            self.assertEqual(len(c1["claims_result"]["created"]), 1)
            claim_id = c1["claims_result"]["created"][0]["claim_id"]

            # link_event_to_claims records impact idempotently
            imp = json.loads(
                _rpc(
                    "link_event_to_claims",
                    {
                        "claim_id": claim_id,
                        "event_source": "manual",
                        "event_ref": "evt_manual_1",
                        "event_published_at": "2026-12-20T00:00:00Z",
                        "impact_direction": "challenges",
                        "impact_weight": "high",
                        "summary": "Margin headwind noted",
                    },
                )["content"][0]["text"]
            )
            self.assertFalse(imp["idempotent_reused"])

            # get_logic_health_tick with read-only simulate_as_of never mutates live clock or DB
            tick_future = json.loads(
                _rpc(
                    "get_logic_health_tick",
                    {"simulate_as_of": "2028-02-01", "include_horizon_view": True},
                )["content"][0]["text"]
            )
            self.assertEqual(tick_future["clock_mode"], "virtual_future")
            self.assertEqual(tick_future["summary_counts"]["horizon_expired"], 1)
            self.assertIn("horizon_view", tick_future)
            self.assertEqual(len(tick_future["horizon_view"]["future_bars"]), 1)
            self.assertEqual(len(tick_future["horizon_view"]["event_impacts"]), 1)

            tick_live = json.loads(_rpc("get_logic_health_tick", {})["content"][0]["text"])
            self.assertEqual(tick_live["clock_mode"], "live")
            self.assertEqual(tick_live["summary_counts"]["horizon_expired"], 0)

            # Invalid simulate_as_of rejected loudly
            self.assertTrue(_rpc("get_logic_health_tick", {"simulate_as_of": "2028-99-99"}).get("isError"))

            # Confirm missing referenced claim rejected BEFORE committing note update
            p_bad_ref = json.loads(
                _rpc(
                    "propose_owner_note_update",
                    {
                        "ticker": "ACME",
                        "action_type": "revise",
                        "reason_summary": "Resolve missing claim",
                        "claims_ops": [{"op": "resolve", "claim_id": "clm_does_not_exist", "status": "confirmed"}],
                    },
                )["content"][0]["text"]
            )
            c_bad = _rpc("commit_owner_note_update", {"proposal_id": p_bad_ref["proposal_id"], "confirmed": True})
            self.assertTrue(c_bad.get("isError"))

            # Supersede via two-phase propose -> commit linking the recorded impact
            # Also verify pure claims_ops proposal leaves the Markdown body untouched
            p2 = json.loads(
                _rpc(
                    "propose_owner_note_update",
                    {
                        "ticker": "ACME",
                        "action_type": "revise",
                        "reason_summary": "Lower FY27 FCF margin claim",
                        "claims_ops": [
                            {
                                "op": "supersede",
                                "supersedes_claim_id": claim_id,
                                "short_label": "FY27 FCF margin >= 22%",
                                "claim_text": "FCF margin remains >= 22% in FY27.",
                                "claim_type": "fundamental_metric",
                                "horizon_end_date": "2027-12-31",
                                "review_date": "2027-06-30",
                                "prob_estimate": 0.65,
                                "impact_ids": [imp["impact_id"]],
                            }
                        ],
                    },
                )["content"][0]["text"]
            )
            self.assertEqual(p2["proposed_content"], p2["existing_content"])
            self.assertIn("[claims_ops only", p2["diff_preview"])
            self.assertEqual(p2["claims_ops_preview"][0]["lifecycle_mode"], "forecast")
            c2 = json.loads(
                _rpc("commit_owner_note_update", {"proposal_id": p2["proposal_id"], "confirmed": True})[
                    "content"
                ][0]["text"]
            )
            self.assertEqual(len(c2["claims_result"]["superseded"]), 1)
            self.assertEqual(c2["claims_result"]["linked_impacts"], 1)

            # get_owner_notes returns entity_view & rendered_markdown for single-target read
            note_res = json.loads(
                _rpc("get_owner_notes", {"scope": "ticker", "ticker": "ACME"})["content"][0]["text"]
            )
            self.assertIn("entity_view", note_res)
            self.assertIn("rendered_markdown", note_res)
            ev = note_res["entity_view"]
            self.assertEqual(ev["counts"]["forecast"], 1)
            self.assertEqual(ev["counts"]["total_open"], 1)
            self.assertIn("# Entity View: ticker:ACME", note_res["rendered_markdown"])
            self.assertIn("FY27 FCF margin >= 22%", note_res["rendered_markdown"])

            # manage_claim_rules: dry-run unless confirmed=true, then create & evaluate
            new_claim_id = c2["claims_result"]["created"][0]["claim_id"]
            r_dry = json.loads(
                _rpc(
                    "manage_claim_rules",
                    {
                        "action": "create",
                        "claim_id": new_claim_id,
                        "rule_kind": "filing_fact",
                        "label": "Uncommenced leases > 100B",
                        "rule_spec": {"op": ">", "threshold": 100, "warn_threshold": 80, "unit": "B"},
                        "confirmed": False,
                    },
                )["content"][0]["text"]
            )
            self.assertEqual(r_dry["status"], "pending_owner_confirmation")
            listed_empty = json.loads(
                _rpc("manage_claim_rules", {"action": "list", "claim_id": new_claim_id})["content"][0]["text"]
            )
            self.assertEqual(listed_empty["count"], 0)

            r_created = json.loads(
                _rpc(
                    "manage_claim_rules",
                    {
                        "action": "create",
                        "claim_id": new_claim_id,
                        "rule_kind": "filing_fact",
                        "label": "Uncommenced leases > 100B",
                        "rule_spec": {"op": ">", "threshold": 100, "warn_threshold": 80, "unit": "B"},
                        "confirmed": True,
                    },
                )["content"][0]["text"]
            )
            self.assertEqual(r_created["status"], "created")
            rid = r_created["rule"]["rule_id"]

            r_obs = json.loads(
                _rpc(
                    "manage_claim_rules",
                    {
                        "action": "record_observation",
                        "rule_id": rid,
                        "observed_value": 90.0,
                        "observed_period": "FY2026Q3",
                        "observed_source": "10-Q",
                        "confirmed": True,
                    },
                )["content"][0]["text"]
            )
            self.assertEqual(r_obs["status"], "updated")

            ev_res = json.loads(
                _rpc("evaluate_entity_rules", {"scope": "ticker", "target_id": "ACME"})["content"][0]["text"]
            )
            self.assertEqual(ev_res["summary_counts"]["approaching"], 1)
            self.assertTrue(verify_chain(cfg)["ok"])

    def test_virtual_clock_cli_simulate_zero_prod_mutation(self) -> None:
        repo_root = Path(__file__).resolve().parents[3]
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            self._seed_company(cfg, "ACME")
            proc = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "modules.virtual_clock",
                    "--project-root",
                    str(td),
                    "simulate",
                    "--as-of",
                    "2026-01-15",
                    "--tickers",
                    "ACME",
                    "--inject-title",
                    "Synthetic past drill",
                    "--cleanup",
                ],
                cwd=str(repo_root),
                text=True,
                capture_output=True,
                timeout=15,
                check=True,
            )
            out = json.loads(proc.stdout)
            self.assertEqual(out["mode"], "virtual_past")
            self.assertTrue(out["network_gate_verified"])
            self.assertTrue(out["prod_data_untouched"])
            self.assertTrue(out["cleaned_up"])
            self.assertEqual(out["tickers"][0]["visible_financial_periods"], 1)
            self.assertEqual(out["tickers"][0]["excluded_future_filed"], 1)
            self.assertEqual(out["tickers"][0]["latest_visible_filing_date"], "2025-11-05")
            # Confirm synthetic event did NOT leak into temp prod curated_kb
            self.assertFalse((cfg.curated_kb_dir / "ACME" / "event_inbox.jsonl").exists())


if __name__ == "__main__":
    unittest.main()
