"""Controlled write ops, monthly backfill, and blind-eval viewers for intel_hub console.

Split out of console_service.py to keep both files well under the 800-line ceiling.
Strictly L1-isolated (never imports logic_vcs, web_console, or mcp_server).
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from collections.abc import Callable
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig

from .adapters import build_default_adapters, build_manual_item
from .extractor import extract_window
from .models import EMERGING_REGISTRY_STATUSES, SOURCE_GRADES
from .rolling import compute_rolling_series
from .schema import init_intel_db, load_raw_items_for_window, upsert_raw_items
from .schema_v32 import add_emerging_alias, set_emerging_status

ProgressCallback = Callable[[str, str], None]

_BLIND_RUN_RE = re.compile(r"^blind_eval_[0-9_]+$")
_YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}")
_PATH_KEYS: frozenset[str] = frozenset(
    {"db_path", "source_db", "run_dir", "output_dir", "report_path", "lab_root", "mapping_path"}
)


def _redact_error(exc: Exception) -> str:
    return f"{type(exc).__name__}: {_ABS_PATH_RE.sub('<path>', str(exc))[:180]}"


def _sanitize_payload(obj: Any) -> Any:
    """Recursively strip path keys and redact embedded server absolute paths."""
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            key = str(k)
            if key in _PATH_KEYS:
                if isinstance(v, str) and v:
                    out[f"{key}_name"] = Path(v).name
                continue
            out[key] = _sanitize_payload(v)
        return out
    if isinstance(obj, list):
        return [_sanitize_payload(x) for x in obj]
    if isinstance(obj, str):
        if obj.startswith("/") and len(Path(obj).parts) >= 3:
            return Path(obj).name
        return _ABS_PATH_RE.sub("<path>", obj)
    return obj


def list_blind_eval_runs(config: AppConfig) -> list[dict[str, Any]]:
    """List validated blind_eval_* directories under config.runs_dir (zero absolute paths)."""
    runs_dir = config.runs_dir.resolve()
    if not runs_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for entry in sorted(runs_dir.iterdir(), reverse=True):
        if entry.is_symlink() or not entry.is_dir() or not _BLIND_RUN_RE.fullmatch(entry.name):
            continue
        comp_path = entry / "comparison.json"
        if not comp_path.is_file() or comp_path.is_symlink():
            continue
        try:
            raw = json.loads(comp_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(raw, dict):
            continue
        out.append({
            "run_id": entry.name,
            "window": raw.get("window"),
            "source_db_name": Path(str(raw.get("source_db") or "")).name if raw.get("source_db") else None,
            "items_anonymized": raw.get("items_anonymized"),
            "entities_masked": raw.get("entities_masked"),
            "residual_proper_noun_rate": raw.get("residual_proper_noun_rate"),
            "shared_extracted_items": raw.get("shared_extracted_items"),
            "spearman_net_index": raw.get("spearman_net_index"),
            "top3_overlap": raw.get("top3_overlap"),
            "top5_overlap": raw.get("top5_overlap"),
            "direction_agreement": raw.get("direction_agreement"),
            "impact_scope_agreement": raw.get("impact_scope_agreement"),
            "wind_slug_agreement": raw.get("wind_slug_agreement"),
            "has_markdown": (entry / "comparison.md").is_file() and not (entry / "comparison.md").is_symlink(),
        })
    return out


def get_blind_eval_detail(config: AppConfig, run_id: str) -> dict[str, Any]:
    """Return sanitized comparison.json + comparison.md for a validated blind_eval_* run_id."""
    rid = str(run_id or "").strip()
    if not _BLIND_RUN_RE.fullmatch(rid):
        raise ValueError("Invalid blind_eval run_id")
    runs_dir = config.runs_dir.resolve()
    entry = runs_dir / rid
    if entry.is_symlink() or not entry.is_dir() or entry.resolve().parent != runs_dir:
        raise FileNotFoundError(f"blind_eval run not found: {rid}")
    comp_path = entry / "comparison.json"
    if not comp_path.is_file() or comp_path.is_symlink():
        raise FileNotFoundError(f"comparison.json missing for {rid}")
    raw = json.loads(comp_path.read_text(encoding="utf-8"))
    md_path = entry / "comparison.md"
    md_text = ""
    if md_path.is_file() and not md_path.is_symlink():
        md_text = _ABS_PATH_RE.sub("<path>", md_path.read_text(encoding="utf-8"))
    return {
        "run_id": rid,
        "comparison": _sanitize_payload(raw),
        "markdown": md_text,
    }


def _month_bounds(year_month: str) -> tuple[str, str, str]:
    ym = str(year_month or "").strip()
    if not _YM_RE.fullmatch(ym):
        raise ValueError(f"year_month must be YYYY-MM, got {year_month!r}")
    today = datetime.now(timezone.utc).date()
    cur_ym = today.strftime("%Y-%m")
    if ym > cur_ym:
        raise ValueError(f"year_month {ym!r} cannot be in the future (current UTC month is {cur_ym})")
    y, m = int(ym[:4]), int(ym[5:7])
    end_d = date(y, m, calendar.monthrange(y, m)[1])
    if end_d > today:
        end_d = today
    return ym, f"{ym}-01", end_d.isoformat()


def _find_fact_month_bounds(db_path: Path, fallback_ym: str) -> tuple[str, str]:
    if not db_path.is_file() or db_path.is_symlink():
        return fallback_ym, fallback_ym
    conn = sqlite3.connect(f"file:{quote(str(db_path.resolve()))}?mode=ro", uri=True, timeout=10.0)
    try:
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='atomic_facts'"
        ).fetchone()
        if not exists:
            return fallback_ym, fallback_ym
        row = conn.execute(
            "SELECT MIN(substr(published_at,1,7)), MAX(substr(published_at,1,7)) FROM atomic_facts"
        ).fetchone()
    finally:
        conn.close()
    lo, hi = fallback_ym, fallback_ym
    if row and row[0] and _YM_RE.fullmatch(str(row[0])):
        lo = min(str(row[0]), fallback_ym)
    if row and row[1] and _YM_RE.fullmatch(str(row[1])):
        hi = max(str(row[1]), fallback_ym)
    return lo, hi


def merge_emerging_alias_op(
    norm_id: str,
    db_path: Path,
    *,
    canonical_tag: str,
    alias_tag: str,
    display_label: str | None = None,
) -> dict[str, Any]:
    res = add_emerging_alias(db_path, canonical_tag, alias_tag, init_intel_db, display_label=display_label)
    return {"db_id": norm_id, **res}


def update_emerging_status_op(
    norm_id: str,
    db_path: Path,
    *,
    canonical_tag: str,
    status: str,
    promoted_track_slug: str | None = None,
) -> dict[str, Any]:
    if str(status).strip().lower() not in EMERGING_REGISTRY_STATUSES:
        raise ValueError(f"Invalid emerging status: {status!r}")
    res = set_emerging_status(
        db_path, canonical_tag, status, init_intel_db, promoted_track_slug=promoted_track_slug
    )
    return {"db_id": norm_id, **res}


def ingest_manual_article_op(
    norm_id: str,
    db_path: Path,
    *,
    title: str,
    body_text: str,
    published_at: str,
    url: str = "",
    source_grade: str = "B",
    source_label: str = "manual_drop",
) -> dict[str, Any]:
    clean_grade = str(source_grade or "B").strip().upper()
    if clean_grade not in SOURCE_GRADES:
        raise ValueError(f"Invalid source_grade: {source_grade!r}")
    clean_url = str(url or "").strip()
    if clean_url and not clean_url.lower().startswith(("http://", "https://")):
        raise ValueError("URL must start with http:// or https://")
    pub_day = str(published_at or "").strip()[:10]
    today_iso = datetime.now(timezone.utc).date().isoformat()
    if pub_day and date.fromisoformat(pub_day) > date.fromisoformat(today_iso):
        raise ValueError(f"published_at {pub_day!r} cannot be in the future (today UTC is {today_iso})")
    clean_label = re.sub(r"[^a-z0-9_]+", "_", str(source_label or "manual_drop").strip().lower()) or "manual_drop"
    item = build_manual_item(
        title=title,
        body_text=body_text,
        published_at=published_at,
        url=clean_url,
        source_grade=clean_grade,
        source_label=clean_label[:40],
    )
    up = upsert_raw_items(db_path, [item])
    return {"db_id": norm_id, "item_id": item.item_id, **up}


def run_historical_backfill_op(
    config: AppConfig,
    norm_id: str,
    db_path: Path,
    is_lab: bool,
    *,
    year_month: str,
    sources: list[str] | None = None,
    with_ai: bool = True,
    max_per_source: int = 15,
    recompute_rolling: bool = True,
    progress_cb: ProgressCallback | None = None,
    adapters_override: dict[str, Any] | None = None,
    llm_client: Any = None,
) -> dict[str, Any]:
    """Single-concurrency monthly backfill strictly writing into the target whitelisted intel DB."""
    ym, start_date, end_date = _month_bounds(year_month)
    cap = max(1, min(50, int(max_per_source)))

    all_adapters = (
        dict(adapters_override)
        if adapters_override is not None
        else build_default_adapters(sec_user_agent=config.sec_user_agent)
    )
    if sources:
        wanted = [str(s).strip() for s in sources if str(s).strip()]
        invalid = [s for s in wanted if s not in all_adapters]
        if invalid:
            raise ValueError(f"Unknown intel source(s): {', '.join(invalid)}")
        adapters = {k: all_adapters[k] for k in wanted}
    else:
        adapters = all_adapters

    if progress_cb:
        progress_cb("backfill", f"[1/3] 抓取 {norm_id} ({ym})，共 {len(adapters)} 个数据源")
    per_source: dict[str, dict[str, Any]] = {}
    errors: list[str] = []
    inserted_total = 0
    for name, adapter in adapters.items():
        try:
            items = adapter.fetch_window(start_date, end_date, max_items=cap)
            up = upsert_raw_items(db_path, items)
            inserted_total += int(up.get("inserted") or 0)
            per_source[name] = {"status": "ok", "fetched": len(items), **up}
        except Exception as exc:
            err = _redact_error(exc)
            errors.append(f"[{name}] {err}")
            per_source[name] = {"status": "error", "error": err}

    extract_stats: dict[str, Any] = {"skipped": not with_ai, "extracted": 0}
    if with_ai and db_path.is_file():
        pending = load_raw_items_for_window(db_path, start_date, end_date, statuses=("pending",))
        if pending:
            if progress_cb:
                progress_cb("backfill", f"[2/3] 抽取 {len(pending)} 条待处理原文（public LLM）")
            try:
                rep = extract_window(
                    config, db_path, start_date, end_date,
                    batch_size=8, dry_run=False, llm_client=llm_client,
                )
                extract_stats = dict(rep.get("stats") or {})
            except Exception as exc:
                err = _redact_error(exc)
                errors.append(f"[extract] {err}")
                extract_stats = {"error": err, "extracted": 0}
        else:
            extract_stats = {"skipped": False, "pending_loaded": 0, "extracted": 0}

    rolling_saved = 0
    rolling_window = None
    if recompute_rolling and db_path.is_file():
        earliest_ym, latest_ym = _find_fact_month_bounds(db_path, ym)
        today = datetime.now(timezone.utc).date()
        end_ym = min(latest_ym, today.strftime("%Y-%m"))
        if progress_cb:
            progress_cb("backfill", f"[3/3] 重算滚动风向 {earliest_ym}..{end_ym}")
        macro_db_path = config.metrics_db_dir / "macro_series.sqlite"
        rolling = compute_rolling_series(
            db_path, earliest_ym, end_ym, save=True,
            macro_db_path=macro_db_path if macro_db_path.is_file() else None,
            as_of_date=today.isoformat(),
        )
        rolling_saved = int(rolling.get("saved_rows") or 0)
        rolling_window = f"{earliest_ym}..{end_ym}"

    ok_sources = sum(1 for v in per_source.values() if v.get("status") == "ok")
    status = "error" if (ok_sources == 0 and adapters) else ("partial" if errors else "ok")
    return {
        "db_id": norm_id,
        "is_lab": is_lab,
        "year_month": ym,
        "window": f"{start_date}..{end_date}",
        "status": status,
        "sources_ok": ok_sources,
        "sources_total": len(adapters),
        "raw_inserted": inserted_total,
        "per_source": per_source,
        "extract_stats": extract_stats,
        "rolling_window": rolling_window,
        "rolling_saved_rows": rolling_saved,
        "errors": errors[:15],
    }
