"""L2 shared read-only 3-pane Cycle Cockpit projection builder (RFC-012, 0-LLM).

Strictly guarantees:
  - Pure read-only (`?mode=ro`) on all SQLite databases.
  - Lab mode (`mode="lab"`) NEVER imports/queries `logic_vcs` or `04_owner_notes/`.
  - All fundamental overlays use `time_contract.align_series_to_grid` (`known_at <= as_of`).
  - Zero server absolute paths and zero `mapping.json` exposure in returned payloads.
"""

from __future__ import annotations

import calendar
import json
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from modules.causal_ontology import (
    TemporalRecord,
    align_series_to_grid,
    normalize_iso_date,
    query_company_units_pit,
)
from modules.core_store import AppConfig, validate_ticker
from modules.cycle_lab.config import ALL_LAB_TICKERS, CHECKPOINTS
from modules.cycle_lab.first_filed import load_first_filed_map
from modules.cycle_reasoner import load_default_business_units, load_default_causal_graph
from modules.cycle_reasoner.console_service import get_cycle_eval_detail, list_cycle_eval_runs
from modules.macro_ingestor import load_catalog

from .ohlcv import (
    CockpitError,
    CockpitNotFoundError,
    aggregate_ohlcv_bars,
    load_equity_daily_bars,
    load_macro_series_points,
)
from .overlays import (
    CockpitOverlayRegistry,
    default_overlay_registry,
    empty_overlays_payload,
)

_ALLOWED_MODES: frozenset[str] = frozenset({"lab", "live"})
_ALLOWED_TYPES: frozenset[str] = frozenset({"equity", "macro_series"})
_ALLOWED_GRANULARITIES: tuple[str, ...] = ("daily", "weekly", "monthly")
_ALLOWED_METRICS: frozenset[str] = frozenset({"none", "revenue_yoy", "gross_margin", "dio", "roic"})
_METRIC_SPECS: dict[str, dict[str, Any]] = {
    "revenue_yoy": {"label": "PoT 营收YoY", "unit": "percent", "zero_line": True},
    "gross_margin": {"label": "PoT 毛利率", "unit": "percent", "zero_line": False},
    "roic": {"label": "PoT ROIC", "unit": "percent", "zero_line": True},
    "dio": {"label": "PoT DIO库存", "unit": "days", "zero_line": False},
}
_MAX_FUNDAMENTAL_PANES = 2
_ABS_PATH_RE = re.compile(r"(?:/[A-Za-z0-9_.\-]+){2,}")

def _map_claim_light(health_status: str | None, rule_verdict: str | None) -> str:
    rv = str(rule_verdict or "").lower()
    if rv == "breached":
        return "red"
    if rv == "approaching":
        return "yellow"
    hs = str(health_status or "").lower()
    if hs in ("expired", "overdue", "invalidated"):
        return "red"
    if hs in ("due_soon", "due_for_review", "stale"):
        return "yellow"
    if hs in ("fresh", "safe", "ok", "verified") or rv == "safe":
        return "green"
    return "gray"


def _find_yoy_prior(series: list[dict[str, Any]], cur_date: str) -> dict[str, Any] | None:
    cd = date.fromisoformat(cur_date)
    best: tuple[int, dict[str, Any]] | None = None
    for cand in series:
        pd_str = str(cand.get("period_end_date") or "")[:10]
        if not pd_str or pd_str >= cur_date:
            continue
        delta = (cd - date.fromisoformat(pd_str)).days
        if 335 <= delta <= 395:
            diff = abs(delta - 365)
            if best is None or diff < best[0]:
                best = (diff, cand)
    return best[1] if best is not None else None


def _month_end_capped(ym: str, cutoff: str) -> str:
    y, m = int(ym[:4]), int(ym[5:7])
    end_d = f"{ym}-{calendar.monthrange(y, m)[1]:02d}"
    return min(end_d, cutoff)


_VERDICT_TONES: dict[str, str] = {
    "high_conviction_bottleneck": "positive",
    "watch_inflection": "neutral",
    "contested_stress": "contested",
    "restraint_avoid": "restraint",
}


def _sanitize_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {str(k): _sanitize_obj(v) for k, v in obj.items() if str(k) not in ("run_dir", "db_path", "mapping_path")}
    if isinstance(obj, list):
        return [_sanitize_obj(x) for x in obj]
    if isinstance(obj, str):
        if obj.startswith("/") and len(Path(obj).parts) >= 3:
            return Path(obj).name
        return _ABS_PATH_RE.sub("<path>", obj)
    return obj


