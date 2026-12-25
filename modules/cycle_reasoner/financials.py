"""Strict PoT cyclical financial signals reader for modules/cycle_reasoner (L1, 0-LLM).

Reads isolated `data/_cycle_lab/02_metrics_db/metrics.sqlite` strictly with `?mode=ro` and
filters every period by `effective_first_filing_date <= as_of` (and `period_end_date <= as_of`).
Explicitly preserves known lab caveats (`TSM` annual-only 20-F, `AVGO` 2018 redomicile, `INTC`
early CapEx/Dep anomaly) and marks unlisted entities `unlisted_no_sec_filings` (never fills 0).
"""

from __future__ import annotations

import math
import sqlite3
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.cycle_lab.first_filed import load_first_filed_map


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file() or db_path.is_symlink():
        return None
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _company_caveats(ticker: str, as_of: str, latest: dict[str, Any] | None) -> list[str]:
    notes: list[str] = []
    if ticker == "TSM":
        notes.append("TSM is a Taiwan FPI (20-F annual-only XBRL in lab; no quarterly SEC XBRL)")
    if ticker == "AVGO" and as_of < "2018-12-21":
        notes.append("AVGO US-redomiciled 10-K filings begin 2018-12-21")
    if ticker == "INTC" and as_of <= "2021-12-31":
        c2d = _safe_float(latest.get("capex_to_dep")) if latest else None
        if c2d is not None and c2d > 10.0:
            notes.append(f"INTC early-period CapEx/Dep anomaly ({c2d:.1f}x) — treated as non-comparable")
    return notes


def _score_financial_features(
    *,
    rev_yoy: float | None,
    gm_delta: float | None,
    dio_yoy_delta: float | None,
    roic: float | None,
    capex_to_dep: float | None,
    is_inventory_glut: bool,
    is_inflection_improving: bool,
    ticker: str,
) -> float:
    score = 0.0
    if rev_yoy is not None:
        if rev_yoy >= 0.30:
            score += 32.0
        elif rev_yoy >= 0.12:
            score += 18.0
        elif rev_yoy >= 0.0:
            score += 6.0
        elif rev_yoy <= -0.15:
            score -= 28.0
        else:
            score -= 12.0
    if gm_delta is not None:
        if gm_delta >= 0.04:
            score += 22.0
        elif gm_delta >= 0.01:
            score += 10.0
        elif gm_delta <= -0.05:
            score -= 22.0
        elif gm_delta <= -0.02:
            score -= 10.0
    if roic is not None:
        if roic >= 0.25:
            score += 16.0
        elif roic >= 0.12:
            score += 8.0
        elif roic < 0.0:
            score -= 12.0
    if capex_to_dep is not None and not (ticker == "INTC" and capex_to_dep > 10.0):
        if 1.0 <= capex_to_dep <= 3.5:
            score += 5.0
    if is_inventory_glut:
        score -= 24.0
    if is_inflection_improving:
        score += 14.0
    return round(max(-60.0, min(80.0, score)), 1)


