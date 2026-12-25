"""SQLite storage layer for modules/intel_hub (V3.2 WAL schema & PoT reads)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Sequence

from modules.core_store import AppConfig
from modules.core_store.logging_utils import utc_now_iso

from .models import (
    EMERGING_REGISTRY_STATUSES,
    ENTITY_LAYERS,
    EVENT_OUTCOMES,
    IMPACT_SCOPES,
    MATERIALITY_TIERS,
    NOVELTY_TIERS,
    RATING_TIERS,
    SIGNAL_DIMENSIONS,
    SOURCE_GRADES,
    TRIAGE_STATUSES,
    WIND_DIRECTIONS,
    AtomicFact,
    RawIntelItem,
    WindRatingCard,
)

_LAB_SUBDIR = "_cycle_lab"
_DB_FILENAME = "intel_hub.sqlite"


def _sql_in(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


INTEL_SCHEMA_DDL = f"""
CREATE TABLE IF NOT EXISTS raw_intel_items (
    item_id TEXT PRIMARY KEY,
    source_provider TEXT NOT NULL,
    source_grade TEXT NOT NULL CHECK (source_grade IN ({_sql_in(SOURCE_GRADES)})),
    published_at TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    body_text TEXT NOT NULL DEFAULT '',
    engagement_score REAL,
    meta_json TEXT NOT NULL DEFAULT '{{}}',
    triage_status TEXT NOT NULL DEFAULT 'pending' CHECK (triage_status IN ({_sql_in(TRIAGE_STATUSES)})),
    discard_reason TEXT
);

CREATE INDEX IF NOT EXISTS idx_raw_intel_pub ON raw_intel_items(published_at);
CREATE INDEX IF NOT EXISTS idx_raw_intel_status ON raw_intel_items(triage_status);

