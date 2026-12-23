"""Serial sync orchestrator, raw-vault archival, and source health diagnostics (L0)."""

from __future__ import annotations

import hashlib
import json
import os
from datetime import date
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, get_logger
from modules.core_store.manifest import atomic_write_text, file_lock
from modules.virtual_clock import ClockProtocol, ResearchClock, assert_live_network_allowed, format_utc_iso

from .adapters import SeriesAdapter, build_default_adapters
from .adapters.eia_v2 import parse_eia_v2_payload
from .http_client import apply_proxy_env_if_missing, scrub_url_secrets
from .models import MacroIngestError, RawObservation, SeriesDefinition, parse_finite_float, validate_series_key
from .registry import compute_derived_observations, load_catalog
from .schema import (
    _open_rw,
    get_latest_fetch_runs,
    init_macro_db,
    insert_observations,
    load_all_observations_for_derivation,
    macro_lock_path,
    query_latest_series_observation,
    record_fetch_run,
    resolve_macro_db_path,
    upsert_catalog,
)


def _archive_raw_payload(
    config: AppConfig,
    canonical_id: str,
    provider_id: str,
    as_of_date: str,
    raw_bytes: bytes,
    raw_ext: str,
    source_ref: str,
    now_iso: str,
) -> dict[str, Any]:
    """Save immutable raw payload + sha256 manifest under 01_raw_vault/_macro/."""
    safe_id = canonical_id.replace(".", "_")
    rel_dir = Path("_macro") / provider_id
    target_dir = config.raw_vault_dir / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    ext = raw_ext.lstrip(".") or "bin"
    filename = f"{safe_id}_{as_of_date}.{ext}"
    target_path = target_dir / filename
    tmp_path = target_dir / f".{filename}.tmp.{os.getpid()}"
    try:
        tmp_path.write_bytes(raw_bytes)
        os.replace(tmp_path, target_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    manifest_path = config.raw_vault_dir / "_macro" / "manifest.json"
    manifest_lock = config.raw_vault_dir / "_macro" / ".manifest.lock"
    entry = {
        "canonical_id": canonical_id,
        "provider": provider_id,
        "source_ref": source_ref,
        "relative_path": (rel_dir / filename).as_posix(),
        "sha256": sha256,
        "bytes": len(raw_bytes),
        "as_of_date": as_of_date,
        "fetched_at": now_iso,
    }
    with file_lock(manifest_lock):
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest = {"schema_version": "1.0.0", "artifacts": {}}
        else:
            manifest = {"schema_version": "1.0.0", "artifacts": {}}
        artifacts = manifest.setdefault("artifacts", {})
        artifacts[f"{canonical_id}:{provider_id}:{as_of_date}"] = entry
        atomic_write_text(
            manifest_path,
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )
    return entry


def _derived_dependency_ids(defn: SeriesDefinition) -> list[str]:
    spec = defn.derived or {}
    if spec.get("kind") == "yoy_pct":
        return [validate_series_key(spec.get("source"))]
    if spec.get("kind") == "ratio":
        return [
            validate_series_key(spec.get("numerator")),
            validate_series_key(spec.get("denominator")),
        ]
    return []


def _expand_selection(
    catalog: dict[str, SeriesDefinition], series_ids: list[str] | None
) -> list[SeriesDefinition]:
    if not series_ids:
        return list(catalog.values())
    selected: dict[str, SeriesDefinition] = {}
    for raw_id in series_ids:
        cid = validate_series_key(raw_id)
        if cid not in catalog:
            raise MacroIngestError(f"Unknown canonical series ID: {cid}")
        defn = catalog[cid]
        for dep_id in _derived_dependency_ids(defn):
            if dep_id in catalog:
                selected[dep_id] = catalog[dep_id]
        selected[cid] = defn
    return list(selected.values())


def _scale_observations(observations: list[RawObservation], scale: float) -> list[RawObservation]:
    if scale == 1.0:
        return observations
    return [
        RawObservation(
            obs_date=o.obs_date,
            value=o.value * scale,
            vintage_date=o.vintage_date,
            vintage_precision=o.vintage_precision,
        )
        for o in observations
    ]


def _sync_single_raw_series(
    config: AppConfig,
    conn,
    defn: SeriesDefinition,
    adapter_map: dict[str, SeriesAdapter],
    *,
    start_date: str,
    as_of_date: str,
    clock: ClockProtocol,
    save_raw: bool,
) -> dict[str, Any]:
    logger = get_logger("macro_ingestor")
    started_at = format_utc_iso(clock.wall_now_utc())
    attempted: list[dict[str, Any]] = []
    used_provider: str | None = None
    fallback_used = False
    last_error: str | None = None

    for idx, pspec in enumerate(defn.providers):
        adapter = adapter_map.get(pspec.provider)
        if adapter is None:
            attempted.append({"provider": pspec.provider, "status": "missing_adapter"})
            continue
        if not adapter.is_available():
            attempted.append({"provider": pspec.provider, "status": "unavailable"})
            continue
        try:
            res = adapter.fetch(
                pspec.ref,
                start_date=start_date,
                as_of_date=as_of_date,
                is_revised=defn.is_revised,
                release_lag_days=defn.release_lag_days,
            )
            scaled = _scale_observations(res.observations, pspec.scale)
            now_iso = format_utc_iso(clock.wall_now_utc())
            if save_raw and res.raw_bytes is not None:
                _archive_raw_payload(
                    config,
                    defn.canonical_id,
                    res.provider_id,
                    as_of_date,
                    res.raw_bytes,
                    res.raw_ext,
                    scrub_url_secrets(res.source_ref),
                    now_iso,
                )
            safe_ref = scrub_url_secrets(res.source_ref)
            rows_inserted = insert_observations(
                conn, defn.canonical_id, res.provider_id, safe_ref, scaled, now_iso
            )
            latest = max(scaled, key=lambda o: (o.obs_date, o.vintage_date))
            used_provider = res.provider_id
            fallback_used = idx > 0
            attempted.append(
                {
                    "provider": pspec.provider,
                    "status": "ok",
                    "fetched_rows": len(scaled),
                    "inserted_rows": rows_inserted,
                }
            )
            finished_at = format_utc_iso(clock.wall_now_utc())
            record_fetch_run(
                conn,
                canonical_id=defn.canonical_id,
                attempted_providers=attempted,
                used_provider=used_provider,
                fallback_used=fallback_used,
                status="success",
                rows_upserted=rows_inserted,
                latest_obs_date=latest.obs_date,
                latest_value=round(latest.value, 8),
                error_message=None,
                started_at=started_at,
                finished_at=finished_at,
            )
            conn.commit()
            return {
                "canonical_id": defn.canonical_id,
                "status": "success",
                "used_provider": used_provider,
                "fallback_used": fallback_used,
                "fetched_rows": len(scaled),
                "rows_inserted": rows_inserted,
                "latest_obs_date": latest.obs_date,
                "latest_value": round(latest.value, 8),
                "unit": defn.unit,
                "attempted": attempted,
            }
        except Exception as exc:
            err_text = scrub_url_secrets(f"{type(exc).__name__}: {exc}")
            last_error = err_text
            logger.warning(
                "[%s] provider %s failed (will try fallback if available): %s",
                defn.canonical_id,
                pspec.provider,
                err_text,
            )
            attempted.append({"provider": pspec.provider, "status": "error", "error": err_text})

    finished_at = format_utc_iso(clock.wall_now_utc())
    err_summary = last_error or "no available provider in chain"
    record_fetch_run(
        conn,
        canonical_id=defn.canonical_id,
        attempted_providers=attempted,
        used_provider=None,
        fallback_used=False,
        status="error",
        rows_upserted=0,
        latest_obs_date=None,
        latest_value=None,
        error_message=err_summary,
        started_at=started_at,
        finished_at=finished_at,
    )
    conn.commit()
    return {
        "canonical_id": defn.canonical_id,
        "status": "error",
        "used_provider": None,
        "fallback_used": False,
        "rows_inserted": 0,
        "error": err_summary,
        "attempted": attempted,
    }


def _sync_single_derived_series(
    conn,
    catalog: dict[str, SeriesDefinition],
    defn: SeriesDefinition,
    *,
    clock: ClockProtocol,
) -> dict[str, Any]:
    started_at = format_utc_iso(clock.wall_now_utc())
    dep_ids = _derived_dependency_ids(defn)
    obs_by_series: dict[str, list[RawObservation]] = {}
    for dep_id in dep_ids:
        dep_defn = catalog.get(dep_id)
        pref = dep_defn.preferred_providers if dep_defn else []
        obs_by_series[dep_id] = load_all_observations_for_derivation(conn, dep_id, pref)
    derived_obs = compute_derived_observations(defn, obs_by_series)
    now_iso = format_utc_iso(clock.wall_now_utc())
    if not derived_obs:
        err = f"insufficient dependency observations for {dep_ids}"
        record_fetch_run(
            conn,
            canonical_id=defn.canonical_id,
            attempted_providers=[{"provider": "derived", "status": "error", "error": err}],
            used_provider=None,
            fallback_used=False,
            status="error",
            rows_upserted=0,
            latest_obs_date=None,
            latest_value=None,
            error_message=err,
            started_at=started_at,
            finished_at=now_iso,
        )
        conn.commit()
        return {
            "canonical_id": defn.canonical_id,
            "status": "error",
            "used_provider": None,
            "fallback_used": False,
            "rows_inserted": 0,
            "error": err,
        }
    src_ref = f"derived:{defn.derived['kind']}:{','.join(dep_ids)}"
    rows_inserted = insert_observations(
        conn, defn.canonical_id, "derived", src_ref, derived_obs, now_iso
    )
    latest = max(derived_obs, key=lambda o: (o.obs_date, o.vintage_date))
    record_fetch_run(
        conn,
        canonical_id=defn.canonical_id,
        attempted_providers=[{"provider": "derived", "status": "ok", "inserted_rows": rows_inserted}],
        used_provider="derived",
        fallback_used=False,
        status="success",
        rows_upserted=rows_inserted,
        latest_obs_date=latest.obs_date,
        latest_value=round(latest.value, 8),
        error_message=None,
        started_at=started_at,
        finished_at=now_iso,
    )
    conn.commit()
    return {
        "canonical_id": defn.canonical_id,
        "status": "success",
        "used_provider": "derived",
        "fallback_used": False,
        "fetched_rows": len(derived_obs),
        "rows_inserted": rows_inserted,
        "latest_obs_date": latest.obs_date,
        "latest_value": round(latest.value, 8),
        "unit": defn.unit,
    }


def sync_series(
    config: AppConfig,
    *,
    series_ids: list[str] | None = None,
    start_date: str = "2016-01-01",
    adapters: dict[str, SeriesAdapter] | None = None,
    catalog_path: Path | None = None,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
    save_raw: bool = True,
) -> dict[str, Any]:
    """Serially sync selected or all catalog series into macro_series.sqlite."""
    clk = clock or ResearchClock.live()
    assert_live_network_allowed(clk, "macro_ingestor.sync")
    resolved = init_macro_db(config, db_path=db_path, clock=clk)
    apply_proxy_env_if_missing(config)
    catalog = load_catalog(catalog_path)
    targets = _expand_selection(catalog, series_ids)
    adapter_map = adapters if adapters is not None else build_default_adapters(config)
    as_of_date = clk.as_of_date()

    raw_targets = [d for d in targets if not d.is_derived]
    derived_targets = [d for d in targets if d.is_derived]
    results: list[dict[str, Any]] = []

    with file_lock(macro_lock_path(config, resolved)):
        conn = _open_rw(resolved)
        try:
            upsert_catalog(conn, list(catalog.values()), format_utc_iso(clk.wall_now_utc()))
            conn.commit()
            for defn in raw_targets:
                results.append(
                    _sync_single_raw_series(
                        config,
                        conn,
                        defn,
                        adapter_map,
                        start_date=start_date,
                        as_of_date=as_of_date,
                        clock=clk,
                        save_raw=save_raw,
                    )
                )
            for defn in derived_targets:
                results.append(_sync_single_derived_series(conn, catalog, defn, clock=clk))
        finally:
            conn.close()

    ok_count = sum(1 for r in results if r["status"] == "success")
    err_count = sum(1 for r in results if r["status"] == "error")
    fallback_count = sum(1 for r in results if r.get("fallback_used"))
    return {
        "db_path": str(resolved),
        "as_of_date": as_of_date,
        "total": len(results),
        "success": ok_count,
        "errors": err_count,
        "fallbacks": fallback_count,
        "results": results,
    }


def diagnose_sources(
    config: AppConfig,
    *,
    adapters: dict[str, SeriesAdapter] | None = None,
    catalog_path: Path | None = None,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Read-only diagnostics report for adapter availability, fallbacks, and freshness."""
    clk = clock or ResearchClock.live()
    as_of_str = clk.as_of_date()
    as_of_d = date.fromisoformat(as_of_str)
    catalog = load_catalog(catalog_path)
    adapter_map = adapters if adapters is not None else build_default_adapters(config)
    runs = get_latest_fetch_runs(config, db_path=db_path)

    adapter_status = [
        {
            "provider_id": pid,
            "requires_api_key": bool(ad.requires_api_key),
            "available": bool(ad.is_available()),
        }
        for pid, ad in sorted(adapter_map.items())
    ]

    series_reports: list[dict[str, Any]] = []
    for defn in catalog.values():
        latest = query_latest_series_observation(
            config,
            defn.canonical_id,
            as_of_date=as_of_str,
            preferred_providers=defn.preferred_providers,
            db_path=db_path,
        )
        run = runs.get(defn.canonical_id)
        age_days: int | None = None
        is_stale = True
        if latest is not None:
            try:
                anchor_date = latest["vintage_date"] or latest["obs_date"]
                age_days = (as_of_d - date.fromisoformat(anchor_date)).days
                is_stale = age_days > defn.freshness_days
            except ValueError:
                age_days = None
        series_reports.append(
            {
                "canonical_id": defn.canonical_id,
                "unit": defn.unit,
                "frequency": defn.frequency,
                "freshness_days": defn.freshness_days,
                "provider_chain": defn.preferred_providers,
                "latest_obs_date": latest["obs_date"] if latest else None,
                "latest_vintage_date": latest["vintage_date"] if latest else None,
                "latest_value": latest["value"] if latest else None,
                "active_provider": latest["source_provider"] if latest else None,
                "vintage_precision": latest["vintage_precision"] if latest else None,
                "age_days": age_days,
                "is_stale": is_stale,
                "last_run_status": run["status"] if run else None,
                "fallback_used": bool(run["fallback_used"]) if run else False,
                "last_error": run.get("error_message") if run else None,
            }
        )

    return {
        "as_of_date": as_of_str,
        "db_path": str(resolve_macro_db_path(config, db_path)),
        "adapters": adapter_status,
        "series": series_reports,
    }


_MAX_IMPORT_BYTES = 10 * 1024 * 1024


def import_raw_payload(
    config: AppConfig,
    *,
    canonical_id: str,
    provider_id: str,
    raw_bytes: bytes,
    catalog_path: Path | None = None,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
    save_raw: bool = True,
) -> dict[str, Any]:
    """Import an externally fetched raw payload (e.g. pushed from Win11) into macro_series.sqlite."""
    if len(raw_bytes) > _MAX_IMPORT_BYTES:
        raise MacroIngestError(f"Import payload exceeded {_MAX_IMPORT_BYTES} bytes safety cap")
    cid = validate_series_key(canonical_id)
    pid = str(provider_id or "").strip().lower()
    clk = clock or ResearchClock.live()
    as_of_date = clk.as_of_date()
    catalog = load_catalog(catalog_path)
    if cid not in catalog:
        raise MacroIngestError(f"Unknown canonical series ID: {cid}")
    defn = catalog[cid]
    if defn.is_derived:
        raise MacroIngestError(f"Cannot import raw payload into derived series: {cid}")

    started_at = format_utc_iso(clk.wall_now_utc())
    scale = 1.0
    if pid == "eia_v2":
        pspec = next((p for p in defn.providers if p.provider == "eia_v2"), None)
        if pspec is None:
            raise MacroIngestError(f"Series {cid!r} has no eia_v2 binding in catalog.json")
        route = str(pspec.ref.get("route") or "").strip().strip("/")
        series_code = str(pspec.ref.get("series") or "").strip()
        scale = pspec.scale
        raw_obs = parse_eia_v2_payload(
            raw_bytes,
            series_code=series_code,
            as_of_date=as_of_date,
            release_lag_days=defn.release_lag_days,
            scrub_fn=scrub_url_secrets,
        )
        scaled = _scale_observations(raw_obs, scale)
        source_ref = f"eia_v2:{route}:{series_code}"
    elif pid == "manual_json":
        try:
            payload = json.loads(raw_bytes.decode("utf-8-sig"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MacroIngestError(f"Invalid manual_json payload: {exc}") from None
        if not isinstance(payload, list):
            raise MacroIngestError("manual_json payload must be a JSON array of objects")
        scaled = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            od = str(row.get("obs_date") or "").strip()[:10]
            val = parse_finite_float(row.get("value"))
            if not od or val is None or od > as_of_date:
                continue
            vd = str(row.get("vintage_date") or od).strip()[:10]
            prec = str(row.get("vintage_precision") or "estimated").strip()
            scaled.append(RawObservation(obs_date=od, value=val, vintage_date=vd, vintage_precision=prec))
        if not scaled:
            raise MacroIngestError("manual_json payload contained zero valid observations")
        source_ref = f"manual_json:{cid}"
    else:
        raise MacroIngestError(f"Unsupported import provider {pid!r} (expected 'eia_v2' or 'manual_json')")

    resolved = init_macro_db(config, db_path=db_path, clock=clk)
    now_iso = format_utc_iso(clk.wall_now_utc())
    with file_lock(macro_lock_path(config, resolved)):
        conn = _open_rw(resolved)
        try:
            upsert_catalog(conn, list(catalog.values()), now_iso)
            if save_raw:
                _archive_raw_payload(
                    config, cid, pid, as_of_date, raw_bytes, "json", source_ref, now_iso
                )
            rows_inserted = insert_observations(conn, cid, pid, source_ref, scaled, now_iso)
            latest = max(scaled, key=lambda o: (o.obs_date, o.vintage_date))
            record_fetch_run(
                conn,
                canonical_id=cid,
                attempted_providers=[
                    {
                        "provider": pid,
                        "status": "ok",
                        "mode": "import_push",
                        "fetched_rows": len(scaled),
                        "inserted_rows": rows_inserted,
                    }
                ],
                used_provider=pid,
                fallback_used=False,
                status="success",
                rows_upserted=rows_inserted,
                latest_obs_date=latest.obs_date,
                latest_value=round(latest.value, 8),
                error_message=None,
                started_at=started_at,
                finished_at=format_utc_iso(clk.wall_now_utc()),
            )
            conn.commit()
        finally:
            conn.close()

    return {
        "canonical_id": cid,
        "provider": pid,
        "source_ref": source_ref,
        "fetched_rows": len(scaled),
        "rows_inserted": rows_inserted,
        "latest_obs_date": latest.obs_date,
        "latest_value": round(latest.value, 8),
        "unit": defn.unit,
        "db_path": str(resolved),
    }
