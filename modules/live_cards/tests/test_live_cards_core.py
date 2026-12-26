"""Unit tests for RFC-015 Slice 1: AST evaluator, store, market pulse, and card evaluator."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.live_cards import (
    ExprValidationError,
    LiveCardError,
    archive_card,
    build_market_pulse,
    commit_proposal,
    evaluate_card,
    evaluate_expression,
    get_card,
    list_card_history,
    propose_card,
    rollback_card,
    save_card_direct,
    validate_card_spec,
    validate_expression,
)
import sqlite3
from modules.macro_ingestor.models import RawObservation
from modules.macro_ingestor.schema import init_macro_db, insert_observations, resolve_macro_db_path
from modules.virtual_clock.clock import ResearchClock


def _sample_card(card_id: str = "sample_playbook") -> dict:
    return {
        "card_id": card_id,
        "title": "Sample Tactical Playbook",
        "card_kind": "tactical_playbook",
        "status": "active",
        "horizon_window": {"start_date": "2026-12-20", "end_date": "2027-02-15", "label": "Winter"},
        "linked_entities": {"tickers": ["FTNT"], "themes": [], "series": ["index.vix", "etf.qqq", "etf.qqqe"]},
        "widgets": [
            {
                "type": "metric_strip",
                "title": "Pulse",
                "items": [
                    {"alias": "vix", "ref": "macro:index.vix", "label": "VIX", "format": "number", "highlight_expr": "vix < 17"},
                    {"alias": "breadth_gap", "ref": "spread:macro:etf.qqq:ret_5d-macro:etf.qqqe:ret_5d", "label": "QQQ-QQQE", "format": "pct"},
                    {"alias": "missing_x", "ref": "macro:nonexistent.series", "label": "Missing", "format": "number"},
                ],
            },
            {
                "type": "signal_matrix",
                "title": "Signals",
                "signals": [
                    {
                        "signal_id": "sig_low_vol",
                        "label": "Low Volatility Regime",
                        "tone": "watch",
                        "description": "Calm tape",
                        "trigger_mode": "all",
                        "conditions": [{"label": "VIX < 17", "expr": "vix < 17"}],
                    },
                    {
                        "signal_id": "sig_missing",
                        "label": "Missing Metric Check",
                        "tone": "alert",
                        "trigger_mode": "all",
                        "conditions": [{"label": "X > 0", "expr": "missing_x > 0"}],
                    },
                ],
            },
            {
                "type": "catalyst_timeline",
                "title": "Calendar",
                "events": [
                    {"event_id": "e1", "start_date": "2026-12-20", "end_date": "2026-12-31", "title": "Active Win"},
                    {"event_id": "e2", "start_date": "2027-01-08", "title": "Jobs Print"},
                ],
            },
            {"type": "live_markdown", "auto_log_enabled": True},
        ],
        "markdown_body": "# Notes\nInitial body with 做空复盘 allowed in owner markdown.",
    }


def _fixed_live_clock(iso_date: str = "2026-12-26") -> ResearchClock:
    return ResearchClock(real_now_override=datetime.fromisoformat(f"{iso_date}T08:00:00+00:00"))


class ExprEvalTest(unittest.TestCase):
    def test_valid_expressions_and_short_circuit(self) -> None:
        self.assertEqual(validate_expression("vix < 17 and (a + b) > 2"), ["a", "b", "vix"])
        res = evaluate_expression("vix < 17 and (a + b) / 2 >= 2.0", {"vix": 15.0, "a": 1.0, "b": 3.0})
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["result"])

    def test_malicious_and_disallowed_ast_rejected(self) -> None:
        for bad in (
            "__import__('os').system('ls')",
            "vix.bit_length()",
            "items[0] > 1",
            "2 ** 9999",
            "len(x) > 1",
            "_secret > 1",
        ):
            with self.assertRaises(ExprValidationError, msg=bad):
                validate_expression(bad)

    def test_missing_null_and_div_zero_return_unverified(self) -> None:
        r_miss = evaluate_expression("vix < 17 and missing_y > 1", {"vix": 20.0})
        self.assertEqual(r_miss["status"], "unverified")
        self.assertIn("missing_y", r_miss["missing"])
        r_null = evaluate_expression("vix < 17", {"vix": None})
        self.assertEqual(r_null["status"], "unverified")
        r_div = evaluate_expression("a / b > 1", {"a": 10.0, "b": 0.0})
        self.assertEqual(r_div["status"], "unverified")
        self.assertEqual(r_div["error"], "division_by_zero")


class StoreAndEvalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        repo_root = Path(__file__).resolve().parents[3]
        base = load_config(project_root=repo_root)
        self.config = base.__class__(
            **{
                **base.__dict__,
                "project_root": self.root,
                "data_dir": self.root / "data",
                "raw_vault_dir": self.root / "data/01_raw_vault",
                "metrics_db_dir": self.root / "data/02_metrics_db",
                "metrics_db_path": self.root / "data/02_metrics_db/metrics.sqlite",
                "metrics_exports_dir": self.root / "data/02_metrics_db/exports",
                "curated_kb_dir": self.root / "data/03_curated_kb",
                "owner_notes_dir": self.root / "data/04_owner_notes",
                "mandates_dir": self.root / "data/04_owner_notes/mandates",
                "runs_dir": self.root / "runs",
            }
        )
        init_workspace(self.config)
        init_macro_db(self.config, clock=_fixed_live_clock())
        obs = [
            ("index.vix", [RawObservation(f"2026-12-{d:02d}", 15.0 + (0.2 if d < 20 else 0.0), f"2026-12-{d:02d}", "exact") for d in range(1, 25)]),
            ("etf.spy", [RawObservation(f"2026-12-{d:02d}", 100.0 + d * 0.5, f"2026-12-{d:02d}", "exact") for d in range(1, 25)]),
            ("etf.rsp", [RawObservation(f"2026-12-{d:02d}", 100.0 + d * 0.2, f"2026-12-{d:02d}", "exact") for d in range(1, 25)]),
            ("etf.qqq", [RawObservation(f"2026-12-{d:02d}", 200.0 + d * 1.0, f"2026-12-{d:02d}", "exact") for d in range(1, 25)]),
            ("etf.qqqe", [RawObservation(f"2026-12-{d:02d}", 100.0 + d * 0.1, f"2026-12-{d:02d}", "exact") for d in range(1, 25)]),
        ]
        db_path = resolve_macro_db_path(self.config)
        conn = sqlite3.connect(str(db_path))
        try:
            for cid, rows in obs:
                insert_observations(conn, cid, "yahoo_v8", f"yahoo_v8:{cid}", rows, "2026-12-26T08:00:00Z")
            conn.commit()
        finally:
            conn.close()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_virtual_clock_blocks_writes(self) -> None:
        vclk = ResearchClock.virtual(as_of="2026-12-20", sandbox_id="test_sbx")
        with self.assertRaises(LiveCardError):
            save_card_direct(self.config, _sample_card(), clock=vclk)
        with self.assertRaises(LiveCardError):
            propose_card(self.config, _sample_card(), clock=vclk)

    def test_trading_command_blocked_in_signal_label(self) -> None:
        bad = _sample_card()
        bad["widgets"][1]["signals"][0]["label"] = "Strong Buy Trigger"
        with self.assertRaises(LiveCardError):
            validate_card_spec(bad)

    def test_propose_commit_rollback_archive_lifecycle(self) -> None:
        clk = _fixed_live_clock()
        prop = propose_card(self.config, _sample_card(), reason_summary="Initial mount", clock=clk)
        with self.assertRaises(LiveCardError):
            commit_proposal(self.config, prop["proposal_id"], owner_confirmed=False, clock=clk)
        spec = commit_proposal(self.config, prop["proposal_id"], owner_confirmed=True, clock=clk)
        self.assertEqual(spec["revision"], 1)

        updated = _sample_card()
        updated["title"] = "Updated Title"
        spec2 = save_card_direct(self.config, updated, expected_revision=1, clock=clk)
        self.assertEqual(spec2["revision"], 2)

        with self.assertRaises(LiveCardError):
            save_card_direct(self.config, updated, expected_revision=1, clock=clk)

        hist = list_card_history(self.config, "sample_playbook")
        self.assertEqual(len(hist), 1)
        rb = rollback_card(self.config, "sample_playbook", hist[0]["snapshot_name"], clock=clk)
        self.assertEqual(rb["title"], "Sample Tactical Playbook")
        self.assertEqual(rb["revision"], 3)

        arch = archive_card(self.config, "sample_playbook", clock=clk)
        self.assertEqual(arch["status"], "archived")
        self.assertEqual(get_card(self.config, "sample_playbook")["status"], "archived")

    def test_rollback_prefix_collision_and_stale_proposal_blocked(self) -> None:
        clk = _fixed_live_clock()
        save_card_direct(self.config, _sample_card("foo"), clock=clk)
        save_card_direct(self.config, _sample_card("foo_bar"), clock=clk)
        fb2 = _sample_card("foo_bar")
        fb2["title"] = "Foo Bar v2"
        save_card_direct(self.config, fb2, clock=clk)
        fb_hist = list_card_history(self.config, "foo_bar")
        self.assertEqual(len(fb_hist), 1)
        # Must reject attempting to roll back 'foo' using 'foo_bar' snapshot
        with self.assertRaises(LiveCardError):
            rollback_card(self.config, "foo", fb_hist[0]["snapshot_name"], clock=clk)
        self.assertEqual(get_card(self.config, "foo_bar")["title"], "Foo Bar v2")

        # Stale proposal based on rev 1 rejected after direct edit bumps to rev 2
        stale_prop = propose_card(self.config, _sample_card("foo"), reason_summary="stale", clock=clk)
        f2 = _sample_card("foo")
        f2["title"] = "Foo Owner Edit"
        save_card_direct(self.config, f2, clock=clk)
        with self.assertRaises(LiveCardError):
            commit_proposal(self.config, stale_prop["proposal_id"], owner_confirmed=True, clock=clk)

    def test_evaluator_and_market_pulse(self) -> None:
        clk = _fixed_live_clock("2026-12-26")
        save_card_direct(self.config, _sample_card(), clock=clk)
        state = evaluate_card(self.config, "sample_playbook", clock=clk)
        self.assertEqual(state["alert_level"], "watch")
        ms = next(w for w in state["widgets_eval"] if w["type"] == "metric_strip")
        self.assertTrue(ms["items"][0]["highlighted"])
        self.assertIsNotNone(ms["items"][1]["value"])
        self.assertIsNone(ms["items"][2]["value"])

        sm = next(w for w in state["widgets_eval"] if w["type"] == "signal_matrix")
        self.assertEqual(sm["signals"][0]["light"], "yellow")
        self.assertEqual(sm["signals"][1]["light"], "gray")
        self.assertEqual(sm["signals"][1]["status"], "unverified")

        ct = next(w for w in state["widgets_eval"] if w["type"] == "catalyst_timeline")
        self.assertEqual(ct["events"][0]["window_state"], "active_window")
        self.assertEqual(ct["events"][1]["countdown"], "T-13d")
        self.assertEqual(len(state["observation_log"]), 1)

        pulse = build_market_pulse(self.config, clock=clk)
        self.assertIsNotNone(pulse["breadth"]["spy_minus_rsp_5d"])
        self.assertIsNotNone(pulse["breadth"]["qqq_minus_qqqe_5d"])


if __name__ == "__main__":
    unittest.main()