def read_company_financial_signals_pit(
    metrics_db_path: Path | None,
    company_id: str,
    as_of: str,
) -> dict[str, Any]:
    """Return strict PoT cyclical financial features for one company_id at as_of."""
    if company_id.startswith("unlisted:"):
        return {
            "financial_status": "unlisted_no_sec_filings",
            "financial_score": 0.0,
            "latest_period_end_date": None,
            "latest_filing_date": None,
            "revenue_yoy": None,
            "gross_margin": None,
            "gross_margin_delta": None,
            "dio": None,
            "dio_yoy_delta": None,
            "capex_to_dep": None,
            "roic": None,
            "is_inventory_glut": False,
            "is_inflection_improving": False,
            "data_caveats": ["Unlisted / non-US entity without SEC EDGAR XBRL filings"],
            "relative_periods": [],
        }

    if metrics_db_path is None:
        return {
            "financial_status": "missing_metrics_db",
            "financial_score": 0.0,
            "is_inventory_glut": False,
            "is_inflection_improving": False,
            "data_caveats": ["Cycle lab metrics DB not supplied"],
            "relative_periods": [],
        }
    conn = _open_ro(metrics_db_path)
    if conn is None:
        return {
            "financial_status": "missing_metrics_db",
            "financial_score": 0.0,
            "is_inventory_glut": False,
            "is_inflection_improving": False,
            "data_caveats": ["Cycle lab metrics DB unavailable"],
            "relative_periods": [],
        }
    try:
        fmap = load_first_filed_map(metrics_db_path, company_id)
        rows = conn.execute(
            "SELECT * FROM financial_periods WHERE ticker = ? ORDER BY period_end_date ASC",
            (company_id,),
        ).fetchall()
    finally:
        conn.close()

    cutoff = as_of[:10]
    visible_q: list[dict[str, Any]] = []
    visible_a: list[dict[str, Any]] = []
    for r in rows:
        rd = dict(r)
        ptype = str(rd.get("period_type") or "")
        p_end = str(rd.get("period_end_date") or "")[:10]
        ff = fmap.get((ptype, p_end)) or (str(rd.get("filing_date"))[:10] if rd.get("filing_date") else None)
        if not ff or ff > cutoff or (p_end and p_end > cutoff):
            continue
        rd["effective_first_filing_date"] = ff
        if ptype == "quarterly":
            visible_q.append(rd)
        elif ptype == "annual":
            visible_a.append(rd)

    series = visible_q if len(visible_q) >= 2 else (visible_a if visible_a else visible_q)
    if not series:
        return {
            "financial_status": "no_disclosed_filings_yet",
            "financial_score": 0.0,
            "latest_period_end_date": None,
            "latest_filing_date": None,
            "revenue_yoy": None,
            "gross_margin": None,
            "gross_margin_delta": None,
            "dio": None,
            "dio_yoy_delta": None,
            "capex_to_dep": None,
            "roic": None,
            "is_inventory_glut": False,
            "is_inflection_improving": False,
            "data_caveats": _company_caveats(company_id, cutoff, None),
            "relative_periods": [],
        }

    latest = series[-1]
    lookback_idx = -5 if (series is visible_q and len(series) >= 5) else (-2 if (series is visible_a and len(series) >= 2) else None)
    prior = series[lookback_idx] if lookback_idx is not None else None
    prev = series[-2] if len(series) >= 2 else None

    rev_now, rev_prev = _safe_float(latest.get("revenue")), _safe_float(prior.get("revenue")) if prior else None
    rev_yoy = (rev_now / rev_prev - 1.0) if (rev_now is not None and rev_prev is not None and rev_prev > 0) else None
    gm_now, gm_ref = _safe_float(latest.get("gross_margin")), _safe_float(prior.get("gross_margin")) if prior else None
    gm_delta = (gm_now - gm_ref) if (gm_now is not None and gm_ref is not None) else None
    dio_now, dio_ref = _safe_float(latest.get("dio")), _safe_float(prior.get("dio")) if prior else None
    dio_yoy_delta = (dio_now - dio_ref) if (dio_now is not None and dio_ref is not None) else None
    c2d = _safe_float(latest.get("capex_to_dep"))
    roic = _safe_float(latest.get("roic"))

    is_inventory_glut = bool(
        (dio_yoy_delta is not None and dio_yoy_delta >= 20.0 and (rev_yoy is not None and rev_yoy <= -0.05))
        or (rev_yoy is not None and rev_yoy <= -0.15 and gm_delta is not None and gm_delta <= -0.05)
    )
    prev_gm = _safe_float(prev.get("gross_margin")) if prev else None
    prev_rev = _safe_float(prev.get("revenue")) if prev else None
    is_inflection_improving = bool(
        not is_inventory_glut
        and prev_gm is not None and gm_now is not None and gm_now - prev_gm >= 0.02
        and prev_rev is not None and rev_now is not None and rev_now > prev_rev
    )

    rel_periods = []
    tail = series[-4:]
    n = len(tail)
    for i, item in enumerate(tail):
        offset = i - (n - 1)
        rel_periods.append({
            "rel_period": f"Q{offset}" if series is visible_q else f"FY{offset}",
            "revenue": _safe_float(item.get("revenue")),
            "gross_margin": _safe_float(item.get("gross_margin")),
            "dio": _safe_float(item.get("dio")),
            "roic": _safe_float(item.get("roic")),
        })

    f_score = _score_financial_features(
        rev_yoy=rev_yoy,
        gm_delta=gm_delta,
        dio_yoy_delta=dio_yoy_delta,
        roic=roic,
        capex_to_dep=c2d,
        is_inventory_glut=is_inventory_glut,
        is_inflection_improving=is_inflection_improving,
        ticker=company_id,
    )
    return {
        "financial_status": "ok_quarterly" if series is visible_q else "ok_annual_only",
        "financial_score": f_score,
        "latest_period_end_date": str(latest.get("period_end_date") or "")[:10],
        "latest_filing_date": str(latest.get("effective_first_filing_date") or "")[:10],
        "revenue_yoy": round(rev_yoy, 4) if rev_yoy is not None else None,
        "gross_margin": round(gm_now, 4) if gm_now is not None else None,
        "gross_margin_delta": round(gm_delta, 4) if gm_delta is not None else None,
        "dio": round(dio_now, 1) if dio_now is not None else None,
        "dio_yoy_delta": round(dio_yoy_delta, 1) if dio_yoy_delta is not None else None,
        "capex_to_dep": round(c2d, 2) if (c2d is not None and not (company_id == "INTC" and c2d > 10.0)) else None,
        "roic": round(roic, 4) if roic is not None else None,
        "is_inventory_glut": is_inventory_glut,
        "is_inflection_improving": is_inflection_improving,
        "data_caveats": _company_caveats(company_id, cutoff, latest),
        "relative_periods": rel_periods,
    }
