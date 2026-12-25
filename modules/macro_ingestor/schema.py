"""SQLite bitemporal store for macro/energy/credit/index series (L0, append-only)."""

from __future__ import annotations

import json
import sqlite3
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig
from modules.core_store.manifest import file_lock
from modules.virtual_clock.clock import ClockProtocol, ResearchClock, format_utc_iso

from .models import RawObservation, SeriesDefinition

MACRO_DB_FILENAME = "macro_series.sqlite"

MACRO_SCHEMA_DDL = """
CREATE TABLE IF NOT EXISTS series_catalog (
    canonical_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT NOT NULL,
    unit TEXT NOT NULL,
    frequency TEXT NOT NULL,
    freshness_days INTEGER NOT NULL,
    is_derived INTEGER NOT NULL DEFAULT 0 CHECK (is_derived IN (0, 1)),
    definition_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS series_observations (
    canonical_id TEXT NOT NULL,
    obs_date TEXT NOT NULL,
    vintage_date TEXT NOT NULL,
    source_provider TEXT NOT NULL,
    value REAL NOT NULL,
    vintage_precision TEXT NOT NULL CHECK (vintage_precision IN ('exact', 'estimated', 'derived')),
    source_ref TEXT NOT NULL,
    ingested_at TEXT NOT NULL,
    PRIMARY KEY (canonical_id, obs_date, vintage_date, source_provider)
);

CREATE INDEX IF NOT EXISTS idx_series_obs_pot
    ON series_observations (canonical_id, vintage_date, obs_date);

CREATE TABLE IF NOT EXISTS source_fetch_runs (
    run_id TEXT PRIMARY KEY,
    canonical_id TEXT NOT NULL,
    attempted_providers_json TEXT NOT NULL,
    used_provider TEXT,
    fallback_used INTEGER NOT NULL DEFAULT 0 CHECK (fallback_used IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('success', 'error', 'skipped')),
    rows_upserted INTEGER NOT NULL DEFAULT 0,
    latest_obs_date TEXT,
    latest_value REAL,
    error_message TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_source_fetch_runs_series
    ON source_fetch_runs (canonical_id, finished_at DESC);
"""


def resolve_macro_db_path(config: AppConfig, db_path: Path | None = None) -> Path:
    return db_path.resolve() if db_path is not None else (config.metrics_db_dir / MACRO_DB_FILENAME)


def macro_lock_path(config: AppConfig, resolved_db_path: Path) -> Path:
    return resolved_db_path.parent / f".{resolved_db_path.name}.lock"