def _open_ro(db_path: Path) -> sqlite3.Connection | None:
    if not db_path.is_file() or db_path.is_symlink():
        return None
    uri = f"file:{quote(str(db_path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _mode_paths(config: AppConfig, mode: str) -> tuple[Path, Path, Path]:
    if mode == "lab":
        base = config.data_dir / "_cycle_lab"
        return (
            base / "01_raw_vault",
            base / "02_metrics_db" / "metrics.sqlite",
            base / "intel_hub_v33.sqlite",
        )
    return (
        config.raw_vault_dir,
        config.metrics_db_path,
        config.curated_kb_dir / "intel_hub.sqlite",
    )


def build_cockpit_catalog(config: AppConfig, *, mode: str = "lab") -> dict[str, Any]:
    """Return selectable equities, macro/index series, and cycle_eval runs for one mode."""
    m = str(mode or "lab").strip().lower()
    if m not in _ALLOWED_MODES:
        raise CockpitError(f"Invalid mode {mode!r}; expected 'lab' or 'live'")
    _vault, metrics_db, _intel_db = _mode_paths(config, m)
    if m == "lab":
        equities = [{"symbol": t, "label": t, "group": "lab_cohort"} for t in ALL_LAB_TICKERS]
    else:
        equities = []
        conn = _open_ro(metrics_db)
        if conn is not None:
            try:
                rows = conn.execute("SELECT ticker, company_name FROM companies ORDER BY ticker ASC").fetchall()
                equities = [{"symbol": r["ticker"], "label": f"{r['ticker']} · {r['company_name'] or r['ticker']}", "group": "live_db"} for r in rows]
            finally:
                conn.close()

    cat_map = load_catalog()
    macro_items = [
        {
            "symbol": cid,
            "label": f"{cid} · {spec.name}" if hasattr(spec, "name") else cid,
            "epistemic_domain": getattr(spec, "epistemic_domain", None) or "world",
            "data_shape": getattr(spec, "data_shape", None) or "scalar_ts",
            "unit": getattr(spec, "unit", ""),
        }
        for cid, spec in sorted(cat_map.items())
    ]
    eval_runs = list_cycle_eval_runs(config) if m == "lab" else []
    return _sanitize_obj({
        "mode": m,
        "equities": equities,
        "macro_series": macro_items,
        "eval_runs": eval_runs,
        "granularities": list(_ALLOWED_GRANULARITIES),
        "fundamental_metrics": sorted(_ALLOWED_METRICS),
    })


