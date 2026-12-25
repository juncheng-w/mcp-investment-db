"""Causal multi-month EWMA rolling momentum engine for modules/intel_hub (V3.2).

Strictly causal PoT (`t` depends only on `<= t`), 3-tier update (normal `alpha=0.65`, sparse
1-event `alpha_sparse=0.30`, coverage gap pure decay `gap_decay=0.45` with `raw_* = NULL`),
partial-month adaptive scaling, and exact identity `ewma_net = round(ewma_tw - 0.70 * ewma_hw, 1)`.
"""

from __future__ import annotations

import calendar
import json
import re
from collections import defaultdict, deque
from datetime import date
from pathlib import Path
from typing import Any

from modules.core_store.logging_utils import utc_now_iso

from .clustering import effective_direction
from .macro_bridge import load_macro_regime_facts_with_meta
from .models import EXOGENOUS_RADARS, EXOGENOUS_SPILLOVER_RULES, INVESTABLE_TRACKS
from .rater import rate_window
from .schema import load_atomic_facts_for_window, save_rolling_wind_states

_YM_RE = re.compile(r"^(\d{4})-(0[1-9]|1[0-2])$")


def iter_months(start_month: str, end_month: str) -> list[tuple[str, str, str]]:
    """Return inclusive list of (YYYY-MM, YYYY-MM-01, YYYY-MM-last_day) tuples."""
    m1, m2 = _YM_RE.match(str(start_month).strip()), _YM_RE.match(str(end_month).strip())
    if not m1 or not m2:
        raise ValueError(f"Expected YYYY-MM months, got start={start_month!r}, end={end_month!r}")
    y, mo, ey, emo = int(m1.group(1)), int(m1.group(2)), int(m2.group(1)), int(m2.group(2))
    if (y, mo) > (ey, emo):
        raise ValueError(f"start_month {start_month!r} > end_month {end_month!r}")
    out: list[tuple[str, str, str]] = []
    while (y, mo) <= (ey, emo):
        ym = f"{y:04d}-{mo:02d}"
        out.append((ym, f"{ym}-01", f"{ym}-{calendar.monthrange(y, mo)[1]:02d}"))
        y, mo = (y + 1, 1) if mo == 12 else (y, mo + 1)
    return out


def _classify_ewma_tier(
    *,
    ewma_tw: float,
    ewma_hw: float,
    ewma_net: float,
    rolling_sources_3m: int,
    has_grade_a_wide_hw: bool,
) -> str:
    is_risk_alert = (rolling_sources_3m >= 2 or has_grade_a_wide_hw) and (
        (ewma_hw >= 40.0 and ewma_hw > ewma_tw + 10.0) or (ewma_hw >= 60.0 and ewma_net < 15.0)
    )
    if is_risk_alert:
        return "Risk-Alert"
    if rolling_sources_3m >= 2:
        if ewma_net >= 62.0:
            return "S"
        if ewma_net >= 45.0:
            return "A"
        if ewma_net >= 28.0:
            return "B"
    if ewma_net >= 15.0:
        return "C"
    if max(ewma_tw, ewma_hw) >= 10.0:
        return "Watch"
    return "Unrated"


def _compute_streak(prev_streak: int, new_tier: str) -> int:
    if new_tier in {"S", "A", "B"}:
        return prev_streak + 1 if prev_streak > 0 else 1
    if new_tier == "Risk-Alert":
        return prev_streak - 1 if prev_streak < 0 else -1
    return 0


