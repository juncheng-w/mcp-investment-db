"""Offline unit tests for RFC-011 Slice 2 & 3: SQLite task scheduler & single-concurrency tick."""

from __future__ import annotations

import fcntl
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from modules.core_store import init_workspace, load_config
from modules.pipelines.registry import PipelineError, get_pipeline_spec
from modules.pipelines.scheduler import (
    build_schedule_overview,
    cancel_task,
    classify_error_for_retry,
    compute_backoff_run_after,
    enqueue_task,
    materialize_due_templates,
    pause_task,
    prioritize_task,
    recover_stale_leases,
    reschedule_task,
    resume_task,
    sanitize_error_text,
    seed_default_templates,
    set_template_enabled,
)
from modules.pipelines.scheduler_schema import connect_scheduler_db, scheduler_db_path, scheduler_lock_path
from modules.pipelines.scheduler_tick import run_scheduler_tick


class _FakeClock:
    def __init__(self, iso_utc: str, mode: str = "live") -> None:
        self._dt = datetime.fromisoformat(iso_utc.replace("Z", "+00:00")).astimezone(timezone.utc)
        self.mode = mode

    def wall_now_utc(self) -> datetime:
        return self._dt

    def now_utc(self) -> datetime:
        return self._dt


class SchedulerTest(unittest.TestCase):
    def _make_app(self, tmp: str):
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
            }
        )
        init_workspace(app)
        return app

    def test_cycle_eval_8cp_registered_and_error_helpers(self) -> None:
        spec = get_pipeline_spec("cycle_eval_8cp")
        self.assertEqual(spec.layer, "L1")
        self.assertEqual(spec.privacy_scope, "public")
        self.assertEqual(classify_error_for_retry("HTTP 503 UNAVAILABLE high demand"), (True, "transient_503"))
        self.assertEqual(classify_error_for_retry("503 Server Error: Service Unavailable"), (True, "transient_503"))
        self.assertEqual(classify_error_for_retry("Field unavailable in payload"), (False, "permanent"))
        self.assertEqual(classify_error_for_retry("HTTP 429 RESOURCE_EXHAUSTED"), (True, "transient_429"))
        self.assertEqual(classify_error_for_retry("TimeoutError: read timed out"), (True, "transient_timeout"))
        self.assertEqual(classify_error_for_retry("RemoteDisconnected"), (True, "transient_timeout"))
        self.assertEqual(classify_error_for_retry("HTTP 401 unauthorized"), (False, "permanent"))
        self.assertEqual(compute_backoff_run_after("2026-12-25T15:00:00Z", 1), "2026-12-25T15:30:00Z")
        self.assertEqual(compute_backoff_run_after("2026-12-25T15:00:00Z", 2), "2026-12-25T17:00:00Z")
        self.assertEqual(compute_backoff_run_after("2026-12-25T15:00:00Z", 3), "2026-12-25T19:00:00Z")
        self.assertEqual(compute_backoff_run_after("2026-12-25T15:00:00Z", 4), "2026-12-25T21:00:00Z")
        fake_aiza = "AIza" + "Sy1234567890abcdef"
        fake_gh = "gh" + "p_1234567890abcdefghij12345"
        cleaned = sanitize_error_text(
            f"Failed /opt/harness/data/x.sqlite?api_key=MYSECRETKEY123 Bearer abcdefghij123456 "
            f"{fake_aiza} token=tok999999 {fake_gh}"
        )
        for bad in ("/opt/harness", "AIzaSy", "abcdefghij", "MYSECRETKEY123", "tok999999", "gh" + "p_"):
            self.assertNotIn(bad, cleaned)

    def test_templates_dedup_mutators_virtual_block_and_lease_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp)
            # VIRTUAL mode hard-blocked
            with self.assertRaises(PipelineError):
                seed_default_templates(app, clock=_FakeClock("2026-12-25T22:40:00Z", mode="virtual_past"))

            # Seed default templates idempotently (06:30 daily_patrol + Mon 07:00 drift_review)
            clk_sat_0640 = _FakeClock("2026-12-25T22:40:00Z")  # 2026-12-26 06:40 CST (Sat)
            self.assertEqual(seed_default_templates(app, clock=clk_sat_0640), 2)
            self.assertEqual(seed_default_templates(app, clock=clk_sat_0640), 0)

            created = materialize_due_templates(app, clock=clk_sat_0640)
            self.assertEqual(len(created), 1)
            self.assertEqual(created[0]["pipeline_id"], "daily_patrol")
            # Second materialization in same slot creates zero duplicates
            self.assertEqual(materialize_due_templates(app, clock=clk_sat_0640), [])

            # Manual Monday check materializes drift_review
            clk_mon_0710 = _FakeClock("2026-12-27T23:10:00Z")  # 2026-12-28 07:10 CST (Mon)
            created_mon = materialize_due_templates(app, clock=clk_mon_0710)
            self.assertIn("drift_review", [t["pipeline_id"] for t in created_mon])

            # Active dedup_key idempotency
            t1 = enqueue_task(app, "cycle_eval_8cp", params={"with_ai": True}, dedup_key="v33_8cp", clock=clk_sat_0640)
            t2 = enqueue_task(app, "cycle_eval_8cp", params={"with_ai": True}, dedup_key="v33_8cp", clock=clk_sat_0640)
            self.assertFalse(t1["deduplicated"])
            self.assertTrue(t2["deduplicated"])
            self.assertEqual(t1["task_id"], t2["task_id"])

            # Mutators: pause -> resume -> reschedule -> prioritize -> cancel
            self.assertEqual(pause_task(app, t1["task_id"], clock=clk_sat_0640)["status"], "paused")
            self.assertEqual(resume_task(app, t1["task_id"], clock=clk_sat_0640)["status"], "pending")
            rs = reschedule_task(app, t1["task_id"], "2026-12-29T00:00:00Z", priority=30, clock=clk_sat_0640)
            self.assertEqual(rs["priority"], 30)
            pr = prioritize_task(app, t1["task_id"], clock=clk_sat_0640)
            self.assertEqual(pr["priority"], 95)
            self.assertEqual(cancel_task(app, t1["task_id"], clock=clk_sat_0640)["status"], "canceled")

            # Template toggle
            tpl = set_template_enabled(app, "tpl_weekly_drift_review", False, clock=clk_sat_0640)
            self.assertFalse(tpl["enabled"])

            # Stale lease recovery increments retry_count and transitions to failed once exhausted
            t3 = enqueue_task(app, "macro_sync", max_retries=1, clock=clk_sat_0640)
            conn = connect_scheduler_db(scheduler_db_path(app))
            conn.execute(
                "UPDATE scheduled_tasks SET status='running', heartbeat_at='2026-12-25T20:00:00Z' WHERE task_id=?",
                (t3["task_id"],),
            )
            conn.commit()
            conn.close()
            self.assertEqual(recover_stale_leases(app, lease_timeout_min=90, clock=clk_sat_0640), 1)
            ov = build_schedule_overview(app, clock=clk_sat_0640)
            self.assertEqual(ov["summary"]["waiting_retry"], 1)
            t3_ov = next(x for x in ov["active_tasks"] if x["task_id"] == t3["task_id"])
            self.assertEqual(t3_ov["retry_count"], 1)
            self.assertEqual(t3_ov["status"], "waiting_retry")
            # Second timeout exhausts max_retries=1 -> failed + audit row recorded
            conn = connect_scheduler_db(scheduler_db_path(app))
            conn.execute(
                "UPDATE scheduled_tasks SET status='running', heartbeat_at='2026-12-25T20:00:00Z' WHERE task_id=?",
                (t3["task_id"],),
            )
            conn.commit()
            conn.close()
            self.assertEqual(recover_stale_leases(app, lease_timeout_min=90, clock=clk_sat_0640), 1)
            ov2 = build_schedule_overview(app, clock=clk_sat_0640)
            self.assertEqual(ov2["summary"]["failed"], 1)
            self.assertEqual(len(ov2["recent_runs"]), 2)

    def test_tick_lock_transient_retry_max_retries_and_success(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app = self._make_app(tmp)
            clk0 = _FakeClock("2026-12-25T15:00:00Z")
            seed_default_templates(app, clock=clk0)
            set_template_enabled(app, "tpl_daily_patrol", False, clock=clk0)
            set_template_enabled(app, "tpl_weekly_drift_review", False, clock=clk0)

            t = enqueue_task(app, "cycle_eval_8cp", params={"with_ai": True}, max_retries=2, clock=clk0)

            # Busy flock -> skipped_locked immediately
            lp = scheduler_lock_path(app)
            lp.parent.mkdir(parents=True, exist_ok=True)
            with lp.open("a+") as fh:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                res_lock = run_scheduler_tick(app, clock=clk0)
                self.assertEqual(res_lock["status"], "skipped_locked")

            # Transient 503 -> waiting_retry (+30m)
            def _fail_503(_cfg, _pid, **_kw):
                raise RuntimeError("HTTP 503 UNAVAILABLE high demand")

            r1 = run_scheduler_tick(app, clock=clk0, runner_fn=_fail_503, notify_daily_patrol=False)
            self.assertEqual(r1["executed"][0]["outcome"], "waiting_retry")
            self.assertEqual(r1["executed"][0]["next_run_after"], "2026-12-25T15:30:00Z")

            # Not yet due at +15m
            r_wait = run_scheduler_tick(app, clock=_FakeClock("2026-12-25T15:15:00Z"), runner_fn=_fail_503)
            self.assertEqual(r_wait["executed"], [])

            # Succeeds at +35m -> done
            def _ok(_cfg, _pid, **_kw):
                return {"status": "ok", "report_id": "cycle_eval_20261225_153500"}

            r2 = run_scheduler_tick(
                app, clock=_FakeClock("2026-12-25T15:35:00Z"), runner_fn=_ok, notify_daily_patrol=False
            )
            self.assertEqual(r2["executed"][0]["outcome"], "done")
            self.assertEqual(r2["executed"][0]["report_id"], "cycle_eval_20261225_153500")

            # Max retries exhausted -> failed
            tf = enqueue_task(app, "macro_sync", max_retries=0, clock=clk0)
            rf = run_scheduler_tick(app, clock=clk0, runner_fn=_fail_503, notify_daily_patrol=False)
            self.assertEqual(rf["executed"][0]["task_id"], tf["task_id"])
            self.assertEqual(rf["executed"][0]["outcome"], "failed")

            # backoff_policy='none' -> transient error does NOT retry even when max_retries=5
            tn = enqueue_task(app, "macro_sync", max_retries=5, backoff_policy="none", clock=clk0)
            rn = run_scheduler_tick(app, clock=clk0, runner_fn=_fail_503, notify_daily_patrol=False)
            self.assertEqual(rn["executed"][0]["task_id"], tn["task_id"])
            self.assertEqual(rn["executed"][0]["outcome"], "failed")

            # Permanent error (HTTP 401) -> immediate failed without retry
            def _fail_401(_cfg, _pid, **_kw):
                raise RuntimeError("HTTP 401 unauthorized")

            tp = enqueue_task(app, "macro_sync", max_retries=5, clock=clk0)
            rp = run_scheduler_tick(app, clock=clk0, runner_fn=_fail_401, notify_daily_patrol=False)
            self.assertEqual(rp["executed"][0]["task_id"], tp["task_id"])
            self.assertEqual(rp["executed"][0]["outcome"], "failed")
            self.assertEqual(rp["executed"][0]["error_kind"], "permanent")


if __name__ == "__main__":
    unittest.main()
