"""Offline unit tests for RFC-002 Slice 1: virtual_clock kernel, gates, sandbox, and PoT reader."""

from __future__ import annotations

import ast
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.virtual_clock import (
    ResearchClock,
    VirtualClockNetworkBlockedError,
    VirtualClockWriteViolationError,
    assert_live_network_allowed,
    create_virtual_session,
    read_events_pit,
    read_financial_periods_pit,
    read_insider_trades_pit,
    read_latest_price_pit,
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


class TestVirtualClockSlice1(unittest.TestCase):
    def test_modes_network_gate_and_write_isolation(self) -> None:
        real_now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)
        live = ResearchClock.live()
        self.assertEqual(live.mode, "live")
        self.assertFalse(live.is_virtual)
        self.assertIsNone(live.sandbox_id)
        live.assert_live_network_allowed("sec_fetch")
        assert_live_network_allowed(live, "yahoo_rss")

        # Virtual mode without sandbox_id must fail loudly
        with self.assertRaises(ValueError):
            ResearchClock.virtual("2025-06-01", sandbox_id="")

        past = ResearchClock.virtual("2026-01-15", sandbox_id="sb_past", real_now_override=real_now)
        self.assertEqual(past.mode, "virtual_past")
        self.assertTrue(past.is_virtual)
        with self.assertRaises(VirtualClockNetworkBlockedError):
            past.assert_live_network_allowed("yahoo_rss")
        with self.assertRaises(VirtualClockNetworkBlockedError):
            assert_live_network_allowed(past, "sec_fetch")

        future = ResearchClock.virtual("2027-06-01", sandbox_id="sb_fut", real_now_override=real_now)
        self.assertEqual(future.mode, "virtual_future")
        self.assertTrue(future.is_virtual)

        with tempfile.TemporaryDirectory() as td:
            prod_data = Path(td) / "data"
            sandbox_out = Path(td) / "runs/_sim_sandboxes/s1/out.json"
            with self.assertRaises(VirtualClockWriteViolationError):
                past.assert_write_target_allowed(prod_data / "02_metrics_db/metrics.sqlite", prod_data)
            # Writing inside runs/ sandbox is allowed
            past.assert_write_target_allowed(sandbox_out, prod_data)

    def test_pit_reader_filing_date_strict_no_lookahead(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            init_workspace(cfg)
            conn = sqlite3.connect(str(cfg.metrics_db_path))
            try:
                conn.execute(
                    "INSERT INTO companies (ticker, company_name, archetype, updated_at) "
                    "VALUES ('ACME', 'Acme Corp', 'compounder', '2026-03-01T00:00:00Z')"
                )
                # Disclosed BEFORE 2026-01-15
                conn.execute(
                    "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, "
                    "period_end_date, filing_date, source, updated_at) "
                    "VALUES ('ACME', 'quarterly', 2025, 'Q3', '2025-09-30', '2025-11-01', 'sec_edgar', '2026-03-01T00:00:00Z')"
                )
                # Period ended BEFORE 2026-01-15, filed AFTER 2026-01-15 (must NOT leak!)
                conn.execute(
                    "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, "
                    "period_end_date, filing_date, source, updated_at) "
                    "VALUES ('ACME', 'annual', 2025, 'FY', '2025-12-31', '2026-02-15', 'sec_edgar', '2026-03-01T00:00:00Z')"
                )
                # Missing filing_date (must be excluded and counted!)
                conn.execute(
                    "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, "
                    "period_end_date, filing_date, source, updated_at) "
                    "VALUES ('ACME', 'annual', 2024, 'FY', '2024-12-31', NULL, 'sec_edgar', '2026-03-01T00:00:00Z')"
                )
                # Insider trades: one visible, one future-filed, one missing filing_date
                conn.execute(
                    "INSERT INTO insider_trades (ticker, trade_uid, filing_date, transaction_date, source, updated_at) "
                    "VALUES ('ACME', 't1', '2026-01-10', '2026-01-08', 'sec_edgar', '2026-03-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO insider_trades (ticker, trade_uid, filing_date, transaction_date, source, updated_at) "
                    "VALUES ('ACME', 't2', '2026-01-25', '2026-01-12', 'sec_edgar', '2026-03-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO insider_trades (ticker, trade_uid, filing_date, transaction_date, source, updated_at) "
                    "VALUES ('ACME', 't3', NULL, '2026-01-05', 'sec_edgar', '2026-03-01T00:00:00Z')"
                )
                conn.commit()
            finally:
                conn.close()

            fp_res = read_financial_periods_pit(cfg, "ACME", as_of="2026-01-15")
            self.assertEqual(len(fp_res["rows"]), 1)
            self.assertEqual(fp_res["rows"][0]["fiscal_period"], "Q3")
            self.assertEqual(fp_res["excluded_future_filed"], 1)
            self.assertEqual(fp_res["excluded_missing_filing_date"], 1)

            it_res = read_insider_trades_pit(cfg, "ACME", as_of="2026-01-15")
            self.assertEqual([r["trade_uid"] for r in it_res["rows"]], ["t1"])
            self.assertEqual(it_res["excluded_future_filed"], 1)
            self.assertEqual(it_res["excluded_missing_filing_date"], 1)

            mkt_dir = cfg.raw_vault_dir / "ACME/market"
            mkt_dir.mkdir(parents=True, exist_ok=True)
            (mkt_dir / "quote_history_10y.json").write_text(
                json.dumps({"daily_bars": [{"date": "2026-01-14", "close": 50.0}, {"date": "2026-01-20", "close": 80.0}]}),
                encoding="utf-8",
            )
            self.assertEqual(read_latest_price_pit(cfg, "ACME", as_of="2026-01-15"), (50.0, "2026-01-14"))

            kb_dir = cfg.curated_kb_dir / "ACME"
            kb_dir.mkdir(parents=True, exist_ok=True)
            (kb_dir / "event_inbox.jsonl").write_text(
                json.dumps({"event_id": "e1", "published_at": "2026-01-10T00:00:00Z", "source": "yahoo_rss"}) + "\n"
                + json.dumps({"event_id": "e2", "published_at": "2026-02-01T00:00:00Z", "source": "yahoo_rss"}) + "\n",
                encoding="utf-8",
            )
            ev_res = read_events_pit(cfg, "ACME", as_of="2026-01-15")
            self.assertEqual([e["event_id"] for e in ev_res["events"]], ["e1"])
            self.assertEqual(ev_res["excluded_future_events"], 1)

    def test_sandbox_advance_and_synthetic_event_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            init_workspace(cfg)
            (cfg.curated_kb_dir / "ACME").mkdir(parents=True, exist_ok=True)
            prod_inbox = cfg.curated_kb_dir / "ACME/event_inbox.jsonl"
            prod_inbox.write_text("", encoding="utf-8")

            sess = create_virtual_session(cfg, "2027-01-01", session_id="fut_demo", tickers=["ACME"])
            self.assertEqual(sess.clock.mode, "virtual_future")
            sess.inject_synthetic_event("ACME", title="Synthetic FY26Q4 earnings beat")
            sb_cfg = sess.build_sandbox_config()
            self.assertEqual(len(read_events_pit(sb_cfg, "ACME", clock=sess.clock)["events"]), 1)
            # Production inbox MUST remain untouched!
            self.assertEqual(prod_inbox.read_text(encoding="utf-8"), "")

            sess.advance_to("2027-03-01", note="Q1 step")
            self.assertEqual(sess.clock.as_of_date(), "2027-03-01")
            with self.assertRaises(ValueError):
                sess.advance_to("2027-02-01")
            state = json.loads(sess.state_path.read_text(encoding="utf-8"))
            self.assertEqual(len(state["step_history"]), 1)
            sess.cleanup()

    def test_ast_no_bare_clock_outside_clock_py(self) -> None:
        vc_dir = Path(__file__).resolve().parents[1]
        violations: list[str] = []
        for py in sorted(vc_dir.glob("*.py")):
            if py.name == "clock.py":
                continue
            tree = ast.parse(py.read_text(encoding="utf-8"), filename=py.name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    if node.func.attr in {"now", "today", "utcnow", "fromtimestamp"}:
                        violations.append(f"{py.name}:{node.lineno}: .{node.func.attr}()")
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
