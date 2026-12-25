"""V3.2 SQLite repository helpers for rolling_wind_state & emerging_theme_registry.

Split out of schema.py to keep both files concise and well under the 800-line ceiling.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, Sequence

from modules.core_store.logging_utils import utc_now_iso

from .models import EMERGING_REGISTRY_STATUSES, INVESTABLE_TRACKS


def _connect_wal(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=20.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def load_emerging_alias_map(db_path: Path, init_fn: Any) -> tuple[dict[str, str], set[str]]:
    """Return (alias_or_canonical -> canonical_tag, dismissed_canonical_tags)."""
    if not db_path.is_file():
        return {}, set()
    init_fn(db_path)
    conn = _connect_wal(db_path)
    try:
        rows = conn.execute(
            "SELECT canonical_tag, aliases_json, status FROM emerging_theme_registry"
        ).fetchall()
    finally:
        conn.close()
    alias_map: dict[str, str] = {}
    dismissed: set[str] = set()
    for r in rows:
        canon = str(r["canonical_tag"]).strip().lower()
        alias_map[canon] = canon
        if str(r["status"]) == "dismissed":
            dismissed.add(canon)
        try:
            aliases = json.loads(str(r["aliases_json"] or "[]"))
        except json.JSONDecodeError:
            aliases = []
        if isinstance(aliases, list):
            for al in aliases:
                norm = str(al).strip().lower()
                if norm:
                    alias_map[norm] = canon
    return alias_map, dismissed


def sync_emerging_candidates(
    db_path: Path, canonical_tags: Sequence[str], as_of_month: str, init_fn: Any
) -> int:
    """Register unseen emerging tags as 'candidate' and idempotently track distinct seen months."""
    if not canonical_tags:
        return 0
    init_fn(db_path)
    ym = as_of_month[:7]
    now_iso = utc_now_iso()
    conn = _connect_wal(db_path)
    touched = 0
    try:
        conn.execute("BEGIN")
        for raw_tag in dict.fromkeys(str(t).strip().lower() for t in canonical_tags if str(t).strip()):
            row = conn.execute(
                "SELECT seen_months_json FROM emerging_theme_registry WHERE canonical_tag = ?",
                (raw_tag,),
            ).fetchone()
            if row is None:
                label = raw_tag.replace("_", " ").title()
                seen_months = [ym]
                conn.execute(
                    """
                    INSERT INTO emerging_theme_registry (
                        canonical_tag, display_label, aliases_json, status,
                        promoted_track_slug, first_seen_month, last_seen_month,
                        windows_seen, seen_months_json, updated_at
                    ) VALUES (?, ?, '[]', 'candidate', NULL, ?, ?, 1, ?, ?)
                    """,
                    (raw_tag, label, ym, ym, json.dumps(seen_months), now_iso),
                )
            else:
                try:
                    existing = json.loads(str(row["seen_months_json"] or "[]"))
                except json.JSONDecodeError:
                    existing = []
                seen_months = sorted({str(m)[:7] for m in existing if str(m).strip()} | {ym})
                conn.execute(
                    """
                    UPDATE emerging_theme_registry
                    SET first_seen_month = ?, last_seen_month = ?, windows_seen = ?,
                        seen_months_json = ?, updated_at = ?
                    WHERE canonical_tag = ?
                    """,
                    (
                        seen_months[0],
                        seen_months[-1],
                        len(seen_months),
                        json.dumps(seen_months),
                        now_iso,
                        raw_tag,
                    ),
                )
            touched += 1
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return touched


def add_emerging_alias(
    db_path: Path,
    canonical_tag: str,
    alias_tag: str,
    init_fn: Any,
    *,
    display_label: str | None = None,
) -> dict[str, Any]:
    """Attach a unique emerging free-text alias to a canonical tag (no wall-clock month pollution)."""
    canon = str(canonical_tag).strip().lower()
    alias = str(alias_tag).strip().lower()
    if not canon or not alias:
        raise ValueError("canonical_tag and alias_tag must be non-empty")
    if canon == alias:
        raise ValueError("alias_tag cannot equal canonical_tag")
    init_fn(db_path)
    now_iso = utc_now_iso()
    conn = _connect_wal(db_path)
    try:
        conn.execute("BEGIN")
        all_rows = conn.execute(
            "SELECT canonical_tag, aliases_json FROM emerging_theme_registry"
        ).fetchall()
        for r in all_rows:
            other_canon = str(r["canonical_tag"]).strip().lower()
            if other_canon == alias:
                raise ValueError(f"alias_tag {alias!r} collides with existing canonical_tag")
            try:
                other_aliases = json.loads(str(r["aliases_json"] or "[]"))
            except json.JSONDecodeError:
                other_aliases = []
            if other_canon != canon and alias in {str(x).strip().lower() for x in other_aliases}:
                raise ValueError(
                    f"alias_tag {alias!r} is already bound to canonical_tag {other_canon!r}"
                )

        row = conn.execute(
            "SELECT display_label, aliases_json, status FROM emerging_theme_registry WHERE canonical_tag = ?",
            (canon,),
        ).fetchone()
        if row is None:
            label = (display_label or canon.replace("_", " ").title()).strip()
            aliases = [alias]
            conn.execute(
                """
                INSERT INTO emerging_theme_registry (
                    canonical_tag, display_label, aliases_json, status,
                    promoted_track_slug, first_seen_month, last_seen_month,
                    windows_seen, seen_months_json, updated_at
                ) VALUES (?, ?, ?, 'candidate', NULL, '', '', 0, '[]', ?)
                """,
                (canon, label, json.dumps(aliases, ensure_ascii=False), now_iso),
            )
            status = "candidate"
        else:
            label = (display_label or str(row["display_label"])).strip()
            try:
                existing = json.loads(str(row["aliases_json"] or "[]"))
            except json.JSONDecodeError:
                existing = []
            aliases = list(dict.fromkeys([str(x).strip().lower() for x in existing if str(x).strip()] + [alias]))
            conn.execute(
                "UPDATE emerging_theme_registry SET display_label = ?, aliases_json = ?, updated_at = ? WHERE canonical_tag = ?",
                (label, json.dumps(aliases, ensure_ascii=False), now_iso, canon),
            )
            status = str(row["status"])
        conn.commit()
        return {"canonical_tag": canon, "display_label": label, "aliases": aliases, "status": status}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_emerging_status(
    db_path: Path,
    canonical_tag: str,
    status: str,
    init_fn: Any,
    *,
    promoted_track_slug: str | None = None,
) -> dict[str, Any]:
    """Explicit Owner action to transition an emerging registry entry status."""
    canon = str(canonical_tag).strip().lower()
    norm_status = str(status).strip().lower()
    if norm_status not in EMERGING_REGISTRY_STATUSES:
        raise ValueError(f"Invalid status {status!r}; expected one of {EMERGING_REGISTRY_STATUSES}")
    eff_track = promoted_track_slug if norm_status == "promoted" else None
    if eff_track is not None and eff_track not in INVESTABLE_TRACKS:
        raise ValueError(f"Unknown promoted_track_slug {eff_track!r}; expected an INVESTABLE_TRACKS slug")
    init_fn(db_path)
    now_iso = utc_now_iso()
    conn = _connect_wal(db_path)
    try:
        conn.execute("BEGIN")
        cur = conn.execute(
            """
            UPDATE emerging_theme_registry
            SET status = ?, promoted_track_slug = ?, updated_at = ?
            WHERE canonical_tag = ?
            """,
            (norm_status, eff_track, now_iso, canon),
        )
        if cur.rowcount == 0:
            raise ValueError(f"Emerging tag not found in registry: {canon!r}")
        conn.commit()
        return {"canonical_tag": canon, "status": norm_status, "promoted_track_slug": eff_track}
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def list_emerging_registry(db_path: Path, init_fn: Any) -> list[dict[str, Any]]:
    """List all entries in emerging_theme_registry ordered by recency."""
    if not db_path.is_file():
        return []
    init_fn(db_path)
    conn = _connect_wal(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM emerging_theme_registry ORDER BY last_seen_month DESC, windows_seen DESC, canonical_tag ASC"
        ).fetchall()
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        for jkey, outkey in (("aliases_json", "aliases"), ("seen_months_json", "seen_months")):
            try:
                d[outkey] = json.loads(str(d.pop(jkey) or "[]"))
            except json.JSONDecodeError:
                d[outkey] = []
        out.append(d)
    return out


def save_rolling_wind_states(db_path: Path, states: Sequence[dict[str, Any]], init_fn: Any) -> int:
    """Upsert monthly EWMA rolling states into rolling_wind_state."""
    if not states:
        return 0
    init_fn(db_path)
    now_iso = utc_now_iso()
    conn = _connect_wal(db_path)
    try:
        conn.execute("BEGIN")
        for st in states:
            conn.execute(
                """
                INSERT INTO rolling_wind_state (
                    as_of_month, entity_layer, wind_slug, decay_alpha,
                    raw_tw, raw_hw, raw_net, ewma_tw, ewma_hw, ewma_net,
                    ewma_tier, momentum_delta, streak_months, window_count,
                    coverage_gap, is_partial_month, rolling_sources_3m, generated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(as_of_month, entity_layer, wind_slug) DO UPDATE SET
                    decay_alpha = excluded.decay_alpha,
                    raw_tw = excluded.raw_tw,
                    raw_hw = excluded.raw_hw,
                    raw_net = excluded.raw_net,
                    ewma_tw = excluded.ewma_tw,
                    ewma_hw = excluded.ewma_hw,
                    ewma_net = excluded.ewma_net,
                    ewma_tier = excluded.ewma_tier,
                    momentum_delta = excluded.momentum_delta,
                    streak_months = excluded.streak_months,
                    window_count = excluded.window_count,
                    coverage_gap = excluded.coverage_gap,
                    is_partial_month = excluded.is_partial_month,
                    rolling_sources_3m = excluded.rolling_sources_3m,
                    generated_at = excluded.generated_at
                """,
                (
                    str(st["as_of_month"]),
                    str(st["entity_layer"]),
                    str(st["wind_slug"]),
                    float(st["decay_alpha"]),
                    st.get("raw_tw"),
                    st.get("raw_hw"),
                    st.get("raw_net"),
                    float(st["ewma_tw"]),
                    float(st["ewma_hw"]),
                    float(st["ewma_net"]),
                    str(st["ewma_tier"]),
                    float(st["momentum_delta"]),
                    int(st["streak_months"]),
                    int(st["window_count"]),
                    int(st.get("coverage_gap") or 0),
                    int(st.get("is_partial_month") or 0),
                    int(st.get("rolling_sources_3m") or 0),
                    str(st.get("generated_at") or now_iso),
                ),
            )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return len(states)


def load_rolling_wind_states(
    db_path: Path, init_fn: Any, *, as_of_month: str | None = None, before_month: str | None = None
) -> list[dict[str, Any]]:
    """Read persisted rolling EWMA states with optional month filters."""
    if not db_path.is_file():
        return []
    init_fn(db_path)
    clauses: list[str] = []
    params: list[Any] = []
    if as_of_month:
        clauses.append("as_of_month = ?")
        params.append(as_of_month[:7])
    if before_month:
        clauses.append("as_of_month < ?")
        params.append(before_month[:7])
    where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    conn = _connect_wal(db_path)
    try:
        rows = conn.execute(
            f"SELECT * FROM rolling_wind_state {where_sql} ORDER BY as_of_month ASC, entity_layer ASC, wind_slug ASC",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