CREATE TABLE IF NOT EXISTS atomic_facts (
    fact_id TEXT PRIMARY KEY,
    item_id TEXT NOT NULL REFERENCES raw_intel_items(item_id),
    source_provider TEXT NOT NULL,
    source_grade TEXT NOT NULL CHECK (source_grade IN ({_sql_in(SOURCE_GRADES)})),
    published_at TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    one_line_fact TEXT NOT NULL,
    entity_layer TEXT NOT NULL CHECK (entity_layer IN ({_sql_in(ENTITY_LAYERS)})),
    signal_dimension TEXT NOT NULL CHECK (signal_dimension IN ({_sql_in(SIGNAL_DIMENSIONS)})),
    direction_for_wind TEXT NOT NULL CHECK (direction_for_wind IN ({_sql_in(WIND_DIRECTIONS)})),
    materiality_tier TEXT NOT NULL CHECK (materiality_tier IN ({_sql_in(MATERIALITY_TIERS)})),
    event_outcome TEXT NOT NULL CHECK (event_outcome IN ({_sql_in(EVENT_OUTCOMES)})),
    wind_slug TEXT NOT NULL,
    wind_label TEXT NOT NULL,
    affected_tracks_json TEXT NOT NULL DEFAULT '[]',
    entities_json TEXT NOT NULL DEFAULT '[]',
    novelty_tier TEXT NOT NULL CHECK (novelty_tier IN ({_sql_in(NOVELTY_TIERS)})),
    engagement_score REAL,
    cluster_key TEXT NOT NULL,
    impact_scope TEXT NOT NULL DEFAULT 'ecosystem_wide' CHECK (impact_scope IN ({_sql_in(IMPACT_SCOPES)})),
    event_key TEXT NOT NULL DEFAULT '',
    emerging_theme_tag TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    model_tag TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_atomic_facts_pub ON atomic_facts(published_at);
CREATE INDEX IF NOT EXISTS idx_atomic_facts_wind ON atomic_facts(wind_slug);
CREATE INDEX IF NOT EXISTS idx_atomic_facts_layer ON atomic_facts(entity_layer);

CREATE TABLE IF NOT EXISTS wind_snapshots (
    window_start TEXT NOT NULL,
    window_end TEXT NOT NULL,
    entity_layer TEXT NOT NULL CHECK (entity_layer IN ({_sql_in(ENTITY_LAYERS)})),
    wind_slug TEXT NOT NULL,
    wind_label TEXT NOT NULL,
    rating_tier TEXT NOT NULL CHECK (rating_tier IN ({_sql_in(RATING_TIERS)})),
    tailwind_score REAL NOT NULL,
    headwind_alert REAL NOT NULL,
    net_index REAL NOT NULL,
    dim_scores_json TEXT NOT NULL,
    source_diversity INTEGER NOT NULL,
    fact_count INTEGER NOT NULL,
    tailwind_count INTEGER NOT NULL,
    headwind_count INTEGER NOT NULL,
    neutral_count INTEGER NOT NULL,
    top_facts_json TEXT NOT NULL,
    flags_json TEXT NOT NULL DEFAULT '[]',
    generated_at TEXT NOT NULL,
    PRIMARY KEY (window_start, window_end, entity_layer, wind_slug)
);

CREATE TABLE IF NOT EXISTS rolling_wind_state (
    as_of_month TEXT NOT NULL,
    entity_layer TEXT NOT NULL CHECK (entity_layer IN ('track', 'exogenous')),
    wind_slug TEXT NOT NULL,
    decay_alpha REAL NOT NULL CHECK (decay_alpha >= 0.0 AND decay_alpha <= 1.0),
    raw_tw REAL,
    raw_hw REAL,
    raw_net REAL,
    ewma_tw REAL NOT NULL,
    ewma_hw REAL NOT NULL,
    ewma_net REAL NOT NULL,
    ewma_tier TEXT NOT NULL CHECK (ewma_tier IN ({_sql_in(RATING_TIERS)})),
    momentum_delta REAL NOT NULL,
    streak_months INTEGER NOT NULL,
    window_count INTEGER NOT NULL,
    coverage_gap INTEGER NOT NULL DEFAULT 0 CHECK (coverage_gap IN (0, 1)),
    is_partial_month INTEGER NOT NULL DEFAULT 0 CHECK (is_partial_month IN (0, 1)),
    rolling_sources_3m INTEGER NOT NULL DEFAULT 0,
    generated_at TEXT NOT NULL,
    PRIMARY KEY (as_of_month, entity_layer, wind_slug)
);

CREATE TABLE IF NOT EXISTS emerging_theme_registry (
    canonical_tag TEXT PRIMARY KEY,
    display_label TEXT NOT NULL,
    aliases_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'candidate' CHECK (status IN ({_sql_in(EMERGING_REGISTRY_STATUSES)})),
    promoted_track_slug TEXT,
    first_seen_month TEXT NOT NULL DEFAULT '',
    last_seen_month TEXT NOT NULL DEFAULT '',
    windows_seen INTEGER NOT NULL DEFAULT 0,
    seen_months_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
"""


def resolve_intel_db_path(
    config: AppConfig, *, mode: str = "lab", db_path: Path | None = None
) -> Path:
    """Resolve isolated SQLite DB path for lab or live mode."""
    if db_path is not None:
        return Path(db_path).resolve()
    norm_mode = str(mode or "lab").strip().lower()
    if norm_mode == "lab":
        return (config.data_dir / _LAB_SUBDIR / _DB_FILENAME).resolve()
    if norm_mode == "live":
        return (config.curated_kb_dir / _DB_FILENAME).resolve()
    raise ValueError(f"Unsupported mode={mode!r}; expected 'lab' or 'live'")


def reset_lab_db(db_path: Path) -> None:
    """Remove an isolated lab intel DB (and WAL sidecars); refuses non-lab paths."""
    resolved = db_path.resolve()
    if _LAB_SUBDIR not in resolved.parts:
        raise ValueError(f"Refusing to reset intel DB outside {_LAB_SUBDIR}: {resolved}")
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(resolved) + suffix)
        if p.is_file():
            p.unlink()


def reset_lab_extractions(db_path: Path) -> dict[str, int]:
    """Preserve raw_intel_items while resetting triage status and rebuilding derived tables (lab only)."""
    resolved = db_path.resolve()
    if _LAB_SUBDIR not in resolved.parts:
        raise ValueError(f"Refusing to reset intel extractions outside {_LAB_SUBDIR}: {resolved}")
    if not resolved.is_file():
        init_intel_db(resolved)
        return {"reset_raw_items": 0}
    conn = _connect(resolved)
    try:
        conn.execute("BEGIN")
        cur = conn.execute(
            "UPDATE raw_intel_items SET triage_status = 'pending', discard_reason = NULL"
        )
        reset_count = cur.rowcount if cur.rowcount > 0 else 0
        conn.execute("DROP TABLE IF EXISTS atomic_facts")
        conn.execute("DROP TABLE IF EXISTS wind_snapshots")
        conn.execute("DROP TABLE IF EXISTS rolling_wind_state")
        conn.commit()
        conn.executescript(INTEL_SCHEMA_DDL)
        conn.commit()
        return {"reset_raw_items": reset_count}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_intel_db(db_path: Path) -> Path:
    """Create V3.1.3 intel_hub tables idempotently and guard against stale schemas."""
    resolved = db_path.resolve()
    conn = _connect(resolved)
    try:
        conn.executescript(INTEL_SCHEMA_DDL)
        cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(atomic_facts)").fetchall()}
        snap_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(wind_snapshots)").fetchall()}
        if (
            "entity_layer" not in cols
            or "materiality_tier" not in cols
            or "impact_scope" not in cols
            or "event_key" not in cols
            or "emerging_theme_tag" not in cols
            or "flags_json" not in snap_cols
        ):
            raise RuntimeError(
                f"Stale intel_hub schema at {resolved}; use a fresh --db-path or pass --reset-lab-extractions (lab mode)."
            )
        conn.commit()
    finally:
        conn.close()
    return resolved


def upsert_raw_items(db_path: Path, items: Sequence[RawIntelItem]) -> dict[str, int]:
    """Insert new raw items idempotently without overwriting existing triage_status."""
    init_intel_db(db_path)
    if not items:
        return {"inserted": 0, "skipped_existing": 0}
    conn = _connect(db_path)
    inserted = 0
    try:
        conn.execute("BEGIN")
        for it in items:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO raw_intel_items (
                    item_id, source_provider, source_grade, published_at, fetched_at,
                    url, title, body_text, engagement_score, meta_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    it.item_id,
                    it.source_provider,
                    it.source_grade,
                    it.published_at,
                    it.fetched_at,
                    it.url,
                    it.title,
                    it.body_text,
                    it.engagement_score,
                    it.meta_json,
                ),
            )
            inserted += cur.rowcount if cur.rowcount > 0 else 0
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"inserted": inserted, "skipped_existing": len(items) - inserted}


def load_raw_items_for_window(
    db_path: Path,
    start_date: str,
    end_date: str,
    *,
    statuses: Sequence[str] | None = ("pending",),
    sources: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Read raw items strictly within [start_date, end_date] by published_at[:10]."""
    if not db_path.is_file():
        return []
    clauses = ["substr(published_at, 1, 10) >= ?", "substr(published_at, 1, 10) <= ?"]
    params: list[Any] = [start_date[:10], end_date[:10]]
    if statuses:
        ph = ", ".join("?" for _ in statuses)
        clauses.append(f"triage_status IN ({ph})")
        params.extend(statuses)
    if sources:
        ph = ", ".join("?" for _ in sources)
        clauses.append(f"source_provider IN ({ph})")
        params.extend(sources)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM raw_intel_items WHERE {' AND '.join(clauses)} "
            "ORDER BY published_at ASC, item_id ASC",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def apply_extraction_results(
    db_path: Path,
    *,
    facts: Sequence[AtomicFact],
    status_updates: Sequence[tuple[str, str, str | None]],
) -> dict[str, int]:
    """Commit triage status updates and extracted atomic facts atomically (0 LLM)."""
    init_intel_db(db_path)
    conn = _connect(db_path)
    inserted_facts = 0
    updated_items = 0
    try:
        conn.execute("BEGIN")
        for item_id, status, reason in status_updates:
            cur = conn.execute(
                "UPDATE raw_intel_items SET triage_status = ?, discard_reason = ? WHERE item_id = ?",
                (status, reason, item_id),
            )
            updated_items += cur.rowcount if cur.rowcount > 0 else 0
        for f in facts:
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO atomic_facts (
                    fact_id, item_id, source_provider, source_grade, published_at, observed_at,
                    one_line_fact, entity_layer, signal_dimension, direction_for_wind,
                    materiality_tier, event_outcome, wind_slug, wind_label,
                    affected_tracks_json, entities_json, novelty_tier,
                    engagement_score, cluster_key, impact_scope, event_key, emerging_theme_tag,
                    url, model_tag
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    f.fact_id,
                    f.item_id,
                    f.source_provider,
                    f.source_grade,
                    f.published_at,
                    f.observed_at,
                    f.one_line_fact,
                    f.entity_layer,
                    f.signal_dimension,
                    f.direction_for_wind,
                    f.materiality_tier,
                    f.event_outcome,
                    f.wind_slug,
                    f.wind_label,
                    f.affected_tracks_json,
                    f.entities_json,
                    f.novelty_tier,
                    f.engagement_score,
                    f.cluster_key,
                    f.impact_scope,
                    f.event_key,
                    f.emerging_theme_tag,
                    f.url,
                    f.model_tag,
                ),
            )
            inserted_facts += cur.rowcount if cur.rowcount > 0 else 0
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"updated_items": updated_items, "inserted_facts": inserted_facts}


