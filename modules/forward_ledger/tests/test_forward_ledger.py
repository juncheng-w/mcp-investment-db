"""Offline unit tests for RFC-014 Slice 3: modules/forward_ledger (L2, zero LLM)."""

from __future__ import annotations

import json
import os
import stat
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modules.core_store import get_db_connection, init_workspace, load_config, upsert_company
from modules.forward_ledger import (
    ForwardLedgerError,
    SnapshotIntegrityError,
    build_forward_ledger_report,
    create_prod_snapshot,
    render_forward_ledger_markdown,
    resolve_snapshots_dir,
    validate_and_build_claim_op,
    verify_snapshot,
)
from modules.logic_vcs import create_claim, resolve_claim
from modules.logic_vcs.store import record_commit
from modules.virtual_clock import ResearchClock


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


def _seed_prod(cfg, ticker: str = "MU") -> str:
    init_workspace(cfg)
    conn = get_db_connection(cfg)
    try:
        upsert_company(conn, cfg, ticker, company_name="Micron Test", archetype="cyclical", archetype_confirmed_by_owner=1)
        conn.execute(
            """
            INSERT INTO financial_periods (
                ticker, period_type, fiscal_year, fiscal_period,
                period_end_date, filing_date, revenue, gross_margin, dio, source, updated_at
            ) VALUES (?, 'quarterly', 2026, 'Q1', '2026-11-30', '2026-12-20', 8.5e9, 0.38, 120, 'sec_xbrl', '2026-12-20T00:00:00Z')
            """,
            (ticker,),
        )
        conn.execute(
            """
            INSERT INTO valuation_snapshots (
                ticker, snapshot_date, source, price, pb, pb_hist_percentile, updated_at
            ) VALUES (?, '2026-12-24', 'yahoo_v8', 95.0, 2.1, 0.65, '2026-12-24T00:00:00Z')
            """,
            (ticker,),
        )
        conn.commit()
    finally:
        conn.close()

    clk = ResearchClock.live()
    commit = record_commit(
        cfg,
        scope="ticker",
        target_id=ticker,
        content=f"# {ticker}\nBaseline thesis",
        action_type="create",
        source_channel="manual_sync",
        author="owner",
        commit_message="seed",
        clock=clk,
    )
    return commit["commit_id"]


