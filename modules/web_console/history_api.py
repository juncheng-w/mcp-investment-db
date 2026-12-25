"""History & Intel Console API handlers for modules/web_console (ADR-030).

Zero direct SQLite usage — strictly delegates to domain console_service facades in
modules.intel_hub, modules.cycle_lab, and modules.macro_ingestor plus JobManager.
All GET endpoints are pure read-only; all POST endpoints run behind 401 auth + CSRF.
"""

from __future__ import annotations

import re
from typing import Any

from modules.cycle_lab.console_service import get_cycle_lab_overview, get_cycle_lab_slice
from modules.cycle_reasoner.console_service import get_cycle_eval_detail, list_cycle_eval_runs
from modules.intel_hub.console_service import (
    get_blind_eval_detail,
    get_intel_board,
    ingest_manual_article,
    list_available_sources,
    list_blind_eval_runs,
    list_emerging_themes_ro,
    list_intel_databases,
    list_intel_items,
    merge_emerging_alias,
    resolve_whitelisted_intel_db,
    run_historical_backfill_month,
    update_emerging_status,
)
from modules.macro_ingestor.console_service import get_macro_series_points, list_macro_series_summary
from modules.mcp_server.config import McpServerConfig
from modules.mcp_server.jobs import JobManager

from .api import WebUiError, WebUiNotFoundError


_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}")


def _redact_err_msg(exc: Exception) -> str:
    return f"{type(exc).__name__}: {_ABS_PATH_RE.sub('<path>', str(exc))[:180]}"


def _parse_int(raw: Any, default: int, *, min_val: int, max_val: int) -> int:
    if raw is None or str(raw).strip() == "":
        return default
    try:
        v = int(str(raw).strip())
    except ValueError as exc:
        raise WebUiError(f"Expected integer parameter, got {raw!r}") from exc
    return max(min_val, min(max_val, v))


def _parse_bool(raw: Any, default: bool) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    raise WebUiError(f"Expected boolean parameter, got {raw!r}")


def dispatch_history_get(
    path: str,
    qs: dict[str, str],
    config: McpServerConfig,
    jobs: JobManager,
) -> dict[str, Any] | None:
    """Handle GET /api/ui/history/* endpoints; return None if route does not match."""
    try:
        if path == "/api/ui/history/intel/dbs":
            return {
                "databases": list_intel_databases(config.app),
                "available_sources": list_available_sources(),
            }
        if path == "/api/ui/history/intel/board":
            return get_intel_board(
                config.app,
                qs.get("db_id") or "live",
                month=qs.get("month") or None,
                start_month=qs.get("start_month") or None,
                end_month=qs.get("end_month") or None,
            )
        if path == "/api/ui/history/intel/items":
            return list_intel_items(
                config.app,
                qs.get("db_id") or "live",
                tab=qs.get("tab") or "facts",
                status=qs.get("status") or None,
                slug=qs.get("slug") or None,
                source=qs.get("source") or None,
                start_date=qs.get("start_date") or None,
                end_date=qs.get("end_date") or None,
                q=qs.get("q") or None,
                limit=_parse_int(qs.get("limit"), 100, min_val=1, max_val=200),
                offset=_parse_int(qs.get("offset"), 0, min_val=0, max_val=100000),
            )
        if path == "/api/ui/history/intel/emerging":
            return list_emerging_themes_ro(config.app, qs.get("db_id") or "live")
        if path == "/api/ui/history/intel/blind-evals":
            return {"runs": list_blind_eval_runs(config.app)}
        if path == "/api/ui/history/intel/blind-eval":
            run_id = str(qs.get("id") or "").strip()
            if not run_id:
                raise WebUiError("Missing blind_eval run id")
            return get_blind_eval_detail(config.app, run_id)
        if path == "/api/ui/history/cycle-eval/runs":
            return {"runs": list_cycle_eval_runs(config.app)}
        if path == "/api/ui/history/cycle-eval/detail":
            run_id = str(qs.get("id") or "").strip()
            if not run_id:
                raise WebUiError("Missing cycle_eval run id")
            return get_cycle_eval_detail(config.app, run_id)
        if path == "/api/ui/history/cycle-lab/overview":
            return get_cycle_lab_overview(config.app)
        if path == "/api/ui/history/cycle-lab/slice":
            as_of = str(qs.get("as_of") or "").strip()
            if not as_of:
                raise WebUiError("Missing as_of date (YYYY-MM-DD)")
            return get_cycle_lab_slice(
                config.app, as_of=as_of, ticker=qs.get("ticker") or None
            )
        if path == "/api/ui/history/macro/series":
            return list_macro_series_summary(config.app, as_of=qs.get("as_of") or None)
        if path == "/api/ui/history/macro/points":
            cid = str(qs.get("id") or "").strip()
            if not cid:
                raise WebUiError("Missing macro canonical_id")
            return get_macro_series_points(
                config.app,
                cid,
                as_of=qs.get("as_of") or None,
                start_date=qs.get("start_date") or None,
                end_date=qs.get("end_date") or None,
            )
    except FileNotFoundError as exc:
        raise WebUiNotFoundError(str(exc)) from exc
    except ValueError as exc:
        raise WebUiError(str(exc)) from exc
    except Exception as exc:
        raise WebUiError(_redact_err_msg(exc)) from exc
    return None