def load_atomic_facts_for_window(
    db_path: Path, start_date: str, end_date: str
) -> list[dict[str, Any]]:
    """Strict PoT read of atomic_facts published inside [start_date, end_date]."""
    if not db_path.is_file():
        return []
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """
            SELECT * FROM atomic_facts
            WHERE substr(published_at, 1, 10) >= ? AND substr(published_at, 1, 10) <= ?
            ORDER BY published_at ASC, fact_id ASC
            """,
            (start_date[:10], end_date[:10]),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def save_wind_snapshots(db_path: Path, cards: Sequence[WindRatingCard]) -> int:
    """Persist computed orthogonal track & exogenous rating snapshots for a window."""
    if not cards:
        return 0
    init_intel_db(db_path)
    now_iso = utc_now_iso()
    conn = _connect(db_path)
    try:
        conn.execute("BEGIN")
        conn.execute(
            "DELETE FROM wind_snapshots WHERE window_start = ? AND window_end = ?",
            (cards[0].window_start, cards[0].window_end),
        )
        for card in cards:
            conn.execute(
                """
                INSERT INTO wind_snapshots (
                    window_start, window_end, entity_layer, wind_slug, wind_label,
                    rating_tier, tailwind_score, headwind_alert, net_index,
                    dim_scores_json, source_diversity, fact_count,
                    tailwind_count, headwind_count, neutral_count,
                    top_facts_json, flags_json, generated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    card.window_start,
                    card.window_end,
                    card.entity_layer,
                    card.wind_slug,
                    card.wind_label,
                    card.rating_tier,
                    card.tailwind_score,
                    card.headwind_alert,
                    card.net_index,
                    json.dumps(card.dim_scores, ensure_ascii=False),
                    card.source_diversity,
                    card.fact_count,
                    card.tailwind_count,
                    card.headwind_count,
                    card.neutral_count,
                    json.dumps(card.top_facts, ensure_ascii=False),
                    json.dumps(card.flags, ensure_ascii=False),
                    now_iso,
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(cards)


def load_emerging_alias_map(db_path: Path) -> tuple[dict[str, str], set[str]]:
    """Return (alias_or_canonical -> canonical_tag, dismissed_canonical_tags)."""
    from .schema_v32 import load_emerging_alias_map as _impl

    return _impl(db_path, init_intel_db)


def sync_emerging_candidates(
    db_path: Path, canonical_tags: Sequence[str], as_of_month: str
) -> int:
    """Register newly seen emerging tags as 'candidate' and track distinct seen months."""
    from .schema_v32 import sync_emerging_candidates as _impl

    return _impl(db_path, canonical_tags, as_of_month, init_intel_db)


def add_emerging_alias(
    db_path: Path, canonical_tag: str, alias_tag: str, *, display_label: str | None = None
) -> dict[str, Any]:
    """Attach a unique emerging free-text alias to a canonical candidate tag."""
    from .schema_v32 import add_emerging_alias as _impl

    return _impl(db_path, canonical_tag, alias_tag, init_intel_db, display_label=display_label)


def set_emerging_status(
    db_path: Path,
    canonical_tag: str,
    status: str,
    *,
    promoted_track_slug: str | None = None,
) -> dict[str, Any]:
    """Explicit Owner action to transition an emerging registry entry status."""
    from .schema_v32 import set_emerging_status as _impl

    return _impl(
        db_path, canonical_tag, status, init_intel_db, promoted_track_slug=promoted_track_slug
    )


def list_emerging_registry(db_path: Path) -> list[dict[str, Any]]:
    """List all entries in emerging_theme_registry ordered by recency."""
    from .schema_v32 import list_emerging_registry as _impl

    return _impl(db_path, init_intel_db)


def save_rolling_wind_states(db_path: Path, states: Sequence[dict[str, Any]]) -> int:
    """Upsert monthly EWMA rolling states into rolling_wind_state."""
    from .schema_v32 import save_rolling_wind_states as _impl

    return _impl(db_path, states, init_intel_db)


def load_rolling_wind_states(
    db_path: Path, *, as_of_month: str | None = None, before_month: str | None = None
) -> list[dict[str, Any]]:
    """Read persisted rolling EWMA states with optional month filters."""
    from .schema_v32 import load_rolling_wind_states as _impl

    return _impl(db_path, init_intel_db, as_of_month=as_of_month, before_month=before_month)


def get_hub_status(db_path: Path) -> dict[str, Any]:
    """Return compact counts by source, triage status, and rating snapshots."""
    if not db_path.is_file():
        return {"initialized": False, "db_path": str(db_path), "raw_total": 0, "facts_total": 0, "snapshots_total": 0}
    conn = _connect(db_path)
    try:
        raw_total = int(conn.execute("SELECT COUNT(*) FROM raw_intel_items").fetchone()[0])
        facts_total = int(conn.execute("SELECT COUNT(*) FROM atomic_facts").fetchone()[0])
        snap_total = int(conn.execute("SELECT COUNT(*) FROM wind_snapshots").fetchone()[0])
        by_source = {
            str(r[0]): int(r[1])
            for r in conn.execute("SELECT source_provider, COUNT(*) FROM raw_intel_items GROUP BY source_provider ORDER BY source_provider").fetchall()
        }
        by_status = {
            str(r[0]): int(r[1])
            for r in conn.execute("SELECT triage_status, COUNT(*) FROM raw_intel_items GROUP BY triage_status ORDER BY triage_status").fetchall()
        }
        return {
            "initialized": True,
            "db_path": str(db_path),
            "raw_total": raw_total,
            "facts_total": facts_total,
            "snapshots_total": snap_total,
            "raw_by_source": by_source,
            "raw_by_status": by_status,
        }
    finally:
        conn.close()
