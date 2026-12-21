"""Offline unit tests for scripts/dev_inspect.py (read-only inspector)."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from scripts import dev_inspect


def _seed_data_dir(data_dir: Path) -> None:
    (data_dir / "02_metrics_db").mkdir(parents=True)
    (data_dir / "03_curated_kb/MU").mkdir(parents=True)
    (data_dir / "04_owner_notes/_vcs").mkdir(parents=True)
    (data_dir / "04_owner_notes/_history").mkdir(parents=True)
    (data_dir / "04_owner_notes/_proposals").mkdir(parents=True)
    (data_dir / "04_owner_notes/_themes").mkdir(parents=True)

    # Seed minimal metrics.sqlite
    mc = sqlite3.connect(data_dir / "02_metrics_db/metrics.sqlite")
    mc.executescript(
        """
        CREATE TABLE companies (ticker TEXT PRIMARY KEY, company_name TEXT, archetype TEXT,
            archetype_confirmed_by_owner INTEGER, updated_at TEXT);
        CREATE TABLE financial_periods (ticker TEXT, period_type TEXT, fiscal_year INTEGER,
            fiscal_period TEXT, period_end_date TEXT, filing_date TEXT, revenue REAL, fcf_ex_sbc REAL);
        CREATE TABLE valuation_snapshots (ticker TEXT, snapshot_date TEXT, price REAL, market_cap REAL,
            pe_ttm REAL, pb REAL, ev_ebitda REAL, pb_hist_percentile REAL, ev_sales_hist_percentile REAL,
            fcf_yield_ex_sbc REAL);
        CREATE TABLE insider_trades (ticker TEXT);
        INSERT INTO companies VALUES ('MU', 'Micron', 'cyclical', 1, '2026-12-01T00:00:00Z');
        INSERT INTO financial_periods VALUES ('MU', 'quarterly', 2026, 'Q4', '2026-09-01', '2026-10-01', 100.0, 20.0);
        INSERT INTO valuation_snapshots VALUES ('MU', '2026-12-18', 110.0, 120e9, 15.0, 2.1, 8.0, 0.55, 0.60, 0.04);
        """
    )
    mc.commit()
    mc.close()

    # Seed curated KB & tracking policy
    (data_dir / "03_curated_kb/tracking_policy.json").write_text(
        json.dumps({"tickers": {"MU": {"tier": "core", "auto_escalate": True}}}),
        encoding="utf-8",
    )
    (data_dir / "03_curated_kb/MU/knowledge.json").write_text(
        json.dumps({"updated_at": "2026-12-10", "cycle_timeline": [{}], "promise_tracker": [{"status": "pending"}]}),
        encoding="utf-8",
    )
    (data_dir / "04_owner_notes/MU.md").write_text(
        "- **最后确认更新时间**：`2026-12-12T00:00:00Z`\n- **关联**：Theme:AI_CapEx\n",
        encoding="utf-8",
    )
    (data_dir / "04_owner_notes/_proposals/prop_MU_abc.json").write_text(
        json.dumps({"status": "pending"}),
        encoding="utf-8",
    )

    # Seed minimal logic_vcs.sqlite
    vc = sqlite3.connect(data_dir / "04_owner_notes/_vcs/logic_vcs.sqlite")
    vc.executescript(
        """
        CREATE TABLE logic_commits (commit_id TEXT PRIMARY KEY, scope TEXT, target_id TEXT,
            action_type TEXT, source_channel TEXT, is_backfilled INTEGER, commit_message TEXT,
            effective_date TEXT, committed_at TEXT, stance TEXT, driver_category TEXT, display_title TEXT);
        CREATE TABLE logic_refs (scope TEXT, target_id TEXT, branch TEXT, head_commit_id TEXT, updated_at TEXT);
        CREATE TABLE commit_upstream_refs (commit_id TEXT, upstream_scope TEXT, upstream_target_id TEXT, upstream_commit_id TEXT);
        CREATE TABLE logic_tags (tag_name TEXT PRIMARY KEY);

        INSERT INTO logic_commits VALUES
            ('m1', 'macro', 'MARKET', 'genesis_import', 'genesis_import', 1, 'Genesis import (history snapshot): _history/M1.md', '2026-12-01', '2026-12-01T00:00:00Z', NULL, NULL, NULL),
            ('m2', 'macro', 'MARKET', 'genesis_import', 'genesis_import', 1, 'Genesis import (live baseline): _macro/MARKET.md', '2026-12-15', '2026-12-15T00:00:00Z', NULL, NULL, NULL),
            ('mu1', 'ticker', 'MU', 'genesis_import', 'genesis_import', 1, 'Genesis import (live baseline): MU.md', '2026-12-12', '2026-12-12T00:00:00Z', NULL, NULL, NULL);
        INSERT INTO logic_refs VALUES
            ('macro', 'MARKET', 'main', 'm2', '2026-12-15T00:00:00Z'),
            ('ticker', 'MU', 'main', 'mu1', '2026-12-12T00:00:00Z');
        INSERT INTO commit_upstream_refs VALUES ('mu1', 'macro', 'MARKET', 'm1');
        """
    )
    vc.commit()
    vc.close()


class TestDevInspect(unittest.TestCase):
    def test_overview_and_vcs_audit_classify_genesis_and_drift(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            _seed_data_dir(data_dir)

            ov = dev_inspect.inspect_overview(data_dir)
            self.assertEqual(ov["metrics_db"]["companies"], 1)
            self.assertEqual(ov["owner_notes"]["pending_proposals"], 1)
            self.assertEqual(ov["logic_vcs"]["commits_by_class"]["genesis_live_baseline"], 2)
            self.assertEqual(ov["logic_vcs"]["commits_by_class"]["genesis_history_snapshot"], 1)
            self.assertEqual(ov["logic_vcs"]["edges_drifted"], 1)

            audit = dev_inspect.inspect_vcs_audit(data_dir)
            self.assertEqual(audit["drifted_by_upstream"][0]["upstream"], "macro:MARKET")
            self.assertEqual(audit["drifted_by_upstream"][0]["count"], 1)
            self.assertEqual(audit["pending_proposals"], 1)

    def test_ticker_cross_layer_slice_and_claims_missing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            _seed_data_dir(data_dir)

            tk = dev_inspect.inspect_ticker(data_dir, "mu")
            self.assertEqual(tk["ticker"], "MU")
            self.assertEqual(tk["company"]["archetype"], "cyclical")
            self.assertEqual(tk["curated_kb"]["pending_promises"], 1)
            self.assertEqual(tk["owner_note"]["linked_themes"], ["AI_CapEx"])
            self.assertTrue(tk["upstream_refs"][0]["drifted"])

            claims = dev_inspect.inspect_claims_due(data_dir, as_of="2026-12-21")
            self.assertFalse(claims["table_present"])

    def test_missing_dbs_graceful(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            ov = dev_inspect.inspect_overview(data_dir)
            self.assertFalse(ov["metrics_db"]["present"])
            self.assertFalse(ov["logic_vcs"]["present"])


if __name__ == "__main__":
    unittest.main()
