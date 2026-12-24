"""Isolated lab workspace bootstrap, read-only seeding, and L0 ticker ingestion."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig, init_workspace, validate_ticker
from modules.core_store.manifest import atomic_write_text
from modules.market_ingestor.ingestor import ingest_market_tickers
from modules.metrics_engine.engine import compute_tickers_metrics
from modules.sec_ingestor.ingestor import DEFAULT_FORM_LIMITS, ingest_tickers

from .config import (
    ALL_LAB_TICKERS,
    CHECKPOINTS,
    DEFAULT_LAB_DIR_NAME,
    EXISTING_PROD_TICKERS,
    NEW_LAB_TICKERS,
    UNLISTED_INTEL_ENTITIES,
    build_lab_config,
    resolve_lab_root,
)

_SEED_TABLES: tuple[str, ...] = (
    "companies",
    "financial_periods",
    "valuation_snapshots",
    "insider_trades",
)


def compute_prod_fingerprint(prod_data_dir: Path, *, exclude_dir_name: str = DEFAULT_LAB_DIR_NAME) -> str:
    """Hash (rel_path, size, mtime_ns) of production data_dir excluding the isolated lab dir."""
    snap: dict[str, tuple[int, int]] = {}
    root = prod_data_dir.resolve()
    if not root.is_dir():
        return hashlib.sha256(b"{}").hexdigest()
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if exclude_dir_name and rel.parts and rel.parts[0] == exclude_dir_name:
            continue
        if not path.is_file() or path.name.endswith(".sqlite-shm"):
            continue
        try:
            st = path.stat()
            if path.name.endswith(".sqlite-wal") and st.st_size == 0:
                continue
            snap[rel.as_posix()] = (st.st_size, st.st_mtime_ns)
        except OSError:
            continue
    payload = json.dumps(snap, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _open_ro_sqlite(db_path: Path) -> sqlite3.Connection:
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_symlink(link_path: Path, target_path: Path) -> str:
    resolved_target = target_path.resolve()
    if not resolved_target.exists():
        return "missing_target"
    if link_path.is_symlink():
        if link_path.resolve() == resolved_target:
            return "unchanged"
        link_path.unlink()
    elif link_path.exists():
        return "skipped_existing_real_path"
    link_path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(resolved_target, link_path)
    return "linked"


def _seed_existing_tickers_from_prod(
    prod_config: AppConfig,
    lab_config: AppConfig,
    tickers: tuple[str, ...],
) -> dict[str, Any]:
    if not prod_config.metrics_db_path.is_file():
        raise FileNotFoundError(f"Production metrics DB not found: {prod_config.metrics_db_path}")

    prod_conn = _open_ro_sqlite(prod_config.metrics_db_path)
    lab_conn = sqlite3.connect(str(lab_config.metrics_db_path), timeout=15.0)
    lab_conn.execute("PRAGMA foreign_keys = ON")
    copied_counts: dict[str, int] = {t: 0 for t in _SEED_TABLES}
    seeded_tickers: list[str] = []
    missing_tickers: list[str] = []
    try:
        lab_conn.execute("BEGIN")
        for raw_t in tickers:
            t = validate_ticker(raw_t)
            comp_row = prod_conn.execute(
                "SELECT * FROM companies WHERE ticker = ?", (t,)
            ).fetchone()
            if comp_row is None:
                missing_tickers.append(t)
                continue
            seeded_tickers.append(t)
            for table in _SEED_TABLES:
                if table == "companies":
                    rows = [comp_row]
                else:
                    rows = prod_conn.execute(
                        f"SELECT * FROM {table} WHERE ticker = ?", (t,)
                    ).fetchall()
                if not rows:
                    continue
                cols = [c for c in rows[0].keys() if c != "id"]
                placeholders = ", ".join("?" for _ in cols)
                col_list = ", ".join(cols)
                sql = f"INSERT OR REPLACE INTO {table} ({col_list}) VALUES ({placeholders})"
                lab_conn.executemany(sql, [tuple(r[c] for c in cols) for r in rows])
                copied_counts[table] += len(rows)
        lab_conn.commit()
    except Exception:
        lab_conn.rollback()
        raise
    finally:
        prod_conn.close()
        lab_conn.close()

    symlinks: dict[str, str] = {}
    for raw_t in seeded_tickers:
        t = validate_ticker(raw_t)
        symlinks[t] = _ensure_symlink(
            lab_config.raw_vault_dir / t,
            prod_config.raw_vault_dir / t,
        )
    sec_map_src = prod_config.raw_vault_dir / "_sec_company_tickers.json"
    if sec_map_src.is_file():
        symlinks["_sec_company_tickers.json"] = _ensure_symlink(
            lab_config.raw_vault_dir / "_sec_company_tickers.json",
            sec_map_src,
        )

    return {
        "seeded_tickers": seeded_tickers,
        "missing_tickers": missing_tickers,
        "copied_rows": copied_counts,
        "symlinks": symlinks,
    }


def bootstrap_lab_workspace(
    prod_config: AppConfig,
    *,
    lab_root: Path | None = None,
    existing_tickers: tuple[str, ...] = EXISTING_PROD_TICKERS,
) -> dict[str, Any]:
    """Initialize isolated data/_cycle_lab/ workspace and seed existing 7 tickers read-only."""
    before_fp = compute_prod_fingerprint(prod_config.data_dir)
    lab_cfg = build_lab_config(prod_config, lab_root=lab_root)
    init_workspace(lab_cfg)

    seed_report = _seed_existing_tickers_from_prod(prod_config, lab_cfg, existing_tickers)
    manifest = {
        "lab_name": "2017-2026 AI Cycle Lab",
        "slice": "3.0-S1",
        "existing_prod_tickers": list(existing_tickers),
        "new_lab_tickers": list(NEW_LAB_TICKERS),
        "all_lab_tickers": list(ALL_LAB_TICKERS),
        "unlisted_intel_entities": list(UNLISTED_INTEL_ENTITIES),
        "checkpoints": [
            {
                "checkpoint_id": cp.checkpoint_id,
                "as_of": cp.as_of,
                "phase": cp.phase,
                "polarity": cp.polarity,
                "description": cp.description,
            }
            for cp in CHECKPOINTS
        ],
    }
    atomic_write_text(
        resolve_lab_root(prod_config, lab_root) / "lab_manifest.json",
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
    )
    after_fp = compute_prod_fingerprint(prod_config.data_dir)
    return {
        "status": "ok",
        "lab_root": str(resolve_lab_root(prod_config, lab_root)),
        "prod_data_untouched": before_fp == after_fp,
        "seed": seed_report,
    }


def ingest_new_lab_tickers(
    prod_config: AppConfig,
    *,
    tickers: list[str] | tuple[str, ...] = NEW_LAB_TICKERS,
    lab_root: Path | None = None,
    min_year: int = 2014,
    force_sec: bool = False,
    form_limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Ingest SEC filings, 10y Yahoo daily bars, and deterministic metrics strictly into lab dir."""
    norm_tickers = [validate_ticker(t) for t in tickers]
    if not norm_tickers:
        raise ValueError("tickers must be non-empty")
    overlap = sorted(set(norm_tickers) & set(EXISTING_PROD_TICKERS))
    if overlap:
        raise ValueError(
            f"Refusing to re-ingest symlinked production tickers inside lab: {', '.join(overlap)}"
        )

    before_fp = compute_prod_fingerprint(prod_config.data_dir)
    lab_cfg = build_lab_config(prod_config, lab_root=lab_root)
    init_workspace(lab_cfg)

    sec_summary = ingest_tickers(
        lab_cfg,
        norm_tickers,
        form_limits=form_limits or DEFAULT_FORM_LIMITS,
        force=force_sec,
    )
    # Must stay "10y" so quote_history_10y.json matches virtual_clock.pit_reader contract
    mkt_summary = ingest_market_tickers(lab_cfg, norm_tickers, range_str="10y")
    met_summary = compute_tickers_metrics(lab_cfg, norm_tickers, min_year=min_year)

    after_fp = compute_prod_fingerprint(prod_config.data_dir)
    overall = (
        "success"
        if sec_summary.get("overall_status") == "success"
        and mkt_summary.get("overall_status") == "success"
        and met_summary.get("overall_status") == "success"
        else "partial"
    )
    return {
        "status": overall,
        "lab_root": str(resolve_lab_root(prod_config, lab_root)),
        "tickers": norm_tickers,
        "prod_data_untouched": before_fp == after_fp,
        "sec_status": sec_summary.get("overall_status"),
        "market_status": mkt_summary.get("overall_status"),
        "metrics_status": met_summary.get("overall_status"),
        "sec": sec_summary,
        "market": mkt_summary,
        "metrics": met_summary,
    }


