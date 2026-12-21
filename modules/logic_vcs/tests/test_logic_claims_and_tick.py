"""RFC-002 Slice 3 tests: logic_claims lifecycle, event impacts, triggers, tick, horizon view, export."""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import load_config
from modules.logic_vcs import (
    FixedClock,
    LogicVcsError,
    build_bitemporal_horizon_view,
    create_claim,
    default_vcs_db_path,
    get_claim,
    init_vcs_db,
    list_claims,
    record_claim_impact,
    record_commit,
    resolve_claim,
    run_logic_health_tick,
    supersede_claim,
    validate_claims_ops,
    verify_chain,
)
from modules.logic_vcs.export import export_claims_calibration


def _make_config(tmp: Path):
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


class TestLogicClaimsAndTick(unittest.TestCase):
    def test_full_claim_lifecycle_triggers_tick_view_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            clk_t0 = FixedClock("2026-01-10T10:00:00Z", wall_now_override="2026-01-10T10:00:01Z")
            init_vcs_db(cfg, clock=clk_t0)

            macro_c1 = record_commit(
                cfg,
                scope="macro",
                target_id="MARKET",
                content="# Macro v1\nRates steady.\n",
                action_type="create",
                commit_message="Initial macro stance",
                source_channel="mcp_commit",
                clock=clk_t0,
            )
            ticker_c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME v1\nMargin expansion expected.\n",
                action_type="create",
                commit_message="Initial ACME thesis",
                source_channel="mcp_commit",
                clock=clk_t0,
            )

            # 1. Create open claim on ACME
            clm_v1 = create_claim(
                cfg,
                created_commit_id=ticker_c1["commit_id"],
                scope="ticker",
                target_id="ACME",
                short_label="FY26 Gross Margin >= 55%",
                claim_text="ACME gross margin stays at or above 55% through FY26.",
                claim_type="fundamental_metric",
                horizon_end_date="2026-06-30",
                horizon_precision="quarter",
                review_date="2026-03-01",
                milestones=[{"date": "2026-02-15", "label": "Q4 Earnings Check"}],
                prob_estimate=0.72,
                uncertainty_band="medium",
                observable_metric="gross_margin",
                falsification_rule="Two consecutive quarters below 52%",
                clock=clk_t0,
            )
            self.assertEqual(clm_v1["status"], "open")
            self.assertAlmostEqual(clm_v1["prob_estimate"], 0.72)

            # 2. Event impact on T1 (idempotent + rejects future published_at)
            clk_t1 = FixedClock("2026-02-10T12:00:00Z", wall_now_override="2026-02-10T12:00:01Z")
            with self.assertRaises(LogicVcsError):
                record_claim_impact(
                    cfg,
                    claim_id=clm_v1["claim_id"],
                    event_source="sec_filing",
                    event_ref="0001-26-000999",
                    event_published_at="2026-02-20T00:00:00Z",
                    impact_direction="challenges",
                    summary="Future event must be blocked",
                    clock=clk_t1,
                )

            imp1 = record_claim_impact(
                cfg,
                claim_id=clm_v1["claim_id"],
                event_source="delta_event_inbox",
                event_ref="evt_acme_001",
                event_published_at="2026-02-09T09:00:00Z",
                impact_direction="challenges",
                impact_weight="high",
                summary="Input costs rose 180 bps YoY",
                clock=clk_t1,
            )
            self.assertFalse(imp1["idempotent_reused"])
            imp1_dup = record_claim_impact(
                cfg,
                claim_id=clm_v1["claim_id"],
                event_source="delta_event_inbox",
                event_ref="evt_acme_001",
                event_published_at="2026-02-09T09:00:00Z",
                impact_direction="challenges",
                impact_weight="high",
                summary="Duplicate delivery",
                clock=clk_t1,
            )
            self.assertTrue(imp1_dup["idempotent_reused"])
            # Recording an impact must NEVER mutate formal claim status without Owner confirmation
            self.assertEqual(get_claim(cfg, clm_v1["claim_id"])["status"], "open")

            # 3. Supersede claim with revised probability when Owner commits v2
            ticker_c2 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME v2\nRevised margin target.\n",
                action_type="revise",
                commit_message="Trim margin expectation after cost update",
                source_channel="mcp_commit",
                clock=clk_t1,
            )
            sup_res = supersede_claim(
                cfg,
                supersedes_claim_id=clm_v1["claim_id"],
                created_commit_id=ticker_c2["commit_id"],
                scope="ticker",
                target_id="ACME",
                short_label="FY26 Gross Margin >= 53%",
                claim_text="ACME gross margin stays at or above 53% through FY26.",
                claim_type="fundamental_metric",
                horizon_end_date="2026-06-30",
                horizon_precision="quarter",
                review_date="2026-04-01",
                prob_estimate=0.60,
                uncertainty_band="high",
                resolution_note="Lowered target after cost shock",
                impact_ids=[imp1["impact_id"]],
                clock=clk_t1,
            )
            clm_v2 = sup_res["created"]
            self.assertEqual(sup_res["linked_impacts"], 1)
            self.assertEqual(sup_res["superseded"]["status"], "superseded")
            self.assertEqual(clm_v2["claim_group_id"], clm_v1["claim_group_id"])
            self.assertEqual(clm_v2["supersedes_claim_id"], clm_v1["claim_id"])

            # Verify DB triggers reject mutating terminal claim & rewriting prob_estimate & DELETE
            db_path = default_vcs_db_path(cfg)
            conn = sqlite3.connect(str(db_path))
            try:
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE logic_claims SET prob_estimate = 0.99 WHERE claim_id = ?", (clm_v1["claim_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE logic_claims SET prob_estimate = 0.95 WHERE claim_id = ?", (clm_v2["claim_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE logic_claims SET as_of_date = '2025-01-01' WHERE claim_id = ?", (clm_v2["claim_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM logic_claims WHERE claim_id = ?", (clm_v2["claim_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM claim_event_impacts WHERE impact_id = ?", (imp1["impact_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "UPDATE claim_event_impacts SET summary = 'rewritten' WHERE impact_id = ?",
                        (imp1["impact_id"],),
                    )
                # Cannot re-link resulting_commit_id once set
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute(
                        "UPDATE claim_event_impacts SET resulting_commit_id = ? WHERE impact_id = ?",
                        (ticker_c1["commit_id"], imp1["impact_id"]),
                    )
            finally:
                conn.close()

            # 4. Forward virtual clock: review due -> stale -> horizon expired
            tick_due = run_logic_health_tick(
                cfg,
                clock=FixedClock("2026-03-25T00:00:00Z", mode="virtual_future", is_virtual=True, sandbox_id="sb1"),
            )
            self.assertEqual(tick_due["summary_counts"]["due_for_review"], 1)
            self.assertEqual(tick_due["claims_health"][0]["claim_id"], clm_v2["claim_id"])

            tick_exp = run_logic_health_tick(
                cfg,
                clock=FixedClock("2026-07-05T00:00:00Z", mode="virtual_future", is_virtual=True, sandbox_id="sb2"),
            )
            self.assertEqual(tick_exp["summary_counts"]["horizon_expired"], 1)
            self.assertEqual(len(tick_exp["expired_horizons"]), 1)

            # 5. Upstream drift triggers upstream_drifted on dependent claim
            record_commit(
                cfg,
                scope="macro",
                target_id="MARKET",
                content="# Macro v2\nRates shifted.\n",
                action_type="revise",
                commit_message="Macro shift",
                source_channel="mcp_commit",
                clock=FixedClock("2026-04-05T00:00:00Z"),
            )
            tick_drift = run_logic_health_tick(cfg, clock=FixedClock("2026-04-06T00:00:00Z"))
            self.assertTrue(any(d["target_id"] == "ACME" for d in tick_drift["drifted_targets"]))
            acme_health = [c for c in tick_drift["claims_health"] if c["claim_id"] == clm_v2["claim_id"]][0]
            self.assertEqual(acme_health["health_status"], "upstream_drifted")

            # 6. Resolve clm_v2 as confirmed
            clk_res = FixedClock("2026-07-01T10:00:00Z")
            ticker_c3 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME v3\nFY26 margin landed at 53.8%.\n",
                action_type="confirm_review",
                commit_message="Confirm FY26 margin claim",
                source_channel="mcp_commit",
                clock=clk_res,
            )
            resolved = resolve_claim(
                cfg,
                claim_id=clm_v2["claim_id"],
                resolved_by_commit_id=ticker_c3["commit_id"],
                status="confirmed",
                resolution_note="Reported 53.8% gross margin",
                clock=clk_res,
            )
            self.assertEqual(resolved["status"], "confirmed")
            self.assertEqual(resolved["resolved_at"], "2026-07-01")
            with self.assertRaises(LogicVcsError):
                resolve_claim(
                    cfg,
                    claim_id=clm_v2["claim_id"],
                    resolved_by_commit_id=ticker_c3["commit_id"],
                    status="falsified",
                    clock=clk_res,
                )

            # 7. Bitemporal horizon view at past date (2026-02-01) must show ONLY v1 as open, zero v2/imp1 leak
            past_view = build_bitemporal_horizon_view(
                cfg,
                clock=FixedClock("2026-02-01T00:00:00Z", mode="virtual_past", is_virtual=True, sandbox_id="sb_p"),
            )
            self.assertEqual(past_view["clock_mode"], "virtual_past")
            self.assertEqual(len(past_view["future_bars"]), 1)
            self.assertEqual(past_view["future_bars"][0]["claim_id"], clm_v1["claim_id"])
            self.assertEqual(past_view["future_bars"][0]["status"], "open")
            self.assertEqual(past_view["event_impacts"], [])
            # Verify pure JSON serializable with zero HTML/SVG tags
            view_json = json.dumps(past_view, ensure_ascii=False)
            self.assertNotIn("<svg", view_json.lower())
            self.assertNotIn("<html", view_json.lower())

            # Full view at 2026-07-02 includes both bars, impact, and dependency edge
            full_view = build_bitemporal_horizon_view(cfg, clock=FixedClock("2026-07-02T00:00:00Z"))
            self.assertEqual(len(full_view["future_bars"]), 2)
            self.assertEqual(len(full_view["event_impacts"]), 1)
            self.assertTrue(len(full_view["dependency_edges"]) >= 1)
            self.assertEqual([ln["scope"] for ln in full_view["lanes"]], ["macro", "ticker"])
            self.assertEqual(len(list_claims(cfg, target_id="ACME", include_resolved=False)), 0)
            self.assertEqual(len(list_claims(cfg, target_id="ACME", include_resolved=True)), 2)

            # 8. Calibration export (JSONL & CSV)
            jsonl_out = Path(td) / "claims_calibration.jsonl"
            csv_out = Path(td) / "claims_calibration.csv"
            exp_j = export_claims_calibration(cfg, output_path=jsonl_out, fmt="jsonl")
            exp_c = export_claims_calibration(cfg, output_path=csv_out, fmt="csv")
            self.assertEqual(exp_j["row_count"], 2)
            self.assertEqual(exp_c["row_count"], 2)
            rows_j = [json.loads(line) for line in jsonl_out.read_text(encoding="utf-8").splitlines()]
            by_id = {r["claim_id"]: r for r in rows_j}
            self.assertEqual(by_id[clm_v1["claim_id"]]["impact_count"], 1)
            self.assertEqual(by_id[clm_v1["claim_id"]]["challenge_count"], 1)
            self.assertEqual(by_id[clm_v2["claim_id"]]["status"], "confirmed")
            self.assertEqual(by_id[clm_v2["claim_id"]]["days_to_resolution"], 141)
            with csv_out.open(encoding="utf-8") as fh:
                csv_rows = list(csv.DictReader(fh))
            self.assertEqual(len(csv_rows), 2)

            # 9. VCS integrity check confirms claims tables & triggers intact
            chk = verify_chain(cfg)
            self.assertTrue(chk["ok"], msg=str(chk["errors"]))

    def test_validate_claims_ops_edge_cases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            with self.assertRaises(LogicVcsError):
                validate_claims_ops(
                    cfg,
                    [{"op": "create", "short_label": "x" * 41, "claim_text": "t", "claim_type": "catalyst_event", "review_date": "2026-06-01"}],
                )
            with self.assertRaises(LogicVcsError):
                validate_claims_ops(
                    cfg,
                    [{"op": "create", "short_label": "ok", "claim_text": "t", "claim_type": "catalyst_event"}],  # open-ended w/o review_date
                )
            with self.assertRaises(LogicVcsError):
                validate_claims_ops(
                    cfg,
                    [{"op": "create", "short_label": "ok", "claim_text": "t", "claim_type": "catalyst_event", "review_date": "2026-06-01", "prob_estimate": 1.0}],
                )
            with self.assertRaises(LogicVcsError):
                validate_claims_ops(
                    cfg,
                    [{"op": "resolve", "claim_id": "clm_1", "status": "open"}],
                )
            # Space-separated timestamp & cross-target hijacking & open_ended mismatch
            with self.assertRaises(LogicVcsError):
                validate_claims_ops(
                    cfg,
                    [{"op": "create", "short_label": "ok", "claim_text": "t", "claim_type": "catalyst_event", "horizon_end_date": "2027-01-01", "horizon_precision": "open_ended"}],
                )
            with self.assertRaises(LogicVcsError):
                validate_claims_ops(
                    cfg,
                    [
                        {"op": "resolve", "claim_id": "clm_1", "status": "confirmed"},
                        {"op": "supersede", "supersedes_claim_id": "clm_1", "short_label": "x", "claim_text": "y", "claim_type": "catalyst_event", "review_date": "2027-01-01"},
                    ],
                )
            # impact_ids preserved on op='resolve'
            res_ops = validate_claims_ops(
                cfg,
                [{"op": "resolve", "claim_id": "clm_1", "status": "confirmed", "impact_ids": ["imp_1"]}],
            )
            self.assertEqual(res_ops[0]["impact_ids"], ["imp_1"])


if __name__ == "__main__":
    unittest.main()
