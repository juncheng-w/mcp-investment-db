"""Unit tests for modules.intel_hub.console_service & console_ops."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Any

from modules.core_store import init_workspace, load_config
from modules.intel_hub.console_service import (
    get_blind_eval_detail,
    get_intel_board,
    ingest_manual_article,
    list_blind_eval_runs,
    list_emerging_themes_ro,
    list_intel_databases,
    list_intel_items,
    merge_emerging_alias,
    resolve_whitelisted_intel_db,
    run_historical_backfill_month,
    update_emerging_status,
)
from modules.intel_hub.models import RawIntelItem
from modules.intel_hub.schema import init_intel_db, upsert_raw_items
from modules.intel_hub.schema_v32 import sync_emerging_candidates


def _make_app_cfg(tmp: str):
    root = Path(tmp)
    base = load_config(project_root=Path(__file__).resolve().parents[3])
    app = base.__class__(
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
    init_workspace(app)
    return app


class _FakeAdapter:
    def __init__(self, name: str, items: list[RawIntelItem]):
        self.name = name
        self._items = items

    def fetch_window(self, start_date: str, end_date: str, max_items: int = 15) -> list[RawIntelItem]:
        return self._items[:max_items]


class IntelConsoleServiceTest(unittest.TestCase):
    def test_whitelist_blocks_traversal_and_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_app_cfg(tmp)
            lab_dir = app.data_dir / "_cycle_lab"
            lab_dir.mkdir(parents=True)
            real_db = lab_dir / "intel_hub_v32.sqlite"
            real_db.write_bytes(b"")
            other = Path(tmp) / "secret.sqlite"
            other.write_bytes(b"")
            sym = lab_dir / "intel_hub_sym.sqlite"
            os.symlink(other, sym)

            nid, path, is_lab = resolve_whitelisted_intel_db(app, "lab:intel_hub_v32.sqlite")
            self.assertEqual(nid, "lab:intel_hub_v32.sqlite")
            self.assertTrue(is_lab)
            self.assertEqual(path, real_db.resolve())

            for bad in ("lab:../secret.sqlite", "lab:/etc/passwd", "lab:intel_hub_sym.sqlite", "lab:random.sqlite", "/tmp/x.sqlite"):
                with self.assertRaises(ValueError):
                    resolve_whitelisted_intel_db(app, bad)

            # Live DB symlink must also be rejected before .resolve()
            live_sym = app.curated_kb_dir / "intel_hub.sqlite"
            os.symlink(other, live_sym)
            with self.assertRaises(ValueError):
                resolve_whitelisted_intel_db(app, "live")
            live_sym.unlink()

            listed_ids = [d["db_id"] for d in list_intel_databases(app)]
            self.assertIn("live", listed_ids)
            self.assertIn("lab:intel_hub_v32.sqlite", listed_ids)
            self.assertNotIn("lab:intel_hub_sym.sqlite", listed_ids)

    def test_readonly_get_handles_legacy_db_without_v32_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_app_cfg(tmp)
            legacy_db = app.data_dir / "_cycle_lab" / "intel_hub.sqlite"
            legacy_db.parent.mkdir(parents=True)
            conn = sqlite3.connect(str(legacy_db))
            conn.executescript(
                """
                CREATE TABLE raw_intel_items (
                    item_id TEXT PRIMARY KEY, source_provider TEXT, source_grade TEXT,
                    published_at TEXT, fetched_at TEXT, url TEXT, title TEXT, body_text TEXT,
                    engagement_score REAL, meta_json TEXT, triage_status TEXT, discard_reason TEXT
                );
                INSERT INTO raw_intel_items VALUES ('i1','hn_algolia','B','2022-10-05','2022-10-06','https://example.com','T','Body text here over 15 chars',10,'{}','discarded','micro_noise');
                """
            )
            conn.commit()
            conn.close()
            before_stat = legacy_db.stat()

            board = get_intel_board(app, "lab:intel_hub.sqlite")
            self.assertFalse(board["has_rolling"])
            self.assertEqual(board["monthly_tracks"], [])

            items = list_intel_items(app, "lab:intel_hub.sqlite", tab="raw", status="discarded")
            self.assertEqual(items["total"], 1)
            self.assertEqual(items["items"][0]["discard_reason"], "micro_noise")

            em = list_emerging_themes_ro(app, "lab:intel_hub.sqlite")
            self.assertFalse(em["has_table"])
            self.assertEqual(em["entries"], [])

            after_stat = legacy_db.stat()
            self.assertEqual(before_stat.st_mtime_ns, after_stat.st_mtime_ns)
            self.assertFalse(Path(f"{legacy_db}-wal").exists())

    def test_blind_eval_sanitizes_paths_and_rejects_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_app_cfg(tmp)
            rdir = app.runs_dir / "blind_eval_20261225_031659"
            rdir.mkdir(parents=True)
            (rdir / "comparison.json").write_text(
                json.dumps({
                    "window": "2024-06-01..2024-06-30",
                    "source_db": "/opt/harness/data/_cycle_lab/intel_hub_v313.sqlite",
                    "run_dir": "/opt/harness/runs/blind_eval_20261225_031659",
                    "top5_overlap": 5,
                    "spearman_net_index": 0.7455,
                    "note": "Loaded from /opt/harness/data/private_dir/file.sqlite ok",
                }),
                encoding="utf-8",
            )
            (rdir / "comparison.md").write_text("DB: /opt/harness/data/secret.sqlite\nOK\n", encoding="utf-8")

            runs = list_blind_eval_runs(app)
            self.assertEqual(len(runs), 1)
            self.assertNotIn("/opt/harness", json.dumps(runs))

            detail = get_blind_eval_detail(app, "blind_eval_20261225_031659")
            dumped = json.dumps(detail)
            self.assertNotIn("/opt/harness", dumped)
            self.assertEqual(detail["comparison"]["source_db_name"], "intel_hub_v313.sqlite")
            self.assertIn("<path>", detail["comparison"]["note"])

            with self.assertRaises(ValueError):
                get_blind_eval_detail(app, "../etc")

    def test_emerging_mutations_and_manual_ingest_and_backfill_isolation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_app_cfg(tmp)
            lab_id = "lab:intel_hub_v32.sqlite"
            _, lab_path, _ = resolve_whitelisted_intel_db(app, lab_id)
            _, live_path, _ = resolve_whitelisted_intel_db(app, "live")
            init_intel_db(lab_path)
            sync_emerging_candidates(lab_path, ["quantum_computing"], "2022-10", init_intel_db)

            m = merge_emerging_alias(app, lab_id, canonical_tag="quantum_computing", alias_tag="qubit_hw")
            self.assertIn("qubit_hw", m["aliases"])
            st = update_emerging_status(
                app, lab_id, canonical_tag="quantum_computing", status="promoted", promoted_track_slug="compute_logic_silicon"
            )
            self.assertEqual(st["status"], "promoted")

            with self.assertRaises(ValueError):
                ingest_manual_article(
                    app, lab_id, title="Bad URL", body_text="A" * 30, published_at="2022-10-10", url="javascript:alert(1)"
                )
            with self.assertRaises(ValueError):
                ingest_manual_article(
                    app, lab_id, title="Future", body_text="A" * 30, published_at="2099-01-01"
                )
            ing = ingest_manual_article(
                app, lab_id, title="Manual Item", body_text="Concrete enterprise announcement text over twenty chars.",
                published_at="2022-10-10", url="https://example.com/a", source_grade="A",
            )
            self.assertEqual(ing["inserted"], 1)
            self.assertFalse(live_path.exists())

            fake_item = RawIntelItem(
                item_id="bf1", source_provider="hn_algolia", source_grade="B",
                published_at="2022-10-12", fetched_at="2022-10-12T00:00:00Z",
                url="https://example.com/b", title="Backfill item",
                body_text="Enterprise server chip demand expands sharply in Q3.",
            )
            rep = run_historical_backfill_month(
                app, lab_id, year_month="2022-10", sources=["hn_algolia"], with_ai=False,
                recompute_rolling=True, adapters_override={"hn_algolia": _FakeAdapter("hn_algolia", [fake_item])},
            )
            self.assertEqual(rep["status"], "ok")
            self.assertEqual(rep["raw_inserted"], 1)
            self.assertFalse(live_path.exists())
            self.assertNotIn(str(app.data_dir), json.dumps(rep))

            with self.assertRaises(ValueError):
                run_historical_backfill_month(app, lab_id, year_month="2099-01", with_ai=False)

    def test_list_intel_items_facts_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = _make_app_cfg(tmp)
            lab_id = "lab:intel_hub_v32.sqlite"
            _, lab_path, _ = resolve_whitelisted_intel_db(app, lab_id)
            init_intel_db(lab_path)
            raw = RawIntelItem(
                item_id="f_raw_1", source_provider="hn_algolia", source_grade="A",
                published_at="2022-10-15T12:00:00Z", fetched_at="2022-10-15T12:05:00Z",
                url="https://example.com/hbm", title="HBM demand jumps",
                body_text="Memory makers expand HBM wafer capacity sharply.",
            )
            upsert_raw_items(lab_path, [raw])
            conn = sqlite3.connect(str(lab_path))
            conn.execute(
                """
                INSERT INTO atomic_facts (
                    fact_id, item_id, source_provider, source_grade, published_at, observed_at,
                    one_line_fact, entity_layer, signal_dimension, direction_for_wind,
                    materiality_tier, event_outcome, wind_slug, wind_label, affected_tracks_json,
                    entities_json, novelty_tier, cluster_key, impact_scope, emerging_theme_tag, url, model_tag
                ) VALUES (
                    'af1','f_raw_1','hn_algolia','A','2022-10-15T12:00:00Z','2022-10-15T12:10:00Z',
                    'HBM wafer demand jumps in Q4','track','organic_pmf','tailwind',
                    'industry_moving','positive_expansion','memory_storage_foundry','Memory',
                    '[]','[]','breakthrough','ck1','ecosystem_wide','','https://example.com/hbm','m1'
                )
                """
            )
            conn.commit()
            conn.close()

            hit = list_intel_items(
                app, lab_id, tab="facts", slug="memory_storage_foundry", source="hn_algolia",
                q="HBM", start_date="2022-10-01", end_date="2022-10-15",
            )
            self.assertEqual(hit["total"], 1)
            self.assertEqual(hit["items"][0]["fact_id"], "af1")
            miss = list_intel_items(app, lab_id, tab="facts", slug="compute_logic_silicon")
            self.assertEqual(miss["total"], 0)


if __name__ == "__main__":
    unittest.main()
