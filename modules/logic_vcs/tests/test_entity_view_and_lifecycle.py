"""Tests for three-mode lifecycle classification, entity view, and high-SNR Markdown projection."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from modules.core_store import load_config
from modules.logic_vcs import (
    FixedClock,
    build_entity_view,
    classify_lifecycle_mode,
    create_claim,
    init_vcs_db,
    lifecycle_status_label,
    record_commit,
    render_entity_markdown,
    resolve_claim,
    run_logic_health_tick,
)
from modules.logic_vcs.entity_view import strip_redundant_history_section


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


class TestEntityViewAndLifecycle(unittest.TestCase):
    def test_classify_lifecycle_mode_and_status_labels(self) -> None:
        self.assertEqual(classify_lifecycle_mode("kill_condition"), "guardrail")
        self.assertEqual(classify_lifecycle_mode("fundamental_metric"), "forecast")
        self.assertEqual(classify_lifecycle_mode("catalyst_event"), "forecast")
        self.assertEqual(classify_lifecycle_mode("competitive_moat"), "standing")
        self.assertEqual(classify_lifecycle_mode("industry_cycle"), "standing")
        self.assertEqual(classify_lifecycle_mode("macro_regime"), "standing")
        self.assertEqual(classify_lifecycle_mode(None, "open_ended"), "standing")
        self.assertEqual(classify_lifecycle_mode("unknown", "day"), "forecast")

        self.assertEqual(lifecycle_status_label("guardrail", "open", "fresh"), "watching")
        self.assertEqual(lifecycle_status_label("guardrail", "open", "due_for_review"), "due_check")
        self.assertEqual(lifecycle_status_label("guardrail", "falsified"), "triggered")
        self.assertEqual(lifecycle_status_label("guardrail", "superseded"), "retired")
        self.assertEqual(lifecycle_status_label("guardrail", "confirmed"), "cleared")
        self.assertEqual(lifecycle_status_label("standing", "open"), "active")
        self.assertEqual(lifecycle_status_label("standing", "superseded"), "evolved")
        self.assertEqual(lifecycle_status_label("standing", "falsified"), "invalidated")
        self.assertEqual(lifecycle_status_label("forecast", "open", "horizon_expired"), "due_settlement")
        self.assertEqual(lifecycle_status_label("forecast", "confirmed"), "confirmed")

    def test_guardrail_window_end_is_due_for_review_not_expired(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            t0 = FixedClock("2026-01-10T00:00:00Z")
            init_vcs_db(cfg, clock=t0)
            c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME\nCore thesis.\n",
                action_type="create",
                commit_message="Initial thesis",
                source_channel="mcp_commit",
                clock=t0,
            )
            create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Margin >= 20% kill guardrail",
                claim_text="Operating margin stays >= 20%.",
                claim_type="kill_condition",
                horizon_end_date="2026-06-30",
                review_date="2026-06-30",
                clock=t0,
            )
            create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Q2 rev growth >= 15%",
                claim_text="Revenue grows >= 15% YoY in Q2.",
                claim_type="fundamental_metric",
                horizon_end_date="2026-06-30",
                review_date="2026-05-15",
                clock=t0,
            )

            tick = run_logic_health_tick(
                cfg,
                clock=FixedClock("2026-07-05T00:00:00Z", mode="virtual_future", is_virtual=True, sandbox_id="sb"),
            )
            self.assertEqual(tick["summary_counts"]["horizon_expired"], 1)
            self.assertEqual(tick["summary_counts"]["due_for_review"], 1)
            by_type = {item["claim_type"]: item for item in tick["claims_health"]}
            self.assertEqual(by_type["kill_condition"]["lifecycle_mode"], "guardrail")
            self.assertEqual(by_type["kill_condition"]["health_status"], "due_for_review")
            self.assertEqual(by_type["fundamental_metric"]["lifecycle_mode"], "forecast")
            self.assertEqual(by_type["fundamental_metric"]["health_status"], "horizon_expired")

    def test_entity_view_missing_db_and_empty_target(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            t0 = FixedClock("2026-01-10T00:00:00Z")
            empty = build_entity_view(cfg, scope="ticker", target_id="NEWCO", clock=t0)
            self.assertFalse(empty["has_vcs_history"])
            self.assertEqual(empty["counts"]["total_open"], 0)
            self.assertIn("# Entity View: ticker:NEWCO", render_entity_markdown(empty))

            init_vcs_db(cfg, clock=t0)
            empty2 = build_entity_view(cfg, scope="ticker", target_id="NEWCO", clock=t0)
            self.assertFalse(empty2["has_vcs_history"])
            self.assertIsNone(empty2["head_commit"])

    def test_entity_view_three_tracks_drift_and_markdown_projection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            t0 = FixedClock("2026-01-10T00:00:00Z")
            t1 = FixedClock("2026-02-01T00:00:00Z")
            init_vcs_db(cfg, clock=t0)
            record_commit(
                cfg,
                scope="macro",
                target_id="MARKET",
                content="# Macro v1\nStable.\n",
                action_type="create",
                commit_message="Macro v1",
                source_channel="mcp_commit",
                clock=t0,
            )
            c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME\nSlow thesis.\n",
                action_type="create",
                commit_message="ACME v1",
                source_channel="mcp_commit",
                stance="constructive",
                confidence="medium",
                holding_horizon="long",
                next_review_date="2026-04-30",
                clock=t0,
            )
            create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Core moat durable",
                claim_text="Switching costs keep churn < 3%.",
                claim_type="competitive_moat",
                review_date="2026-06-30",
                clock=t0,
            )
            create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Debt/EBITDA < 3x",
                claim_text="Leverage remains below 3x.",
                claim_type="kill_condition",
                review_date="2026-04-30",
                falsification_rule="net_debt_to_ebitda > 3.0",
                clock=t0,
            )
            f_claim = create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Q1 FCF positive",
                claim_text="Q1 FCF > 0.",
                claim_type="fundamental_metric",
                horizon_end_date="2026-05-01",
                review_date="2026-04-15",
                clock=t0,
            )
            done_claim = create_claim(
                cfg,
                scope="ticker",
                target_id="ACME",
                created_commit_id=c1["commit_id"],
                short_label="Legacy launch",
                claim_text="Product ships in Jan.",
                claim_type="catalyst_event",
                horizon_end_date="2026-01-31",
                clock=t0,
            )
            c2 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME\nSlow thesis refined.\n",
                action_type="revise",
                commit_message="ACME v2",
                source_channel="mcp_commit",
                stance="constructive",
                clock=t1,
            )
            resolve_claim(
                cfg,
                claim_id=done_claim["claim_id"],
                resolved_by_commit_id=c2["commit_id"],
                status="confirmed",
                resolution_note="Shipped on time.",
                clock=t1,
            )
            # Update macro to trigger upstream drift on ACME
            record_commit(
                cfg,
                scope="macro",
                target_id="MARKET",
                content="# Macro v2\nRates shifted.\n",
                action_type="revise",
                commit_message="Macro v2",
                source_channel="mcp_commit",
                clock=t1,
            )

            ev_open = build_entity_view(cfg, scope="ticker", target_id="ACME", include_resolved=False, clock=t1)
            self.assertTrue(ev_open["has_vcs_history"])
            self.assertTrue(ev_open["is_drifted"])
            self.assertEqual(ev_open["counts"]["standing"], 1)
            self.assertEqual(ev_open["counts"]["guardrail"], 1)
            self.assertEqual(ev_open["counts"]["forecast"], 1)
            self.assertEqual(ev_open["resolved_claims"], [])

            ev_all = build_entity_view(cfg, scope="ticker", target_id="ACME", include_resolved=True, clock=t1)
            self.assertEqual(len(ev_all["resolved_claims"]), 1)
            self.assertEqual(ev_all["resolved_claims"][0]["claim_id"], done_claim["claim_id"])
            self.assertEqual(ev_open["claims_by_lifecycle"]["forecast"][0]["claim_id"], f_claim["claim_id"])

            raw_note = (
                "# Owner Notes: ACME\n\n"
                "- **已确认原型（Archetype）**：`compounder`\n"
                "- **核心定位备注**：Unique positioning note\n"
                "- **挂载的行业/宏观主题（Themes）**：`Theme:T1`\n"
                "- **最后确认更新时间**：`2026-12-20T00:00:00Z`\n\n"
                "## 核心逻辑\nSlow durable business.\n\n"
                "## 判断演变与推翻记录（Append-Only）\n- old log line\n"
            )
            self.assertNotIn("old log line", strip_redundant_history_section(raw_note))
            md = render_entity_markdown(ev_open, raw_note_content=raw_note)
            self.assertIn("# Entity View: ticker:ACME", md)
            self.assertNotIn("# Owner Notes: ACME", md)
            self.assertIn("stance=`constructive`", md)
            self.assertIn("updated=`2026-02-01`", md)
            self.assertIn("Unique positioning note", md)
            # head_commit in this test has no archetype/linked_themes, so keep them in body; updated_at is stripped.
            self.assertIn("已确认原型（Archetype）", md)
            self.assertIn("挂载的行业/宏观主题（Themes）", md)
            self.assertNotIn("最后确认更新时间", md)

            # When head_commit carries archetype & linked_themes, those duplicated bullets are stripped too.
            full_view = {
                **ev_open,
                "head_commit": {
                    **(ev_open["head_commit"] or {}),
                    "archetype": "compounder",
                    "linked_themes": ["Theme:T1"],
                },
            }
            md_full = render_entity_markdown(full_view, raw_note_content=raw_note)
            self.assertNotIn("# Owner Notes: ACME", md_full)
            self.assertNotIn("已确认原型（Archetype）", md_full)
            self.assertNotIn("挂载的行业/宏观主题（Themes）", md_full)
            self.assertNotIn("最后确认更新时间", md_full)
            self.assertIn("Unique positioning note", md_full)
            self.assertIn("## 哨兵红线 (Guardrails)", md)
            self.assertIn("## 限时预期与必查项 (Forecasts)", md)
            self.assertIn("## 演进态核心判断 (Standing)", md)
            self.assertIn("## 最近演进记录 (Logic VCS)", md)
            self.assertIn("上游漂移待复核", md)
            self.assertNotIn("old log line", md)

            # Without head_commit metadata, header metadata bullets must be preserved.
            empty_view = {"scope": "ticker", "target_id": "ACME", "head_commit": None, "claims_by_lifecycle": {}}
            md_empty = render_entity_markdown(empty_view, raw_note_content=raw_note)
            self.assertNotIn("# Owner Notes: ACME", md_empty)
            self.assertIn("已确认原型（Archetype）", md_empty)
            self.assertIn("最后确认更新时间", md_empty)


if __name__ == "__main__":
    unittest.main()