def get_lab_status(prod_config: AppConfig, *, lab_root: Path | None = None) -> dict[str, Any]:
    """Summarize isolated lab DB and raw-vault readiness across all 12+3 cohort entities."""
    root = resolve_lab_root(prod_config, lab_root)
    lab_cfg = build_lab_config(prod_config, lab_root=lab_root)
    if not lab_cfg.metrics_db_path.is_file():
        return {
            "initialized": False,
            "lab_root": str(root),
            "tickers": [],
            "unlisted_intel_entities": list(UNLISTED_INTEL_ENTITIES),
        }

    conn = _open_ro_sqlite(lab_cfg.metrics_db_path)
    try:
        rows = conn.execute(
            """
            SELECT c.ticker, c.company_name, c.archetype,
                   MIN(f.filing_date) AS min_filing_date,
                   MAX(f.filing_date) AS max_filing_date,
                   COUNT(f.period_end_date) AS period_count
            FROM companies c
            LEFT JOIN financial_periods f ON c.ticker = f.ticker
            GROUP BY c.ticker
            ORDER BY c.ticker
            """
        ).fetchall()
    finally:
        conn.close()

    by_ticker: dict[str, dict[str, Any]] = {}
    for r in rows:
        t = str(r["ticker"])
        hist_path = lab_cfg.raw_vault_dir / t / "market" / "quote_history_10y.json"
        bars_range: dict[str, Any] = {"present": False, "first_date": None, "last_date": None, "bar_count": 0}
        if hist_path.is_file():
            try:
                doc = json.loads(hist_path.read_text(encoding="utf-8"))
                bars = doc.get("daily_bars") if isinstance(doc, dict) else []
                if isinstance(bars, list) and bars:
                    bars_range = {
                        "present": True,
                        "first_date": bars[0].get("date"),
                        "last_date": bars[-1].get("date"),
                        "bar_count": len(bars),
                    }
            except (OSError, json.JSONDecodeError):
                pass
        by_ticker[t] = {
            "ticker": t,
            "company_name": r["company_name"],
            "archetype": r["archetype"],
            "source_origin": "prod_seeded" if t in EXISTING_PROD_TICKERS else "lab_ingested",
            "raw_vault_is_symlink": (lab_cfg.raw_vault_dir / t).is_symlink(),
            "period_count": int(r["period_count"]),
            "min_filing_date": r["min_filing_date"],
            "max_filing_date": r["max_filing_date"],
            "market_10y": bars_range,
        }

    missing = [t for t in ALL_LAB_TICKERS if t not in by_ticker]
    return {
        "initialized": True,
        "lab_root": str(root),
        "ready_count": len(ALL_LAB_TICKERS) - len(missing),
        "expected_count": len(ALL_LAB_TICKERS),
        "missing_tickers": missing,
        "tickers": [by_ticker[t] for t in ALL_LAB_TICKERS if t in by_ticker],
        "unlisted_intel_entities": list(UNLISTED_INTEL_ENTITIES),
    }
