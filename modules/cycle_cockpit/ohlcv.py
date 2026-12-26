"""Read-only OHLCV & PoT macro series loaders + daily/weekly/monthly aggregation (RFC-012, L2)."""

from __future__ import annotations

import json
import math
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.causal_ontology import normalize_iso_date
from modules.core_store import validate_ticker


class CockpitError(ValueError):
    """Raised on invalid Cycle Cockpit query parameters."""


class CockpitNotFoundError(FileNotFoundError):
    """Raised when the requested symbol or data file does not exist."""


def _finite_pos(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if (math.isfinite(f) and f > 0.0) else None


def _finite_nonneg(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if (math.isfinite(f) and f >= 0.0) else None


def _bucket_key(iso_date: str, granularity: str) -> str:
    if granularity == "daily":
        return iso_date
    if granularity == "monthly":
        return iso_date[:7]
    if granularity == "weekly":
        y, w, _ = date.fromisoformat(iso_date).isocalendar()
        return f"{y:04d}-W{w:02d}"
    raise CockpitError(f"Unsupported granularity: {granularity!r}")


def load_equity_daily_bars(
    raw_vault_dir: Path,
    ticker: str,
    *,
    as_of: str | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """Load split/dividend-adjusted daily OHLCV bars strictly <= as_of (zero synthetic 0-fill)."""
    try:
        sym = validate_ticker(ticker)
    except ValueError as exc:
        raise CockpitError(str(exc)) from exc

    vault_root = raw_vault_dir.resolve()
    qh_path = (vault_root / sym / "market" / "quote_history_10y.json").resolve()
    try:
        qh_path.relative_to(vault_root)
    except ValueError as exc:
        raise CockpitError("Invalid ticker path") from exc
    if not qh_path.is_file() or (raw_vault_dir / sym / "market" / "quote_history_10y.json").is_symlink():
        raise CockpitNotFoundError(f"quote_history_10y.json not found for {sym}")

    cutoff = normalize_iso_date(as_of, field_name="as_of") if as_of else None
    raw = json.loads(qh_path.read_text(encoding="utf-8"))
    daily = raw.get("daily_bars") if isinstance(raw, dict) else []
    if not isinstance(daily, list):
        return [], "none"

    adjusted_any = False
    bars_by_date: dict[str, dict[str, Any]] = {}
    for row in daily:
        if not isinstance(row, dict):
            continue
        raw_date = str(row.get("date") or "")[:10]
        if not raw_date:
            continue
        try:
            d_str = normalize_iso_date(raw_date, field_name="bar_date")
        except ValueError:
            continue
        if cutoff and d_str > cutoff:
            continue
        o = _finite_pos(row.get("open"))
        h = _finite_pos(row.get("high"))
        lo = _finite_pos(row.get("low"))
        c = _finite_pos(row.get("close"))
        if o is None or h is None or lo is None or c is None:
            continue
        adj_c = _finite_pos(row.get("adj_close"))
        ratio = 1.0
        if adj_c is not None and c > 0.0:
            ratio = adj_c / c
            if abs(ratio - 1.0) > 1e-6:
                adjusted_any = True
        vol = _finite_nonneg(row.get("volume"))
        ao, ah, al, ac = o * ratio, h * ratio, lo * ratio, c * ratio
        ah = max(ah, ao, ac)
        al = min(al, ao, ac)
        bars_by_date[d_str] = {
            "time": d_str,
            "open": round(ao, 4),
            "high": round(ah, 4),
            "low": round(al, 4),
            "close": round(ac, 4),
            "volume": round(vol, 0) if vol is not None else None,
        }

    bars = [bars_by_date[k] for k in sorted(bars_by_date)]
    policy = "split_div_adjusted" if adjusted_any else "unadjusted"
    return bars, policy


def aggregate_ohlcv_bars(
    daily_bars: list[dict[str, Any]],
    granularity: str = "weekly",
) -> list[dict[str, Any]]:
    """Aggregate sorted daily OHLCV bars to daily / weekly / monthly using real last trading date."""
    g = str(granularity or "weekly").strip().lower()
    if g not in ("daily", "weekly", "monthly"):
        raise CockpitError(f"Unsupported granularity: {granularity!r}")
    if g == "daily":
        return list(daily_bars)

    ordered = sorted(daily_bars, key=lambda b: str(b["time"]))
    buckets: dict[str, list[dict[str, Any]]] = {}
    for bar in ordered:
        bk = _bucket_key(str(bar["time"]), g)
        buckets.setdefault(bk, []).append(bar)

    out: list[dict[str, Any]] = []
    for bk in sorted(buckets):
        grp = buckets[bk]
        vols = [float(b["volume"]) for b in grp if b.get("volume") is not None]
        out.append({
            "time": str(grp[-1]["time"]),
            "open": grp[0]["open"],
            "high": round(max(float(b["high"]) for b in grp), 4),
            "low": round(min(float(b["low"]) for b in grp), 4),
            "close": grp[-1]["close"],
            "volume": round(sum(vols), 0) if vols else None,
        })
    return out


def load_macro_series_points(
    macro_db_path: Path,
    canonical_id: str,
    *,
    as_of: str | None = None,
    granularity: str = "weekly",
) -> list[dict[str, Any]]:
    """Read macro/index scalar time series strictly PoT (`vintage_date <= as_of`, `?mode=ro`)."""
    g = str(granularity or "weekly").strip().lower()
    if g not in ("daily", "weekly", "monthly"):
        raise CockpitError(f"Unsupported granularity: {granularity!r}")
    if not macro_db_path.is_file() or macro_db_path.is_symlink():
        raise CockpitNotFoundError("macro_series.sqlite not found")

    cutoff = normalize_iso_date(as_of, field_name="as_of") if as_of else None
    uri = f"file:{quote(str(macro_db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    try:
        if cutoff:
            rows = conn.execute(
                """
                SELECT obs_date, vintage_date, value
                  FROM series_observations
                 WHERE canonical_id = ?
                   AND obs_date <= ?
                   AND vintage_date <= ?
                 ORDER BY obs_date ASC, vintage_date ASC
                """,
                (canonical_id, cutoff, cutoff),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT obs_date, vintage_date, value
                  FROM series_observations
                 WHERE canonical_id = ?
                 ORDER BY obs_date ASC, vintage_date ASC
                """,
                (canonical_id,),
            ).fetchall()
    finally:
        conn.close()

    latest_by_obs: dict[str, tuple[str, float]] = {}
    for r in rows:
        val = r["value"]
        if val is None or isinstance(val, bool):
            continue
        try:
            fv = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(fv):
            continue
        od = str(r["obs_date"] or "")[:10]
        vd = str(r["vintage_date"] or "")[:10]
        if not od:
            continue
        prev = latest_by_obs.get(od)
        if prev is None or vd >= prev[0]:
            latest_by_obs[od] = (vd, fv)

    if not latest_by_obs:
        return []

    buckets: dict[str, tuple[str, str, float]] = {}
    for od in sorted(latest_by_obs):
        vd, fv = latest_by_obs[od]
        bk = _bucket_key(od, g)
        buckets[bk] = (od, vd, fv)

    return [
        {"time": od, "value": round(fv, 6), "vintage_date": vd}
        for _bk, (od, vd, fv) in sorted(buckets.items(), key=lambda kv: kv[1][0])
    ]
