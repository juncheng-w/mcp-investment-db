"""Pipeline execution engine and safe report-apply dispatcher (L2, zero shell-out)."""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Callable
from datetime import timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, atomic_write_text, validate_ticker
from modules.delta_monitor import run_tracking_cycle
from modules.logic_distiller import (
    align_from_drift_report,
    apply_event_bridge_report,
    apply_filing_facts_report,
    backfill_filing_facts,
    check_drifted_edges,
    scan_event_bridge_candidates,
)
from modules.logic_vcs import ClockProtocol, ensure_clock, format_utc_iso
from modules.live_cards.pipeline_task import apply_live_cards_refresh_report, run_live_cards_refresh_pipeline
from modules.macro_ingestor import diagnose_sources, load_catalog, sync_series

from .registry import PipelineError, PipelineNotFoundError, get_pipeline_spec

ProgressCallback = Callable[[str, str], None]

_SAFE_REPORT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,96}$")
_APPLIED_MARKER_NAME = "applied.json"


def _emit(cb: ProgressCallback | None, stage: str, msg: str) -> None:
    if cb is not None:
        cb(stage, msg)


def _utc_stamp(clock: ClockProtocol | None) -> str:
    clk = ensure_clock(clock)
    return clk.wall_now_utc().astimezone(timezone.utc).strftime("%Y%m%d_%H%M%S")


def _unique_run_dir(runs_dir: Path, prefix: str, clock: ClockProtocol | None) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    base = f"{prefix}{_utc_stamp(clock)}"
    candidate = runs_dir / base
    if not candidate.exists():
        candidate.mkdir(parents=True, exist_ok=False)
        return candidate
    for idx in range(1, 100):
        alt = runs_dir / f"{base}_{idx}"
        if not alt.exists():
            alt.mkdir(parents=True, exist_ok=False)
            return alt
    raise PipelineError(f"Unable to allocate unique run directory for {prefix}")


def safe_report_dir(runs_dir: Path, report_id: str) -> Path:
    """Validate report_id and guarantee the resolved directory stays directly inside runs_dir."""
    rid = str(report_id or "").strip()
    if not _SAFE_REPORT_ID_RE.fullmatch(rid) or ".." in rid:
        raise PipelineError(f"Invalid report_id: {report_id!r}")
    root = runs_dir.resolve()
    target = (root / rid).resolve()
    if target.parent != root or not target.is_dir():
        raise PipelineNotFoundError(f"Report directory not found: {rid}")
    if not (target / "report.json").is_file():
        raise PipelineNotFoundError(f"report.json missing for report_id: {rid}")
    return target


def applied_marker_path(report_dir: Path) -> Path:
    return report_dir / _APPLIED_MARKER_NAME


def _sanitize_apply_result(raw_res: Any) -> Any:
    """Remove server-local filesystem paths (e.g. report_path) before persisting or returning."""
    if isinstance(raw_res, dict):
        return {
            k: _sanitize_apply_result(v)
            for k, v in raw_res.items()
            if k not in ("report_path", "db_path", "tmp_path")
        }
    if isinstance(raw_res, list):
        return [_sanitize_apply_result(x) for x in raw_res]
    return raw_res


