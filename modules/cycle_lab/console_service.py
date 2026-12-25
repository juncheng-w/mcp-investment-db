"""L0 read-only console query facade for isolated 2017-2026 Cycle Lab PoT slices.

Strict guarantees:
  - L0-isolated (zero LLM, zero logic_vcs/web_console/mcp_server imports, zero 04_owner_notes/).
  - Pure ?mode=ro SQLite reads on data/_cycle_lab/02_metrics_db/metrics.sqlite.
  - Strict Point-in-Time visibility: effective_first_filing_date <= as_of and price_date <= as_of.
  - Never returns server absolute filesystem paths.
"""

from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.core_store import AppConfig, validate_ticker

from .config import ALL_LAB_TICKERS, CHECKPOINTS, UNLISTED_INTEL_ENTITIES, resolve_lab_root
from .first_filed import load_first_filed_map

_FIRST_FILED_CACHE: dict[tuple[str, str, int, int], dict[tuple[str, str], str]] = {}
_PRICE_BARS_CACHE: dict[tuple[str, int, int], list[tuple[str, float]]] = {}


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file() or db_path.is_symlink():
        return None
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _get_first_filed_cached(db_path: Path, ticker: str) -> dict[tuple[str, str], str]:
    try:
        st = db_path.stat()
    except OSError:
        return {}
    key = (str(db_path.resolve()), ticker, st.st_mtime_ns, st.st_size)
    hit = _FIRST_FILED_CACHE.get(key)
    if hit is not None:
        return hit
    mapping = load_first_filed_map(db_path, ticker)
    if len(_FIRST_FILED_CACHE) > 128:
        _FIRST_FILED_CACHE.clear()
    _FIRST_FILED_CACHE[key] = mapping
    return mapping


