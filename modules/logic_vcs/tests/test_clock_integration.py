"""RFC-002 Slice 2 integration tests: clock injection across logic_vcs, briefing_engine, delta_monitor."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from modules.briefing_engine.confidence import (
    build_confidence_audit,
    estimate_upcoming_catalysts,
)
from modules.core_store import AppConfig, init_workspace, load_config
from modules.delta_monitor.detector import build_ticker_snapshot, detect_ticker_deltas
from modules.delta_monitor.events import (
    fetch_yahoo_rss_events,
    ingest_events,
    ingest_manual_event,
)
from modules.delta_monitor.tracker import run_tracking_cycle
from modules.logic_vcs.context_capture import capture_context_snapshot
from modules.virtual_clock import (
    ResearchClock,
    VirtualClockNetworkBlockedError,
    create_virtual_session,
    read_events_pit,
)


def _make_config(tmp: Path) -> AppConfig:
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


def _seed_financials_and_prices(cfg: AppConfig, ticker: str) -> None:
    conn = sqlite3.connect(str(cfg.metrics_db_path))
    try:
        conn.execute(
            """
            INSERT OR REPLACE INTO companies (ticker, company_name, archetype, updated_at)
            VALUES (?, 'Test Corp', 'compounder', '2026-03-01T00:00:00Z')
            """,
            (ticker,),
        )
        # Disclosed before 2026-01-15
        conn.execute(
            """
            INSERT OR REPLACE INTO financial_periods (
                ticker, period_type, fiscal_year, fiscal_period,
                period_end_date, filing_date, revenue, source, updated_at
            ) VALUES (?, 'quarterly', 2025, 'Q3', '2025-09-30', '2025-11-05', 100.0, 'sec_edgar', '2026-03-01T00:00:00Z')
            """,
            (ticker,),
        )
        # Period ended BEFORE 2026-01-15, but NOT filed until 2026-02-15!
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

    market_dir = cfg.raw_vault_dir / ticker / "market"
    market_dir.mkdir(parents=True, exist_ok=True)
    (market_dir / "quote_history_10y.json").write_text(
        json.dumps(
            {
                "daily_bars": [
                    {"date": "2026-01-14", "close": 120.5},
                    {"date": "2026-02-16", "close": 199.0},
                ]
            }
        ),
        encoding="utf-8",
    )


class TestClockIntegration(unittest.TestCase):
    def test_past_rewind_zero_lookahead_in_vcs_and_confidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = _make_config(Path(tmp))
            _seed_financials_and_prices(cfg, "ACME")

            past_clock = ResearchClock.virtual(
                "2026-01-15",
                sandbox_id="past-replay-1",
                real_now_override=datetime(2026, 6, 1, tzinfo=timezone.utc),
            )
            self.assertEqual(past_clock.mode, "virtual_past")

            # logic_vcs context capture must NOT see the 2025 FY report filed on 2026-02-15
            snap = capture_context_snapshot(
                cfg,
                scope="ticker",
                target_id="ACME",
                effective_date=past_clock.as_of_date(),
                is_backfilled=True,
                clock=past_clock,
            )
            self.assertEqual(snap["latest_fiscal_period"], "FY2025Q3")
            self.assertEqual(snap["latest_filing_date"], "2025-11-05")
            self.assertAlmostEqual(snap["price"], 120.5)
            self.assertEqual(snap["price_date"], "2026-01-14")
            self.assertEqual(snap["captured_at"], "2026-01-15T23:59:59Z")

            # briefing_engine.confidence honors injected clock for catalyst window & filing age
            bundle = {
                "ticker": "ACME",
                "manifest": {
                    "artifacts": [
                        {
                            "status": "ok",
                            "source": "sec_edgar",
                            "doc_type": "sec_10k",
                            "filing_date": "2025-11-05",
                        }
                    ]
                },
                "submissions": {
                    "filings": {
                        "recent": {
                            "form": ["10-K"],
                            "filingDate": ["2025-02-01"],
                        }
                    }
                },
                "valuation_snapshot": {"snapshot_date": "2026-01-14", "history_years_used": 8},
                "annuals": [{}],
                "company": {},
            }
            cats = estimate_upcoming_catalysts(bundle, window_days=30, clock=past_clock)
            self.assertEqual(len(cats), 1)
            self.assertEqual(cats[0]["estimated_date"], (date(2025, 2, 1) + timedelta(days=365)).isoformat())

            audit = build_confidence_audit(bundle, clock=past_clock)
            self.assertEqual(audit["latest_sec_filing_age_days"], (date(2026, 1, 15) - date(2025, 11, 5)).days)
            self.assertEqual(audit["latest_snapshot_age_days"], 1)

    def test_future_sandbox_network_block_and_prod_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            prod_cfg = _make_config(Path(tmp))
            _seed_financials_and_prices(prod_cfg, "ACME")

            prod_inbox = prod_cfg.curated_kb_dir / "ACME" / "event_inbox.jsonl"
            prod_inbox_existed = prod_inbox.exists()

            session = create_virtual_session(
                prod_cfg,
                "2027-03-01",
                session_id="future-sim-1",
                tickers=["ACME"],
            )
            try:
                self.assertEqual(session.clock.mode, "virtual_future")

                # Live Yahoo RSS call MUST raise VirtualClockNetworkBlockedError
                with self.assertRaises(VirtualClockNetworkBlockedError):
                    fetch_yahoo_rss_events("ACME", clock=session.clock)

                # Tracking cycle with virtual clock MUST block live sec/market/rss network calls
                sb_cfg = session.build_sandbox_config()
                for flag_kwargs in (
                    {"refresh_sec": True, "refresh_market": False, "refresh_rss": False},
                    {"refresh_sec": False, "refresh_market": True, "refresh_rss": False},
                    {"refresh_sec": False, "refresh_market": False, "refresh_rss": True},
                ):
                    with self.assertRaises(VirtualClockNetworkBlockedError):
                        run_tracking_cycle(
                            sb_cfg,
                            tickers=["ACME"],
                            with_ai=False,
                            clock=session.clock,
                            **flag_kwargs,
                        )

                # Synthetic event injection & step-forward clock work strictly inside sandbox
                session.inject_synthetic_event(
                    "ACME",
                    title="Future CapEx guidance cut",
                    summary="Hypothetical slowdown",
                    published_at="2027-03-01T12:00:00Z",
                )
                session.advance_to("2027-04-01", note="Q1 check")
                session.inject_synthetic_event(
                    "ACME",
                    title="Follow-up margin recovery",
                    published_at="2027-05-01T12:00:00Z",
                )
                pit = read_events_pit(sb_cfg, "ACME", clock=session.clock)
                self.assertEqual(len(pit["events"]), 1)
                self.assertEqual(pit["excluded_future_events"], 1)

                # ingest_events / ingest_manual_event / detector snapshot respect injected clock
                res = ingest_manual_event(
                    sb_cfg,
                    "ACME",
                    title="Manual sim note",
                    summary="check",
                    source="synthetic_sim",
                    clock=session.clock,
                )
                self.assertEqual(res["added_pending"][0]["ingested_at"], "2027-04-01T23:59:59Z")
                self.assertEqual(res["added_pending"][0]["published_at"], "2027-04-01T23:59:59Z")

                res2 = ingest_events(
                    sb_cfg,
                    "ACME",
                    [{"source": "synthetic_sim", "title": "Second note", "summary": "ok"}],
                    clock=session.clock,
                )
                self.assertEqual(res2["added_pending"][0]["ingested_at"], "2027-04-01T23:59:59Z")

                delta_res = detect_ticker_deltas(
                    {"ticker": "ACME", "company": {}, "manifest": {"artifacts": []}},
                    None,
                    clock=session.clock,
                )
                self.assertEqual(delta_res["current_snapshot"]["captured_at"], "2027-04-01T23:59:59Z")

                snap = build_ticker_snapshot(
                    {"ticker": "ACME", "company": {}, "manifest": {"artifacts": []}},
                    clock=session.clock,
                )
                self.assertEqual(snap["captured_at"], "2027-04-01T23:59:59Z")

                # Mock rss_fetcher allowed in virtual mode and writes only to sandbox
                run_res = run_tracking_cycle(
                    sb_cfg,
                    tickers=["ACME"],
                    refresh_sec=False,
                    refresh_market=False,
                    refresh_rss=True,
                    with_ai=False,
                    rss_fetcher=lambda _t: [
                        {
                            "source": "synthetic_sim",
                            "title": "Mock RSS event",
                            "summary": "simulated",
                            "published_at": "2027-04-01T10:00:00Z",
                        }
                    ],
                    clock=session.clock,
                )
                self.assertEqual(run_res["status"], "success")
                self.assertEqual(prod_inbox.exists(), prod_inbox_existed)
                self.assertTrue((session.sandbox_curated_kb_dir / "ACME" / "event_inbox.jsonl").is_file())
            finally:
                session.cleanup()


if __name__ == "__main__":
    unittest.main()
