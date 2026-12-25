"""L1 domain query & controlled-write facade for the Web Console History & Intel view.

Strict guarantees:
  - L1-isolated (never imports logic_vcs, web_console, or mcp_server; never touches 04_owner_notes/).
  - All read endpoints open SQLite strictly with ?mode=ro and NEVER call init_intel_db().
  - Database selection uses a strict server-side whitelist (`live` or top-level `lab:intel_hub*.sqlite`).
  - Blind-eval run IDs are strictly validated and non-symlinked under config.runs_dir.
  - Returned payloads never expose server absolute filesystem paths.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig

from .console_ops import (
    ProgressCallback,
    get_blind_eval_detail,
    ingest_manual_article_op,
    list_blind_eval_runs,
    merge_emerging_alias_op,
    run_historical_backfill_op,
    update_emerging_status_op,
)
from .models import (
    EXOGENOUS_RADARS,
    INVESTABLE_TRACKS,
    TRIAGE_STATUSES,
)

_LAB_SUBDIR = "_cycle_lab"
_LAB_DB_RE = re.compile(r"^intel_hub(?:_[a-z0-9_]+)?\.sqlite$")
_YM_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

AVAILABLE_INTEL_SOURCES: tuple[str, ...] = (
    "federal_register",
    "hn_algolia",
    "openalex",
    "sec_form_d",
    "semiengineering_wp",
    "servethehome_wp",
    "siliconangle_wp",
    "techcrunch_wp",
)

TRACK_LABELS_ZH: dict[str, str] = {
    "software_ai_analytics": "软件 / AI / 数据平台",
    "compute_logic_silicon": "算力 / 处理器 / 逻辑芯片",
    "memory_storage_foundry": "存储 / 晶圆代工 / 设备",
    "cloud_network_infra": "云计算 / 服务器 / 网络",
    "energy_power_utilities": "能源 / 电力 / 电网散热",
    "digital_assets_ledgers": "数字资产 / 分布式账本",
    "consumer_hardware_spatial": "消费硬件 / 空间计算",
    "robotics_mobility_auto": "机器人 / 自动驾驶 / 汽车",
    "enterprise_cybersecurity": "网络安全 / 身份防御",
    "biotech_life_sciences": "生物科技 / 医药诊断",
    "fintech_financial_infra": "金融科技 / 支付基础设施",
    "consumer_internet_media": "消费互联网 / 广告媒体",
    "aerospace_defense_industrial": "航空航天 / 国防工业",
}

EXOGENOUS_LABELS_ZH: dict[str, str] = {
    "export_controls_geopolitics": "出口管制 / 地缘贸易",
    "monetary_banking_macro": "货币政策 / 银行流动性",
    "antitrust_platform_regulation": "反垄断 / 平台隐私监管",
    "financial_markets_regulation": "金融证券 / 加密监管",
    "industrial_env_policy": "工业 / 能源 / 环保合规",
    "venture_capital_cycle": "风投 / 一级市场周期",
}

_KNOWN_LAB_LABELS: dict[str, str] = {
    "intel_hub.sqlite": "基础实验库 (intel_hub.sqlite)",
    "intel_hub_v313.sqlite": "V3.1.3 OOS 窗口实验库",
    "intel_hub_v32.sqlite": "V3.2 连续滚动实验库",
    "intel_hub_v32_sources.sqlite": "V3.2 新数据源实验库 (Form D / OpenAlex)",
}


def list_available_sources() -> list[str]:
    """Return static sorted list of built-in adapter provider IDs (no network side effects)."""
    return list(AVAILABLE_INTEL_SOURCES)


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file() or db_path.is_symlink():
        return None
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table_name,)
    ).fetchone()
    return row is not None


def _lab_dir(config: AppConfig) -> Path:
    raw = config.data_dir / _LAB_SUBDIR
    if raw.is_symlink():
        raise ValueError("Symlinked lab directory is not allowed")
    resolved = raw.resolve()
    data_root = config.data_dir.resolve()
    if resolved.parent != data_root:
        raise ValueError("Lab directory must reside directly inside data_dir")
    return resolved


def resolve_whitelisted_intel_db(config: AppConfig, db_id: str) -> tuple[str, Path, bool]:
    """Resolve a whitelisted db_id ('live' or 'lab:<filename>') to (db_id, path, is_lab)."""
    raw = str(db_id or "live").strip()
    if raw == "live":
        kb_dir = config.curated_kb_dir.resolve()
        candidate = kb_dir / "intel_hub.sqlite"
        if candidate.is_symlink():
            raise ValueError("Symlinked live intel DB is not allowed")
        resolved = candidate.resolve()
        if resolved.parent != kb_dir:
            raise ValueError("Live intel DB must reside directly inside curated_kb_dir")
        return "live", resolved, False
    if not raw.startswith("lab:"):
        raise ValueError("Invalid or unwhitelisted intel db_id")
    fname = raw[4:]
    if "/" in fname or "\\" in fname or ".." in fname or not _LAB_DB_RE.fullmatch(fname):
        raise ValueError("Invalid or unwhitelisted lab intel db filename")
    lab_root = _lab_dir(config)
    candidate = lab_root / fname
    if candidate.is_symlink():
        raise ValueError("Symlinked intel DB is not allowed")
    resolved = candidate.resolve()
    if resolved.parent != lab_root:
        raise ValueError("Lab intel DB must reside directly inside lab root")
    return f"lab:{fname}", resolved, True


def _inspect_db_summary(db_id: str, path: Path, *, is_lab: bool, label: str) -> dict[str, Any]:
    base: dict[str, Any] = {
        "db_id": db_id,
        "label": label,
        "is_lab": is_lab,
        "filename": path.name,
        "exists": path.is_file() and not path.is_symlink(),
        "size_kb": round(path.stat().st_size / 1024, 1) if (path.is_file() and not path.is_symlink()) else 0.0,
        "raw_count": 0,
        "fact_count": 0,
        "emerging_count": 0,
        "rolling_months": [],
        "fact_months": [],
        "min_date": None,
        "max_date": None,
        "has_rolling": False,
        "has_emerging": False,
    }
    conn = _open_ro(path)
    if conn is None:
        return base
    try:
        if _table_exists(conn, "raw_intel_items"):
            r = conn.execute(
                "SELECT COUNT(*), MIN(substr(published_at,1,10)), MAX(substr(published_at,1,10)) FROM raw_intel_items"
            ).fetchone()
            base["raw_count"] = int(r[0] or 0)
            base["min_date"] = str(r[1]) if r[1] else None
            base["max_date"] = str(r[2]) if r[2] else None
        if _table_exists(conn, "atomic_facts"):
            r = conn.execute("SELECT COUNT(*) FROM atomic_facts").fetchone()
            base["fact_count"] = int(r[0] or 0)
            mrows = conn.execute(
                "SELECT DISTINCT substr(published_at,1,7) AS ym FROM atomic_facts "
                "WHERE published_at IS NOT NULL AND length(published_at) >= 7 ORDER BY ym ASC"
            ).fetchall()
            base["fact_months"] = [str(m[0]) for m in mrows if _YM_RE.fullmatch(str(m[0]))]
        if _table_exists(conn, "rolling_wind_state"):
            base["has_rolling"] = True
            rrows = conn.execute(
                "SELECT DISTINCT as_of_month FROM rolling_wind_state ORDER BY as_of_month ASC"
            ).fetchall()
            base["rolling_months"] = [str(m[0]) for m in rrows if _YM_RE.fullmatch(str(m[0]))]
        if _table_exists(conn, "emerging_theme_registry"):
            base["has_emerging"] = True
            er = conn.execute("SELECT COUNT(*) FROM emerging_theme_registry").fetchone()
            base["emerging_count"] = int(er[0] or 0)
    except sqlite3.OperationalError as exc:
        base["read_error"] = f"{type(exc).__name__}"
    finally:
        conn.close()
    return base


def list_intel_databases(config: AppConfig) -> list[dict[str, Any]]:
    """List live DB plus all whitelisted top-level lab intel SQLite DBs."""
    items: list[dict[str, Any]] = []
    live_path = (config.curated_kb_dir / "intel_hub.sqlite").resolve()
    items.append(_inspect_db_summary("live", live_path, is_lab=False, label="实盘情报库 (live)"))
    lab_root = _lab_dir(config)
    if lab_root.is_dir():
        for entry in sorted(lab_root.iterdir()):
            if entry.is_symlink() or not entry.is_file():
                continue
            if not _LAB_DB_RE.fullmatch(entry.name):
                continue
            label = _KNOWN_LAB_LABELS.get(entry.name, f"实验库 ({entry.name})")
            items.append(_inspect_db_summary(f"lab:{entry.name}", entry.resolve(), is_lab=True, label=label))
    return items


def _slug_display(layer: str, slug: str) -> str:
    if layer == "exogenous":
        return EXOGENOUS_LABELS_ZH.get(slug, EXOGENOUS_RADARS.get(slug, slug))
    return TRACK_LABELS_ZH.get(slug, INVESTABLE_TRACKS.get(slug, slug))


def get_intel_board(
    config: AppConfig,
    db_id: str = "live",
    *,
    month: str | None = None,
    start_month: str | None = None,
    end_month: str | None = None,
) -> dict[str, Any]:
    """Return read-only rolling EWMA matrix plus single-month atomic_facts aggregation."""
    norm_id, db_path, is_lab = resolve_whitelisted_intel_db(config, db_id)
    conn = _open_ro(db_path)
    if conn is None:
        return {
            "db_id": norm_id, "is_lab": is_lab, "exists": False,
            "months": [], "selected_month": None, "has_rolling": False,
            "rolling_tracks": [], "rolling_exogenous": [],
            "monthly_tracks": [], "monthly_exogenous": [],
        }
    try:
        rolling_months: list[str] = []
        rolling_rows: list[dict[str, Any]] = []
        has_rolling = _table_exists(conn, "rolling_wind_state")
        if has_rolling:
            clauses: list[str] = []
            params: list[Any] = []
            if start_month and _YM_RE.fullmatch(start_month.strip()):
                clauses.append("as_of_month >= ?")
                params.append(start_month.strip())
            if end_month and _YM_RE.fullmatch(end_month.strip()):
                clauses.append("as_of_month <= ?")
                params.append(end_month.strip())
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            raw = conn.execute(
                f"SELECT * FROM rolling_wind_state {where_sql} ORDER BY as_of_month ASC, entity_layer ASC, wind_slug ASC",
                params,
            ).fetchall()
            rolling_rows = [dict(r) for r in raw]
            rolling_months = sorted({str(r["as_of_month"]) for r in rolling_rows})

        fact_months: list[str] = []
        if _table_exists(conn, "atomic_facts"):
            mrows = conn.execute(
                "SELECT DISTINCT substr(published_at,1,7) AS ym FROM atomic_facts "
                "WHERE published_at IS NOT NULL AND length(published_at) >= 7 ORDER BY ym ASC"
            ).fetchall()
            fact_months = [str(m[0]) for m in mrows if _YM_RE.fullmatch(str(m[0]))]

        all_months = sorted(set(rolling_months) | set(fact_months))
        sel_month = month.strip() if (month and _YM_RE.fullmatch(month.strip())) else (
            rolling_months[-1] if rolling_months else (fact_months[-1] if fact_months else None)
        )

        # Build rolling matrix grouped by layer/slug
        def _build_matrix(layer: str) -> list[dict[str, Any]]:
            grouped: dict[str, dict[str, dict[str, Any]]] = {}
            for r in rolling_rows:
                if str(r["entity_layer"]) != layer:
                    continue
                slug = str(r["wind_slug"])
                grouped.setdefault(slug, {})[str(r["as_of_month"])] = {
                    "as_of_month": str(r["as_of_month"]),
                    "ewma_net": round(float(r["ewma_net"]), 1),
                    "ewma_tw": round(float(r["ewma_tw"]), 1),
                    "ewma_hw": round(float(r["ewma_hw"]), 1),
                    "ewma_tier": str(r["ewma_tier"]),
                    "raw_tw": r["raw_tw"],
                    "raw_hw": r["raw_hw"],
                    "raw_net": r["raw_net"],
                    "momentum_delta": round(float(r["momentum_delta"]), 1),
                    "streak_months": int(r["streak_months"]),
                    "coverage_gap": int(r["coverage_gap"]),
                    "is_partial_month": int(r["is_partial_month"]),
                    "rolling_sources_3m": int(r["rolling_sources_3m"]),
                }
            out = []
            for slug, cells in grouped.items():
                latest_m = max(cells.keys())
                out.append({
                    "entity_layer": layer,
                    "wind_slug": slug,
                    "label_zh": _slug_display(layer, slug),
                    "latest_month": latest_m,
                    "latest": cells[latest_m],
                    "cells": cells,
                })
            out.sort(key=lambda x: (-float(x["latest"]["ewma_net"]), x["wind_slug"]))
            return out

        # Single-month aggregation directly from atomic_facts (works for labs without rolling)
        monthly_tracks: list[dict[str, Any]] = []
        monthly_exog: list[dict[str, Any]] = []
        if sel_month and _table_exists(conn, "atomic_facts"):
            agg = conn.execute(
                """
                SELECT entity_layer, wind_slug,
                       SUM(CASE WHEN direction_for_wind='tailwind' THEN 1 ELSE 0 END) AS tw,
                       SUM(CASE WHEN direction_for_wind='headwind' THEN 1 ELSE 0 END) AS hw,
                       SUM(CASE WHEN direction_for_wind='neutral' THEN 1 ELSE 0 END) AS neu,
                       COUNT(*) AS total,
                       COUNT(DISTINCT source_provider) AS sources
                FROM atomic_facts
                WHERE substr(published_at, 1, 7) = ? AND entity_layer IN ('track', 'exogenous')
                GROUP BY entity_layer, wind_slug
                ORDER BY total DESC, wind_slug ASC
                """,
                (sel_month,),
            ).fetchall()
            for row in agg:
                layer = str(row["entity_layer"])
                slug = str(row["wind_slug"])
                item = {
                    "entity_layer": layer,
                    "wind_slug": slug,
                    "label_zh": _slug_display(layer, slug),
                    "tailwind_count": int(row["tw"] or 0),
                    "headwind_count": int(row["hw"] or 0),
                    "neutral_count": int(row["neu"] or 0),
                    "total_count": int(row["total"] or 0),
                    "source_count": int(row["sources"] or 0),
                }
                if layer == "exogenous":
                    monthly_exog.append(item)
                else:
                    monthly_tracks.append(item)

        return {
            "db_id": norm_id,
            "is_lab": is_lab,
            "exists": True,
            "has_rolling": has_rolling and bool(rolling_months),
            "months": all_months,
            "rolling_months": rolling_months,
            "selected_month": sel_month,
            "rolling_tracks": _build_matrix("track"),
            "rolling_exogenous": _build_matrix("exogenous"),
            "monthly_tracks": monthly_tracks,
            "monthly_exogenous": monthly_exog,
        }
    finally:
        conn.close()


def list_intel_items(
    config: AppConfig,
    db_id: str = "live",
    *,
    tab: str = "facts",
    status: str | None = None,
    slug: str | None = None,
    source: str | None = None,
    start_date: str | None = None,
    end_date: str | None = None,
    q: str | None = None,
    limit: int = 100,
    offset: int = 0,
) -> dict[str, Any]:
    """Read-only filtered list of atomic_facts or raw_intel_items (with status/source facets)."""
    norm_id, db_path, is_lab = resolve_whitelisted_intel_db(config, db_id)
    eff_tab = "raw" if str(tab).strip().lower() == "raw" else "facts"
    eff_limit = max(1, min(200, int(limit)))
    eff_offset = max(0, int(offset))
    conn = _open_ro(db_path)
    if conn is None:
        return {"db_id": norm_id, "is_lab": is_lab, "tab": eff_tab, "total": 0, "items": [], "facets": {}}
    try:
        facets: dict[str, Any] = {}
        if _table_exists(conn, "raw_intel_items"):
            st_rows = conn.execute(
                "SELECT triage_status, COUNT(*) FROM raw_intel_items GROUP BY triage_status"
            ).fetchall()
            src_rows = conn.execute(
                "SELECT source_provider, COUNT(*) FROM raw_intel_items GROUP BY source_provider ORDER BY source_provider"
            ).fetchall()
            facets["statuses"] = {str(r[0]): int(r[1]) for r in st_rows}
            facets["sources"] = {str(r[0]): int(r[1]) for r in src_rows}

        clauses: list[str] = []
        params: list[Any] = []
        if start_date and start_date.strip():
            clauses.append(f"{'f.' if eff_tab == 'facts' else ''}published_at >= ?")
            params.append(start_date.strip()[:10])
        if end_date and end_date.strip():
            clauses.append(f"{'f.' if eff_tab == 'facts' else ''}published_at <= ?")
            params.append(end_date.strip()[:10] + "Z")
        if source and source.strip():
            clauses.append(f"{'f.' if eff_tab == 'facts' else ''}source_provider = ?")
            params.append(source.strip())
        kw = (q or "").strip()

        if eff_tab == "raw":
            if not _table_exists(conn, "raw_intel_items"):
                return {"db_id": norm_id, "is_lab": is_lab, "tab": "raw", "total": 0, "items": [], "facets": facets}
            if status and status.strip() in TRIAGE_STATUSES:
                clauses.append("triage_status = ?")
                params.append(status.strip())
            if kw:
                clauses.append("(title LIKE ? OR body_text LIKE ? OR COALESCE(discard_reason,'') LIKE ?)")
                like = f"%{kw}%"
                params.extend([like, like, like])
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            total = int(conn.execute(f"SELECT COUNT(*) FROM raw_intel_items {where_sql}", params).fetchone()[0])
            rows = conn.execute(
                f"""
                SELECT item_id, source_provider, source_grade, substr(published_at,1,10) AS published_at,
                       title, url, substr(body_text,1,280) AS excerpt, engagement_score,
                       triage_status, discard_reason
                FROM raw_intel_items {where_sql}
                ORDER BY published_at DESC, item_id ASC
                LIMIT ? OFFSET ?
                """,
                [*params, eff_limit, eff_offset],
            ).fetchall()
            return {"db_id": norm_id, "is_lab": is_lab, "tab": "raw", "total": total, "items": [dict(r) for r in rows], "facets": facets}

        if not _table_exists(conn, "atomic_facts"):
            return {"db_id": norm_id, "is_lab": is_lab, "tab": "facts", "total": 0, "items": [], "facets": facets}
        slug_val = (slug or "").strip()
        if slug_val:
            clauses.append("(f.wind_slug = ? OR f.emerging_theme_tag = ? OR f.affected_tracks_json LIKE ?)")
            params.extend([slug_val, slug_val, f'%"{slug_val}"%'])
        if kw:
            clauses.append("(f.one_line_fact LIKE ? OR COALESCE(r.title,'') LIKE ? OR f.wind_slug LIKE ? OR f.emerging_theme_tag LIKE ?)")
            like = f"%{kw}%"
            params.extend([like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        total = int(conn.execute(
            f"SELECT COUNT(*) FROM atomic_facts f LEFT JOIN raw_intel_items r ON f.item_id = r.item_id {where_sql}",
            params,
        ).fetchone()[0])
        rows = conn.execute(
            f"""
            SELECT f.fact_id, f.item_id, f.source_provider, f.source_grade,
                   substr(f.published_at,1,10) AS published_at, f.one_line_fact,
                   f.entity_layer, f.signal_dimension, f.direction_for_wind,
                   f.materiality_tier, f.impact_scope, f.wind_slug, f.wind_label,
                   f.emerging_theme_tag, f.affected_tracks_json, f.novelty_tier,
                   COALESCE(NULLIF(f.url,''), r.url, '') AS url, r.title AS raw_title
            FROM atomic_facts f
            LEFT JOIN raw_intel_items r ON f.item_id = r.item_id
            {where_sql}
            ORDER BY f.published_at DESC, f.fact_id ASC
            LIMIT ? OFFSET ?
            """,
            [*params, eff_limit, eff_offset],
        ).fetchall()
        items = []
        for row in rows:
            d = dict(row)
            try:
                d["affected_tracks"] = json.loads(str(d.pop("affected_tracks_json", "[]") or "[]"))
            except json.JSONDecodeError:
                d["affected_tracks"] = []
            items.append(d)
        return {"db_id": norm_id, "is_lab": is_lab, "tab": "facts", "total": total, "items": items, "facets": facets}
    finally:
        conn.close()


def list_emerging_themes_ro(config: AppConfig, db_id: str = "live") -> dict[str, Any]:
    """Read-only list of emerging_theme_registry entries with atomic_facts hit counts."""
    norm_id, db_path, is_lab = resolve_whitelisted_intel_db(config, db_id)
    tracks = [{"slug": k, "label_zh": TRACK_LABELS_ZH.get(k, v)} for k, v in INVESTABLE_TRACKS.items()]
    conn = _open_ro(db_path)
    if conn is None:
        return {"db_id": norm_id, "is_lab": is_lab, "entries": [], "tracks": tracks, "has_table": False}
    try:
        fact_counts: dict[str, int] = {}
        if _table_exists(conn, "atomic_facts"):
            for r in conn.execute(
                "SELECT emerging_theme_tag, COUNT(*) FROM atomic_facts "
                "WHERE emerging_theme_tag IS NOT NULL AND emerging_theme_tag != '' GROUP BY emerging_theme_tag"
            ).fetchall():
                fact_counts[str(r[0]).strip().lower()] = int(r[1])
        if not _table_exists(conn, "emerging_theme_registry"):
            return {"db_id": norm_id, "is_lab": is_lab, "entries": [], "tracks": tracks, "has_table": False}
        rows = conn.execute(
            "SELECT * FROM emerging_theme_registry ORDER BY last_seen_month DESC, windows_seen DESC, canonical_tag ASC"
        ).fetchall()
        entries: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            for jk, ok in (("aliases_json", "aliases"), ("seen_months_json", "seen_months")):
                try:
                    d[ok] = json.loads(str(d.pop(jk, "[]") or "[]"))
                except json.JSONDecodeError:
                    d[ok] = []
            canon = str(d["canonical_tag"]).strip().lower()
            hits = fact_counts.get(canon, 0) + sum(
                fact_counts.get(str(al).strip().lower(), 0) for al in d["aliases"]
            )
            d["fact_count"] = hits
            entries.append(d)
        return {"db_id": norm_id, "is_lab": is_lab, "entries": entries, "tracks": tracks, "has_table": True}
    finally:
        conn.close()


def merge_emerging_alias(
    config: AppConfig,
    db_id: str,
    *,
    canonical_tag: str,
    alias_tag: str,
    display_label: str | None = None,
) -> dict[str, Any]:
    norm_id, db_path, _ = resolve_whitelisted_intel_db(config, db_id)
    return merge_emerging_alias_op(
        norm_id, db_path, canonical_tag=canonical_tag, alias_tag=alias_tag, display_label=display_label
    )


def update_emerging_status(
    config: AppConfig,
    db_id: str,
    *,
    canonical_tag: str,
    status: str,
    promoted_track_slug: str | None = None,
) -> dict[str, Any]:
    norm_id, db_path, _ = resolve_whitelisted_intel_db(config, db_id)
    return update_emerging_status_op(
        norm_id, db_path, canonical_tag=canonical_tag, status=status, promoted_track_slug=promoted_track_slug
    )


def ingest_manual_article(
    config: AppConfig,
    db_id: str,
    *,
    title: str,
    body_text: str,
    published_at: str,
    url: str = "",
    source_grade: str = "B",
    source_label: str = "manual_drop",
) -> dict[str, Any]:
    norm_id, db_path, _ = resolve_whitelisted_intel_db(config, db_id)
    return ingest_manual_article_op(
        norm_id, db_path, title=title, body_text=body_text, published_at=published_at,
        url=url, source_grade=source_grade, source_label=source_label,
    )


def run_historical_backfill_month(
    config: AppConfig,
    db_id: str,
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
    norm_id, db_path, is_lab = resolve_whitelisted_intel_db(config, db_id)
    return run_historical_backfill_op(
        config, norm_id, db_path, is_lab, year_month=year_month, sources=sources,
        with_ai=with_ai, max_per_source=max_per_source, recompute_rolling=recompute_rolling,
        progress_cb=progress_cb, adapters_override=adapters_override, llm_client=llm_client,
    )


__all__ = [
    "AVAILABLE_INTEL_SOURCES",
    "EXOGENOUS_LABELS_ZH",
    "TRACK_LABELS_ZH",
    "get_blind_eval_detail",
    "get_intel_board",
    "ingest_manual_article",
    "list_available_sources",
    "list_blind_eval_runs",
    "list_emerging_themes_ro",
    "list_intel_databases",
    "list_intel_items",
    "merge_emerging_alias",
    "resolve_whitelisted_intel_db",
    "run_historical_backfill_month",
    "update_emerging_status",
]