class ForwardLedgerTest(unittest.TestCase):
    def test_snapshot_reproducibility_readonly_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_prod(cfg, "MU")
            clk = ResearchClock.live()

            snap1 = create_prod_snapshot(cfg, "ticker", "MU", clock=clk)
            snap2 = create_prod_snapshot(cfg, "ticker", "MU", clock=clk)
            self.assertEqual(snap1["snapshot_id"], snap2["snapshot_id"])
            self.assertEqual(snap1["input_sha256"], snap2["input_sha256"])
            self.assertEqual(snap1["payload_sha256"], snap2["payload_sha256"])

            snap_file = resolve_snapshots_dir(cfg) / f"{snap1['snapshot_id']}.json"
            mode = stat.S_IMODE(snap_file.stat().st_mode)
            self.assertEqual(mode & 0o222, 0, "Snapshot file must be read-only (no write bits)")
            self.assertTrue(verify_snapshot(cfg, snap1["snapshot_id"])["ok"])

            # Tamper file -> verify_snapshot MUST fail
            os.chmod(snap_file, 0o644)
            tampered = json.loads(snap_file.read_text(encoding="utf-8"))
            tampered["state_payload"]["universe_manifest"]["prod_tickers_count"] = 999
            snap_file.write_text(json.dumps(tampered), encoding="utf-8")
            with self.assertRaises(SnapshotIntegrityError):
                verify_snapshot(cfg, snap1["snapshot_id"])

            # Empty / invalid sha8 prefix & snapshot_id mismatch MUST fail
            with self.assertRaises(SnapshotIntegrityError):
                verify_snapshot(cfg, snap1["snapshot_id"], expected_sha8="")
            with self.assertRaises(SnapshotIntegrityError):
                verify_snapshot(cfg, snap1["snapshot_id"], expected_sha8="ZZZZZZZZ")
            # Renamed copy fails snapshot_id match check
            fake_id = snap1["snapshot_id"][:-8] + "deadbeef"
            fake_path = snap_file.parent / f"{fake_id}.json"
            fake_path.write_text(snap_file.read_text(encoding="utf-8"), encoding="utf-8")
            with self.assertRaises(SnapshotIntegrityError):
                verify_snapshot(cfg, fake_id)

    def test_unknown_ticker_and_virtual_clock_write_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_prod(cfg, "MU")
            clk = ResearchClock.live()
            with self.assertRaises(ForwardLedgerError):
                create_prod_snapshot(cfg, "ticker", "NVDA", clock=clk)

            v_clk = ResearchClock.virtual("2023-06-01", sandbox_id="sim_test")
            with self.assertRaises(Exception):
                create_prod_snapshot(cfg, "ticker", "MU", clock=v_clk)

    def test_propose_validation_guards_and_full_report_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            cid = _seed_prod(cfg, "MU")
            clk = ResearchClock.live()
            snap = create_prod_snapshot(cfg, "ticker", "MU", clock=clk)

            base_kwargs = dict(
                snapshot_meta=snap,
                short_label="MU gross margin hold >=40%",
                claim_text="Quarterly DRAM gross margin stays at or above 40% through Q2 FY27.",
                claim_type="fundamental_metric",
                prob_estimate=0.65,
                observable_metric="SEC 10-Q quarterly gross_margin",
                falsification_rule="Quarterly gross_margin falls below 35%",
                horizon_end_date="2027-06-30",
                clock=clk,
            )
            # Missing falsification_rule / observable_metric / prob_estimate rejected
            for bad_field in ("falsification_rule", "observable_metric", "prob_estimate"):
                kw = dict(base_kwargs)
                kw[bad_field] = None
                with self.assertRaises(ForwardLedgerError, msg=f"Should reject missing {bad_field}"):
                    validate_and_build_claim_op(cfg, **kw)

            # Missing horizon_end_date on non-kill_condition rejected
            kw_no_end = dict(base_kwargs, horizon_end_date=None)
            with self.assertRaises(ForwardLedgerError):
                validate_and_build_claim_op(cfg, **kw_no_end)

            # EN & ZH advice words blocked
            for bad_txt in ("Strong buy the stock at target price 150", "建议买入并加仓，目标价150"):
                with self.assertRaises(ForwardLedgerError):
                    validate_and_build_claim_op(cfg, **{**base_kwargs, "claim_text": bad_txt})

            # Valid op passes logic_vcs create_claim + report roundtrip
            op1 = validate_and_build_claim_op(cfg, **base_kwargs)
            op2 = validate_and_build_claim_op(
                cfg,
                **{
                    **base_kwargs,
                    "short_label": "MU DIO below 110 days",
                    "claim_text": "Inventory DIO falls below 110 days within two quarters.",
                    "prob_estimate": 0.45,
                },
            )
            fields1 = {k: v for k, v in op1.items() if k != "op"}
            fields2 = {k: v for k, v in op2.items() if k != "op"}
            c1 = create_claim(cfg, created_commit_id=cid, scope="ticker", target_id="MU", clock=clk, **fields1)
            create_claim(cfg, created_commit_id=cid, scope="ticker", target_id="MU", clock=clk, **fields2)
            resolve_claim(
                cfg,
                claim_id=c1["claim_id"],
                resolved_by_commit_id=cid,
                status="confirmed",
                resolution_note="Verified in 10-Q",
                clock=clk,
            )

            rep = build_forward_ledger_report(cfg, clock=clk)
            self.assertEqual(rep["summary"]["total"], 2)
            self.assertEqual(rep["summary"]["open"], 1)
            self.assertEqual(rep["summary"]["confirmed"], 1)
            self.assertEqual(rep["summary"]["hit_rate"], 1.0)
            self.assertEqual(rep["summary"]["integrity_ok"], 2)
            self.assertEqual(rep["summary"]["integrity_failed"], 0)
            md = render_forward_ledger_markdown(rep)
            self.assertIn("Simple Hit Rate", md)
            self.assertIn("100.0%", md)
            self.assertNotIn(str(td), json.dumps(rep))

            # kill_condition with review_date only (no horizon_end_date) passes validation
            op_kc = validate_and_build_claim_op(
                cfg,
                **{
                    **base_kwargs,
                    "short_label": "MU CapEx surge guardrail",
                    "claim_type": "kill_condition",
                    "horizon_end_date": None,
                    "review_date": "2027-03-31",
                },
            )
            self.assertIsNone(op_kc["horizon_end_date"])
            self.assertEqual(op_kc["review_date"], "2027-03-31")

            # Cross-target snapshot binding (MU snapshot attached to V claim) MUST report integrity_status='failed'
            cid_v = _seed_prod(cfg, "V")
            create_claim(cfg, created_commit_id=cid_v, scope="ticker", target_id="V", clock=clk, **fields2)
            rep_v = build_forward_ledger_report(cfg, scope="ticker", target_id="V", clock=clk)
            self.assertEqual(rep_v["summary"]["integrity_failed"], 1)
            self.assertEqual(rep_v["claims"][0]["integrity_status"], "failed")


if __name__ == "__main__":
    unittest.main()