def _load_daily_bars_cached(lab_root: Path, ticker: str) -> list[tuple[str, float]]:
    hist_path = lab_root / "01_raw_vault" / ticker / "market" / "quote_history_10y.json"
    if not hist_path.is_file():
        return []
    try:
        st = hist_path.stat()
    except OSError:
        return []
    key = (str(hist_path.resolve()), st.st_mtime_ns, st.st_size)
    hit = _PRICE_BARS_CACHE.get(key)
    if hit is not None:
        return hit
    try:
        doc = json.loads(hist_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    bars = doc.get("daily_bars") if isinstance(doc, dict) else None
    if not isinstance(bars, list):
        return []
    parsed: list[tuple[str, float]] = []
    for b in bars:
        if not isinstance(b, dict):
            continue
        bd = b.get("date")
        bc = b.get("close")
        if not isinstance(bd, str) or bc is None:
            continue
        try:
            cf = float(bc)
        except (TypeError, ValueError):
            continue
        if math.isfinite(cf):
            parsed.append((bd[:10], cf))
    parsed.sort(key=lambda x: x[0])
    if len(_PRICE_BARS_CACHE) > 64:
        _PRICE_BARS_CACHE.clear()
    _PRICE_BARS_CACHE[key] = parsed
    return parsed


def _downsample(points: list[dict[str, Any]], max_points: int = 120) -> list[dict[str, Any]]:
    if len(points) <= max_points:
        return points
    step = (len(points) - 1) / float(max_points - 1)
    idxs = sorted({round(i * step) for i in range(max_points)})
    return [points[i] for i in idxs]


def _pick_latest_price_pit(bars: list[tuple[str, float]], as_of: str) -> tuple[float | None, str | None]:
    best: tuple[str, float] | None = None
    for d, c in bars:
        if d > as_of:
            break
        best = (d, c)
    return (round(best[1], 4), best[0]) if best else (None, None)


def get_cycle_lab_overview(config: AppConfig, *, lab_root: Path | None = None) -> dict[str, Any]:
    """Return Cycle Lab metadata, 8 checkpoint definitions, ticker counts, and audit filenames."""
    root = resolve_lab_root(config, lab_root)
    db_path = root / "02_metrics_db" / "metrics.sqlite"
    exists = db_path.is_file() and not db_path.is_symlink()

    db_tickers: list[str] = []
    period_counts: dict[str, int] = {}
    read_error: str | None = None
    conn = _open_ro(db_path)
    if conn is not None:
        try:
            db_tickers = [str(r[0]) for r in conn.execute("SELECT ticker FROM companies ORDER BY ticker").fetchall()]
            for r in conn.execute("SELECT ticker, COUNT(*) FROM financial_periods GROUP BY ticker").fetchall():
                period_counts[str(r[0])] = int(r[1])
        except sqlite3.OperationalError as exc:
            read_error = type(exc).__name__
        finally:
            conn.close()

    manifest_summary: dict[str, Any] = {}
    manifest_path = root / "lab_manifest.json"
    if manifest_path.is_file() and not manifest_path.is_symlink():
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                manifest_summary = {
                    k: raw[k] for k in ("created_at", "updated_at", "prod_data_untouched", "seeded_tickers", "ingested_tickers")
                    if k in raw
                }
        except (OSError, json.JSONDecodeError):
            pass

    audits: list[dict[str, Any]] = []
    audits_dir = root / "audits"
    if audits_dir.is_dir():
        for entry in sorted(audits_dir.iterdir()):
            if entry.is_symlink() or not entry.is_file() or entry.suffix != ".json":
                continue
            item: dict[str, Any] = {"name": entry.name, "size_kb": round(entry.stat().st_size / 1024, 1)}
            try:
                doc = json.loads(entry.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    item["status"] = doc.get("status")
                    item["leak_count"] = len(doc.get("leak_violations") or [])
                    item["prod_data_untouched"] = doc.get("prod_data_untouched")
            except (OSError, json.JSONDecodeError):
                pass
            audits.append(item)

    return {
        "exists": exists,
        "read_error": read_error,
        "tickers": db_tickers or list(ALL_LAB_TICKERS),
        "period_counts": period_counts,
        "checkpoints": [asdict(cp) for cp in CHECKPOINTS],
        "unlisted_entities": list(UNLISTED_INTEL_ENTITIES),
        "manifest": manifest_summary,
        "audits": audits,
    }


def _safe_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def get_cycle_lab_slice(
    config: AppConfig,
    *,
    as_of: str,
    ticker: str | None = None,
    lab_root: Path | None = None,
) -> dict[str, Any]:
    """Return strict Point-in-Time financial snapshot for all lab tickers plus optional ticker series."""
    cutoff = str(as_of or "").strip()[:10]
    date.fromisoformat(cutoff)

    root = resolve_lab_root(config, lab_root)
    db_path = root / "02_metrics_db" / "metrics.sqlite"
    conn = _open_ro(db_path)
    if conn is None:
        return {"exists": False, "as_of": cutoff, "rows": [], "detail": None}

    focus_ticker = validate_ticker(ticker) if (ticker and ticker.strip()) else None
    try:
        db_tickers = [str(r[0]) for r in conn.execute("SELECT ticker FROM companies ORDER BY ticker").fetchall()]
        if focus_ticker and focus_ticker not in db_tickers:
            raise ValueError(f"Ticker {focus_ticker!r} not found in cycle lab DB")

        rows: list[dict[str, Any]] = []
        detail: dict[str, Any] | None = None
        for t in db_tickers:
            fmap = _get_first_filed_cached(db_path, t)
            fin_rows = conn.execute(
                "SELECT * FROM financial_periods WHERE ticker = ? ORDER BY period_end_date DESC",
                (t,),
            ).fetchall()
            visible: list[dict[str, Any]] = []
            excluded_future = 0
            for raw in fin_rows:
                rd = dict(raw)
                key = (str(rd.get("period_type") or ""), str(rd.get("period_end_date") or ""))
                ff = fmap.get(key) or (str(rd.get("filing_date"))[:10] if rd.get("filing_date") else None)
                p_end = str(rd.get("period_end_date") or "")[:10]
                if not ff or ff > cutoff or (p_end and p_end > cutoff):
                    excluded_future += 1
                    continue
                rd["effective_first_filing_date"] = ff
                visible.append(rd)

            q_rows = [r for r in visible if r.get("period_type") == "quarterly"]
            latest_q = (
                max(q_rows, key=lambda r: (str(r.get("period_end_date") or ""), str(r.get("effective_first_filing_date") or "")))
                if q_rows
                else (visible[0] if visible else None)
            )
            bars = _load_daily_bars_cached(root, t)
            price, price_date = _pick_latest_price_pit(bars, cutoff)
            rows.append({
                "ticker": t,
                "visible_periods": len(visible),
                "excluded_future_filed": excluded_future,
                "latest_period_end_date": latest_q.get("period_end_date") if latest_q else None,
                "latest_filing_date": latest_q.get("effective_first_filing_date") if latest_q else None,
                "latest_period_type": latest_q.get("period_type") if latest_q else None,
                "revenue": _safe_float(latest_q.get("revenue")) if latest_q else None,
                "gross_margin": _safe_float(latest_q.get("gross_margin")) if latest_q else None,
                "operating_margin": _safe_float(latest_q.get("operating_margin")) if latest_q else None,
                "roic": _safe_float(latest_q.get("roic")) if latest_q else None,
                "dio": _safe_float(latest_q.get("dio")) if latest_q else None,
                "capex_to_dep": _safe_float(latest_q.get("capex_to_dep")) if latest_q else None,
                "fcf_standard": _safe_float(latest_q.get("fcf_standard")) if latest_q else None,
                "latest_price": price,
                "latest_price_date": price_date,
            })

            if focus_ticker == t:
                q_asc = sorted(q_rows, key=lambda r: str(r.get("period_end_date") or ""))
                price_pts = [{"date": d, "close": round(c, 4)} for d, c in bars if d <= cutoff]
                detail = {
                    "ticker": t,
                    "as_of": cutoff,
                    "price_series": _downsample(price_pts, 120),
                    "quarterly_series": [
                        {
                            "period_end_date": r.get("period_end_date"),
                            "effective_first_filing_date": r.get("effective_first_filing_date"),
                            "revenue": _safe_float(r.get("revenue")),
                            "gross_margin": _safe_float(r.get("gross_margin")),
                            "operating_margin": _safe_float(r.get("operating_margin")),
                            "roic": _safe_float(r.get("roic")),
                            "dio": _safe_float(r.get("dio")),
                            "capex_to_dep": _safe_float(r.get("capex_to_dep")),
                            "fcf_standard": _safe_float(r.get("fcf_standard")),
                        }
                        for r in q_asc[-28:]
                    ],
                }
        return {"exists": True, "as_of": cutoff, "rows": rows, "detail": detail}
    finally:
        conn.close()
