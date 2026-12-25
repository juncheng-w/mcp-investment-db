"""Unit tests for /api/ui/history/* routes in modules/web_console/history_api.py."""

from __future__ import annotations

import ast
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import init_workspace, load_config
from modules.intel_hub.schema import init_intel_db
from modules.intel_hub.schema_v32 import sync_emerging_candidates
from modules.mcp_server.config import McpServerConfig, SmtpConfig
from modules.mcp_server.jobs import JobManager
from modules.web_console.api import (
    WebUiError,
    WebUiNotFoundError,
    dispatch_ui_get_api,
    dispatch_ui_post_api,
)


def _make_server_cfg(tmp: str) -> tuple[McpServerConfig, JobManager]:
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
    state_dir = app.data_dir / "_mcp_state"
    cfg = McpServerConfig(
        app=app,
        host="127.0.0.1",
        port=28080,
        public_base_url="http://127.0.0.1:28080",
        api_token=None,
        oauth_client_id=None,
        oauth_client_secret=None,
        owner_password=None,
        state_dir=state_dir,
        allow_insecure_local=True,
        smtp=SmtpConfig(enabled=False),
    )
    return cfg, JobManager(state_dir)


class HistoryConsoleApiTest(unittest.TestCase):
    def test_history_api_has_zero_sqlite_imports(self) -> None:
        src = Path(__file__).resolve().parents[1] / "history_api.py"
        tree = ast.parse(src.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertFalse(any(a.name == "sqlite3" for a in node.names))
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "sqlite3")

    def test_get_routes_and_security_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            dbs = dispatch_ui_get_api("/api/ui/history/intel/dbs", {}, config=cfg, jobs=jobs)
            self.assertIn("databases", dbs)
            self.assertIn("available_sources", dbs)

            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/history/intel/board", {"db_id": "lab:../hack.sqlite"}, config=cfg, jobs=jobs
                )
            with self.assertRaises(WebUiNotFoundError):
                dispatch_ui_get_api(
                    "/api/ui/history/intel/blind-eval", {"id": "blind_eval_20260101_000000"}, config=cfg, jobs=jobs
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api("/api/ui/history/cycle-lab/slice", {}, config=cfg, jobs=jobs)
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api("/api/ui/history/macro/points", {"id": "bad_id"}, config=cfg, jobs=jobs)

            ov = dispatch_ui_get_api("/api/ui/history/cycle-lab/overview", {}, config=cfg, jobs=jobs)
            self.assertFalse(ov["exists"])
            ms = dispatch_ui_get_api("/api/ui/history/macro/series", {}, config=cfg, jobs=jobs)
            self.assertFalse(ms["exists"])
            ce_runs = dispatch_ui_get_api("/api/ui/history/cycle-eval/runs", {}, config=cfg, jobs=jobs)
            self.assertEqual(ce_runs["runs"], [])
            with self.assertRaises(WebUiNotFoundError):
                dispatch_ui_get_api(
                    "/api/ui/history/cycle-eval/detail", {"id": "cycle_eval_20260101_000000"}, config=cfg, jobs=jobs
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/history/cycle-eval/detail", {"id": "../bad"}, config=cfg, jobs=jobs
                )

    def test_post_emerging_manual_and_backfill_job_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            lab_db = cfg.app.data_dir / "_cycle_lab" / "intel_hub_v32.sqlite"
            init_intel_db(lab_db)
            sync_emerging_candidates(lab_db, ["quantum_computing"], "2022-10", init_intel_db)

            res_al = dispatch_ui_post_api(
                "/api/ui/history/intel/emerging/alias",
                {"db_id": "lab:intel_hub_v32.sqlite", "canonical_tag": "quantum_computing", "alias_tag": "qc_chip"},
                config=cfg, jobs=jobs,
            )
            self.assertTrue(res_al["ok"])
            res_st = dispatch_ui_post_api(
                "/api/ui/history/intel/emerging/status",
                {"db_id": "lab:intel_hub_v32.sqlite", "canonical_tag": "quantum_computing", "status": "dismissed"},
                config=cfg, jobs=jobs,
            )
            self.assertEqual(res_st["result"]["status"], "dismissed")

            res_man = dispatch_ui_post_api(
                "/api/ui/history/intel/manual",
                {
                    "db_id": "lab:intel_hub_v32.sqlite",
                    "title": "Test manual item",
                    "published_at": "2022-10-20",
                    "body_text": "Enterprise hardware supply expands substantially in Q4.",
                    "source_grade": "B",
                },
                config=cfg, jobs=jobs,
            )
            self.assertEqual(res_man["result"]["inserted"], 1)

            def _slow_backfill(*args, **kwargs):
                time.sleep(0.08)
                return {"status": "ok", "db_id": "lab:intel_hub_v32.sqlite"}

            with mock.patch("modules.web_console.history_api.run_historical_backfill_month", side_effect=_slow_backfill):
                j1 = dispatch_ui_post_api(
                    "/api/ui/history/intel/backfill",
                    {"db_id": "lab:intel_hub_v32.sqlite", "year_month": "2022-10", "sources": ["hn_algolia"], "with_ai": False},
                    config=cfg, jobs=jobs,
                )
                j2 = dispatch_ui_post_api(
                    "/api/ui/history/intel/backfill",
                    {"db_id": "lab:intel_hub_v32.sqlite", "year_month": "2022-10", "sources": ["hn_algolia"], "with_ai": False},
                    config=cfg, jobs=jobs,
                )
                self.assertEqual(j1["job"]["job_id"], j2["job"]["job_id"])
                time.sleep(0.18)

            with self.assertRaises(WebUiError):
                dispatch_ui_post_api(
                    "/api/ui/history/intel/backfill",
                    {"db_id": "lab:intel_hub_v32.sqlite", "year_month": "2022-10", "sources": ["unknown_src"]},
                    config=cfg, jobs=jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_post_api(
                    "/api/ui/history/intel/manual",
                    {"db_id": "live", "title": "X", "published_at": "2022-10-20", "body_text": "Too short"},
                    config=cfg, jobs=jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_get_api(
                    "/api/ui/history/intel/items", {"limit": "not_a_number"}, config=cfg, jobs=jobs
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_post_api(
                    "/api/ui/history/intel/backfill",
                    {"db_id": "lab:intel_hub_v32.sqlite", "year_month": "2022-10", "sources": "hn_algolia"},
                    config=cfg, jobs=jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_post_api(
                    "/api/ui/history/intel/backfill",
                    {"db_id": "lab:intel_hub_v32.sqlite", "year_month": "2022-10", "sources": []},
                    config=cfg, jobs=jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_ui_post_api(
                    "/api/ui/history/intel/backfill",
                    {"db_id": "lab:intel_hub_v32.sqlite", "year_month": "2022-10", "with_ai": "yes"},
                    config=cfg, jobs=jobs,
                )
            with mock.patch(
                "modules.web_console.history_api.list_intel_databases",
                side_effect=RuntimeError("boom at /opt/harness/data/secret.sqlite"),
            ):
                with self.assertRaises(WebUiError) as ctx:
                    dispatch_ui_get_api("/api/ui/history/intel/dbs", {}, config=cfg, jobs=jobs)
                self.assertNotIn("/opt/harness", str(ctx.exception))
                self.assertIn("<path>", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
