"""Offline unit tests for Slice 2: PoT context capture, manual sync, genesis import, export."""

from __future__ import annotations

import csv
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.logic_vcs import FixedClock, get_commit_detail, get_commit_log, verify_chain
from modules.logic_vcs.context_capture import capture_context_snapshot
from modules.logic_vcs.export import export_backtest_dataset
from modules.logic_vcs.genesis import get_workspace_status, import_genesis, sync_manual_edits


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


def _seed_market_and_metrics(cfg) -> None:
    init_workspace(cfg)
    # Market raw vault for ACME
    mkt_dir = cfg.raw_vault_dir / "ACME" / "market"
    mkt_dir.mkdir(parents=True, exist_ok=True)
    (mkt_dir / "quote_history_10y.json").write_text(
        json.dumps(
            {
                "daily_bars": [
                    {"date": "2026-01-10", "close": 101.25},
                    {"date": "2026-01-20", "close": 105.50},
                    {"date": "2026-03-01", "close": 120.00},
                ]
            }
        ),
        encoding="utf-8",
    )

    conn = sqlite3.connect(str(cfg.metrics_db_path))
    try:
        conn.execute(
            "INSERT INTO companies (ticker, company_name, archetype, archetype_confirmed_by_owner, updated_at) "
            "VALUES ('ACME', 'Acme Corp', 'compounder', 1, '2026-03-01T00:00:00Z')"
        )
        # Disclosed before 2026-01-15
        conn.execute(
            "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, "
            "period_end_date, filing_date, source, updated_at) "
            "VALUES ('ACME', 'quarterly', 2025, 'Q3', '2025-09-30', '2025-11-01', 'sec_edgar', '2026-03-01T00:00:00Z')"
        )
        # Period ended BEFORE 2026-01-15, but FILED AFTER 2026-01-15 (must NOT leak!)
        conn.execute(
            "INSERT INTO financial_periods (ticker, period_type, fiscal_year, fiscal_period, "
            "period_end_date, filing_date, source, updated_at) "
            "VALUES ('ACME', 'annual', 2025, 'FY', '2025-12-31', '2026-02-15', 'sec_edgar', '2026-03-01T00:00:00Z')"
        )
        # Valuation snapshot (current)
        conn.execute(
            "INSERT INTO valuation_snapshots (ticker, snapshot_date, price, market_cap, pe_ttm, "
            "pb_hist_percentile, source, updated_at) "
            "VALUES ('ACME', '2026-01-12', 102.0, 5000000000, 25.0, 0.85, 'yahoo', '2026-03-01T00:00:00Z')"
        )
        conn.commit()
    finally:
        conn.close()

    # Tracking policy & curated KB
    (cfg.curated_kb_dir / "tracking_policy.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0.0",
                "updated_at": "2026-03-01T00:00:00Z",
                "default_tier": "watchlist",
                "tickers": {"ACME": {"tier": "core", "strike_zone_val_pctile": 0.3}},
            }
        ),
        encoding="utf-8",
    )
    kb_dir = cfg.curated_kb_dir / "ACME"
    kb_dir.mkdir(parents=True, exist_ok=True)
    (kb_dir / "knowledge.json").write_text(
        json.dumps(
            {
                "updated_at": "2026-01-11T00:00:00Z",
                "profile": {"summary": "test"},
                "cycle_timeline": [],
                "promise_tracker": [],
                "red_team": [],
            }
        ),
        encoding="utf-8",
    )
    (cfg.curated_kb_dir / "evidence_links.json").write_text('{"links":[]}\n', encoding="utf-8")