def _load_fundamental_overlay(
    metrics_db: Path,
    ticker: str,
    target_dates: list[str],
    *,
    metric: str,
    mode: str,
    as_of: str | None,
) -> tuple[dict[str, Any] | None, list[str]]:
    caveats: list[str] = []
    if ticker == "TSM":
        caveats.append("TSM is a Taiwan FPI (20-F annual-only XBRL in lab)")
    if ticker == "AVGO" and (as_of is None or as_of < "2018-12-21"):
        caveats.append("AVGO US-redomiciled 10-K filings begin 2018-12-21")
    if ticker == "INTC":
        caveats.append("INTC early 2017–2020 CapEx/Dep anomaly excluded from comparability")
    if metric == "none" or not target_dates:
        return None, caveats

    conn = _open_ro(metrics_db)
    if conn is None:
        return None, caveats
    try:
        fmap = load_first_filed_map(metrics_db, ticker) if mode == "lab" else {}
        rows = conn.execute(
            "SELECT period_type, period_end_date, filing_date, revenue, gross_margin, dio, roic FROM financial_periods WHERE ticker = ? ORDER BY period_end_date ASC",
            (ticker,),
        ).fetchall()
    finally:
        conn.close()

    q_rows: list[dict[str, Any]] = []
    a_rows: list[dict[str, Any]] = []
    for r in rows:
        d = dict(r)
        ptype = str(d.get("period_type") or "")
        pe = str(d.get("period_end_date") or "")[:10]
        known = fmap.get((ptype, pe)) or (str(d.get("filing_date") or "")[:10] if d.get("filing_date") else None)
        if not pe or not known:
            continue
        d["known_at"] = known
        if ptype == "quarterly":
            q_rows.append(d)
        elif ptype == "annual":
            a_rows.append(d)

    series = q_rows if len(q_rows) >= 2 else a_rows
    gran = "quarterly" if series is q_rows else "annual"
    recs: list[TemporalRecord] = []
    restatement_lag_seen = False
    for cur in series:
        pe = str(cur["period_end_date"])[:10]
        kn = str(cur["known_at"])
        if (date.fromisoformat(kn) - date.fromisoformat(pe)).days > (150 if gran == "quarterly" else 420):
            restatement_lag_seen = True
        val: float | None = None
        if metric == "revenue_yoy":
            prior = _find_yoy_prior(series, pe)
            if prior is not None and cur.get("revenue") and prior.get("revenue") and float(prior["revenue"]) > 0:
                val = float(cur["revenue"]) / float(prior["revenue"]) - 1.0
        else:
            raw_v = cur.get(metric)
            val = float(raw_v) if raw_v is not None else None
        if val is None:
            continue
        recs.append(TemporalRecord(
            valid_date=pe,
            known_at=kn,
            granularity=gran,
            value=round(val, 4),
            source_ref=f"{ticker}:{gran}:{pe}",
        ))
    if mode == "live" and restatement_lag_seen:
        caveats.append("Live metrics.sqlite uses latest filing_date; restated rows may shift visibility later")

    max_age = 150 if gran == "quarterly" else 420
    aligned = align_series_to_grid(recs, target_dates, max_age_days=max_age)
    points = [
        {
            "time": pt.as_of,
            "value": pt.value,
            "source_valid_date": pt.source_valid_date,
            "source_known_at": pt.source_known_at,
            "is_stale": pt.is_stale,
        }
        for pt in aligned
    ]
    spec = _METRIC_SPECS[metric]
    return {
        "metric": metric,
        "label": spec["label"],
        "unit": spec["unit"],
        "zero_line": spec["zero_line"],
        "granularity": gran,
        "alignment_policy": "locf_pit",
        "points": points,
    }, caveats


def _load_rolling_wind_series(intel_db: Path, *, as_of: str | None) -> list[dict[str, Any]]:
    conn = _open_ro(intel_db)
    if conn is None:
        return []
    try:
        has_tbl = conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='rolling_wind_state'").fetchone()
        if not has_tbl:
            return []
        cutoff_day = as_of[:10] if as_of else "9999-12-31"
        cutoff_ym = cutoff_day[:7]
        rows = conn.execute(
            """
            SELECT as_of_month, entity_layer, wind_slug, ewma_tier, ewma_net, is_partial_month, generated_at
              FROM rolling_wind_state
             WHERE as_of_month <= ?
             ORDER BY as_of_month ASC, ewma_net DESC
            """,
            (cutoff_ym,),
        ).fetchall()
    finally:
        conn.close()
    out: list[dict[str, Any]] = []
    for r in rows:
        gen_day = str(r["generated_at"] or "")[:10]
        if gen_day and gen_day > cutoff_day:
            continue
        out.append({
            "month": str(r["as_of_month"]),
            "entity_layer": str(r["entity_layer"] or "track"),
            "wind_slug": str(r["wind_slug"]),
            "rating_tier": str(r["ewma_tier"] or "Unrated"),
            "ewma_net": round(float(r["ewma_net"]), 1) if r["ewma_net"] is not None else None,
            "is_partial_month": bool(r["is_partial_month"]),
        })
    return out


