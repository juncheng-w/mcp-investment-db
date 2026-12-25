"""Pipelines Center API handlers for modules/web_console (ADR-030).

Strictly delegates to modules.pipelines shared L2 service and JobManager.
No direct SQL, no 04_owner_notes/ reads, no shell-outs, no mcp_server business imports.
"""

from __future__ import annotations

from typing import Any

from modules.mcp_server.config import McpServerConfig
from modules.mcp_server.jobs import JobManager
from modules.pipelines import (
    PipelineError,
    PipelineNotFoundError,
    apply_pipeline_report,
    build_pipelines_overview,
    get_pipeline_spec,
    load_pipeline_report_preview,
    run_pipeline,
)

from .api import WebUiError, WebUiNotFoundError

_ALLOWED_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "include_eia",
        "include_existing",
        "include_forecasts",
        "include_intel",
        "include_sec_form_d",
        "include_openalex",
        "refresh_sec",
        "refresh_market",
        "refresh_rss",
        "with_ai",
        "use_ai",
        "auto_apply",
        "tickers",
    }
)


def _sanitize_run_params(pipeline_id: str, raw_params: Any) -> dict[str, Any]:
    if raw_params is None:
        return {}
    if not isinstance(raw_params, dict):
        raise WebUiError("params must be an object")
    spec = get_pipeline_spec(pipeline_id)
    allowed_for_spec = {str(o.get("key")) for o in spec.options_schema if o.get("key")}
    clean: dict[str, Any] = {}
    for opt in spec.options_schema:
        k_opt = str(opt.get("key") or "")
        if k_opt and opt.get("type") == "bool" and isinstance(opt.get("default"), bool):
            clean[k_opt] = opt["default"]
    for k, v in raw_params.items():
        key = str(k).strip()
        if key not in _ALLOWED_PARAM_KEYS:
            continue
        if allowed_for_spec and key not in allowed_for_spec:
            continue
        if key == "tickers":
            if isinstance(v, list):
                clean[key] = [str(x).strip() for x in v if str(x).strip()]
            elif isinstance(v, str):
                clean[key] = v.strip()
            else:
                raise WebUiError("tickers must be a string or list of strings")
        else:
            if not isinstance(v, bool):
                raise WebUiError(f"Parameter {key!r} must be a boolean")
            clean[key] = v
    return clean


def _parse_selected_ids(raw: Any) -> list[str] | None:
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise WebUiError("selected_ids must be a list of strings")
    out: list[str] = []
    for item in raw:
        s = str(item).strip()
        if not s:
            continue
        if len(s) > 200:
            raise WebUiError("selected_ids entry too long")
        out.append(s)
    return out


def dispatch_pipelines_get(
    path: str,
    qs: dict[str, str],
    config: McpServerConfig,
    jobs: JobManager,
) -> dict[str, Any] | None:
    """Handle GET /api/ui/pipelines* endpoints; return None if route does not match."""
    if path.startswith("/api/ui/pipelines/schedule"):
        from .schedule_api import dispatch_schedule_get
        return dispatch_schedule_get(path, qs, config)
    if path == "/api/ui/pipelines":
        return build_pipelines_overview(config.app, jobs=jobs.list_jobs(limit=20))
    if path == "/api/ui/pipelines/report":
        report_id = str(qs.get("id") or "").strip()
        if not report_id:
            raise WebUiError("Missing report id")
        try:
            return load_pipeline_report_preview(config.app, report_id)
        except PipelineNotFoundError as exc:
            raise WebUiNotFoundError(str(exc)) from exc
        except PipelineError as exc:
            raise WebUiError(str(exc)) from exc
    return None


def dispatch_pipelines_post(
    path: str,
    body: dict[str, Any],
    config: McpServerConfig,
    jobs: JobManager,
) -> dict[str, Any] | None:
    """Handle POST /api/ui/pipelines* endpoints; return None if route does not match."""
    if path.startswith("/api/ui/pipelines/schedule"):
        from .schedule_api import dispatch_schedule_post
        return dispatch_schedule_post(path, body, config, jobs, _sanitize_run_params)
    if path == "/api/ui/pipelines/run":
        pipeline_id = str(body.get("pipeline_id") or "").strip()
        if not pipeline_id:
            raise WebUiError("Missing pipeline_id")
        try:
            spec = get_pipeline_spec(pipeline_id)
            clean_params = _sanitize_run_params(spec.id, body.get("params"))
        except PipelineNotFoundError as exc:
            raise WebUiNotFoundError(str(exc)) from exc
        except PipelineError as exc:
            raise WebUiError(str(exc)) from exc

        def _worker(progress_cb: Any) -> dict[str, Any]:
            from modules.pipelines.scheduler_schema import try_acquire_scheduler_lock
            with try_acquire_scheduler_lock(config.app) as acquired:
                if not acquired:
                    raise PipelineError("Another pipeline or scheduler tick is currently running; please retry shortly")
                res = run_pipeline(config.app, spec.id, params=clean_params, progress_cb=progress_cb)
            # Strip bulky raw tracking payload from persisted jobs.json
            return {k: v for k, v in res.items() if k != "tracking_summary"}

        # Omit step_total so JobManager._infer_pct_from_stage_msg parses [1/3], [2/3], [3/3] smoothly
        job = jobs.submit(
            f"pipeline:{spec.id}",
            {"pipeline_id": spec.id, **clean_params},
            _worker,
            deduplicate_active=True,
        )
        return {"ok": True, "job": job}

    if path == "/api/ui/pipelines/apply":
        pipeline_id = str(body.get("pipeline_id") or "").strip()
        report_id = str(body.get("report_id") or "").strip()
        if not pipeline_id or not report_id:
            raise WebUiError("Missing pipeline_id or report_id")
        selected_ids = _parse_selected_ids(body.get("selected_ids"))
        try:
            applied = apply_pipeline_report(
                config.app,
                pipeline_id,
                report_id,
                selected_ids=selected_ids,
            )
            return {"ok": True, "result": applied}
        except PipelineNotFoundError as exc:
            raise WebUiNotFoundError(str(exc)) from exc
        except PipelineError as exc:
            raise WebUiError(str(exc)) from exc

    return None