def _read_existing_marker(report_dir: Path) -> dict[str, Any] | None:
    p = applied_marker_path(report_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_applied_marker(
    report_dir: Path,
    *,
    pipeline_id: str,
    report_id: str,
    result: Any,
    selected_ids: list[str] | None,
    applied_all: bool,
    applied_item_ids: list[str],
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    marker = {
        "pipeline_id": pipeline_id,
        "report_id": report_id,
        "applied_at": format_utc_iso(clk.wall_now_utc()),
        "applied_all": applied_all,
        "applied_item_ids": sorted(set(applied_item_ids)),
        "selected_ids": list(selected_ids) if selected_ids is not None else None,
        "result": _sanitize_apply_result(result),
    }
    atomic_write_text(
        applied_marker_path(report_dir),
        json.dumps(marker, ensure_ascii=False, indent=2) + "\n",
    )
    return marker


def _parse_bool(val: Any, default: bool) -> bool:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    low = str(val).strip().lower()
    if low in ("1", "true", "yes", "on"):
        return True
    if low in ("0", "false", "no", "off"):
        return False
    raise PipelineError(f"Invalid boolean parameter: {val!r}")


def _parse_tickers(val: Any) -> list[str] | None:
    if val is None or val == "":
        return None
    if isinstance(val, str):
        raw_items = [x.strip() for x in re.split(r"[\s,;]+", val) if x.strip()]
    elif isinstance(val, (list, tuple)):
        raw_items = [str(x).strip() for x in val if str(x).strip()]
    else:
        raise PipelineError(f"Invalid tickers parameter: {val!r}")
    if not raw_items:
        return None
    out: list[str] = []
    for t in raw_items:
        norm = validate_ticker(t)
        if norm not in out:
            out.append(norm)
    return out


def _select_server_pullable_series(include_eia: bool) -> tuple[list[str], list[str]]:
    """Return (pull_ids, external_push_ids) using catalog metadata (never fakes EIA success)."""
    catalog = load_catalog()
    pull_ids: list[str] = []
    ext_push_ids: list[str] = []
    for cid, defn in catalog.items():
        if defn.is_derived:
            pull_ids.append(cid)
            continue
        provider_ids = [p.provider for p in defn.providers]
        if not include_eia and provider_ids == ["eia_v2"]:
            ext_push_ids.append(cid)
            continue
        pull_ids.append(cid)
    return pull_ids, ext_push_ids


def _run_macro_sync(
    config: AppConfig,
    params: dict[str, Any],
    progress_cb: ProgressCallback | None,
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    include_eia = _parse_bool(params.get("include_eia"), False)
    explicit_ids = params.get("series_ids")
    if isinstance(explicit_ids, list) and explicit_ids:
        pull_ids = [str(s).strip() for s in explicit_ids if str(s).strip()]
        ext_push_ids: list[str] = []
    else:
        pull_ids, ext_push_ids = _select_server_pullable_series(include_eia)

    _emit(progress_cb, "macro_sync", f"Syncing {len(pull_ids)} macro/credit/index series")
    sync_res = sync_series(config, series_ids=pull_ids, clock=clk)
    diag = diagnose_sources(config, clock=clk)

    ext_diag = [
        s for s in (diag.get("series") or []) if s.get("canonical_id") in set(ext_push_ids)
    ]
    failed_items = [
        {
            "canonical_id": r.get("canonical_id"),
            "error": r.get("error") or r.get("last_error") or "sync_error",
        }
        for r in (sync_res.get("results") or [])
        if r.get("status") == "error"
    ]
    ok_count = int(sync_res.get("success") or 0)
    err_count = int(sync_res.get("errors") or 0)
    total = int(sync_res.get("total") or 0)
    status = "ok" if err_count == 0 else ("partial" if ok_count > 0 else "error")

    run_dir = _unique_run_dir(config.runs_dir, "macro_sync_", clk)
    report_path = run_dir / "report.json"
    report = {
        "schema_version": "1.0.0",
        "pipeline_id": "macro_sync",
        "created_at": format_utc_iso(clk.wall_now_utc()),
        "as_of": clk.as_of_date(),
        "status": status,
        "include_eia": include_eia,
        "total": total,
        "success": ok_count,
        "errors": err_count,
        "fallbacks": int(sync_res.get("fallbacks") or 0),
        "external_push_series": [
            {
                "canonical_id": s.get("canonical_id"),
                "latest_obs_date": s.get("latest_obs_date"),
                "latest_value": s.get("latest_value"),
                "active_provider": s.get("active_provider"),
                "is_stale": bool(s.get("is_stale")),
                "age_days": s.get("age_days"),
            }
            for s in ext_diag
        ],
        "results": sync_res.get("results") or [],
    }
    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return {
        "pipeline_id": "macro_sync",
        "status": status,
        "report_id": run_dir.name,
        "metrics": {
            "total": total,
            "success": ok_count,
            "errors": err_count,
            "fallbacks": int(sync_res.get("fallbacks") or 0),
            "external_push_count": len(ext_push_ids),
            "stale_total": sum(1 for s in (diag.get("series") or []) if s.get("is_stale")),
        },
        "errors": failed_items,
    }


def _run_tracking(
    config: AppConfig,
    params: dict[str, Any],
    progress_cb: ProgressCallback | None,
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    tickers = _parse_tickers(params.get("tickers"))
    refresh_sec = _parse_bool(params.get("refresh_sec"), True)
    refresh_market = _parse_bool(params.get("refresh_market"), True)
    refresh_rss = _parse_bool(params.get("refresh_rss"), True)
    with_ai = _parse_bool(params.get("with_ai"), True)

    _emit(progress_cb, "tracking_cycle", "Running SEC/market/RSS delta tracking")
    summary = run_tracking_cycle(
        config,
        tickers=tickers,
        refresh_market=refresh_market,
        refresh_sec=refresh_sec,
        refresh_rss=refresh_rss,
        with_ai=with_ai,
        clock=clk,
        progress_cb=progress_cb,
    )
    refresh_issues = list(summary.get("refresh_issues") or [])
    status = "partial" if refresh_issues else "ok"
    tickers_done = list(summary.get("tickers") or [])
    challenged = summary.get("challenged_tickers")
    escalated = summary.get("escalated_tickers")
    challenged_n = len(challenged) if isinstance(challenged, list) else int(challenged or 0)
    escalated_n = len(escalated) if isinstance(escalated, list) else int(escalated or 0)
    if "theme_ripples_count" in summary and summary.get("theme_ripples_count") is not None:
        ripples_n = int(summary.get("theme_ripples_count") or 0)
    else:
        ripples_n = len(summary.get("theme_ripples") or [])

    formatted_issues = [
        (
            f"[{x.get('ticker', '?')}/{x.get('stage', '?')}] {x.get('reason') or x.get('error') or ''}".strip()
            if isinstance(x, dict)
            else str(x)
        )
        for x in refresh_issues[:10]
    ]

    run_dir = _unique_run_dir(config.runs_dir, "tracking_cycle_", clk)
    report_path = run_dir / "report.json"
    compact = {
        "schema_version": "1.0.0",
        "pipeline_id": "tracking_cycle",
        "created_at": str(summary.get("generated_at") or format_utc_iso(clk.wall_now_utc())),
        "as_of": clk.as_of_date(),
        "status": status,
        "tickers": tickers_done,
        "refresh_sec": refresh_sec,
        "with_ai": with_ai,
        "challenged_count": challenged_n,
        "escalated_count": escalated_n,
        "theme_ripples_count": ripples_n,
        "refresh_issues": refresh_issues,
        "briefing_name": summary.get("briefing_name"),
        "llm_usage": summary.get("llm_usage") or {},
    }
    atomic_write_text(report_path, json.dumps(compact, ensure_ascii=False, indent=2) + "\n")
    return {
        "pipeline_id": "tracking_cycle",
        "status": status,
        "report_id": run_dir.name,
        "metrics": {
            "tickers": len(tickers_done),
            "challenged": challenged_n,
            "escalated": escalated_n,
            "theme_ripples": ripples_n,
            "refresh_issues": len(refresh_issues),
        },
        "errors": formatted_issues,
        "tracking_summary": summary,
    }


def _run_event_bridge(
    config: AppConfig,
    params: dict[str, Any],
    progress_cb: ProgressCallback | None,
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    tickers = _parse_tickers(params.get("tickers"))
    use_ai = _parse_bool(params.get("use_ai"), True)
    auto_apply = _parse_bool(params.get("auto_apply"), False)

    _emit(progress_cb, "event_bridge", "Scanning event inbox against active event_watch rules")
    report = scan_event_bridge_candidates(config, tickers=tickers, use_ai=use_ai, clock=clk)
    report_path = Path(str(report["report_path"]))
    report_id = report_path.parent.name
    matched = int(report.get("matched_links") or 0)
    applied_result = None
    errors: list[Any] = []
    status = "ok"

    if auto_apply and matched > 0:
        _emit(progress_cb, "event_bridge", f"Applying {matched} matched event impact(s)")
        applied_result = _sanitize_apply_result(apply_event_bridge_report(config, report_path, clock=clk))
        apply_errs = list(applied_result.get("errors") or [])
        inserted_n = int(applied_result.get("inserted") or 0)
        reused_n = int(applied_result.get("reused") or 0)
        if apply_errs:
            errors.extend(apply_errs)
            status = "partial" if (inserted_n + reused_n) > 0 else "error"
        if (inserted_n + reused_n) > 0:
            err_keys = {
                f"{e.get('event_id')}|{e.get('claim_id')}"
                for e in apply_errs
                if isinstance(e, dict)
            }
            all_ids = [
                f"{m.get('event_id')}|{m.get('rule_id')}"
                for m in (report.get("matches") or [])
                if isinstance(m, dict)
                and f"{m.get('event_id')}|{m.get('claim_id')}" not in err_keys
            ]
            _write_applied_marker(
                report_path.parent,
                pipeline_id="event_bridge",
                report_id=report_id,
                result=applied_result,
                selected_ids=None,
                applied_all=(len(apply_errs) == 0),
                applied_item_ids=all_ids,
                clock=clk,
            )

    return {
        "pipeline_id": "event_bridge",
        "status": status,
        "report_id": report_id,
        "metrics": {
            "tickers_scanned": int(report.get("tickers_scanned") or 0),
            "candidate_events": int(report.get("candidate_events") or 0),
            "matched_links": matched,
            "auto_applied": bool(applied_result is not None),
            "inserted": int((applied_result or {}).get("inserted") or 0),
            "reused": int((applied_result or {}).get("reused") or 0),
        },
        "errors": errors,
        "usage": report.get("usage") or {},
    }


def _run_filing_backfill(
    config: AppConfig,
    params: dict[str, Any],
    progress_cb: ProgressCallback | None,
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    tickers = _parse_tickers(params.get("tickers"))
    include_existing = _parse_bool(params.get("include_existing"), False)
    include_forecasts = _parse_bool(params.get("include_forecasts"), False)
    _emit(progress_cb, "filing_backfill", "Extracting filing_fact candidates from 01_raw_vault")
    report = backfill_filing_facts(
        config,
        tickers=tickers,
        include_existing=include_existing,
        include_forecasts=include_forecasts,
        clock=clk,
    )
    report_id = Path(str(report["report_path"])).parent.name
    return {
        "pipeline_id": "filing_backfill",
        "status": "ok",
        "report_id": report_id,
        "metrics": {
            "selected_rules": int(report.get("selected_rules") or 0),
            "passed_items": int(report.get("passed_items") or 0),
            "rejected_or_missing_items": int(report.get("rejected_or_missing_items") or 0),
        },
        "errors": [],
        "usage": report.get("usage") or {},
    }


def _run_drift_review(
    config: AppConfig,
    params: dict[str, Any],
    progress_cb: ProgressCallback | None,
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    use_ai = _parse_bool(params.get("use_ai"), True)
    _emit(progress_cb, "drift_review", "Checking drifted upstream dependency edges")
    report = check_drifted_edges(config, use_ai=use_ai, clock=clk)
    report_id = Path(str(report["report_path"])).parent.name
    return {
        "pipeline_id": "drift_review",
        "status": "ok",
        "report_id": report_id,
        "metrics": {
            "total_targets": int(report.get("total_targets") or 0),
            "total_edges": int(report.get("total_edges") or 0),
            "no_impact_edges": int(report.get("no_impact_edges") or 0),
            "impacted_edges": int(report.get("impacted_edges") or 0),
            "needs_review_edges": int(report.get("needs_review_edges") or 0),
        },
        "errors": [],
        "usage": report.get("usage") or {},
    }


def _run_intel_daily(
    config: AppConfig, params: dict[str, Any], progress_cb: ProgressCallback | None, clock: ClockProtocol | None
) -> dict[str, Any]:
    from modules.intel_hub.daily import run_intel_daily

    clk = ensure_clock(clock)
    _emit(progress_cb, "intel_daily", "Running live public intel_daily pipeline")
    return run_intel_daily(
        config,
        as_of_date=clk.as_of_date(),
        with_ai=_parse_bool(params.get("with_ai"), True),
        include_sec_form_d=_parse_bool(params.get("include_sec_form_d"), True),
        include_openalex=_parse_bool(params.get("include_openalex"), True),
        progress_cb=progress_cb,
    )


def _run_daily_patrol(
    config: AppConfig,
    params: dict[str, Any],
    progress_cb: ProgressCallback | None,
    clock: ClockProtocol | None,
) -> dict[str, Any]:
    clk = ensure_clock(clock)
    include_eia = _parse_bool(params.get("include_eia"), False)
    refresh_sec = _parse_bool(params.get("refresh_sec"), True)
    with_ai = _parse_bool(params.get("with_ai"), True)
    include_intel = _parse_bool(params.get("include_intel"), True)

    steps: list[dict[str, Any]] = []
    tracking_summary: dict[str, Any] | None = None
    tracking_error: str | None = None

    plan: list[tuple[str, dict[str, Any], Callable[..., dict[str, Any]]]] = [
        ("macro_sync", {"include_eia": include_eia}, _run_macro_sync),
        (
            "tracking_cycle",
            {"refresh_sec": refresh_sec, "refresh_market": True, "refresh_rss": True, "with_ai": with_ai},
            _run_tracking,
        ),
        ("event_bridge", {"use_ai": with_ai, "auto_apply": True}, _run_event_bridge),
    ]
    if include_intel:
        plan.append(
            ("intel_daily", {"with_ai": with_ai, "include_sec_form_d": True, "include_openalex": True}, _run_intel_daily)
        )
    total_steps = len(plan)

    for idx, (step_id, step_params, handler) in enumerate(plan, start=1):
        _emit(progress_cb, step_id, f"[{idx}/{total_steps}] Starting {step_id}")
        try:
            res = handler(config, step_params, progress_cb, clk)
            if step_id == "tracking_cycle":
                tracking_summary = res.pop("tracking_summary", None)
            steps.append(
                {
                    "step": step_id,
                    "status": res["status"],
                    "report_id": res.get("report_id"),
                    "metrics": res.get("metrics") or {},
                    "errors": res.get("errors") or [],
                }
            )
        except Exception as exc:
            err_text = f"{type(exc).__name__}: {exc}"
            if step_id == "tracking_cycle":
                tracking_error = err_text
            steps.append(
                {
                    "step": step_id,
                    "status": "error",
                    "report_id": None,
                    "metrics": {},
                    "errors": [err_text],
                }
            )

    statuses = [s["status"] for s in steps]
    if all(st == "ok" for st in statuses):
        overall = "ok"
    elif all(st == "error" for st in statuses):
        overall = "error"
    else:
        overall = "partial"

    run_dir = _unique_run_dir(config.runs_dir, "daily_patrol_", clk)
    report_path = run_dir / "report.json"
    report = {
        "schema_version": "1.0.0",
        "pipeline_id": "daily_patrol",
        "created_at": format_utc_iso(clk.wall_now_utc()),
        "as_of": clk.as_of_date(),
        "status": overall,
        "steps": steps,
    }
    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    _emit(progress_cb, "done", f"daily_patrol completed ({overall})")
    return {
        "pipeline_id": "daily_patrol",
        "status": overall,
        "report_id": run_dir.name,
        "steps": steps,
        "metrics": {
            "steps_ok": sum(1 for st in statuses if st == "ok"),
            "steps_total": len(steps),
            "steps_partial": sum(1 for st in statuses if st == "partial"),
            "steps_error": sum(1 for st in statuses if st == "error"),
        },
        "errors": [e for s in steps for e in (s.get("errors") or [])][:15],
        "tracking_summary": tracking_summary,
        "tracking_error": tracking_error,
    }


def _run_cycle_eval_8cp(
    config: AppConfig, params: dict[str, Any], progress_cb: ProgressCallback | None, _clock: ClockProtocol | None
) -> dict[str, Any]:
    from modules.cycle_reasoner.blind_runner import run_cycle_dual_track_eval
    independent_blind = bool(params.get("independent_blind", False))
    with_ai = bool(params.get("with_ai", True)) or independent_blind
    intel_db = config.data_dir / "_cycle_lab" / "intel_hub_v33.sqlite"
    metrics_db = config.data_dir / "_cycle_lab" / "02_metrics_db" / "metrics.sqlite"
    _emit(
        progress_cb,
        "cycle_eval_8cp",
        f"Running V3.3 8-checkpoint dual-track eval (with_ai={with_ai}, independent_blind={independent_blind})",
    )
    summary = run_cycle_dual_track_eval(
        config,
        intel_db_path=intel_db,
        metrics_db_path=metrics_db,
        with_ai=with_ai,
        independent_blind=independent_blind,
    )
    ok_restraint = f"{summary.get('restraint_passed')}/{summary.get('restraint_total')}"
    return {
        "pipeline_id": "cycle_eval_8cp",
        "report_id": summary["run_id"],
        "status": "ok",
        "summary_line": f"8CP mode={summary.get('eval_mode')} | restraint={ok_restraint} | leak={summary.get('leak_count')} | top5={summary.get('avg_top5_overlap')}",
        "counts": {"checkpoints": len(summary.get("checkpoints") or []), "leaks": int(summary.get("leak_count") or 0)},
        "errors": [],
    }


def run_pipeline(
    config: AppConfig,
    pipeline_id: str,
    *,
    params: dict[str, Any] | None = None,
    progress_cb: ProgressCallback | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Validate and execute a registered pipeline serially in-process."""
    spec = get_pipeline_spec(pipeline_id)
    p = dict(params or {})
    handlers: dict[str, Callable[..., dict[str, Any]]] = {
        "daily_patrol": _run_daily_patrol,
        "macro_sync": _run_macro_sync,
        "tracking_cycle": _run_tracking,
        "event_bridge": _run_event_bridge,
        "filing_backfill": _run_filing_backfill,
        "drift_review": _run_drift_review,
        "intel_daily": _run_intel_daily, "cycle_eval_8cp": _run_cycle_eval_8cp, "live_cards_refresh": run_live_cards_refresh_pipeline,
    }
    return handlers[spec.id](config, p, progress_cb, clock)


def _apply_filtered_json(
    report_dir: Path,
    payload: dict[str, Any],
    apply_fn: Callable[[Path], Any],
) -> Any:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=str(report_dir),
            prefix=".selected_",
            suffix=".json",
            delete=False,
        ) as fh:
            json.dump(payload, fh, ensure_ascii=False)
            tmp_path = Path(fh.name)
        return apply_fn(tmp_path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def apply_pipeline_report(
    config: AppConfig,
    pipeline_id: str,
    report_id: str,
    *,
    selected_ids: list[str] | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """0-LLM-cost apply of a gated pipeline report with applied.json marker."""
    clk = ensure_clock(clock)
    spec = get_pipeline_spec(pipeline_id)
    if not spec.supports_apply:
        raise PipelineError(f"Pipeline {pipeline_id!r} does not support manual report apply")
    if not str(report_id or "").startswith(spec.report_prefix):
        raise PipelineError(
            f"Report {report_id!r} does not match pipeline {pipeline_id!r} prefix {spec.report_prefix!r}"
        )
    report_dir = safe_report_dir(config.runs_dir, report_id)
    report_path = report_dir / "report.json"
    clean_ids = (
        [str(x).strip() for x in selected_ids if str(x).strip()]
        if selected_ids is not None
        else None
    )
    if clean_ids is not None and not clean_ids:
        raise PipelineError("selected_ids cannot be empty")

    payload = json.loads(report_path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise PipelineError(f"Invalid report JSON: {report_id}")
    prev_marker = _read_existing_marker(report_dir) or {}
    prior_applied_ids = {str(x) for x in (prev_marker.get("applied_item_ids") or [])}

    if spec.id == "filing_backfill":
        eligible_ids = {
            str(it.get("rule_id") or "")
            for it in (payload.get("items") or [])
            if isinstance(it, dict) and it.get("gate_ok") and it.get("extraction_status") == "found"
        }
        attempted = set(clean_ids) & eligible_ids if clean_ids is not None else eligible_ids
        if not attempted:
            raise PipelineError("No gate_ok items matched selected_ids")
        raw_res = apply_filing_facts_report(config, report_path, rule_ids=attempted, clock=clk)
        succeeded_ids = {str(x) for x in (raw_res.get("updated_rule_ids") or [])}
        apply_errs = list(raw_res.get("errors") or [])
    elif spec.id == "event_bridge":
        eligible_matches = [
            m for m in (payload.get("matches") or []) if isinstance(m, dict)
        ]
        eligible_ids = {f"{m.get('event_id')}|{m.get('rule_id')}" for m in eligible_matches}
        if clean_ids is not None:
            want = set(clean_ids) & eligible_ids
            if not want:
                raise PipelineError("No matched items matched selected_ids")
            filtered = dict(payload)
            filtered["matches"] = [
                m for m in eligible_matches if f"{m.get('event_id')}|{m.get('rule_id')}" in want
            ]
            raw_res = _apply_filtered_json(
                report_dir,
                filtered,
                lambda p: apply_event_bridge_report(config, p, clock=clk),
            )
            attempted = want
        else:
            raw_res = apply_event_bridge_report(config, report_path, clock=clk)
            attempted = eligible_ids
        apply_errs = list(raw_res.get("errors") or [])
        failed_pairs = {
            f"{e.get('event_id')}|{e.get('claim_id')}"
            for e in apply_errs
            if isinstance(e, dict)
        }
        succeeded_ids = {
            f"{m.get('event_id')}|{m.get('rule_id')}"
            for m in eligible_matches
            if f"{m.get('event_id')}|{m.get('rule_id')}" in attempted
            and f"{m.get('event_id')}|{m.get('claim_id')}" not in failed_pairs
        }
        if (int(raw_res.get("inserted") or 0) + int(raw_res.get("reused") or 0)) == 0 and apply_errs:
            succeeded_ids = set()
    elif spec.id == "drift_review":
        eligible_targets = [
            t for t in (payload.get("targets") or [])
            if isinstance(t, dict) and t.get("safe_to_align") is True
        ]
        eligible_ids = {f"{t.get('scope')}:{t.get('target_id')}" for t in eligible_targets}
        if clean_ids is not None:
            want = set(clean_ids) & eligible_ids
            if not want:
                raise PipelineError("No safe_to_align targets matched selected_ids")
            filtered = dict(payload)
            filtered["targets"] = [
                t for t in eligible_targets if f"{t.get('scope')}:{t.get('target_id')}" in want
            ]
            raw_res = _apply_filtered_json(
                report_dir,
                filtered,
                lambda p: align_from_drift_report(config, p, clock=clk),
            )
            attempted = want
        else:
            raw_res = align_from_drift_report(config, report_path, clock=clk)
            attempted = eligible_ids
        apply_errs = []
        succeeded_ids = {
            f"{r.get('scope')}:{r.get('target_id')}"
            for r in (raw_res if isinstance(raw_res, list) else [])
            if isinstance(r, dict)
        }
    elif spec.id == "live_cards_refresh":
        raw_res = apply_live_cards_refresh_report(config, report_path, selected_ids=clean_ids, clock=clk)
        eligible_ids = set(raw_res.get("applied_cards") or [])
        attempted, apply_errs, succeeded_ids = eligible_ids, list(raw_res.get("errors") or []), eligible_ids
    else:
        raise PipelineError(f"Unsupported apply handler for {spec.id!r}")

    sanitized_res = _sanitize_apply_result(raw_res)
    if eligible_ids and not succeeded_ids and (apply_errs or attempted):
        raise PipelineError(f"All items failed to apply for {report_id}: {apply_errs or '0 applied'}")

    cumulative_ids = prior_applied_ids | succeeded_ids
    applied_all = (eligible_ids.issubset(cumulative_ids) if eligible_ids else True) and not apply_errs
    marker = _write_applied_marker(
        report_dir,
        pipeline_id=spec.id,
        report_id=report_id,
        result=sanitized_res,
        selected_ids=clean_ids,
        applied_all=applied_all,
        applied_item_ids=list(cumulative_ids),
        clock=clk,
    )
    return {
        "pipeline_id": spec.id,
        "report_id": report_id,
        "applied_at": marker["applied_at"],
        "applied_all": applied_all,
        "applied_item_ids": marker["applied_item_ids"],
        "result": sanitized_res,
    }
