"""L0 read-only console query facade for bitemporal macro_series.sqlite PoT views.

Strict guarantees:
  - L0-isolated (zero LLM, zero logic_vcs/web_console/mcp_server imports, zero 04_owner_notes/).
  - Pure ?mode=ro SQLite reads enforcing vintage_date <= as_of_date.
  - Never returns server absolute filesystem paths.
"""

from __future__ import annotations

import math
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig

from .registry import load_catalog
from .schema import (
    _open_ro,
    get_latest_fetch_runs,
    query_latest_series_observation,
    resolve_macro_db_path,
)


def _resolve_as_of(as_of: str | None) -> str:
    if as_of and as_of.strip():
        day = as_of.strip()[:10]
        date.fromisoformat(day)
        return day
    return datetime.now(timezone.utc).date().isoformat()


def _downsample(points: list[dict[str, Any]], max_points: int = 240) -> list[dict[str, Any]]:
    if len(points) <= max_points:
        return points
    step = (len(points) - 1) / float(max_points - 1)
    idxs = sorted({round(i * step) for i in range(max_points)})
    return [points[i] for i in idxs]


def list_macro_series_summary(
    config: AppConfig,
    *,
    as_of: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return catalog metadata + PoT latest observation + revision counts for every macro series."""
    cutoff = _resolve_as_of(as_of)
    cutoff_d = date.fromisoformat(cutoff)
    catalog = load_catalog()
    resolved = resolve_macro_db_path(config, db_path)
    exists = resolved.is_file() and not resolved.is_symlink()
    latest_runs = get_latest_fetch_runs(config, db_path=db_path) if exists else {}

    row_stats: dict[str, dict[str, Any]] = {}
    conn = _open_ro(resolved) if exists else None
    if conn is not None:
        try:
            for r in conn.execute(
                """
                SELECT canonical_id,
                       COUNT(*) AS total_rows,
                       COUNT(DISTINCT obs_date) AS distinct_obs,
                       MIN(obs_date) AS min_obs_date,
                       MAX(obs_date) AS max_obs_date
                FROM series_observations
                WHERE vintage_date <= ?
                GROUP BY canonical_id
                """,
                (cutoff,),
            ).fetchall():
                total_r = int(r["total_rows"] or 0)
                distinct_o = int(r["distinct_obs"] or 0)
                row_stats[str(r["canonical_id"])] = {
                    "total_rows": total_r,
                    "distinct_obs": distinct_o,
                    "revision_rows": max(0, total_r - distinct_o),
                    "min_obs_date": str(r["min_obs_date"]) if r["min_obs_date"] else None,
                    "max_obs_date": str(r["max_obs_date"]) if r["max_obs_date"] else None,
                }
        finally:
            conn.close()

    series_out: list[dict[str, Any]] = []
    for cid, defn in catalog.items():
        latest = query_latest_series_observation(config, cid, as_of_date=cutoff, db_path=db_path) if exists else None
        st = row_stats.get(cid, {})
        run = latest_runs.get(cid) or {}
        obs_date = latest.get("obs_date") if latest else None
        age_days: int | None = None
        stale = False
        if obs_date:
            try:
                age_days = (cutoff_d - date.fromisoformat(str(obs_date)[:10])).days
                stale = age_days > int(defn.freshness_days)
            except ValueError:
                pass
        series_out.append({
            "canonical_id": cid,
            "title": defn.title,
            "category": defn.category,
            "unit": defn.unit,
            "frequency": defn.frequency,
            "freshness_days": defn.freshness_days,
            "is_derived": defn.is_derived,
            "is_revised": defn.is_revised,
            **defn.ontology_dict(),
            "latest_value": latest.get("value") if latest else None,
            "latest_obs_date": obs_date,
            "latest_vintage_date": latest.get("vintage_date") if latest else None,
            "source_provider": latest.get("source_provider") if latest else None,
            "age_days": age_days,
            "stale": stale,
            "total_rows": st.get("total_rows", 0),
            "distinct_obs": st.get("distinct_obs", 0),
            "revision_rows": st.get("revision_rows", 0),
            "min_obs_date": st.get("min_obs_date"),
            "last_fetch_status": run.get("status"),
            "last_fetch_at": run.get("finished_at"),
        })

    return {"exists": exists, "as_of": cutoff, "series": series_out}


def get_macro_series_points(
    config: AppConfig,
    canonical_id: str,
    *,
    as_of: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    max_history: int = 3000,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Return strict bitemporal PoT history (vintage_date <= as_of) for one macro series."""
    cid = str(canonical_id or "").strip()
    catalog = load_catalog()
    defn = catalog.get(cid)
    if defn is None:
        raise ValueError(f"Unknown macro canonical_id: {cid!r}")

    cutoff = _resolve_as_of(as_of)
    s_day = start_date.strip()[:10] if (start_date and start_date.strip()) else None
    e_day = end_date.strip()[:10] if (end_date and end_date.strip()) else None
    if s_day:
        date.fromisoformat(s_day)
    if e_day:
        date.fromisoformat(e_day)

    resolved = resolve_macro_db_path(config, db_path)
    if not resolved.is_file() or resolved.is_symlink():
        return {"exists": False, "as_of": cutoff, "canonical_id": cid, "chart_points": [], "recent_rows": [], "stats": {}}

    filtered: list[dict[str, Any]] = []
    revision_rows = 0
    conn = _open_ro(resolved)
    if conn is not None:
        try:
            clauses = ["canonical_id = ?", "vintage_date <= ?"]
            params: list[Any] = [cid, cutoff]
            if s_day:
                clauses.append("obs_date >= ?")
                params.append(s_day)
            if e_day:
                clauses.append("obs_date <= ?")
                params.append(e_day)
            where_sql = " AND ".join(clauses)
            pref = ["derived"] if defn.is_derived else [p.provider for p in defn.providers]
            pref_rank = {p: i for i, p in enumerate(pref)}
            prec_rank = {"exact": 0, "derived": 1, "estimated": 2}
            rows = conn.execute(
                f"""
                SELECT canonical_id, obs_date, vintage_date, source_provider,
                       value, vintage_precision, source_ref, ingested_at
                FROM series_observations
                WHERE {where_sql}
                ORDER BY obs_date ASC, vintage_date DESC
                """,
                params,
            ).fetchall()
            by_obs: dict[str, list[Any]] = {}
            for r in rows:
                by_obs.setdefault(str(r["obs_date"]), []).append(r)
            revision_rows = max(0, len(rows) - len(by_obs))
            eff_limit = max(10, min(10000, int(max_history)))
            selected_dates = sorted(by_obs.keys())[-eff_limit:]
            for od in selected_dates:
                chosen = min(
                    by_obs[od],
                    key=lambda r: (
                        pref_rank.get(str(r["source_provider"]), len(pref) + 100),
                        -int(str(r["vintage_date"]).replace("-", "")),
                        prec_rank.get(str(r["vintage_precision"]), 9),
                    ),
                )
                filtered.append({
                    "canonical_id": str(chosen["canonical_id"]),
                    "obs_date": od,
                    "vintage_date": str(chosen["vintage_date"]),
                    "value": float(chosen["value"]),
                    "unit": defn.unit,
                    "source_provider": str(chosen["source_provider"]),
                    "source_ref": str(chosen["source_ref"]),
                    "vintage_precision": str(chosen["vintage_precision"]),
                    "ingested_at": str(chosen["ingested_at"]),
                })
        finally:
            conn.close()

    vals = [float(p["value"]) for p in filtered if p.get("value") is not None and math.isfinite(float(p["value"]))]
    stats: dict[str, Any] = {
        "count": len(filtered),
        "min": round(min(vals), 4) if vals else None,
        "max": round(max(vals), 4) if vals else None,
        "latest": round(vals[-1], 4) if vals else None,
        "first_obs_date": filtered[0]["obs_date"] if filtered else None,
        "last_obs_date": filtered[-1]["obs_date"] if filtered else None,
        "revision_rows": revision_rows,
    }

    chart_pts = [
        {"obs_date": p["obs_date"], "value": round(float(p["value"]), 6), "vintage_date": p["vintage_date"]}
        for p in _downsample(filtered, 240)
    ]
    recent_rows = list(reversed(filtered[-120:]))
    return {
        "exists": True,
        "as_of": cutoff,
        "series": {
            "canonical_id": cid,
            "title": defn.title,
            "category": defn.category,
            "unit": defn.unit,
            "frequency": defn.frequency,
            "freshness_days": defn.freshness_days,
            "is_derived": defn.is_derived,
            "is_revised": defn.is_revised,
            **defn.ontology_dict(),
        },
        "stats": stats,
        "chart_points": chart_pts,
        "recent_rows": recent_rows,
    }