def step_ewma_state(
    prev: dict[str, Any] | None,
    obs: dict[str, Any] | None,
    *,
    as_of_month: str = "",
    entity_layer: str = "track",
    wind_slug: str = "",
    alpha: float = 0.65,
    alpha_sparse: float = 0.30,
    gap_decay: float = 0.45,
    elapsed_ratio: float = 1.0,
    rolling_sources_3m: int = 0,
    has_grade_a_wide_hw: bool = False,
) -> dict[str, Any]:
    """Pure single-step causal EWMA update supporting normal / sparse / coverage-gap tiers."""
    if not (0.0 < alpha <= 1.0) or not (0.0 < alpha_sparse <= 1.0) or not (0.0 <= gap_decay <= 1.0):
        raise ValueError("alpha and alpha_sparse must be in (0, 1]; gap_decay must be in [0, 1]")

    clamped_ratio = max(0.15, min(1.0, float(elapsed_ratio)))
    is_partial = 1 if float(elapsed_ratio) < 0.999 else 0
    prev_tw = float(prev["ewma_tw"]) if prev is not None else 0.0
    prev_hw = float(prev["ewma_hw"]) if prev is not None else 0.0
    prev_net = float(prev["ewma_net"]) if prev is not None else 0.0
    prev_streak = int(prev.get("streak_months") or 0) if prev is not None else 0
    prev_count = int(prev.get("window_count") or 0) if prev is not None else 0
    is_first_real = prev is None or prev_count == 0

    uniq_events = int(obs.get("unique_directional_events") or 0) if obs is not None else 0
    if obs is None or uniq_events <= 0:
        coverage_gap = 1
        eff_gap_decay = round(gap_decay * clamped_ratio, 4) if is_partial else gap_decay
        decay_used = eff_gap_decay
        raw_tw = raw_hw = raw_net = None
        if is_first_real:
            ewma_tw, ewma_hw = 0.0, 0.0
        else:
            ewma_tw = round((1.0 - eff_gap_decay) * prev_tw, 1)
            ewma_hw = round((1.0 - eff_gap_decay) * prev_hw, 1)
        win_count = prev_count
    else:
        coverage_gap = 0
        raw_tw = float(obs["tailwind_score"])
        raw_hw = float(obs["headwind_alert"])
        raw_net = round(raw_tw - 0.70 * raw_hw, 1)
        if is_first_real:
            decay_used = 1.0
            ewma_tw, ewma_hw = round(raw_tw, 1), round(raw_hw, 1)
        else:
            base_alpha = alpha if uniq_events >= 2 else alpha_sparse
            eff_alpha = round(base_alpha * clamped_ratio, 4) if is_partial else base_alpha
            decay_used = eff_alpha
            ewma_tw = round(eff_alpha * raw_tw + (1.0 - eff_alpha) * prev_tw, 1)
            ewma_hw = round(eff_alpha * raw_hw + (1.0 - eff_alpha) * prev_hw, 1)
        win_count = prev_count + 1

    ewma_net = round(ewma_tw - 0.70 * ewma_hw, 1)
    momentum_delta = 0.0 if is_first_real else round(ewma_net - prev_net, 1)
    ewma_tier = _classify_ewma_tier(
        ewma_tw=ewma_tw,
        ewma_hw=ewma_hw,
        ewma_net=ewma_net,
        rolling_sources_3m=rolling_sources_3m,
        has_grade_a_wide_hw=has_grade_a_wide_hw,
    )
    return {
        "as_of_month": as_of_month or (str(obs.get("window_end") or "")[:7] if obs else ""),
        "entity_layer": entity_layer,
        "wind_slug": wind_slug,
        "decay_alpha": decay_used,
        "raw_tw": raw_tw,
        "raw_hw": raw_hw,
        "raw_net": raw_net,
        "ewma_tw": ewma_tw,
        "ewma_hw": ewma_hw,
        "ewma_net": ewma_net,
        "ewma_tier": ewma_tier,
        "momentum_delta": momentum_delta,
        "streak_months": _compute_streak(prev_streak, ewma_tier),
        "window_count": win_count,
        "coverage_gap": coverage_gap,
        "is_partial_month": is_partial,
        "rolling_sources_3m": int(rolling_sources_3m),
    }


