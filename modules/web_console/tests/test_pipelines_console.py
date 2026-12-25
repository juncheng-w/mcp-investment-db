"""Unit tests for /api/ui/pipelines* endpoints in modules/web_console."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from modules.core_store import init_workspace, load_config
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
    repo_root = Path(__file__).resolve().parents[3]
    base = load_config(project_root=repo_root)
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
    jobs = JobManager(state_dir)
    return cfg, jobs


class PipelinesConsoleApiTest(unittest.TestCase):
    def test_get_pipelines_overview_returns_eight_cards(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            with mock.patch("modules.pipelines.history.diagnose_sources", return_value={"series": []}):
                payload = dispatch_ui_get_api("/api/ui/pipelines", {}, config=cfg, jobs=jobs)
            self.assertEqual(len(payload["pipelines"]), 8)
            self.assertEqual(payload["schedule"]["pipeline_id"], "daily_patrol")
            self.assertIn("intel_daily", payload["schedule"]["steps"])

    def test_get_report_preview_and_traversal_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            rdir = cfg.app.runs_dir / "filing_backfill_20261224_010000"
            rdir.mkdir(parents=True)
            (rdir / "report.json").write_text(
                json.dumps({"created_at": "2026-12-24T01:00:00Z", "items": []}),
                encoding="utf-8",
            )
            prev = dispatch_ui_get_api(
                "/api/ui/pipelines/report",
                {"id": "filing_backfill_20261224_010000"},
                config=cfg,
                jobs=jobs,
            )
            self.assertEqual(prev["pipeline_id"], "filing_backfill")

            with self.assertRaises(WebUiNotFoundError):
                dispatch_ui_get_api(
                    "/api/ui/pipelines/report",
                    {"id": "../etc/passwd"},
                    config=cfg,
                    jobs=jobs,
                )

    def test_post_run_validates_and_submits_job(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            with self.assertRaises(WebUiNotFoundError):
                dispatch_ui_post_api(
                    "/api/ui/pipelines/run",
                    {"pipeline_id": "unknown_pipe"},
                    config=cfg,
                    jobs=jobs,
                )

            with mock.patch(
                "modules.web_console.pipelines_api.run_pipeline",
                return_value={"pipeline_id": "macro_sync", "status": "ok", "report_id": "macro_sync_1"},
            ):
                res = dispatch_ui_post_api(
                    "/api/ui/pipelines/run",
                    {"pipeline_id": "macro_sync", "params": {"include_eia": False}},
                    config=cfg,
                    jobs=jobs,
                )
                self.assertTrue(res["ok"])
                job_id = res["job"]["job_id"]
                for _ in range(30):
                    st = jobs.get_job(job_id)
                    if st and st.get("status") in ("succeeded", "failed"):
                        break
                    time.sleep(0.05)
                final = jobs.get_job(job_id)
                self.assertIsNotNone(final)
                self.assertEqual(final["status"], "succeeded")

    def test_post_apply_updates_marker_and_rejects_macro_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = _make_server_cfg(tmp)
            rdir = cfg.app.runs_dir / "event_bridge_20261224_010000"
            rdir.mkdir(parents=True)
            (rdir / "report.json").write_text(
                json.dumps({"created_at": "2026-12-24T01:00:00Z", "matches": []}),
                encoding="utf-8",
            )
            with mock.patch(
                "modules.pipelines.runner.apply_event_bridge_report",
                return_value={"inserted": 0, "reused": 0, "errors": []},
            ):
                res = dispatch_ui_post_api(
                    "/api/ui/pipelines/apply",
                    {
                        "pipeline_id": "event_bridge",
                        "report_id": "event_bridge_20261224_010000",
                    },
                    config=cfg,
                    jobs=jobs,
                )
            self.assertTrue(res["ok"])
            self.assertTrue((rdir / "applied.json").is_file())

            with self.assertRaises(WebUiError):
                dispatch_ui_post_api(
                    "/api/ui/pipelines/apply",
                    {"pipeline_id": "macro_sync", "report_id": "macro_sync_20261224_010000"},
                    config=cfg,
                    jobs=jobs,
                )


if __name__ == "__main__":
    unittest.main()
