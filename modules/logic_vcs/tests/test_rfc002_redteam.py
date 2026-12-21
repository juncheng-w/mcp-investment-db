"""Regression tests for RFC-002 independent red-team review findings (H1-H6, M7-M11, L12-L16)."""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modules.briefing_engine.confidence import build_confidence_audit, estimate_upcoming_catalysts
from modules.core_store import init_workspace, load_config
from modules.delta_monitor.events import ingest_events
from modules.delta_monitor.tracker import run_tracking_cycle
from modules.logic_vcs import (
    FixedClock,
    LogicVcsError,
    apply_claims_ops_in_commit,
    build_bitemporal_horizon_view,
    create_claim,
    init_vcs_db,
    preflight_claims_ops,
    record_claim_impact,
    record_commit,
    resolve_claim,
)
from modules.virtual_clock import (
    ResearchClock,
    VirtualClockWriteViolationError,
    create_virtual_session,
)


def _make_cfg(tmp: Path):
    repo_root = Path(__file__).resolve().parents[3]
    cfg = load_config(project_root=repo_root)
    isolated = cfg.__class__(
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
    init_workspace(isolated)
    return isolated


class TestRfc002RedTeamFixes(unittest.TestCase):
    def test_h1_h2_m8_m10_m11_claims_preflight_scope_impact_and_pot_fixes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            t0 = FixedClock("2026-01-10T10:00:00Z")
            t1 = FixedClock("2026-02-15T10:00:00Z")
            init_vcs_db(cfg, clock=t0)

            c_a = record_commit(
                cfg, scope="ticker", target_id="AAA", content="# AAA\n", action_type="create",
                commit_message="init AAA", source_channel="mcp_commit", clock=t0,
            )
            c_b = record_commit(
                cfg, scope="ticker", target_id="BBB", content="# BBB\n", action_type="create",
                commit_message="init BBB", source_channel="mcp_commit", clock=t0,
            )
            clm_a = create_claim(
                cfg, created_commit_id=c_a["commit_id"], scope="ticker", target_id="AAA",
                short_label="AAA claim", claim_text="AAA margin holds.", claim_type="fundamental_metric",
                horizon_end_date="2026-12-31", review_date="2026-06-01", clock=t0,
            )
            clm_b = create_claim(
                cfg, created_commit_id=c_b["commit_id"], scope="ticker", target_id="BBB",
                short_label="BBB claim", claim_text="BBB margin holds.", claim_type="fundamental_metric",
                horizon_end_date="2026-12-31", review_date="2026-06-01", clock=t0,
            )

            # H1: date rollover preflight blocks horizon_end_date < effective as_of
            with self.assertRaises(LogicVcsError):
                preflight_claims_ops(
                    cfg, scope="ticker", target_id="AAA",
                    claims_ops=[{
                        "op": "create", "short_label": "stale", "claim_text": "t",
                        "claim_type": "catalyst_event", "horizon_end_date": "2026-01-15",
                    }],
                    clock=t1,
                )

            # H2: cross-target hijacking blocked in both preflight and apply
            with self.assertRaises(LogicVcsError):
                preflight_claims_ops(
                    cfg, scope="ticker", target_id="BBB",
                    claims_ops=[{"op": "resolve", "claim_id": clm_a["claim_id"], "status": "confirmed"}],
                    clock=t0,
                )
            with self.assertRaises(LogicVcsError):
                apply_claims_ops_in_commit(
                    cfg, commit_id=c_b["commit_id"], scope="ticker", target_id="BBB",
                    claims_ops=[{"op": "resolve", "claim_id": clm_a["claim_id"], "status": "confirmed"}],
                    clock=t0,
                )

            # M11: space-separated future timestamp rejected
            with self.assertRaises(LogicVcsError):
                record_claim_impact(
                    cfg, claim_id=clm_a["claim_id"], event_source="manual", event_ref="e_space",
                    event_published_at="2026-01-10 23:59:59Z", impact_direction="challenges",
                    summary="future space ts", clock=t0,
                )

            # Record valid impact on AAA at t0
            imp_a = record_claim_impact(
                cfg, claim_id=clm_a["claim_id"], event_source="manual", event_ref="e_ok",
                event_published_at="2026-01-10T08:00:00Z", impact_direction="challenges",
                summary="real challenge", clock=t0,
            )

            # M8: wrong-claim impact_id & nonexistent impact_id rejected
            with self.assertRaises(LogicVcsError):
                apply_claims_ops_in_commit(
                    cfg, commit_id=c_b["commit_id"], scope="ticker", target_id="BBB",
                    claims_ops=[{
                        "op": "resolve", "claim_id": clm_b["claim_id"], "status": "confirmed",
                        "impact_ids": [imp_a["impact_id"]],
                    }],
                    clock=t1,
                )
            with self.assertRaises(LogicVcsError):
                apply_claims_ops_in_commit(
                    cfg, commit_id=c_a["commit_id"], scope="ticker", target_id="AAA",
                    claims_ops=[{
                        "op": "resolve", "claim_id": clm_a["claim_id"], "status": "confirmed",
                        "impact_ids": ["imp_missing"],
                    }],
                    clock=t1,
                )

            # Bind impact to future commit c_a2 at t1; M10: view at 2026-01-20 must hide future resulting_commit_id
            c_a2 = record_commit(
                cfg, scope="ticker", target_id="AAA", content="# AAA v2\n", action_type="revise",
                commit_message="revise AAA", source_channel="mcp_commit", clock=t1,
            )
            apply_claims_ops_in_commit(
                cfg, commit_id=c_a2["commit_id"], scope="ticker", target_id="AAA",
                claims_ops=[{
                    "op": "resolve", "claim_id": clm_a["claim_id"], "status": "falsified",
                    "impact_ids": [imp_a["impact_id"]],
                }],
                clock=t1,
            )
            past_view = build_bitemporal_horizon_view(cfg, clock=FixedClock("2026-01-20T00:00:00Z"))
            self.assertEqual(len(past_view["event_impacts"]), 1)
            self.assertIsNone(past_view["event_impacts"][0]["resulting_commit_id"])
            later_view = build_bitemporal_horizon_view(cfg, clock=FixedClock("2026-02-20T00:00:00Z"))
            self.assertEqual(later_view["event_impacts"][0]["resulting_commit_id"], c_a2["commit_id"])

            # Already-terminal claim rejected
            with self.assertRaises(LogicVcsError):
                resolve_claim(
                    cfg, claim_id=clm_a["claim_id"], resolved_by_commit_id=c_a2["commit_id"],
                    status="confirmed", clock=t1,
                )

    def test_h3_h4_h5_confidence_tracker_and_sandbox_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            past_clk = ResearchClock.virtual(
                "2026-01-15", sandbox_id="rt-past",
                real_now_override=datetime(2026, 12, 21, tzinfo=timezone.utc),
            )

            # H3: future 2026-02-05 10-K must NOT suppress 2026-01-15 catalyst window or leak into audit
            bundle = {
                "ticker": "ACME",
                "manifest": {"artifacts": [
                    {"status": "ok", "source": "sec_edgar", "doc_type": "sec_10k", "filing_date": "2025-11-01"},
                    {"status": "ok", "source": "sec_edgar", "doc_type": "sec_10q", "filing_date": "2026-02-05"},
                ]},
                "submissions": {"filings": {"recent": {
                    "form": ["10-K", "10-K", "424B5"],
                    "filingDate": ["2025-02-01", "2026-02-01", "2026-02-10"],
                    "items": ["", "", ""],
                }}},
                "quarterlies": [{"period_end_date": "2025-09-30"}],
                "annuals": [{"period_end_date": "2024-12-31"}],
                "valuation_snapshot": {"snapshot_date": "2026-01-14", "history_years_used": 8},
                "company": {},
            }
            cats = estimate_upcoming_catalysts(bundle, window_days=30, clock=past_clk)
            self.assertEqual(len(cats), 1)
            audit = build_confidence_audit(bundle, clock=past_clk)
            self.assertEqual(audit["latest_sec_filing_date"], "2025-11-01")
            self.assertEqual(audit["post_period_capital_events"], [])

            # H4: virtual clock targeting prod data_dir MUST raise VirtualClockWriteViolationError
            with self.assertRaises(VirtualClockWriteViolationError):
                ingest_events(cfg, "ACME", [{"source": "manual", "title": "blocked"}], clock=past_clk)
            with self.assertRaises(VirtualClockWriteViolationError):
                run_tracking_cycle(
                    cfg, tickers=["ACME"], refresh_sec=False, refresh_market=False,
                    refresh_rss=False, with_ai=False, clock=past_clk,
                )

            # H5: sandbox_root inside prod data_dir MUST be rejected before creating directories
            evil_root = cfg.data_dir / "bad_sandbox"
            with self.assertRaises(VirtualClockWriteViolationError):
                create_virtual_session(cfg, "2026-01-15", session_id="evil", sandbox_root=evil_root)
            self.assertFalse(evil_root.exists())


if __name__ == "__main__":
    unittest.main()
