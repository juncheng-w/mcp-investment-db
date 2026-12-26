"""Offline unit tests for modules/pipelines registry, runner, fault isolation, and history."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import AppConfig, init_workspace, load_config
from modules.logic_vcs import FixedClock
from modules.pipelines import (
    PIPELINE_SPECS,
    PipelineError,
    PipelineNotFoundError,
    apply_pipeline_report,
    build_pipelines_overview,
    get_pipeline_spec,
    list_pipeline_specs,
    load_pipeline_report_preview,
    run_pipeline,
)


def _make_config(tmp: str) -> AppConfig:
    root = Path(tmp)
    repo_root = Path(__file__).resolve().parents[3]
    base = load_config(project_root=repo_root)
    cfg = base.__class__(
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
            "llm_api_key": None,
        }
    )
    init_workspace(cfg)
    return cfg


def _write_report(cfg: AppConfig, report_id: str, payload: dict) -> Path:
    rdir = cfg.runs_dir / report_id
    rdir.mkdir(parents=True, exist_ok=True)
    rpath = rdir / "report.json"
    rpath.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return rpath


class PipelinesTest(unittest.TestCase):
    def test_registry_has_nine_pipelines_and_rejects_unknown(self) -> None:
        specs = list_pipeline_specs()
        self.assertEqual(len(specs), 9)
        self.assertEqual(
            [s.id for s in specs],
            [
                "daily_patrol",
                "macro_sync",
                "tracking_cycle",
                "event_bridge",
                "filing_backfill",
                "drift_review",
                "intel_daily",
                "cycle_eval_8cp",
                "live_cards_refresh",
            ],
        )
        self.assertEqual(get_pipeline_spec("daily_patrol").layer, "combo")
        self.assertEqual(get_pipeline_spec("intel_daily").privacy_scope, "public")
        self.assertEqual(get_pipeline_spec("cycle_eval_8cp").privacy_scope, "public")
        with self.assertRaises(PipelineNotFoundError):
            get_pipeline_spec("nonexistent_pipe")
        self.assertEqual(len(PIPELINE_SPECS), 9)

    def test_daily_patrol_happy_path_skips_eia_and_auto_applies_events(self) -> None:
        clk = FixedClock("2026-12-24T06:30:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            seen_series_ids: list[str] = []

            def fake_sync(_cfg, *, series_ids=None, clock=None):
                seen_series_ids.extend(series_ids or [])
                return {
                    "total": len(series_ids or []),
                    "success": len(series_ids or []),
                    "errors": 0,
                    "fallbacks": 0,
                    "results": [{"canonical_id": sid, "status": "success"} for sid in (series_ids or [])],
                }

            def fake_diag(_cfg, *, clock=None):
                return {
                    "series": [
                        {
                            "canonical_id": "energy.us_spr_stocks",
                            "provider_chain": ["eia_v2"],
                            "latest_obs_date": "2026-12-18",
                            "latest_value": 263.1,
                            "active_provider": "eia_v2",
                            "is_stale": False,
                            "age_days": 6,
                        }
                    ]
                }

            def fake_track(_cfg, **kwargs):
                self.assertTrue(kwargs["refresh_sec"])
                return {
                    "generated_at": "2026-12-24T06:31:00Z",
                    "tickers": ["MU", "V"],
                    "challenged_tickers": ["MU"],
                    "escalated_tickers": [],
                    "theme_ripples_count": 7,
                    "refresh_issues": [],
                    "briefing_name": "alert.md",
                    "llm_usage": {},
                }

            def fake_scan(_cfg, **kwargs):
                rp = _write_report(
                    cfg,
                    "event_bridge_20261224_063200",
                    {
                        "created_at": "2026-12-24T06:32:00Z",
                        "as_of": "2026-12-24",
                        "tickers_scanned": 2,
                        "candidate_events": 4,
                        "matched_links": 1,
                        "matches": [
                            {
                                "ticker": "MU",
                                "event_id": "ev1",
                                "rule_id": "r1",
                                "claim_id": "c1",
                                "impact_direction": "challenges",
                                "summary": "test impact",
                                "matched_by": "llm",
                            }
                        ],
                    },
                )
                return {"report_path": str(rp), "tickers_scanned": 2, "candidate_events": 4, "matched_links": 1}

            with (
                mock.patch("modules.pipelines.runner.sync_series", side_effect=fake_sync),
                mock.patch("modules.pipelines.runner.diagnose_sources", side_effect=fake_diag),
                mock.patch("modules.pipelines.runner.run_tracking_cycle", side_effect=fake_track),
                mock.patch("modules.pipelines.runner.scan_event_bridge_candidates", side_effect=fake_scan),
                mock.patch(
                    "modules.pipelines.runner.apply_event_bridge_report",
                    return_value={"report_path": "/opt/secret/path.json", "inserted": 1, "reused": 0, "errors": []},
                ) as mock_apply,
                mock.patch(
                    "modules.intel_hub.daily.run_intel_daily",
                    return_value={"pipeline_id": "intel_daily", "status": "ok", "report_id": "intel_daily_x", "metrics": {"facts_extracted": 5}, "errors": []},
                ) as mock_intel,
            ):
                res = run_pipeline(cfg, "daily_patrol", clock=clk)

            self.assertEqual(res["status"], "ok")
            self.assertEqual(len(res["steps"]), 4)
            mock_intel.assert_called_once()
            self.assertNotIn("energy.us_spr_stocks", seen_series_ids)
            self.assertTrue(seen_series_ids)
            self.assertEqual(res["steps"][1]["metrics"]["theme_ripples"], 7)
            mock_apply.assert_called_once()
            marker = json.loads((cfg.runs_dir / "event_bridge_20261224_063200" / "applied.json").read_text(encoding="utf-8"))
            self.assertNotIn("report_path", marker["result"])
            self.assertTrue(marker["applied_all"])
            self.assertIsNotNone(res["tracking_summary"])

    def test_daily_patrol_isolates_macro_failure(self) -> None:
        clk = FixedClock("2026-12-24T06:30:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            with (
                mock.patch("modules.pipelines.runner.sync_series", side_effect=RuntimeError("network down")),
                mock.patch(
                    "modules.pipelines.runner.run_tracking_cycle",
                    return_value={"tickers": ["V"], "refresh_issues": [], "generated_at": "2026-12-24T06:31:00Z"},
                ) as mock_track,
                mock.patch(
                    "modules.pipelines.runner.scan_event_bridge_candidates",
                    side_effect=lambda c, **kw: {
                        "report_path": str(_write_report(c, "event_bridge_20261224_063200", {"matches": []})),
                        "matched_links": 0,
                    },
                ) as mock_scan,
                mock.patch(
                    "modules.intel_hub.daily.run_intel_daily",
                    side_effect=RuntimeError("intel source timeout"),
                ),
            ):
                res = run_pipeline(cfg, "daily_patrol", clock=clk)

            self.assertEqual(res["status"], "partial")
            mock_track.assert_called_once()
            mock_scan.assert_called_once()
            self.assertEqual(res["steps"][0]["status"], "error")
            self.assertIn("network down", res["steps"][0]["errors"][0])
            self.assertEqual(res["steps"][3]["status"], "error")
            self.assertIn("intel source timeout", res["steps"][3]["errors"][0])

    def test_pending_report_lifecycle_and_clear_after_apply(self) -> None:
        clk = FixedClock("2026-12-24T07:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            _write_report(
                cfg,
                "filing_backfill_20261224_065500",
                {
                    "created_at": "2026-12-24T06:55:00Z",
                    "as_of": "2026-12-24",
                    "items": [
                        {
                            "rule_id": "rule_1",
                            "ticker": "CHKP",
                            "label": "RPO YoY",
                            "unit": "%",
                            "extracted_value": 12.5,
                            "period_label": "FY25",
                            "extraction_status": "found",
                            "engine_light": "green",
                            "gate_ok": True,
                            "reject_reasons": [],
                            "quote_snippet": "RPO grew 12.5%",
                        },
                        {
                            "rule_id": "rule_2",
                            "ticker": "MU",
                            "label": "HBM Share",
                            "extraction_status": "not_found_in_snippets",
                            "gate_ok": False,
                            "reject_reasons": ["missing"],
                        },
                    ],
                },
            )
            with mock.patch("modules.pipelines.history.diagnose_sources", return_value={"series": []}):
                ov_before = build_pipelines_overview(cfg, clock=clk)
            fb_before = next(c for c in ov_before["pipelines"] if c["id"] == "filing_backfill")
            self.assertIsNotNone(fb_before["pending_report"])
            self.assertEqual(fb_before["pending_report"]["applicable_count"], 1)

            with mock.patch(
                "modules.pipelines.runner.apply_filing_facts_report",
                return_value={"updated_count": 1, "updated_rule_ids": ["rule_1"], "errors": []},
            ) as mock_apply:
                applied = apply_pipeline_report(
                    cfg,
                    "filing_backfill",
                    "filing_backfill_20261224_065500",
                    selected_ids=["rule_1"],
                    clock=clk,
                )
            self.assertEqual(applied["result"]["updated_count"], 1)
            self.assertEqual(mock_apply.call_args.kwargs["rule_ids"], {"rule_1"})

            with mock.patch("modules.pipelines.history.diagnose_sources", return_value={"series": []}):
                ov_after = build_pipelines_overview(cfg, clock=clk)
            fb_after = next(c for c in ov_after["pipelines"] if c["id"] == "filing_backfill")
            self.assertIsNone(fb_after["pending_report"])
            self.assertTrue(fb_after["last_run"]["applied"])

    def test_security_path_traversal_and_prefix_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            _write_report(cfg, "filing_backfill_20261224_010000", {"items": []})
            with self.assertRaises(PipelineError):
                load_pipeline_report_preview(cfg, "../etc/passwd")
            with self.assertRaises(PipelineError):
                apply_pipeline_report(cfg, "event_bridge", "event_bridge_../../secret")
            with self.assertRaises(PipelineError):
                apply_pipeline_report(cfg, "event_bridge", "filing_backfill_20261224_010000")
            with self.assertRaises(PipelineError):
                apply_pipeline_report(cfg, "macro_sync", "macro_sync_20261224_010000")

    def test_preview_projects_multiple_report_types_without_abs_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            _write_report(
                cfg,
                "event_bridge_20261224_020000",
                {
                    "created_at": "2026-12-24T02:00:00Z",
                    "report_path": "/opt/harness/runs/event_bridge_20261224_020000/report.json",
                    "candidate_events": 3,
                    "matched_links": 1,
                    "matches": [
                        {
                            "event_id": "e1",
                            "rule_id": "r1",
                            "ticker": "NVDA",
                            "rule_label": "Export risk",
                            "impact_direction": "challenges",
                            "summary": "New export rule",
                            "matched_by": "llm",
                        }
                    ],
                },
            )
            _write_report(
                cfg,
                "drift_check_20261224_030000",
                {
                    "created_at": "2026-12-24T03:00:00Z",
                    "targets": [
                        {
                            "scope": "ticker",
                            "target_id": "MU",
                            "drifted_count": 1,
                            "safe_to_align": True,
                            "edges": [{"upstream_target_id": "ai_capex", "verdict": "NO_IMPACT"}],
                        }
                    ],
                },
            )
            ev_prev = load_pipeline_report_preview(cfg, "event_bridge_20261224_020000")
            self.assertNotIn("report_path", ev_prev)
            self.assertEqual(ev_prev["items"][0]["item_id"], "e1|r1")
            self.assertEqual(ev_prev["items"][0]["light"], "yellow")

            dr_prev = load_pipeline_report_preview(cfg, "drift_check_20261224_030000")
            self.assertEqual(dr_prev["applicable_count"], 1)
            self.assertEqual(dr_prev["items"][0]["item_id"], "ticker:MU")
            self.assertTrue(dr_prev["items"][0]["gate_ok"])

            _write_report(
                cfg,
                "macro_sync_20261224_040000",
                {
                    "created_at": "2026-12-24T04:00:00Z",
                    "status": "ok",
                    "success": 1,
                    "total": 1,
                    "results": [
                        {
                            "canonical_id": "rates.ust_10y",
                            "status": "success",
                            "used_provider": "fred_api",
                            "latest_obs_date": "2026-12-23",
                        }
                    ],
                    "external_push_series": [
                        {
                            "canonical_id": "energy.us_spr_stocks",
                            "latest_obs_date": "2026-12-18",
                            "latest_value": 263.1,
                            "active_provider": "eia_v2",
                            "is_stale": False,
                            "age_days": 6,
                        }
                    ],
                },
            )
            ms_prev = load_pipeline_report_preview(cfg, "macro_sync_20261224_040000")
            self.assertEqual(ms_prev["items"][0]["rule_label"], "fred_api")
            self.assertEqual(ms_prev["items"][1]["target"], "energy.us_spr_stocks")

            _write_report(
                cfg,
                "tracking_cycle_20261224_050000",
                {
                    "created_at": "2026-12-24T05:00:00Z",
                    "status": "ok",
                    "tickers": ["MU", "V"],
                    "challenged_count": 1,
                    "escalated_count": 0,
                    "theme_ripples_count": 4,
                    "refresh_issues": [],
                    "briefing_name": "alert.md",
                },
            )
            tr_prev = load_pipeline_report_preview(cfg, "tracking_cycle_20261224_050000")
            self.assertEqual(len(tr_prev["items"]), 1)
            self.assertIn("传导 4", tr_prev["items"][0]["value_display"])

            _write_report(
                cfg,
                "intel_daily_20261224_060000",
                {
                    "created_at": "2026-12-24T06:00:00Z",
                    "status": "partial",
                    "sources_ok": 7,
                    "sources_total": 8,
                    "extract_stats": {"extracted": 12},
                    "top_tracks": [{"wind_slug": "compute_logic_silicon", "wind_label": "Compute", "rating_tier": "A", "net_index": 52.0, "tailwind_score": 52.0, "headwind_alert": 0.0, "source_diversity": 3, "flags": []}],
                    "exogenous_cards": [{"wind_slug": "monetary_banking_macro", "wind_label": "Macro", "rating_tier": "Risk-Alert", "net_index": -28.0, "tailwind_score": 0.0, "headwind_alert": 40.0, "flags": []}],
                    "errors": ["[openalex] timeout"],
                },
            )
            in_prev = load_pipeline_report_preview(cfg, "intel_daily_20261224_060000")
            self.assertEqual(in_prev["pipeline_id"], "intel_daily")
            self.assertEqual(len(in_prev["items"]), 3)
            self.assertEqual(in_prev["items"][0]["light"], "green")
            self.assertEqual(in_prev["items"][1]["light"], "red")
            self.assertEqual(in_prev["items"][2]["light"], "red")

    def test_apply_rejects_empty_handles_partial_and_all_failed(self) -> None:
        clk = FixedClock("2026-12-24T08:00:00Z")
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(tmp)
            _write_report(
                cfg,
                "filing_backfill_20261224_075000",
                {
                    "created_at": "2026-12-24T07:50:00Z",
                    "items": [
                        {"rule_id": "r1", "ticker": "A", "label": "L1", "extraction_status": "found", "gate_ok": True},
                        {"rule_id": "r2", "ticker": "B", "label": "L2", "extraction_status": "found", "gate_ok": True},
                    ],
                },
            )
            # Empty selection rejected
            with self.assertRaises(PipelineError):
                apply_pipeline_report(cfg, "filing_backfill", "filing_backfill_20261224_075000", selected_ids=[], clock=clk)

            # All-failed does NOT write applied.json
            with mock.patch(
                "modules.pipelines.runner.apply_filing_facts_report",
                return_value={"report_path": "/secret", "updated_count": 0, "updated_rule_ids": [], "errors": [{"rule_id": "r1", "error": "boom"}]},
            ):
                with self.assertRaises(PipelineError):
                    apply_pipeline_report(cfg, "filing_backfill", "filing_backfill_20261224_075000", selected_ids=["r1"], clock=clk)
            self.assertFalse((cfg.runs_dir / "filing_backfill_20261224_075000" / "applied.json").exists())

            # Partial apply keeps remaining item pending & strips report_path
            with mock.patch(
                "modules.pipelines.runner.apply_filing_facts_report",
                return_value={"report_path": "/secret", "updated_count": 1, "updated_rule_ids": ["r1"], "errors": []},
            ):
                part = apply_pipeline_report(cfg, "filing_backfill", "filing_backfill_20261224_075000", selected_ids=["r1"], clock=clk)
            self.assertFalse(part["applied_all"])
            self.assertNotIn("report_path", part["result"])
            with mock.patch("modules.pipelines.history.diagnose_sources", return_value={"series": []}):
                ov = build_pipelines_overview(cfg, clock=clk)
            fb = next(c for c in ov["pipelines"] if c["id"] == "filing_backfill")
            self.assertIsNotNone(fb["pending_report"])
            self.assertEqual(fb["pending_report"]["remaining_count"], 1)

            # Completing second item clears pending_report
            with mock.patch(
                "modules.pipelines.runner.apply_filing_facts_report",
                return_value={"report_path": "/secret", "updated_count": 1, "updated_rule_ids": ["r2"], "errors": []},
            ):
                done = apply_pipeline_report(cfg, "filing_backfill", "filing_backfill_20261224_075000", selected_ids=["r2"], clock=clk)
            self.assertTrue(done["applied_all"])
            with mock.patch("modules.pipelines.history.diagnose_sources", return_value={"series": []}):
                ov2 = build_pipelines_overview(cfg, clock=clk)
            fb2 = next(c for c in ov2["pipelines"] if c["id"] == "filing_backfill")
            self.assertIsNone(fb2["pending_report"])


if __name__ == "__main__":
    unittest.main()