class TestLogicVcsPitAndGenesis(unittest.TestCase):
    def test_zero_lookahead_filing_date_and_backfill_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_cfg(Path(td))
            _seed_market_and_metrics(cfg)

            # Live snapshot on 2026-01-15 MUST NOT see FY2025 (period_end=2025-12-31, filing_date=2026-02-15)
            live_snap = capture_context_snapshot(
                cfg,
                scope="ticker",
                target_id="ACME",
                effective_date="2026-01-15",
                is_backfilled=False,
                clock=FixedClock("2026-01-15T12:00:00Z"),
            )
            self.assertEqual(live_snap["latest_fiscal_period"], "FY2025Q3")
            self.assertEqual(live_snap["latest_filing_date"], "2025-11-01")
            self.assertEqual(live_snap["price"], 102.0)
            self.assertEqual(live_snap["price_date"], "2026-01-12")
            self.assertEqual(live_snap["tracking_tier"], "core")
            self.assertEqual(live_snap["pb_hist_percentile"], 0.85)
            self.assertIsNotNone(live_snap["curated_kb_sha256"])
            self.assertIsNotNone(live_snap["evidence_links_sha256"])

            # Backfill snapshot on 2026-01-15 MUST NOT pull today's valuation/tier/KB hashes
            bf_snap = capture_context_snapshot(
                cfg,
                scope="ticker",
                target_id="ACME",
                effective_date="2026-01-15",
                is_backfilled=True,
                clock=FixedClock("2026-01-15T12:00:00Z"),
            )
            self.assertEqual(bf_snap["price"], 101.25)
            self.assertEqual(bf_snap["price_date"], "2026-01-10")
            self.assertEqual(bf_snap["latest_fiscal_period"], "FY2025Q3")
            self.assertIsNone(bf_snap["market_cap"])
            self.assertIsNone(bf_snap["pb_hist_percentile"])
            self.assertIsNone(bf_snap["tracking_tier"])
            self.assertIsNone(bf_snap["curated_kb_sha256"])
            self.assertIsNone(bf_snap["evidence_links_sha256"])

            # After filing_date (2026-02-20), FY2025 becomes visible
            after_snap = capture_context_snapshot(
                cfg,
                scope="ticker",
                target_id="ACME",
                effective_date="2026-02-20",
                is_backfilled=True,
                clock=FixedClock("2026-02-20T12:00:00Z"),
            )
            self.assertEqual(after_snap["latest_fiscal_period"], "FY2025")
            self.assertEqual(after_snap["latest_filing_date"], "2026-02-15")

            # Note-only ticker gracefully returns None (never 0, never crashes)
            note_only = capture_context_snapshot(
                cfg,
                scope="ticker",
                target_id="NOPE",
                effective_date="2026-01-15",
                is_backfilled=False,
                clock=FixedClock("2026-01-15T12:00:00Z"),
            )
            self.assertIsNone(note_only["price"])
            self.assertIsNone(note_only["latest_fiscal_period"])
            self.assertIsNone(note_only["tracking_tier"])

    def test_genesis_import_idempotency_manual_sync_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            cfg = _make_cfg(tmp)
            _seed_market_and_metrics(cfg)

            macro_dir = cfg.owner_notes_dir / "_macro"
            theme_dir = cfg.owner_notes_dir / "_themes"
            hist_dir = cfg.owner_notes_dir / "_history"
            macro_dir.mkdir(parents=True, exist_ok=True)
            theme_dir.mkdir(parents=True, exist_ok=True)
            hist_dir.mkdir(parents=True, exist_ok=True)

            # History snapshots (macro -> theme -> ticker)
            (hist_dir / "MACRO_MARKET_20260102_100000_aaaaaa.md").write_text(
                "# Market Macro\n- **最后确认更新时间**：`2026-01-02T09:00:00Z`\nV1\n",
                encoding="utf-8",
            )
            # History snapshot whose backup timestamp is AFTER the live file's embedded propose timestamp
            (hist_dir / "THEME_AI_CapEx_20260105_100000_bbbbbb.md").write_text(
                "# Theme:AI_CapEx\n- **最后确认更新时间**：`2026-01-05T09:00:00Z`\nV1\n",
                encoding="utf-8",
            )
            (hist_dir / "THEME_Early_Order_20260108_120500_dddddd.md").write_text(
                "# Theme:Early_Order\nV1 backup\n",
                encoding="utf-8",
            )
            (theme_dir / "Early_Order.md").write_text(
                "# Theme:Early_Order\n- **最后确认更新时间**：`2026-01-08T12:04:00Z`\nV2 live\n",
                encoding="utf-8",
            )
            (hist_dir / "ACME_20260110_100000_cccccc.md").write_text(
                "# Owner Notes: ACME\n"
                "- **已确认原型（Archetype）**：`compounder`\n"
                "- **挂载的行业/宏观主题（Themes）**：`Theme:AI_CapEx`\n"
                "- **最后确认更新时间**：`2026-01-10T09:00:00Z`\nV1\n",
                encoding="utf-8",
            )
            # Active live notes
            (macro_dir / "MARKET.md").write_text(
                "# Market Macro\n- **最后确认更新时间**：`2026-01-02T09:00:00Z`\nV1\n",
                encoding="utf-8",
            )
            (theme_dir / "AI_CapEx.md").write_text(
                "# Theme:AI_CapEx\n- **最后确认更新时间**：`2026-01-12T09:00:00Z`\nV2\n",
                encoding="utf-8",
            )
            (cfg.owner_notes_dir / "ACME.md").write_text(
                "# Owner Notes: ACME\n"
                "- **已确认原型（Archetype）**：`compounder`\n"
                "- **挂载的行业/宏观主题（Themes）**：`Theme:AI_CapEx`\n"
                "- **最后确认更新时间**：`2026-01-20T09:00:00Z`\nV2\n",
                encoding="utf-8",
            )

            res1 = import_genesis(cfg, clock=FixedClock("2026-03-01T00:00:00Z"))
            self.assertEqual(res1["imported_count"], 7)  # macro V1 deduped; includes Early_Order V1+V2
            self.assertEqual(res1["deduped_count"], 1)
            self.assertEqual(res1["unparsed_history_files"], [])

            # Repeat run must be 100% idempotent
            res2 = import_genesis(cfg, clock=FixedClock("2026-03-01T00:00:00Z"))
            self.assertEqual(res2["imported_count"], 0)
            self.assertGreaterEqual(res2["skipped_count"], 7)

            # Verify PoT upstream ref on ACME V2 pinned AI_CapEx V2 and macro V1
            acme_logs = get_commit_log(cfg, scope="ticker", target_id="ACME")
            self.assertEqual(len(acme_logs), 2)
            acme_v2 = get_commit_detail(cfg, acme_logs[0]["commit_id"])
            assert acme_v2 is not None
            self.assertTrue(acme_v2["is_backfilled"])
            self.assertEqual(acme_v2["context_snapshot"]["price"], 105.50)
            self.assertIsNone(acme_v2["context_snapshot"]["tracking_tier"])

            theme_logs = get_commit_log(cfg, scope="theme", target_id="Theme:AI_CapEx")
            up_map = {(r["upstream_scope"], r["upstream_target_id"]): r["upstream_commit_id"] for r in acme_v2["upstream_refs"]}
            self.assertEqual(up_map[("theme", "Theme:AI_CapEx")], theme_logs[0]["commit_id"])

            # Status should be clean right after genesis import
            st = get_workspace_status(cfg)
            self.assertTrue(st["clean"])

            # Simulate manual Obsidian edit -> dry-run status -> sync apply
            (cfg.owner_notes_dir / "ACME.md").write_text(
                "# Owner Notes: ACME\n"
                "- **已确认原型（Archetype）**：`compounder`\n"
                "- **挂载的行业/宏观主题（Themes）**：`Theme:AI_CapEx`\n"
                "V3 manual edit\n",
                encoding="utf-8",
            )
            dry = sync_manual_edits(cfg, dry_run=True, clock=FixedClock("2026-03-02T00:00:00Z"))
            self.assertEqual(dry["modified_count"], 1)
            self.assertEqual(dry["committed"], [])

            applied = sync_manual_edits(cfg, dry_run=False, clock=FixedClock("2026-03-02T00:00:00Z"))
            self.assertEqual(applied["committed_count"], 1)
            self.assertTrue(get_workspace_status(cfg)["clean"])

            # Verify live sync captured tracking_tier while genesis did not
            acme_v3 = get_commit_detail(cfg, applied["committed"][0]["commit_id"])
            assert acme_v3 is not None
            self.assertFalse(acme_v3["is_backfilled"])
            self.assertEqual(acme_v3["context_snapshot"]["tracking_tier"], "core")

            # Verify chain integrity & deterministic JSONL/CSV exports
            self.assertTrue(verify_chain(cfg)["ok"])
            jsonl_out = tmp / "export.jsonl"
            csv_out = tmp / "export.csv"
            r_j = export_backtest_dataset(cfg, output_path=jsonl_out, fmt="jsonl")
            r_c = export_backtest_dataset(cfg, output_path=csv_out, fmt="csv")
            self.assertEqual(r_j["row_count"], 8)
            self.assertEqual(r_c["row_count"], 8)
            with csv_out.open("r", encoding="utf-8") as fh:
                csv_rows = list(csv.DictReader(fh))
            self.assertEqual(len(csv_rows), 8)
            # Exclude backfilled leaves only the manual_sync commit
            r_live = export_backtest_dataset(cfg, output_path=tmp / "live.jsonl", fmt="jsonl", include_backfilled=False)
            self.assertEqual(r_live["row_count"], 1)


if __name__ == "__main__":
    unittest.main()