def _extract_monthly_sources_and_hw_flags(
    db_path: Path,
    s_day: str,
    e_day: str,
    macro_db_path: Path | None,
    *,
    epistemic_filter: str = "all",
) -> tuple[dict[tuple[str, str], set[str]], set[tuple[str, str]]]:
    """Collect full (untruncated) directional source_providers and Grade-A wide HW markers."""
    facts = load_atomic_facts_for_window(db_path, s_day, e_day)
    macro_facts, _ = load_macro_regime_facts_with_meta(
        macro_db_path, s_day, e_day, epistemic_filter=epistemic_filter
    )
    src_map: dict[tuple[str, str], set[str]] = defaultdict(set)
    grade_a_hw: set[tuple[str, str]] = set()
    for f in facts + macro_facts:
        eff_dir = effective_direction(f)
        if eff_dir == "neutral":
            continue
        prov = str(f.get("source_provider") or "")
        layer, slug = str(f.get("entity_layer") or "track"), str(f.get("wind_slug") or "")
        is_ga_wide_hw = (
            eff_dir == "headwind"
            and str(f.get("source_grade") or "") == "A"
            and str(f.get("impact_scope") or "ecosystem_wide") == "ecosystem_wide"
        )
        if layer == "exogenous" and slug in EXOGENOUS_RADARS:
            key = ("exogenous", slug)
            if prov:
                src_map[key].add(prov)
            if is_ga_wide_hw:
                grade_a_hw.add(key)
            allowed = EXOGENOUS_SPILLOVER_RULES.get(slug, {})
            try:
                affected = json.loads(str(f.get("affected_tracks_json") or "[]"))
            except json.JSONDecodeError:
                affected = []
            for t_slug in affected:
                if t_slug in INVESTABLE_TRACKS and t_slug in allowed:
                    tkey = ("track", t_slug)
                    if prov:
                        src_map[tkey].add(prov)
                    if is_ga_wide_hw and allowed[t_slug] >= 0.65:
                        grade_a_hw.add(tkey)
        elif layer == "track" and slug in INVESTABLE_TRACKS:
            key = ("track", slug)
            if prov:
                src_map[key].add(prov)
            if is_ga_wide_hw:
                grade_a_hw.add(key)
    return src_map, grade_a_hw


def compute_rolling_series(
    db_path: Path,
    start_month: str,
    end_month: str,
    *,
    alpha: float = 0.65,
    alpha_sparse: float = 0.30,
    gap_decay: float = 0.45,
    save: bool = False,
    macro_db_path: Path | None = None,
    as_of_date: str | None = None,
    epistemic_filter: str = "all",
) -> dict[str, Any]:
    """Run strictly causal month-by-month EWMA over [start_month, end_month]."""
    eff_filter = str(epistemic_filter or "all").strip().lower()
    if save and eff_filter != "all":
        raise ValueError(
            f"Refusing to overwrite persisted rolling_wind_state with epistemic_filter={eff_filter!r}; use save=False"
        )
    months = iter_months(start_month, end_month)
    as_of_day = date.fromisoformat(as_of_date[:10]) if as_of_date else None
    if as_of_day is not None:
        as_of_ym = as_of_day.strftime("%Y-%m")
        if months[-1][0] > as_of_ym:
            raise ValueError(
                f"end_month {months[-1][0]!r} exceeds as_of_date month {as_of_ym!r}; refusing future evaluation"
            )
    now_iso = utc_now_iso()
    prev_states: dict[tuple[str, str], dict[str, Any]] = {}
    recent_sources: dict[tuple[str, str], deque[set[str]]] = defaultdict(lambda: deque(maxlen=3))
    recent_ga_hw: dict[tuple[str, str], deque[bool]] = defaultdict(lambda: deque(maxlen=3))
    all_rows: list[dict[str, Any]] = []
    by_month: dict[str, list[dict[str, Any]]] = {}
    known_keys: set[tuple[str, str]] = set()
    stale_warnings: set[str] = set()

    for ym, s_day, e_day in months:
        eff_end, elapsed_ratio = e_day, 1.0
        if as_of_day is not None and as_of_day.strftime("%Y-%m") == ym:
            month_last = int(e_day[-2:])
            if as_of_day.day < month_last:
                eff_end = as_of_day.isoformat()
                elapsed_ratio = as_of_day.day / float(month_last)

        rated = rate_window(
            db_path, s_day, eff_end, save=False, macro_db_path=macro_db_path, epistemic_filter=eff_filter
        )
        stale_warnings.update(rated.get("macro_stale_series") or [])
        src_map, ga_hw = _extract_monthly_sources_and_hw_flags(
            db_path, s_day, eff_end, macro_db_path, epistemic_filter=eff_filter
        )

        obs_map = {("track", c["wind_slug"]): c for c in rated["track_cards"]}
        obs_map.update({("exogenous", c["wind_slug"]): c for c in rated["exogenous_cards"]})
        known_keys.update(obs_map.keys())

        month_rows: list[dict[str, Any]] = []
        for key in sorted(known_keys):
            recent_sources[key].append(src_map.get(key, set()))
            recent_ga_hw[key].append(key in ga_hw)
            merged_sources = set().union(*recent_sources[key]) if recent_sources[key] else set()
            st = step_ewma_state(
                prev_states.get(key),
                obs_map.get(key),
                as_of_month=ym,
                entity_layer=key[0],
                wind_slug=key[1],
                alpha=alpha,
                alpha_sparse=alpha_sparse,
                gap_decay=gap_decay,
                elapsed_ratio=elapsed_ratio,
                rolling_sources_3m=len(merged_sources),
                has_grade_a_wide_hw=any(recent_ga_hw[key]),
            )
            st["generated_at"] = now_iso
            prev_states[key] = st
            month_rows.append(st)
            all_rows.append(st)
        by_month[ym] = month_rows

    saved_count = save_rolling_wind_states(db_path, all_rows) if save else 0
    latest_rows = by_month.get(months[-1][0], [])
    return {
        "start_month": months[0][0],
        "end_month": months[-1][0],
        "months": [m[0] for m in months],
        "alpha": alpha,
        "alpha_sparse": alpha_sparse,
        "gap_decay": gap_decay,
        "saved_rows": saved_count,
        "epistemic_filter": eff_filter,
        "stale_macro_series": sorted(stale_warnings),
        "latest_tracks": sorted(
            [r for r in latest_rows if r["entity_layer"] == "track"],
            key=lambda r: (r["ewma_net"], r["ewma_tw"]),
            reverse=True,
        ),
        "latest_exogenous": sorted(
            [r for r in latest_rows if r["entity_layer"] == "exogenous"],
            key=lambda r: (r["ewma_net"], r["ewma_tw"]),
            reverse=True,
        ),
        "rows": all_rows,
    }


