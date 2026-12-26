"""Offline unit tests for RFC-011 Slice 4: Web Console schedule API handlers."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from modules.pipelines.scheduler import seed_default_templates
from modules.web_console.api import WebUiError, WebUiNotFoundError
from modules.web_console.pipelines_api import dispatch_pipelines_get, dispatch_pipelines_post
from test_pipelines_console import _make_server_cfg


class ScheduleApiTest(unittest.TestCase):
    def _make_ctx(self, tmp: str):
        return _make_server_cfg(tmp)

    def test_schedule_get_enqueue_actions_template_and_no_path_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg, jobs = self._make_ctx(tmp)
            seed_default_templates(cfg.app)

            ov = dispatch_pipelines_get("/api/ui/pipelines/schedule", {}, cfg, jobs)
            assert ov is not None
            self.assertEqual(len(ov["templates"]), 2)
            self.assertNotIn(str(tmp), json.dumps(ov))

            enq = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/enqueue",
                {
                    "pipeline_id": "cycle_eval_8cp",
                    "title": "V3.3 AI eval",
                    "params": {"with_ai": True, "bad_key": "x"},
                    "priority": 70,
                },
                cfg,
                jobs,
            )
            assert enq is not None
            tid = enq["task"]["task_id"]
            self.assertEqual(enq["task"]["params"], {"with_ai": True, "independent_blind": False})
            self.assertNotIn("bad_key", enq["task"]["params"])

            p_res = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/action",
                {"action": "pause", "task_id": tid},
                cfg,
                jobs,
            )
            self.assertEqual(p_res["task"]["status"], "paused")
            r_res = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/action",
                {"action": "resume", "task_id": tid},
                cfg,
                jobs,
            )
            self.assertEqual(r_res["task"]["status"], "pending")
            rs_res = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/action",
                {"action": "reschedule", "task_id": tid, "run_after": "2026-12-30T00:00:00Z"},
                cfg,
                jobs,
            )
            self.assertEqual(rs_res["task"]["run_after"], "2026-12-30T00:00:00Z")
            pr_res = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/action",
                {"action": "prioritize", "task_id": tid},
                cfg,
                jobs,
            )
            self.assertEqual(pr_res["task"]["priority"], 95)
            c_res = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/action",
                {"action": "cancel", "task_id": tid},
                cfg,
                jobs,
            )
            self.assertEqual(c_res["task"]["status"], "canceled")

            t_res = dispatch_pipelines_post(
                "/api/ui/pipelines/schedule/template",
                {"template_id": "tpl_weekly_drift_review", "enabled": False},
                cfg,
                jobs,
            )
            self.assertFalse(t_res["template"]["enabled"])

            with self.assertRaises(WebUiError):
                dispatch_pipelines_post(
                    "/api/ui/pipelines/schedule/enqueue",
                    {"pipeline_id": "cycle_eval_8cp", "backoff_policy": "bad"},
                    cfg,
                    jobs,
                )
            with self.assertRaises(WebUiError):
                dispatch_pipelines_post(
                    "/api/ui/pipelines/schedule/enqueue",
                    {"pipeline_id": "cycle_eval_8cp", "max_retries": 99},
                    cfg,
                    jobs,
                )
            with self.assertRaises(WebUiNotFoundError):
                dispatch_pipelines_post(
                    "/api/ui/pipelines/schedule/action",
                    {"action": "pause", "task_id": "tsk_missing"},
                    cfg,
                    jobs,
                )


if __name__ == "__main__":
    unittest.main()