def _build_lab_regime_and_timeline(
    config: AppConfig,
    intel_db: Path,
    symbol: str,
    *,
    is_equity: bool,
    cutoff: str,
    eval_run_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    runs = list_cycle_eval_runs(config)
    chosen_id = eval_run_id or (runs[0]["run_id"] if runs else None)
    bands: list[dict[str, Any]] = []
    pulses: list[dict[str, Any]] = []
    if chosen_id:
        try:
            detail = get_cycle_eval_detail(config, chosen_id)
        except ValueError as exc:
            if eval_run_id:
                raise CockpitError(str(exc)) from exc
            detail = {}
        except FileNotFoundError as exc:
            if eval_run_id:
                raise CockpitNotFoundError(str(exc)) from exc
            detail = {}
        cps = (detail.get("summary") or {}).get("checkpoints") or []
        cps_vis = [c for c in cps if str(c.get("as_of") or "") <= cutoff]
        for idx, cp in enumerate(cps_vis):
            cp_date = str(cp.get("as_of") or "")
            start_d = str(cps_vis[idx - 1].get("as_of")) if idx > 0 else (date.fromisoformat(cp_date) - timedelta(days=90)).isoformat()
            cands = cp.get("named_candidates") or []
            sym_hit = next((x for x in cands if x.get("company_id") == symbol), None) if is_equity else None
            tier = (sym_hit or {}).get("tier") or ("contested_stress" if cp.get("polarity") == "red_team" else "watch_inflection")
            hc_list = cp.get("named_high_conviction") or []
            summary_txt = (
                f"{symbol} [{tier}] comp={sym_hit.get('composite')}"
                if sym_hit
                else f"High-Conv: {', '.join(hc_list) or '—'} | Restraint: {cp.get('restraint_pass')}"
            )
            bands.append({
                "start": start_d,
                "end": cp_date,
                "checkpoint_id": str(cp.get("checkpoint_id") or ""),
                "primary_factor": str(cp.get("phase") or ""),
                "primary_label": f"{cp.get('checkpoint_id')} · {cp.get('polarity')}",
                "secondary_factor": ", ".join(hc_list[:3]),
                "verdict_tier": str(tier),
                "tone": _VERDICT_TONES.get(str(tier), "neutral"),
                "epistemic_domain": "world",
                "summary": summary_txt,
            })
            pulses.append({
                "date": cp_date,
                "kind": "checkpoint",
                "title": f"{cp.get('checkpoint_id')} ({cp.get('polarity')})",
                "direction": "tailwind" if tier == "high_conviction_bottleneck" else ("headwind" if tier in ("restraint_avoid", "contested_stress") else "neutral"),
                "checkpoint_id": str(cp.get("checkpoint_id") or ""),
                "summary": summary_txt,
            })

    bunits: list[dict[str, Any]] = []
    if is_equity:
        g = load_default_causal_graph()
        all_units = load_default_business_units(g)
        # Collect all mappings for this company disclosed <= cutoff (for timeline spans)
        seen_ids: set[str] = set()
        for u in sorted(all_units, key=lambda x: (x.effective_from, x.disclosed_at)):
            if u.company_id != symbol or u.disclosed_at > cutoff or u.mapping_id in seen_ids:
                continue
            seen_ids.add(u.mapping_id)
            start_d = max(u.effective_from, u.disclosed_at)
            end_d = min(u.effective_to or cutoff, cutoff)
            if start_d > end_d:
                continue
            bunits.append({
                "mapping_id": u.mapping_id,
                "unit_label": u.unit_label,
                "exposure_role": u.exposure_role,
                "start": start_d,
                "end": end_d,
                "disclosed_at": u.disclosed_at,
                "revenue_share": (u.hard_segment_ref or {}).get("revenue_share"),
                "mounted_node_ids": list(u.mounted_node_ids),
            })

    wind_series = _load_rolling_wind_series(intel_db, as_of=cutoff)
    return (
        {"epistemic_filter": "world_only", "eval_run_id": chosen_id, "bands": bands, "wind_track_series": wind_series},
        {"business_units": bunits, "claims": [], "event_pulses": pulses},
    )


def _build_live_regime_and_timeline(
    config: AppConfig,
    intel_db: Path,
    symbol: str,
    *,
    is_equity: bool,
    cutoff: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    wind_series = _load_rolling_wind_series(intel_db, as_of=cutoff)
    by_month: dict[str, list[dict[str, Any]]] = {}
    for w in wind_series:
        if w.get("entity_layer") == "track" and w.get("ewma_net") is not None:
            by_month.setdefault(w["month"], []).append(w)
    bands: list[dict[str, Any]] = []
    for ym in sorted(by_month):
        top = max(by_month[ym], key=lambda x: float(x["ewma_net"]))
        net = float(top["ewma_net"])
        bands.append({
            "start": f"{ym}-01",
            "end": _month_end_capped(ym, cutoff),
            "checkpoint_id": ym,
            "primary_factor": top["wind_slug"],
            "primary_label": f"{top['wind_slug']} ({top['rating_tier']})",
            "secondary_factor": "",
            "verdict_tier": top["rating_tier"],
            "tone": "positive" if net >= 20.0 else ("restraint" if net <= -20.0 else "neutral"),
            "epistemic_domain": "world",
            "summary": f"{ym} 领涨赛道 {top['wind_slug']} EWMA={net:+.1f}",
        })

    claims: list[dict[str, Any]] = []
    pulses: list[dict[str, Any]] = []
    if is_equity:
        from modules.logic_vcs import build_bitemporal_horizon_view
        from modules.virtual_clock import ResearchClock
        clk = ResearchClock.virtual(cutoff, sandbox_id="cockpit-ro")
        hv = build_bitemporal_horizon_view(config, clock=clk, tickers=[symbol])
        for bar in hv.get("future_bars") or []:
            if bar.get("scope") != "ticker" or str(bar.get("target_id") or "").upper() != symbol:
                continue
            claims.append({
                "claim_id": str(bar.get("claim_id") or ""),
                "label": str(bar.get("short_label") or bar.get("claim_id") or ""),
                "lifecycle_mode": str(bar.get("lifecycle_mode") or ""),
                "status": str(bar.get("status") or ""),
                "light": _map_claim_light(bar.get("health_status"), bar.get("rule_verdict")),
                "start": str(bar.get("horizon_start_date") or bar.get("as_of_date") or cutoff)[:10],
                "end": str(bar.get("horizon_end_date") or bar.get("review_date") or cutoff)[:10],
            })
        for c in hv.get("past_commits") or []:
            if c.get("scope") != "ticker" or str(c.get("target_id") or "").upper() != symbol:
                continue
            pulses.append({
                "date": str(c.get("effective_date") or c.get("committed_at") or "")[:10],
                "kind": "logic_commit",
                "title": str(c.get("display_title") or c.get("action_type") or "commit"),
                "direction": "neutral",
                "commit_id": str(c.get("commit_id") or ""),
                "summary": str(c.get("display_title") or ""),
            })
    return (
        {"epistemic_filter": "world_and_market", "eval_run_id": None, "bands": bands, "wind_track_series": wind_series},
        {"business_units": [], "claims": claims, "event_pulses": pulses},
    )


def _resolve_fundamental_metrics(
    fundamental_metric: str,
    fundamental_metrics: list[str] | tuple[str, ...] | None,
) -> list[str]:
    if fundamental_metrics is None:
        fm = str(fundamental_metric or "revenue_yoy").strip().lower()
        if fm not in _ALLOWED_METRICS:
            raise CockpitError(f"Invalid fundamental_metric: {fundamental_metric!r}")
        return [] if fm == "none" else [fm]
    out: list[str] = []
    for raw in fundamental_metrics:
        m = str(raw or "").strip().lower()
        if not m or m == "none":
            continue
        if m not in _ALLOWED_METRICS:
            raise CockpitError(f"Invalid fundamental_metric: {raw!r}")
        if m not in out:
            out.append(m)
    if len(out) > _MAX_FUNDAMENTAL_PANES:
        raise CockpitError(f"At most {_MAX_FUNDAMENTAL_PANES} fundamental_metrics are allowed; got {len(out)}")
    return out


def build_cockpit_series(
    config: AppConfig,
    *,
    mode: str = "lab",
    instrument_type: str = "equity",
    symbol: str = "NVDA",
    granularity: str = "weekly",
    fundamental_metric: str = "revenue_yoy",
    fundamental_metrics: list[str] | tuple[str, ...] | None = None,
    include_overlays: bool = True,
    overlay_registry: CockpitOverlayRegistry | None = None,
    as_of: str | None = None,
    eval_run_id: str | None = None,
) -> dict[str, Any]:
    """Assemble synchronized multi-pane Cycle Cockpit JSON payload (pure read-only, zero path leaks)."""
    m = str(mode or "lab").strip().lower()
    it = str(instrument_type or "equity").strip().lower()
    g = str(granularity or "weekly").strip().lower()
    if m not in _ALLOWED_MODES:
        raise CockpitError(f"Invalid mode: {mode!r}")
    if it not in _ALLOWED_TYPES:
        raise CockpitError(f"Invalid instrument_type: {instrument_type!r}")
    if g not in _ALLOWED_GRANULARITIES:
        raise CockpitError(f"Invalid granularity: {granularity!r}")
    resolved_metrics = _resolve_fundamental_metrics(fundamental_metric, fundamental_metrics)
    cutoff_arg = normalize_iso_date(as_of, field_name="as_of") if as_of else None

    raw_vault, metrics_db, intel_db = _mode_paths(config, m)
    caveats: list[str] = []
    if it == "equity":
        try:
            sym = validate_ticker(symbol)
        except ValueError as exc:
            raise CockpitError(str(exc)) from exc
        daily_bars, adj_policy = load_equity_daily_bars(raw_vault, sym, as_of=cutoff_arg)
        bars = aggregate_ohlcv_bars(daily_bars, g)
        target_dates = [str(b["time"]) for b in bars]
        latest_date = target_dates[-1] if target_dates else (cutoff_arg or date.today().isoformat())
        effective_cutoff = cutoff_arg or latest_date
        fund_overlays: list[dict[str, Any]] = []
        if not resolved_metrics:
            _, base_cavs = _load_fundamental_overlay(
                metrics_db, sym, target_dates, metric="none", mode=m, as_of=effective_cutoff
            )
            caveats.extend(base_cavs)
        else:
            for met in resolved_metrics:
                ov, ov_cavs = _load_fundamental_overlay(
                    metrics_db, sym, target_dates, metric=met, mode=m, as_of=effective_cutoff
                )
                if ov is not None:
                    fund_overlays.append(ov)
                caveats.extend(ov_cavs)
        pane_price: dict[str, Any] = {
            "series_kind": "ohlcv",
            "bars": bars,
            "fundamental_overlay": fund_overlays[0] if fund_overlays else None,
            "fundamental_overlays": fund_overlays,
        }
        meta_domain = "market"
        meta_label = f"{sym} ({'Lab 2017–2026' if m == 'lab' else 'Live'})"
    else:
        sym = str(symbol or "").strip()
        cat_map = load_catalog()
        if sym not in cat_map:
            raise CockpitNotFoundError(f"Unknown macro_series symbol: {sym!r}")
        macro_db = config.metrics_db_dir / "macro_series.sqlite"
        pts = load_macro_series_points(macro_db, sym, as_of=cutoff_arg, granularity=g)
        target_dates = [str(p["time"]) for p in pts]
        effective_cutoff = cutoff_arg or (target_dates[-1] if target_dates else date.today().isoformat())
        spec = cat_map[sym]
        pane_price = {"series_kind": "line", "bars": pts, "fundamental_overlay": None, "fundamental_overlays": []}
        adj_policy = "none"
        meta_domain = str(getattr(spec, "epistemic_domain", None) or "world")
        meta_label = f"{sym} · {getattr(spec, 'name', sym)}"

    if m == "lab":
        pane_regime, pane_timeline = _build_lab_regime_and_timeline(
            config, intel_db, sym, is_equity=(it == "equity"), cutoff=effective_cutoff, eval_run_id=eval_run_id
        )
        overlay_cutoff = effective_cutoff
    else:
        live_cutoff = cutoff_arg or max(effective_cutoff, date.today().isoformat())
        pane_regime, pane_timeline = _build_live_regime_and_timeline(
            config, intel_db, sym, is_equity=(it == "equity"), cutoff=live_cutoff
        )
        overlay_cutoff = live_cutoff

    if include_overlays:
        reg = overlay_registry if overlay_registry is not None else default_overlay_registry()
        pane_overlays, ov_cavs = reg.collect(
            config, mode=m, instrument_type=it, symbol=sym, as_of=overlay_cutoff
        )
        caveats.extend(ov_cavs)
    else:
        pane_overlays = empty_overlays_payload()

    dedup_caveats = list(dict.fromkeys(c for c in caveats if c))
    return _sanitize_obj({
        "meta": {
            "mode": m,
            "instrument_type": it,
            "symbol": sym,
            "label": meta_label,
            "epistemic_domain": meta_domain,
            "granularity": g,
            "adjustment_policy": adj_policy,
            "as_of": overlay_cutoff,
            "price_as_of": effective_cutoff,
            "date_range": [target_dates[0], target_dates[-1]] if target_dates else [],
            "data_caveats": dedup_caveats,
            "checkpoints_available": [c.checkpoint_id for c in CHECKPOINTS] if m == "lab" else [],
        },
        "pane_price": pane_price,
        "pane_regime": pane_regime,
        "pane_timeline": pane_timeline,
        "pane_overlays": pane_overlays,
    })