def _open_rw(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file():
        return None
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def init_macro_db(
    config: AppConfig,
    *,
    db_path: Path | None = None,
    clock: ClockProtocol | None = None,
) -> Path:
    clk = clock or ResearchClock.live()
    resolved = resolve_macro_db_path(config, db_path)
    clk.assert_write_target_allowed(resolved, config.data_dir)
    with file_lock(macro_lock_path(config, resolved)):
        conn = _open_rw(resolved)
        try:
            conn.executescript(MACRO_SCHEMA_DDL)
            conn.commit()
        finally:
            conn.close()
    return resolved


def upsert_catalog(
    conn: sqlite3.Connection,
    definitions: list[SeriesDefinition],
    now_iso: str,
) -> None:
    for defn in definitions:
        payload = {
            "canonical_id": defn.canonical_id,
            "title": defn.title,
            "category": defn.category,
            "unit": defn.unit,
            "frequency": defn.frequency,
            "freshness_days": defn.freshness_days,
            "is_revised": defn.is_revised,
            "release_lag_days": defn.release_lag_days,
            "providers": [
                {"provider": p.provider, "ref": p.ref, "scale": p.scale}
                for p in defn.providers
            ],
            "derived": defn.derived,
            **defn.ontology_dict(),
        }
        conn.execute(
            """
            INSERT INTO series_catalog (
                canonical_id, title, category, unit, frequency,
                freshness_days, is_derived, definition_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(canonical_id) DO UPDATE SET
                title = excluded.title,
                category = excluded.category,
                unit = excluded.unit,
                frequency = excluded.frequency,
                freshness_days = excluded.freshness_days,
                is_derived = excluded.is_derived,
                definition_json = excluded.definition_json,
                updated_at = excluded.updated_at
            """,
            (
                defn.canonical_id,
                defn.title,
                defn.category,
                defn.unit,
                defn.frequency,
                defn.freshness_days,
                1 if defn.is_derived else 0,
                json.dumps(payload, ensure_ascii=False, sort_keys=True),
                now_iso,
            ),
        )


def insert_observations(
    conn: sqlite3.Connection,
    canonical_id: str,
    provider_id: str,
    source_ref: str,
    observations: list[RawObservation],
    now_iso: str,
) -> int:
    """Append-only insert; preserves prior vintages and distinct provider provenance."""
    inserted = 0
    for obs in observations:
        cur = conn.execute(
            """
            INSERT OR IGNORE INTO series_observations (
                canonical_id, obs_date, vintage_date, source_provider,
                value, vintage_precision, source_ref, ingested_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                canonical_id,
                obs.obs_date,
                obs.vintage_date,
                provider_id,
                round(float(obs.value), 8),
                obs.vintage_precision,
                source_ref,
                now_iso,
            ),
        )
        inserted += max(0, cur.rowcount or 0)
    return inserted


def record_fetch_run(
    conn: sqlite3.Connection,
    *,
    canonical_id: str,
    attempted_providers: list[dict[str, Any]],
    used_provider: str | None,
    fallback_used: bool,
    status: str,
    rows_upserted: int,
    latest_obs_date: str | None,
    latest_value: float | None,
    error_message: str | None,
    started_at: str,
    finished_at: str,
) -> str:
    run_id = f"mac_{uuid.uuid4().hex[:14]}"
    conn.execute(
        """
        INSERT INTO source_fetch_runs (
            run_id, canonical_id, attempted_providers_json, used_provider,
            fallback_used, status, rows_upserted, latest_obs_date, latest_value,
            error_message, started_at, finished_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            run_id,
            canonical_id,
            json.dumps(attempted_providers, ensure_ascii=False),
            used_provider,
            1 if fallback_used else 0,
            status,
            rows_upserted,
            latest_obs_date,
            latest_value,
            error_message,
            started_at,
            finished_at,
        ),
    )
    return run_id


def _load_catalog_meta(conn: sqlite3.Connection, canonical_id: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT unit, freshness_days, definition_json FROM series_catalog WHERE canonical_id = ?",
        (canonical_id,),
    ).fetchone()
    if row is None:
        return {"unit": None, "freshness_days": None, "preferred_providers": []}
    preferred: list[str] = []
    try:
        defn = json.loads(row["definition_json"])
        if defn.get("derived"):
            preferred = ["derived"]
        else:
            preferred = [str(p.get("provider")) for p in (defn.get("providers") or []) if p.get("provider")]
    except (TypeError, ValueError):
        preferred = []
    return {
        "unit": row["unit"],
        "freshness_days": row["freshness_days"],
        "preferred_providers": preferred,
    }


def _provider_rank(provider: str, preferred: list[str]) -> int:
    try:
        return preferred.index(provider)
    except ValueError:
        return len(preferred) + 100


def query_latest_series_observation(
    config: AppConfig,
    canonical_id: str,
    *,
    as_of_date: str,
    preferred_providers: list[str] | None = None,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """Strict PoT read-only query: latest obs_date & vintage_date <= as_of_date."""
    resolved = resolve_macro_db_path(config, db_path)
    conn = _open_ro(resolved)
    if conn is None:
        return None
    try:
        meta = _load_catalog_meta(conn, canonical_id)
        pref = preferred_providers if preferred_providers is not None else meta["preferred_providers"]
        top_row = conn.execute(
            """
            SELECT MAX(obs_date) AS top_obs_date
            FROM series_observations
            WHERE canonical_id = ? AND vintage_date <= ?
            """,
            (canonical_id, as_of_date[:10]),
        ).fetchone()
        if top_row is None or top_row["top_obs_date"] is None:
            return None
        top_obs_date = str(top_row["top_obs_date"])
        candidates = conn.execute(
            """
            SELECT canonical_id, obs_date, vintage_date, source_provider,
                   value, vintage_precision, source_ref, ingested_at
            FROM series_observations
            WHERE canonical_id = ? AND obs_date = ? AND vintage_date <= ?
            """,
            (canonical_id, top_obs_date, as_of_date[:10]),
        ).fetchall()
        if not candidates:
            return None
        precision_rank = {"exact": 0, "derived": 1, "estimated": 2}
        chosen = min(
            candidates,
            key=lambda r: (
                _provider_rank(str(r["source_provider"]), pref),
                -int(str(r["vintage_date"]).replace("-", "")),
                precision_rank.get(str(r["vintage_precision"]), 9),
                str(r["ingested_at"]),
            ),
        )
        return {
            "canonical_id": str(chosen["canonical_id"]),
            "obs_date": str(chosen["obs_date"]),
            "vintage_date": str(chosen["vintage_date"]),
            "value": float(chosen["value"]),
            "unit": meta["unit"],
            "source_provider": str(chosen["source_provider"]),
            "source_ref": str(chosen["source_ref"]),
            "vintage_precision": str(chosen["vintage_precision"]),
            "freshness_days": meta["freshness_days"],
            "ingested_at": str(chosen["ingested_at"]),
        }
    finally:
        conn.close()


def query_series_history(
    config: AppConfig,
    canonical_id: str,
    *,
    as_of_date: str,
    limit: int = 36,
    preferred_providers: list[str] | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Strict PoT read-only history: latest known vintage <= as_of_date per obs_date."""
    resolved = resolve_macro_db_path(config, db_path)
    conn = _open_ro(resolved)
    if conn is None:
        return []
    try:
        meta = _load_catalog_meta(conn, canonical_id)
        pref = preferred_providers if preferred_providers is not None else meta["preferred_providers"]
        rows = conn.execute(
            """
            SELECT canonical_id, obs_date, vintage_date, source_provider,
                   value, vintage_precision, source_ref, ingested_at
            FROM series_observations
            WHERE canonical_id = ? AND vintage_date <= ?
            ORDER BY obs_date DESC, vintage_date DESC
            """,
            (canonical_id, as_of_date[:10]),
        ).fetchall()
        by_obs: dict[str, list[sqlite3.Row]] = {}
        for r in rows:
            od = str(r["obs_date"])
            if od not in by_obs and len(by_obs) >= limit:
                continue
            by_obs.setdefault(od, []).append(r)

        precision_rank = {"exact": 0, "derived": 1, "estimated": 2}
        out: list[dict[str, Any]] = []
        for od in sorted(by_obs.keys(), reverse=True):
            chosen = min(
                by_obs[od],
                key=lambda r: (
                    _provider_rank(str(r["source_provider"]), pref),
                    -int(str(r["vintage_date"]).replace("-", "")),
                    precision_rank.get(str(r["vintage_precision"]), 9),
                ),
            )
            out.append(
                {
                    "canonical_id": str(chosen["canonical_id"]),
                    "obs_date": od,
                    "vintage_date": str(chosen["vintage_date"]),
                    "value": float(chosen["value"]),
                    "unit": meta["unit"],
                    "source_provider": str(chosen["source_provider"]),
                    "source_ref": str(chosen["source_ref"]),
                    "vintage_precision": str(chosen["vintage_precision"]),
                    "ingested_at": str(chosen["ingested_at"]),
                }
            )
        return out
    finally:
        conn.close()


def load_all_observations_for_derivation(
    conn: sqlite3.Connection,
    canonical_id: str,
    preferred_providers: list[str],
) -> list[RawObservation]:
    """Load stored observations for deterministic derived-series computation."""
    rows = conn.execute(
        """
        SELECT obs_date, vintage_date, source_provider, value, vintage_precision
        FROM series_observations
        WHERE canonical_id = ?
        ORDER BY obs_date ASC, vintage_date ASC
        """,
        (canonical_id,),
    ).fetchall()
    # Pick best provider per (obs_date, vintage_date)
    best: dict[tuple[str, str], sqlite3.Row] = {}
    for r in rows:
        key = (str(r["obs_date"]), str(r["vintage_date"]))
        prev = best.get(key)
        if prev is None or _provider_rank(str(r["source_provider"]), preferred_providers) < _provider_rank(
            str(prev["source_provider"]), preferred_providers
        ):
            best[key] = r
    return [
        RawObservation(
            obs_date=k[0],
            vintage_date=k[1],
            value=float(r["value"]),
            vintage_precision=str(r["vintage_precision"]),
        )
        for k, r in sorted(best.items())
    ]


def get_latest_fetch_runs(
    config: AppConfig, *, db_path: Path | None = None
) -> dict[str, dict[str, Any]]:
    resolved = resolve_macro_db_path(config, db_path)
    conn = _open_ro(resolved)
    if conn is None:
        return {}
    try:
        rows = conn.execute(
            """
            SELECT r.*
            FROM source_fetch_runs r
            INNER JOIN (
                SELECT canonical_id, MAX(rowid) AS max_rid
                FROM source_fetch_runs
                GROUP BY canonical_id
            ) m ON r.rowid = m.max_rid
            """
        ).fetchall()
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = dict(r)
            d["attempted_providers"] = json.loads(d.pop("attempted_providers_json", "[]"))
            d["fallback_used"] = bool(d.get("fallback_used", 0))
            out[str(d["canonical_id"])] = d
        return out
    finally:
        conn.close()


def format_now_iso(clock: ClockProtocol | None = None) -> str:
    return format_utc_iso((clock or ResearchClock.live()).wall_now_utc())
