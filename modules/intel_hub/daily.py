"""Live daily intelligence pipeline orchestration for modules/intel_hub (V3.2, L1-clean).

Strictly L1-isolated: accepts plain `as_of_date: str | None` (never imports `logic_vcs` or
`web_console`, never touches `04_owner_notes/`). All LLM calls run with `privacy_scope='public'`.
Writes exclusively to `data/03_curated_kb/intel_hub.sqlite` and `runs/intel_daily_<ts>/`.
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text

from .adapters import build_default_adapters
from .extractor import extract_window
from .rater import rate_window, render_rating_board_markdown
from .rolling import compute_rolling_series
from .schema import load_raw_items_for_window, resolve_intel_db_path, upsert_raw_items

ProgressCallback = Callable[[str, str], None]
_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}")


def _emit(cb: ProgressCallback | None, stage: str, msg: str) -> None:
    if cb is not None:
        cb(stage, msg)


def _redact_error(exc: Exception) -> str:
    msg = _ABS_PATH_RE.sub("<path>", str(exc))
    return f"{type(exc).__name__}: {msg[:180]}"


def _earliest_fact_month(db_path: Path, fallback_ym: str) -> str:
    if not db_path.is_file():
        return fallback_ym
    conn = sqlite3.connect(f"{db_path.resolve().as_uri()}?mode=ro", uri=True, timeout=5.0)
    try:
        row = conn.execute("SELECT MIN(substr(published_at, 1, 7)) FROM atomic_facts").fetchone()
    except sqlite3.Error:
        return fallback_ym
    finally:
        conn.close()
    if row and row[0] and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", str(row[0])):
        return min(str(row[0]), fallback_ym)
    return fallback_ym


def _unique_run_dir(runs_dir: Path, prefix: str) -> Path:
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    cand = runs_dir / f"{prefix}{stamp}"
    if not cand.exists():
        cand.mkdir(parents=True, exist_ok=False)
        return cand
    for idx in range(1, 100):
        alt = runs_dir / f"{prefix}{stamp}_{idx}"
        if not alt.exists():
            alt.mkdir(parents=True, exist_ok=False)
            return alt
    raise RuntimeError(f"Unable to allocate run dir for {prefix}")


def run_intel_daily(
    config: AppConfig,
    *,
    as_of_date: str | None = None,
    lookback_days: int = 7,
    with_ai: bool = True,
    include_sec_form_d: bool = True,
    include_openalex: bool = True,
    max_per_source: int = 25,
    progress_cb: ProgressCallback | None = None,
    report_dir: Path | None = None,
    adapters_override: dict[str, Any] | None = None,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Run incremental live public intel fetch -> extract -> 30d rate -> causal rolling update."""
    as_of_day = date.fromisoformat(as_of_date[:10]) if as_of_date else datetime.now(timezone.utc).date()
    fetch_start = (as_of_day - timedelta(days=max(0, int(lookback_days) - 1))).isoformat()
    rate_start = (as_of_day - timedelta(days=29)).isoformat()
    end_iso = as_of_day.isoformat()
    as_of_ym = as_of_day.strftime("%Y-%m")

    db_path = resolve_intel_db_path(config, mode="live")
    macro_db_path = config.metrics_db_dir / "macro_series.sqlite"
    run_dir = (report_dir or _unique_run_dir(config.runs_dir, "intel_daily_")).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)

    adapters = (
        dict(adapters_override)
        if adapters_override is not None
        else build_default_adapters(sec_user_agent=config.sec_user_agent)
    )
    if not include_sec_form_d:
        adapters.pop("sec_form_d", None)
    if not include_openalex:
        adapters.pop("openalex", None)

    _emit(progress_cb, "intel_daily", f"Fetching {len(adapters)} public intel sources ({fetch_start}..{end_iso})")
    per_source: dict[str, dict[str, Any]] = {}
    fetch_errors: list[str] = []
    inserted_total = 0
    for name, adapter in adapters.items():
        cap = min(max_per_source, 20) if name in {"semiengineering_wp", "servethehome_wp", "federal_register", "sec_form_d", "openalex"} else max_per_source
        try:
            items = adapter.fetch_window(fetch_start, end_iso, max_items=cap)
            up = upsert_raw_items(db_path, items)
            inserted_total += int(up["inserted"])
            per_source[name] = {"status": "ok", "fetched": len(items), **up}
        except Exception as exc:
            err_txt = _redact_error(exc)
            fetch_errors.append(f"[{name}] {err_txt}")
            per_source[name] = {"status": "error", "error": err_txt}

    ok_sources = sum(1 for v in per_source.values() if v.get("status") == "ok")
    extract_stats: dict[str, Any] = {"skipped": not with_ai, "extracted": 0}
    llm_usage: dict[str, Any] = {}
    if with_ai and db_path.is_file():
        pending_items = load_raw_items_for_window(db_path, fetch_start, end_iso, statuses=("pending",))
        if not pending_items:
            extract_stats = {"skipped": False, "pending_loaded": 0, "extracted": 0}
        else:
            _emit(progress_cb, "intel_daily", f"Extracting {len(pending_items)} pending items (public LLM tier)")
            try:
                ext_rep = extract_window(
                    config, db_path, fetch_start, end_iso, batch_size=8, dry_run=False,
                    llm_client=llm_client, report_dir=run_dir / "extract",
                )
                extract_stats = dict(ext_rep.get("stats") or {})
                llm_usage = dict(ext_rep.get("llm_usage") or {})
            except Exception as exc:
                err_txt = _redact_error(exc)
                fetch_errors.append(f"[extract] {err_txt}")
                extract_stats = {"error": err_txt, "extracted": 0}

    _emit(progress_cb, "intel_daily", f"Rating trailing 30d ({rate_start}..{end_iso}) & rolling state")
    rated = rate_window(db_path, rate_start, end_iso, save=True, macro_db_path=macro_db_path)
    # Start rolling series from the earliest fact month in the live DB so >3-month streaks are NEVER reset.
    rolling_start_ym = _earliest_fact_month(db_path, as_of_ym)
    rolling = compute_rolling_series(
        db_path, rolling_start_ym, as_of_ym, save=True, macro_db_path=macro_db_path, as_of_date=end_iso
    )

    status = "error" if (ok_sources == 0 and adapters) else ("partial" if fetch_errors else "ok")
    report_payload: dict[str, Any] = {
        "schema_version": "1.0.0",
        "pipeline_id": "intel_daily",
        "created_at": utc_now_iso(),
        "as_of": end_iso,
        "status": status,
        "window": f"{fetch_start}..{end_iso}",
        "rating_window": f"{rate_start}..{end_iso}",
        "rolling_window": f"{rolling_start_ym}..{as_of_ym}",
        "sources_ok": ok_sources,
        "sources_total": len(adapters),
        "raw_inserted": inserted_total,
        "per_source": per_source,
        "extract_stats": extract_stats,
        "llm_usage": llm_usage,
        "facts_considered": rated["facts_considered"],
        "macro_facts_injected": rated["macro_facts_injected"],
        "macro_stale_series": rated.get("macro_stale_series") or [],
        "emerging_count": rated.get("emerging_count", 0),
        "errors": fetch_errors,
        "top_tracks": [
            {k: c[k] for k in ("wind_slug", "wind_label", "rating_tier", "net_index", "tailwind_score", "headwind_alert", "source_diversity", "flags")}
            for c in rated["track_cards"][:10]
        ],
        "exogenous_cards": [
            {k: c[k] for k in ("wind_slug", "wind_label", "rating_tier", "net_index", "tailwind_score", "headwind_alert", "source_diversity", "flags")}
            for c in rated["exogenous_cards"][:6]
        ],
        "rolling_saved_rows": rolling["saved_rows"],
        "is_partial_month": int(as_of_day.day < calendar.monthrange(as_of_day.year, as_of_day.month)[1]),
    }
    atomic_write_text(run_dir / "report.json", json.dumps(report_payload, ensure_ascii=False, indent=2) + "\n")
    atomic_write_text(run_dir / "summary.md", render_rating_board_markdown(rated))
    return {
        "pipeline_id": "intel_daily",
        "status": status,
        "report_id": run_dir.name,
        "metrics": {
            "sources_ok": ok_sources,
            "sources_total": len(adapters),
            "raw_inserted": inserted_total,
            "facts_extracted": int(extract_stats.get("extracted") or 0),
            "facts_considered": int(rated["facts_considered"]),
            "emerging_count": int(rated.get("emerging_count") or 0),
            "errors": len(fetch_errors),
        },
        "errors": fetch_errors[:15],
        "usage": llm_usage,
    }