def _render_matrix(
    months: list[str], rows: list[dict[str, Any]], layer: str, labels: dict[str, str], heading: str
) -> list[str]:
    grid: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for r in rows:
        if r["entity_layer"] == layer:
            grid[r["wind_slug"]][r["as_of_month"]] = r
    last_m = months[-1]
    slugs = sorted(grid.keys(), key=lambda s: float(grid[s].get(last_m, {}).get("ewma_net", -999.0)), reverse=True)
    lines = [
        heading, "",
        "| Slug | Name | " + " | ".join(months) + " | Tier | Δ | Streak |",
        "| :--- | :--- | " + " | ".join(":---:" for _ in months) + " | :---: | :---: | :---: |",
    ]
    for slug in slugs:
        cells = [
            "—" if (c := grid[slug].get(ym)) is None
            else (f"`{c['ewma_net']:+.1f}`*" if int(c.get("coverage_gap") or 0) == 1 else f"`{c['ewma_net']:+.1f}`")
            for ym in months
        ]
        latest = grid[slug].get(last_m) or {}
        streak = int(latest.get("streak_months") or 0) if latest else 0
        s_txt = f"+{streak}" if streak > 0 else (str(streak) if streak < 0 else "0")
        d_txt = f"`{float(latest.get('momentum_delta') or 0.0):+.1f}`" if latest else "—"
        lines.append(f"| `{slug}` | {labels.get(slug, slug)} | " + " | ".join(cells) + f" | **{latest.get('ewma_tier') or '—'}** | {d_txt} | {s_txt} |")
    if not slugs:
        lines.append("| *(none)* | — | " + " | ".join("—" for _ in months) + " | — | — | — |")
    lines.append("")
    return lines


def render_rolling_series_markdown(result: dict[str, Any]) -> str:
    """Render rolling EWMA multi-month trajectory matrix for tracks & exogenous radars."""
    lines = [
        f"# Intel Hub EWMA Rolling Momentum ({result['start_month']} .. {result['end_month']})",
        "",
        f"> Parameters: `alpha={result['alpha']}`, `alpha_sparse={result['alpha_sparse']}`, `gap_decay={result['gap_decay']}`, `epistemic_filter={result.get('epistemic_filter', 'all')}`. `*` marks a zero-coverage gap month (pure decay, `raw = NULL`). Strictly causal PoT.",
        "",
    ]
    if result.get("stale_macro_series"):
        lines.extend([f"- **Stale Macro Skipped**: `{', '.join(result['stale_macro_series'])}`", ""])
    lines.extend(_render_matrix(result["months"], result["rows"], "track", INVESTABLE_TRACKS, "## 1. Industry Primitives EWMA Net Trajectory"))
    lines.extend(_render_matrix(result["months"], result["rows"], "exogenous", EXOGENOUS_RADARS, "## 2. Exogenous Radars EWMA Net Trajectory"))
    return "\n".join(lines).rstrip() + "\n"
