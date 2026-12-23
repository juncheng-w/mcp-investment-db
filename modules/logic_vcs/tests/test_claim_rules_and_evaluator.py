"""Tests for claim_rules extension table and PoT three-channel rule evaluation engine."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.logic_vcs import (
    FixedClock,
    LogicVcsError,
    build_entity_view,
    create_claim,
    create_claim_rule,
    deactivate_claim_rule,
    evaluate_claim_rules,
    evaluate_entity_rules,
    init_vcs_db,
    list_claim_rules,
    record_claim_impact,
    record_commit,
    record_rule_observation,
    render_entity_markdown,
    validate_rule_spec,
)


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


def _seed_metrics_db(cfg) -> None:
    import sqlite3

    init_workspace(cfg)
    conn = sqlite3.connect(str(cfg.metrics_db_path))
    try:
        conn.execute(
            "INSERT INTO companies (ticker, company_name, archetype, updated_at) "
            "VALUES ('ACME', 'Acme Corp', 'compounder', '2026-12-01T00:00:00Z')"
        )
        # Comparative prior-year quarter (2025Q3) intentionally shares the latest filing_date (2026-10-29)!
        rows = [
            ("ACME", "quarterly", 2025, "Q3", "2025-09-30", "2026-10-29", 10.0, 0.30, 0.30, 100.0),
            ("ACME", "quarterly", 2025, "Q4", "2025-12-31", "2026-02-05", 11.0, 0.31, 0.31, 80.0),
            ("ACME", "quarterly", 2026, "Q1", "2026-03-31", "2026-04-30", 12.0, 0.33, 0.28, 20.0),
            ("ACME", "quarterly", 2026, "Q2", "2026-06-30", "2026-07-23", 13.0, 0.32, 0.24, -10.0),
            ("ACME", "quarterly", 2026, "Q3", "2026-09-30", "2026-10-29", 14.0, 0.29, 0.22, -25.0),
            # Future-filed quarter (must NOT leak when as_of < 2027-02-05)
            ("ACME", "quarterly", 2026, "Q4", "2026-12-31", "2027-02-05", 15.0, 0.26, 0.16, -30.0),
        ]
        for r in rows:
            conn.execute(
                "INSERT INTO financial_periods ("
                "ticker, period_type, fiscal_year, fiscal_period, period_end_date, filing_date, "
                "source, revenue, operating_margin, roic, fcf_ex_sbc, updated_at"
                ") VALUES (?, ?, ?, ?, ?, ?, 'sec_edgar', ?, ?, ?, ?, '2026-12-01T00:00:00Z')",
                r,
            )
        # Quarter with NULL dio to confirm insufficient_data (never fabricated 0)
        conn.execute(
            "INSERT INTO valuation_snapshots ("
            "ticker, snapshot_date, net_buyback_yield, source, updated_at"
            ") VALUES ('ACME', '2026-12-20', -0.015, 'yahoo', '2026-12-20T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO valuation_snapshots ("
            "ticker, snapshot_date, net_buyback_yield, source, updated_at"
            ") VALUES ('ACME', '2027-02-10', -0.025, 'yahoo', '2027-02-10T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()


class TestClaimRulesAndEvaluator(unittest.TestCase):
    def test_validate_rule_spec_rejects_invalid_inputs(self) -> None:
        with self.assertRaises(LogicVcsError):
            validate_rule_spec("unknown", {})
        with self.assertRaises(LogicVcsError):
            validate_rule_spec(
                "metric_rule",
                {"table": "financial_periods", "metric": "drop_table", "op": "<", "threshold": 0},
            )
        with self.assertRaises(LogicVcsError):
            validate_rule_spec(
                "metric_rule",
                {"table": "financial_periods", "metric": "roic", "op": "<", "threshold": 0.2, "aggregation": "ttm"},
            )
        with self.assertRaises(LogicVcsError):
            validate_rule_spec(
                "metric_rule",
                {"table": "financial_periods", "metric": "fcf_ex_sbc", "op": "<", "threshold": 0, "consecutive_periods": 2, "warn_at_periods": 2},
            )
        with self.assertRaises(LogicVcsError):
            validate_rule_spec("event_watch", {"trigger_pattern": "   "})
        with self.assertRaises(LogicVcsError):
            validate_rule_spec(
                "metric_rule",
                {"table": "financial_periods", "metric": "fcf_ex_sbc", "op": "<", "threshold": 0, "min_period_end_date": "2026-1-1"},
            )
        with self.assertRaises(LogicVcsError):
            validate_rule_spec(
                "metric_rule",
                {"table": "valuation_snapshots", "metric": "net_buyback_yield", "op": "<", "threshold": -0.02, "min_period_end_date": "2026-12-31"},
            )
        ok = validate_rule_spec(
            "filing_fact", {"op": ">", "threshold": 180, "warn_threshold": 150, "search_keywords": ["lease"]}
        )
        self.assertEqual(ok["cadence_days"], 105)
        ok_min_dt = validate_rule_spec(
            "metric_rule",
            {"table": "financial_periods", "metric": "fcf_ex_sbc", "op": "<", "threshold": 0, "min_period_end_date": "2026-12-31"},
        )
        self.assertEqual(ok_min_dt["min_period_end_date"], "2026-12-31")

    def test_metric_rule_pot_streak_comparative_quarter_and_null_safety(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_metrics_db(cfg)
            t0 = FixedClock("2026-12-22T00:00:00Z")
            init_vcs_db(cfg, clock=t0)
            c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME\nThesis.\n",
                action_type="create",
                commit_message="Initial",
                source_channel="mcp_commit",
                clock=t0,
            )
            clm = create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="FCF & ROIC guardrail",
                claim_text="Monitor FCF and ROIC.",
                claim_type="kill_condition",
                review_date="2027-02-15",
                clock=t0,
            )
            r_fcf = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="metric_rule",
                severity="warning",
                label="FCF ex-SBC < 0 for 4Q",
                rule_spec={
                    "table": "financial_periods",
                    "period_type": "quarterly",
                    "metric": "fcf_ex_sbc",
                    "op": "<",
                    "threshold": 0,
                    "consecutive_periods": 4,
                    "warn_at_periods": 2,
                },
                clock=t0,
            )
            r_roic = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="metric_rule",
                severity="kill",
                label="ROIC < 18%",
                rule_spec={
                    "table": "financial_periods",
                    "period_type": "quarterly",
                    "metric": "roic",
                    "op": "<",
                    "threshold": 0.18,
                    "warn_threshold": 0.25,
                },
                clock=t0,
            )
            r_dio = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="metric_rule",
                severity="warning",
                label="DIO > 90",
                rule_spec={
                    "table": "financial_periods",
                    "period_type": "quarterly",
                    "metric": "dio",
                    "op": ">",
                    "threshold": 90,
                },
                clock=t0,
            )
            r_bb = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="metric_rule",
                severity="kill",
                label="Net buyback yield < -2%",
                rule_spec={
                    "table": "valuation_snapshots",
                    "metric": "net_buyback_yield",
                    "op": "<",
                    "threshold": -0.02,
                    "warn_threshold": -0.01,
                },
                clock=t0,
            )

            # As of 2026-12-22: 2026Q4 (filed 2027-02-05) MUST be excluded; 2025Q3 comparative must NOT break ordering!
            res_now = evaluate_claim_rules(cfg, clm["claim_id"], clock=t0)
            by_id = {e["rule_id"]: e for e in res_now["evaluations"]}
            self.assertEqual(by_id[r_fcf["rule_id"]]["period_label"], "FY2026Q3")
            self.assertEqual(by_id[r_fcf["rule_id"]]["streak_count"], 2)
            self.assertEqual(by_id[r_fcf["rule_id"]]["verdict"], "approaching")
            self.assertEqual(by_id[r_roic["rule_id"]]["verdict"], "approaching")  # 0.22 < warn 0.25, not < 0.18
            self.assertEqual(by_id[r_dio["rule_id"]]["verdict"], "insufficient_data")
            self.assertEqual(by_id[r_bb["rule_id"]]["verdict"], "approaching")  # -0.015 < -0.01, not < -0.02
            self.assertEqual(res_now["worst_verdict"], "approaching")

            # Advance clock to 2027-02-15: 2026Q4 & 2027-02-10 snapshot become visible -> breached!
            t_fut = FixedClock("2027-02-15T00:00:00Z", mode="virtual_future", is_virtual=True, sandbox_id="sb")
            res_fut = evaluate_claim_rules(cfg, clm["claim_id"], clock=t_fut)
            by_id_f = {e["rule_id"]: e for e in res_fut["evaluations"]}
            self.assertEqual(by_id_f[r_fcf["rule_id"]]["period_label"], "FY2026Q4")
            self.assertEqual(by_id_f[r_fcf["rule_id"]]["streak_count"], 3)
            self.assertEqual(by_id_f[r_roic["rule_id"]]["verdict"], "breached")
            self.assertEqual(by_id_f[r_bb["rule_id"]]["verdict"], "breached")
            self.assertEqual(res_fut["worst_verdict"], "breached")

    def test_filing_fact_event_watch_deactivate_and_entity_view(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            t0 = FixedClock("2026-12-22T00:00:00Z")
            init_vcs_db(cfg, clock=t0)
            c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME\nSlow thesis.\n",
                action_type="create",
                commit_message="Initial",
                source_channel="mcp_commit",
                clock=t0,
            )
            clm = create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Off-BS leases & partner default",
                claim_text="Uncommenced leases <= 180B and no partner default.",
                claim_type="kill_condition",
                review_date="2027-02-15",
                clock=t0,
            )
            r_fact = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="filing_fact",
                label="Uncommenced leases > $180B",
                rule_spec={"op": ">", "threshold": 180, "warn_threshold": 150, "unit": "B", "cadence_days": 90, "search_keywords": ["lease"]},
                clock=t0,
            )
            r_evt = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="event_watch",
                label="Key partner default watch",
                rule_spec={"entities": ["PartnerX"], "trigger_pattern": "contract default or impairment"},
                clock=t0,
            )

            ev0 = evaluate_entity_rules(cfg, scope="ticker", target_id="ACME", clock=t0)
            self.assertEqual(ev0["summary_counts"]["unverified"], 2)
            self.assertEqual(ev0["summary_counts"]["safe"], 0)
            evt0 = next(e for e in ev0["evaluations"] if e["rule_id"] == r_evt["rule_id"])
            self.assertEqual(evt0["verdict"], "unverified")
            self.assertIn("暂无关联事件流入", evt0["detail"])

            # A neutral/supportive event moves event_watch from unverified -> safe
            record_claim_impact(
                cfg,
                claim_id=clm["claim_id"],
                event_source="manual",
                event_ref="evt_sup_1",
                event_published_at="2026-12-19T00:00:00Z",
                impact_direction="reinforces",
                summary="Partner renewed contract",
                clock=t0,
            )
            ev_sup = evaluate_entity_rules(cfg, scope="ticker", target_id="ACME", clock=t0)
            evt_sup = next(e for e in ev_sup["evaluations"] if e["rule_id"] == r_evt["rule_id"])
            self.assertEqual(evt_sup["verdict"], "safe")

            record_rule_observation(
                cfg,
                rule_id=r_fact["rule_id"],
                observed_value=160.0,
                observed_period="FY2026Q3",
                observed_source="10-Q",
                observed_at="2026-09-01T00:00:00Z",
                clock=t0,
            )
            record_claim_impact(
                cfg,
                claim_id=clm["claim_id"],
                event_source="manual",
                event_ref="evt_chal_1",
                event_published_at="2026-12-20T00:00:00Z",
                impact_direction="challenges",
                summary="Partner renegotiation rumor",
                clock=t0,
            )
            ent = build_entity_view(cfg, scope="ticker", target_id="ACME", clock=t0)
            self.assertEqual(ent["counts"]["rules_approaching"], 2)
            md = render_entity_markdown(ent, raw_note_content="# ACME\nSlow thesis.\n")
            self.assertIn("Uncommenced leases > $180B", md)
            self.assertIn("观测待随报刷新", md)
            self.assertIn("🟡", md)

            record_claim_impact(
                cfg,
                claim_id=clm["claim_id"],
                event_source="manual",
                event_ref="evt_inv_1",
                event_published_at="2026-12-21T00:00:00Z",
                impact_direction="invalidates",
                summary="Confirmed default",
                clock=t0,
            )
            self.assertEqual(evaluate_claim_rules(cfg, clm["claim_id"], clock=t0)["worst_verdict"], "breached")

            deactivate_claim_rule(cfg, rule_id=r_evt["rule_id"], clock=t0)
            self.assertEqual(len(list_claim_rules(cfg, claim_id=clm["claim_id"], active_only=True)), 1)
            self.assertEqual(len(list_claim_rules(cfg, claim_id=clm["claim_id"], active_only=False)), 2)

    def test_metric_rule_min_period_end_date_avoids_false_breach(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_metrics_db(cfg)
            t_before = FixedClock("2026-12-22T00:00:00Z")
            init_vcs_db(cfg, clock=t_before)
            c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME\nThesis.\n",
                action_type="create",
                commit_message="Initial",
                source_channel="mcp_commit",
                clock=t_before,
            )
            clm = create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="FY26Q4 FCF turnaround",
                claim_text="Check whether FY26Q4 FCF ex-SBC remains negative.",
                claim_type="fundamental_metric",
                horizon_end_date="2027-02-28",
                review_date="2027-02-15",
                clock=t_before,
            )
            r_single = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="metric_rule",
                severity="warning",
                label="FY26Q4 fcf_ex_sbc < 0",
                rule_spec={
                    "table": "financial_periods",
                    "period_type": "quarterly",
                    "metric": "fcf_ex_sbc",
                    "op": "<",
                    "threshold": 0,
                    "min_period_end_date": "2026-12-31",
                },
                clock=t_before,
            )
            r_ttm = create_claim_rule(
                cfg,
                claim_id=clm["claim_id"],
                rule_kind="metric_rule",
                severity="warning",
                label="TTM@FY26Q4 fcf_ex_sbc < 0",
                rule_spec={
                    "table": "financial_periods",
                    "period_type": "quarterly",
                    "aggregation": "ttm",
                    "metric": "fcf_ex_sbc",
                    "op": "<",
                    "threshold": 0,
                    "min_period_end_date": "2026-12-31",
                },
                clock=t_before,
            )
            ev_before = evaluate_claim_rules(cfg, clm["claim_id"], clock=t_before)
            by_before = {e["rule_id"]: e for e in ev_before["evaluations"]}
            self.assertEqual(by_before[r_single["rule_id"]]["verdict"], "unverified")
            self.assertEqual(by_before[r_ttm["rule_id"]]["verdict"], "unverified")
            self.assertIn("2026-12-31", by_before[r_single["rule_id"]]["detail"])

            # Existing seeded FY2026Q4 is filed on 2027-02-05 with fcf_ex_sbc=-30.0.
            t_after = FixedClock("2027-02-06T00:00:00Z")
            ev_after = evaluate_claim_rules(cfg, clm["claim_id"], clock=t_after)
            by_after = {e["rule_id"]: e for e in ev_after["evaluations"]}
            self.assertEqual(by_after[r_single["rule_id"]]["verdict"], "breached")
            self.assertEqual(by_after[r_single["rule_id"]]["period_label"], "FY2026Q4")
            self.assertAlmostEqual(by_after[r_single["rule_id"]]["current_value"], -30.0)
            # TTM sums Q4(-30) + Q3(-25) + Q2(-10) + Q1(+20) = -45.0 -> breached
            self.assertEqual(by_after[r_ttm["rule_id"]]["verdict"], "breached")
            self.assertEqual(by_after[r_ttm["rule_id"]]["period_label"], "TTM@2026Q4")
            self.assertAlmostEqual(by_after[r_ttm["rule_id"]]["current_value"], -45.0)


if __name__ == "__main__":
    unittest.main()
