"""Offline unit tests for Slice 1: contracts, immutable DAG, refs, tags, time-travel, projection."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from modules.core_store import load_config
from modules.logic_vcs import (
    FixedClock,
    LogicVcsError,
    build_timeline_projection,
    compute_blob_hash,
    create_tag,
    default_vcs_db_path,
    diff_commits,
    get_commit_detail,
    get_commit_log,
    init_vcs_db,
    list_tags,
    record_commit,
    revert_to_commit,
    time_travel,
    verify_chain,
)
from modules.logic_vcs.schema import ALL_VCS_TABLES, EXPECTED_TABLES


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


class TestLogicVcsCore(unittest.TestCase):
    def test_init_creates_six_tables_and_immutability_triggers(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            db_path = init_vcs_db(cfg)
            self.assertEqual(db_path, default_vcs_db_path(cfg).resolve())

            conn = sqlite3.connect(str(db_path))
            try:
                tables = {
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
                    ).fetchall()
                }
                self.assertEqual(tables, ALL_VCS_TABLES)
                self.assertTrue(EXPECTED_TABLES.issubset(tables))

                c = record_commit(
                    cfg,
                    scope="macro",
                    target_id="MACRO:MARKET",
                    content="# Macro v1\nRates high.\n",
                    action_type="create",
                    commit_message="Initial macro thesis",
                    source_channel="mcp_commit",
                    clock=FixedClock("2026-01-10T10:00:00Z", wall_now_override="2026-12-21T05:00:00Z"),
                )
                self.assertEqual(c["target_id"], "MARKET")
                self.assertEqual(c["committed_at"], "2026-01-10T10:00:00Z")
                self.assertEqual(c["recorded_at"], "2026-12-21T05:00:00Z")
                self.assertEqual(c["effective_date"], "2026-01-10")

                # Triggers must reject UPDATE and DELETE on all append-only tables
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE logic_commits SET commit_message = 'hacked' WHERE commit_id = ?", (c["commit_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM logic_commits WHERE commit_id = ?", (c["commit_id"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("UPDATE logic_blobs SET content = 'x' WHERE blob_hash = ?", (c["blob_hash"],))
                with self.assertRaises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM commit_context_snapshots WHERE commit_id = ?", (c["commit_id"],))
            finally:
                conn.close()

    def test_cross_layer_upstream_refs_drift_time_travel_and_projection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            m1 = record_commit(
                cfg,
                scope="macro",
                content="# Macro v1\nTight liquidity.\n",
                action_type="create",
                commit_message="Initial macro tight liquidity baseline",
                source_channel="mcp_commit",
                stance="cautious",
                clock=FixedClock("2026-01-05T08:00:00Z"),
            )
            t1 = record_commit(
                cfg,
                scope="theme",
                target_id="Theme:Sample_Theme",
                content="# Theme v1\nSupply disciplined.\n",
                action_type="create",
                commit_message="Theme baseline",
                source_channel="mcp_commit",
                clock=FixedClock("2026-01-06T08:00:00Z"),
            )
            k1 = record_commit(
                cfg,
                scope="ticker",
                target_id="ACME",
                content="# ACME v1\nStrong moat.\n",
                action_type="create",
                commit_message="Initial thesis for ACME with long message exceeding forty characters",
                source_channel="mcp_commit",
                driver_category="initial_thesis",
                stance="constructive",
                confidence="high",
                holding_horizon="long",
                next_review_date="2026-06-30",
                archetype="compounder",
                linked_themes=["Theme:Sample_Theme"],
                risk_traits=["customer_concentration"],
                context_snapshot={"price": 100.5, "price_date": "2026-01-07", "tracking_tier": "core"},
                clock=FixedClock("2026-01-07T08:00:00Z"),
            )

            # Verify upstream refs pinned macro + theme
            up_map = {(r["upstream_scope"], r["upstream_target_id"]): r["upstream_commit_id"] for r in k1["upstream_refs"]}
            self.assertEqual(up_map[("macro", "MARKET")], m1["commit_id"])
            self.assertEqual(up_map[("theme", "Theme:Sample_Theme")], t1["commit_id"])

            # Advance macro -> ACME commit should report drifted upstream
            m2 = record_commit(
                cfg,
                scope="macro",
                content="# Macro v2\nEasing starts.\n",
                action_type="revise",
                commit_message="Macro pivot",
                source_channel="mcp_commit",
                driver_category="macro_shift",
                clock=FixedClock("2026-03-01T08:00:00Z"),
            )

            detail_k1 = get_commit_detail(cfg, k1["commit_id"])
            assert detail_k1 is not None
            self.assertTrue(detail_k1["is_drifted"])
            self.assertEqual(detail_k1["drifted_upstreams"][0]["current_head_commit_id"], m2["commit_id"])
            self.assertLessEqual(len(detail_k1["display_title"]), 40)

            # Point-in-time time travel before macro pivot
            snap_jan = time_travel(cfg, as_of="2026-01-15", include_content=True)
            self.assertEqual(snap_jan["macro"]["commit_id"], m1["commit_id"])
            self.assertEqual(len(snap_jan["themes"]), 1)
            self.assertEqual(len(snap_jan["tickers"]), 1)
            self.assertIn("Strong moat", snap_jan["tickers"][0]["content"])

            snap_early = time_travel(cfg, as_of="2026-01-05")
            self.assertEqual(snap_early["macro"]["commit_id"], m1["commit_id"])
            self.assertEqual(snap_early["themes"], [])
            self.assertEqual(snap_early["tickers"], [])

            # Projection is pure JSON-serializable data with macro->theme->ticker lane order
            proj = build_timeline_projection(cfg, as_of="2026-03-05")
            json.dumps(proj)
            self.assertEqual([ln["scope"] for ln in proj["lanes"]], ["macro", "theme", "ticker"])
            acme_lane = proj["lanes"][2]
            self.assertTrue(acme_lane["is_drifted"])
            self.assertTrue(any(e["is_drifted"] for e in proj["dependency_edges"]))

    def test_revert_diff_tags_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            c1 = record_commit(
                cfg,
                scope="ticker",
                target_id="XYZ",
                content="# XYZ\nVersion 1\n",
                action_type="create",
                commit_message="v1",
                source_channel="mcp_commit",
                stance="constructive",
                context_snapshot={"price": 50.0, "price_date": "2026-02-01"},
                clock=FixedClock("2026-02-01T09:00:00Z"),
            )
            # Duplicate unchanged commit skipped cleanly
            dup = record_commit(
                cfg,
                scope="ticker",
                target_id="XYZ",
                content="# XYZ\r\nVersion 1",
                action_type="revise",
                commit_message="noop",
                source_channel="manual_sync",
                skip_if_unchanged=True,
                clock=FixedClock("2026-02-02T09:00:00Z"),
            )
            self.assertTrue(dup["skipped"])
            self.assertEqual(dup["commit_id"], c1["commit_id"])

            c2 = record_commit(
                cfg,
                scope="ticker",
                target_id="XYZ",
                content="# XYZ\nVersion 2\n",
                action_type="revise",
                commit_message="v2",
                source_channel="mcp_commit",
                stance="cautious",
                context_snapshot={"price": 62.5, "price_date": "2026-02-10"},
                clock=FixedClock("2026-02-10T09:00:00Z"),
            )
            d = diff_commits(cfg, c1["commit_id"], c2["commit_id"])
            self.assertIn("-Version 1", d["text_diff"])
            self.assertIn("+Version 2", d["text_diff"])
            self.assertEqual(d["metadata_diff"]["stance"], {"from": "constructive", "to": "cautious"})
            self.assertEqual(d["context_diff"]["price"], {"from": 50.0, "to": 62.5})

            # Non-destructive revert adds a 3rd commit
            c3 = revert_to_commit(
                cfg,
                scope="ticker",
                target_id="XYZ",
                target_commit_id=c1["commit_id"],
                clock=FixedClock("2026-02-15T09:00:00Z"),
            )
            self.assertEqual(c3["action_type"], "revert")
            self.assertEqual(c3["reverted_commit_id"], c1["commit_id"])
            self.assertEqual(c3["blob_hash"], compute_blob_hash("# XYZ\nVersion 1\n"))
            self.assertEqual(len(get_commit_log(cfg, scope="ticker", target_id="XYZ")), 3)

            # Single-target tag & global snapshot tag + duplicate rejection
            t_single = create_tag(cfg, tag_name="xyz-v1", scope="ticker", target_id="XYZ", commit_id=c1["commit_id"])
            self.assertEqual(t_single["tag_type"], "target")
            t_global = create_tag(cfg, tag_name="milestone-q1", note="End of Q1 review")
            self.assertEqual(t_global["tag_type"], "global_snapshot")
            self.assertEqual(t_global["snapshot_heads"]["ticker:XYZ"], c3["commit_id"])
            with self.assertRaises(LogicVcsError):
                create_tag(cfg, tag_name="milestone-q1")
            self.assertEqual(len(list_tags(cfg)), 2)

            check = verify_chain(cfg)
            self.assertTrue(check["ok"], check["errors"])
            self.assertEqual(check["checked_commits"], 3)

    def test_invalid_vocab_and_tamper_detection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = _make_config(Path(td))
            with self.assertRaises(LogicVcsError):
                record_commit(
                    cfg,
                    scope="ticker",
                    target_id="BAD",
                    content="hello\n",
                    action_type="create",
                    commit_message="bad stance",
                    source_channel="mcp_commit",
                    stance="moonshot",
                )
            with self.assertRaises(LogicVcsError):
                record_commit(
                    cfg,
                    scope="ticker",
                    target_id="BAD",
                    content="hello\n",
                    action_type="create",
                    commit_message="bad date",
                    source_channel="mcp_commit",
                    next_review_date="2026-13-45",
                )

            c = record_commit(
                cfg,
                scope="ticker",
                target_id="GOOD",
                content="# GOOD\nOriginal\n",
                action_type="create",
                commit_message="original",
                source_channel="mcp_commit",
            )
            # Simulate out-of-band tampering after dropping trigger
            conn = sqlite3.connect(str(default_vcs_db_path(cfg)))
            try:
                conn.execute("DROP TRIGGER trg_logic_commits_no_update;")
                conn.execute(
                    "UPDATE logic_commits SET commit_message = 'tampered' WHERE commit_id = ?",
                    (c["commit_id"],),
                )
                conn.commit()
            finally:
                conn.close()
            report = verify_chain(cfg)
            self.assertFalse(report["ok"])
            self.assertTrue(any("tampered" in e for e in report["errors"]))


if __name__ == "__main__":
    unittest.main()