def dispatch_history_post(
    path: str,
    body: dict[str, Any],
    config: McpServerConfig,
    jobs: JobManager,
) -> dict[str, Any] | None:
    """Handle POST /api/ui/history/* endpoints; return None if route does not match."""
    try:
        if path == "/api/ui/history/intel/emerging/alias":
            db_id = str(body.get("db_id") or "live").strip()
            canon = str(body.get("canonical_tag") or "").strip()
            alias = str(body.get("alias_tag") or "").strip()
            label = str(body.get("display_label") or "").strip() or None
            res = merge_emerging_alias(
                config.app, db_id, canonical_tag=canon, alias_tag=alias, display_label=label
            )
            return {"ok": True, "result": res}

        if path == "/api/ui/history/intel/emerging/status":
            db_id = str(body.get("db_id") or "live").strip()
            canon = str(body.get("canonical_tag") or "").strip()
            status = str(body.get("status") or "").strip()
            promoted = str(body.get("promoted_track_slug") or "").strip() or None
            res = update_emerging_status(
                config.app, db_id, canonical_tag=canon, status=status, promoted_track_slug=promoted
            )
            return {"ok": True, "result": res}

        if path == "/api/ui/history/intel/manual":
            db_id = str(body.get("db_id") or "live").strip()
            res = ingest_manual_article(
                config.app,
                db_id,
                title=str(body.get("title") or ""),
                body_text=str(body.get("body_text") or ""),
                published_at=str(body.get("published_at") or ""),
                url=str(body.get("url") or ""),
                source_grade=str(body.get("source_grade") or "B"),
                source_label=str(body.get("source_label") or "manual_drop"),
            )
            return {"ok": True, "result": res}

        if path == "/api/ui/history/intel/backfill":
            raw_db_id = str(body.get("db_id") or "live").strip()
            norm_id, _, is_lab = resolve_whitelisted_intel_db(config.app, raw_db_id)
            year_month = str(body.get("year_month") or "").strip()
            if not year_month:
                raise WebUiError("Missing year_month (YYYY-MM)")
            raw_sources = body.get("sources")
            sources: list[str] | None = None
            if raw_sources is not None:
                if not isinstance(raw_sources, list):
                    raise WebUiError("sources must be an array of provider IDs")
                allowed = set(list_available_sources())
                sources = [str(s).strip() for s in raw_sources if str(s).strip()]
                bad = [s for s in sources if s not in allowed]
                if bad:
                    raise WebUiError(f"Unknown source(s): {', '.join(bad)}")
                if not sources:
                    raise WebUiError("Select at least one intel source")
            with_ai = _parse_bool(body.get("with_ai"), True)
            recompute_rolling = _parse_bool(body.get("recompute_rolling"), True)
            max_per_source = _parse_int(body.get("max_per_source"), 15, min_val=1, max_val=50)

            def _worker(progress_cb: Any) -> dict[str, Any]:
                return run_historical_backfill_month(
                    config.app,
                    norm_id,
                    year_month=year_month,
                    sources=sources,
                    with_ai=with_ai,
                    max_per_source=max_per_source,
                    recompute_rolling=recompute_rolling,
                    progress_cb=progress_cb,
                )

            job = jobs.submit(
                "history:backfill",
                {
                    "db_id": norm_id,
                    "is_lab": is_lab,
                    "year_month": year_month,
                    "sources": sources or "ALL",
                    "with_ai": with_ai,
                    "max_per_source": max_per_source,
                    "recompute_rolling": recompute_rolling,
                    "source": "web_ui",
                },
                _worker,
                deduplicate_active=True,
            )
            return {"ok": True, "job": job}
    except FileNotFoundError as exc:
        raise WebUiNotFoundError(str(exc)) from exc
    except ValueError as exc:
        raise WebUiError(str(exc)) from exc
    except Exception as exc:
        raise WebUiError(_redact_err_msg(exc)) from exc
    return None
