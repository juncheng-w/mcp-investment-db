"""Web Console API handlers for /api/ui/pipelines/schedule* (RFC-011, ADR-030).

Delegates strictly to modules.pipelines scheduler functions and JobManager.
No direct SQL, no 04_owner_notes/ reads, no shell-outs, zero absolute paths in responses.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from modules.mcp_server.config import McpServerConfig
from modules.mcp_server.jobs import JobManager
from modules.pipelines import (
    PipelineError,
    PipelineNotFoundError,
    build_schedule_overview,
    cancel_task,
    enqueue_task,
    get_pipeline_spec,
    pause_task,
    prioritize_task,
    reschedule_task,
    resume_task,
    run_scheduler_tick,
    set_template_enabled,
)

from modules.pipelines.scheduler import sanitize_error_text

from .api import WebUiError, WebUiNotFoundError

_ALLOWED_ACTIONS: frozenset[str] = frozenset(
    {"pause", "resume", "cancel", "prioritize", "reschedule"}
)
_ALLOWED_BACKOFFS: frozenset[str] = frozenset(
    {"none", "transient_standard", "offpeak_prefer"}
)


def dispatch_schedule_get(
    path: str,
    _qs: dict[str, str],
    config: McpServerConfig,
) -> dict[str, Any] | None:
    if path == "/api/ui/pipelines/schedule":
        return build_schedule_overview(config.app)
    return None


def dispatch_schedule_post(
    path: str,
    body: dict[str, Any],
    config: McpServerConfig,
    jobs: JobManager,
    sanitize_params_fn: Callable[[str, Any], dict[str, Any]],
) -> dict[str, Any] | None:
    if path == "/api/ui/pipelines/schedule/enqueue":
        pipeline_id = str(body.get("pipeline_id") or "").strip()
        if not pipeline_id:
            raise WebUiError("Missing pipeline_id")
        backoff = str(body.get("backoff_policy") or "transient_standard").strip()
        if backoff not in _ALLOWED_BACKOFFS:
            raise WebUiError(f"Invalid backoff_policy: {backoff!r}")
        raw_prio = body.get("priority", 50)
        raw_retries = body.get("max_retries", 5)
        if isinstance(raw_retries, bool):
            raise WebUiError("max_retries must be an integer 0..20")
        try:
            clean_retries = int(raw_retries)
        except (TypeError, ValueError) as exc:
            raise WebUiError("max_retries must be an integer 0..20") from exc
        if not (0 <= clean_retries <= 20):
            raise WebUiError("max_retries must be 0..20")
        try:
            spec = get_pipeline_spec(pipeline_id)
            clean_params = sanitize_params_fn(spec.id, body.get("params"))
            task = enqueue_task(
                config.app,
                spec.id,
                params=clean_params,
                title=str(body.get("title") or "").strip() or None,
                run_after=str(body.get("run_after") or "").strip() or None,
                priority=raw_prio,
                dedup_key=str(body.get("dedup_key") or "").strip() or None,
                source="manual_ui",
                max_retries=clean_retries,
                backoff_policy=backoff,
            )
            return {"ok": True, "task": task}
        except PipelineNotFoundError as exc:
            raise WebUiNotFoundError(sanitize_error_text(exc)) from exc
        except (PipelineError, ValueError) as exc:
            raise WebUiError(sanitize_error_text(exc)) from exc

    if path == "/api/ui/pipelines/schedule/action":
        action = str(body.get("action") or "").strip().lower()
        task_id = str(body.get("task_id") or "").strip()
        if action not in _ALLOWED_ACTIONS or not task_id:
            raise WebUiError("Invalid schedule action or missing task_id")
        try:
            if action == "pause":
                task = pause_task(config.app, task_id)
            elif action == "resume":
                task = resume_task(config.app, task_id)
            elif action == "cancel":
                task = cancel_task(config.app, task_id)
            elif action == "prioritize":
                task = prioritize_task(config.app, task_id)
            else:
                run_after = str(body.get("run_after") or "").strip()
                if not run_after:
                    raise WebUiError("reschedule requires run_after (UTC ISO-8601)")
                raw_prio = body.get("priority")
                task = reschedule_task(
                    config.app,
                    task_id,
                    run_after,
                    priority=raw_prio if raw_prio not in (None, "") else None,
                )
            return {"ok": True, "task": task}
        except PipelineNotFoundError as exc:
            raise WebUiNotFoundError(sanitize_error_text(exc)) from exc
        except (PipelineError, ValueError) as exc:
            raise WebUiError(sanitize_error_text(exc)) from exc

    if path == "/api/ui/pipelines/schedule/template":
        template_id = str(body.get("template_id") or "").strip()
        enabled = body.get("enabled")
        if not template_id or not isinstance(enabled, bool):
            raise WebUiError("Requires template_id and boolean enabled")
        try:
            tpl = set_template_enabled(config.app, template_id, enabled)
            return {"ok": True, "template": tpl}
        except PipelineNotFoundError as exc:
            raise WebUiNotFoundError(sanitize_error_text(exc)) from exc
        except (PipelineError, ValueError) as exc:
            raise WebUiError(sanitize_error_text(exc)) from exc

    if path == "/api/ui/pipelines/schedule/tick":
        def _worker(progress_cb: Any) -> dict[str, Any]:
            return run_scheduler_tick(config.app, max_tasks=1, progress_cb=progress_cb)

        job = jobs.submit(
            "pipeline:scheduler_tick",
            {"max_tasks": 1},
            _worker,
            deduplicate_active=True,
        )
        return {"ok": True, "job": job}

    return None
