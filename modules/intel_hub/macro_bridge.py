"""Read-only L0 -> L1 deterministic PoT macro regime bridge for modules/intel_hub (V3.2).

Reads `macro_series.sqlite` strictly in read-only SQLite URI mode (`?mode=ro`) with
`obs_date <= window_end` AND `vintage_date <= window_end` (zero look-ahead bias).
Enforces freshness (`max_stale_days=120`) and a bounded 90d lookback window (`-150d..-90d`).
Emits Grade-A deterministic exogenous facts into `monetary_banking_macro` with 0 LLM cost.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import EXOGENOUS_RADARS

DEFAULT_MAX_STALE_DAYS = 120
_LOOKBACK_MIN_DAYS = 84
_LOOKBACK_MAX_DAYS = 150


def _latest_pot_obs(
    conn: sqlite3.Connection,
    canonical_id: str,
    max_obs_date: str,
    max_vintage_date: str,
    *,
    max_stale_days: int = DEFAULT_MAX_STALE_DAYS,
) -> tuple[tuple[str, float] | None, str | None]:
    """Return ((obs_date, value), None) if fresh, or (None, stale_marker) if outdated."""
    if max_stale_days < 1:
        raise ValueError(f"max_stale_days must be >= 1, got {max_stale_days}")
    row = conn.execute(
        """
        SELECT obs_date, value FROM series_observations
        WHERE canonical_id = ? AND obs_date <= ? AND vintage_date <= ?
        ORDER BY obs_date DESC, vintage_date DESC
        LIMIT 1
        """,
        (canonical_id, max_obs_date, max_vintage_date),
    ).fetchone()
    if row is None:
        return None, None
    obs_date = str(row[0])
    # Freshness guard: do not let multi-quarter stale macro readings masquerade as current regime.
    is_fresh = conn.execute(
        "SELECT CASE WHEN ? >= date(?, ?) THEN 1 ELSE 0 END",
        (obs_date, max_obs_date, f"-{int(max_stale_days)} days"),
    ).fetchone()[0]
    if not is_fresh:
        return None, f"{canonical_id}:{obs_date}"
    return (obs_date, float(row[1])), None


def _obs_90d_ago(
    conn: sqlite3.Connection, canonical_id: str, ref_obs_date: str, vintage_cutoff: str
) -> tuple[str, float] | None:
    """Return latest observation within [ref_obs_date - 150d, ref_obs_date - 90d] (strict PoT vintage)."""
    row = conn.execute(
        """
        SELECT obs_date, value FROM series_observations
        WHERE canonical_id = ?
          AND obs_date <= date(?, ?)
          AND obs_date >= date(?, ?)
          AND vintage_date <= ?
        ORDER BY obs_date DESC, vintage_date DESC
        LIMIT 1
        """,
        (
            canonical_id,
            ref_obs_date,
            f"-{_LOOKBACK_MIN_DAYS} days",
            ref_obs_date,
            f"-{_LOOKBACK_MAX_DAYS} days",
            vintage_cutoff,
        ),
    ).fetchone()
    if row is None:
        return None
    return str(row[0]), float(row[1])


def _make_macro_fact(
    *,
    fact_id: str,
    source_provider: str,
    end_day: str,
    one_line_fact: str,
    signal_dimension: str,
    direction_for_wind: str,
    materiality_tier: str,
    event_outcome: str,
    novelty_tier: str,
    affected_tracks: list[str],
    event_key: str,
    entities: list[str],
) -> dict[str, Any]:
    return {
        "fact_id": fact_id,
        "item_id": f"l0_macro_{fact_id}",
        "source_provider": source_provider,
        "source_grade": "A",
        "published_at": end_day,
        "observed_at": end_day,
        "one_line_fact": one_line_fact,
        "entity_layer": "exogenous",
        "signal_dimension": signal_dimension,
        "direction_for_wind": direction_for_wind,
        "materiality_tier": materiality_tier,
        "event_outcome": event_outcome,
        "wind_slug": "monetary_banking_macro",
        "wind_label": EXOGENOUS_RADARS["monetary_banking_macro"],
        "affected_tracks_json": json.dumps(affected_tracks, ensure_ascii=False),
        "entities_json": json.dumps(entities, ensure_ascii=False),
        "novelty_tier": novelty_tier,
        "engagement_score": None,
        "cluster_key": event_key,
        "impact_scope": "ecosystem_wide",
        "event_key": event_key,
        "url": "",
        "model_tag": "l0_macro_bridge",
    }


def _build_rates_signal(
    ym: str,
    end_day: str,
    u10_now: float | None,
    u10_d90: float | None,
    real_now: float | None,
    real_d90: float | None,
) -> dict[str, Any] | None:
    if u10_now is None and real_now is None:
        return None
    parts: list[str] = []
    if u10_now is not None:
        delta = f" ({u10_d90 * 10000:+.0f}bps)" if u10_d90 is not None else ""
        parts.append(f"10Y UST {u10_now * 100:.2f}%{delta}")
    if real_now is not None:
        delta = f" ({real_d90 * 10000:+.0f}bps)" if real_d90 is not None else ""
        parts.append(f"10Y real {real_now * 100:.2f}%{delta}")
    metrics_txt = ", ".join(parts)

    is_tightening = (real_d90 is not None and real_d90 >= 0.0050) or (
        u10_d90 is not None and u10_d90 >= 0.0060
    )
    is_easing = (real_d90 is not None and real_d90 <= -0.0035) or (
        u10_d90 is not None and u10_d90 <= -0.0035
    )

    if is_tightening:
        return _make_macro_fact(
            fact_id=f"macro_rates_{ym}",
            source_provider="macro_l0_rates",
            end_day=end_day,
            one_line_fact=f"L0 PoT Macro (90d): {metrics_txt} — acute valuation liquidity tightening.",
            signal_dimension="supply_policy",
            direction_for_wind="headwind",
            materiality_tier="industry_moving",
            event_outcome="negative_setback",
            novelty_tier="breakthrough",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra", "digital_assets_ledgers"],
            event_key=f"{ym}_l0_real_rate_tightening",
            entities=["US Treasury", "Real Yields"],
        )
    if is_easing:
        return _make_macro_fact(
            fact_id=f"macro_rates_{ym}",
            source_provider="macro_l0_rates",
            end_day=end_day,
            one_line_fact=f"L0 PoT Macro (90d): {metrics_txt} — discount-rate easing relief.",
            signal_dimension="supply_policy",
            direction_for_wind="tailwind",
            materiality_tier="company_material",
            event_outcome="positive_expansion",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra"],
            event_key=f"{ym}_l0_rate_easing",
            entities=["US Treasury", "Real Yields"],
        )
    return _make_macro_fact(
        fact_id=f"macro_rates_{ym}",
        source_provider="macro_l0_rates",
        end_day=end_day,
        one_line_fact=f"L0 PoT Macro (90d): {metrics_txt} — rates rangebound.",
        signal_dimension="supply_policy",
        direction_for_wind="neutral",
        materiality_tier="company_material",
        event_outcome="neutral_factual",
        novelty_tier="routine",
        affected_tracks=[],
        event_key=f"{ym}_l0_rates_neutral",
        entities=["US Treasury", "Real Yields"],
    )


def _build_vol_signal(
    ym: str,
    end_day: str,
    core_pce: float | None,
    vix_now: float | None,
    ndx_ret_90d: float | None,
) -> dict[str, Any] | None:
    if core_pce is None and vix_now is None and ndx_ret_90d is None:
        return None
    parts: list[str] = []
    if core_pce is not None:
        parts.append(f"Core PCE YoY {core_pce * 100:.2f}%")
    if vix_now is not None:
        parts.append(f"VIX {vix_now:.1f}")
    if ndx_ret_90d is not None:
        parts.append(f"NDX 90d {ndx_ret_90d * 100:+.1f}%")
    metrics_txt = ", ".join(parts)

    is_inflation_vol = (
        core_pce is not None and vix_now is not None and core_pce >= 0.040 and vix_now >= 25.0
    )
    is_market_panic = (
        vix_now is not None and ndx_ret_90d is not None and vix_now >= 30.0 and ndx_ret_90d <= -0.05
    )
    is_goldilocks = (
        core_pce is not None
        and vix_now is not None
        and ndx_ret_90d is not None
        and core_pce <= 0.025
        and vix_now <= 15.0
        and ndx_ret_90d >= 0.04
    )

    if is_inflation_vol and is_market_panic:
        label = "inflation & market-selloff risk-off stress"
        ev_key = f"{ym}_l0_inflation_panic_stress"
    elif is_inflation_vol:
        label = "inflation & volatility risk-off stress"
        ev_key = f"{ym}_l0_inflation_vol_stress"
    elif is_market_panic:
        label = "acute equity volatility & market-selloff stress"
        ev_key = f"{ym}_l0_market_panic_stress"
    else:
        label = ""
        ev_key = ""

    if label:
        return _make_macro_fact(
            fact_id=f"macro_vol_{ym}",
            source_provider="macro_l0_vol",
            end_day=end_day,
            one_line_fact=f"L0 PoT Macro: {metrics_txt} — {label}.",
            signal_dimension="headwind_fade",
            direction_for_wind="headwind",
            materiality_tier="industry_moving",
            event_outcome="negative_setback",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra", "consumer_internet_media"],
            event_key=ev_key,
            entities=["Core PCE", "VIX", "NDX"],
        )
    if is_goldilocks:
        return _make_macro_fact(
            fact_id=f"macro_vol_{ym}",
            source_provider="macro_l0_vol",
            end_day=end_day,
            one_line_fact=f"L0 PoT Macro: {metrics_txt} — benign inflation & supportive risk liquidity.",
            signal_dimension="supply_policy",
            direction_for_wind="tailwind",
            materiality_tier="company_material",
            event_outcome="positive_expansion",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "consumer_internet_media"],
            event_key=f"{ym}_l0_goldilocks_liquidity",
            entities=["Core PCE", "VIX", "NDX"],
        )
    return _make_macro_fact(
        fact_id=f"macro_vol_{ym}",
        source_provider="macro_l0_vol",
        end_day=end_day,
        one_line_fact=f"L0 PoT Macro: {metrics_txt} — mixed macro backdrop.",
        signal_dimension="supply_policy",
        direction_for_wind="neutral",
        materiality_tier="company_material",
        event_outcome="neutral_factual",
        novelty_tier="routine",
        affected_tracks=[],
        event_key=f"{ym}_l0_vol_neutral",
        entities=["Core PCE", "VIX", "NDX"],
    )


def load_macro_regime_facts_with_meta(
    macro_db_path: Path | None,
    start_date: str,
    end_date: str,
    *,
    max_stale_days: int = DEFAULT_MAX_STALE_DAYS,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Query L0 macro_series.sqlite read-only (PoT) and return (facts, {'stale_series': [...]})."""
    _ = start_date
    meta: dict[str, Any] = {"stale_series": []}
    if macro_db_path is None:
        return [], meta
    resolved = Path(macro_db_path).resolve()
    if not resolved.is_file():
        return [], meta

    end_day = end_date[:10]
    ym = end_day[:7]
    stale_series: list[str] = []
    conn = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        u10_cur, s1 = _latest_pot_obs(conn, "rates.ust_10y", end_day, end_day, max_stale_days=max_stale_days)
        u10_prev = _obs_90d_ago(conn, "rates.ust_10y", u10_cur[0], end_day) if u10_cur else None
        real_cur, s2 = _latest_pot_obs(conn, "rates.ust_real_10y", end_day, end_day, max_stale_days=max_stale_days)
        real_prev = _obs_90d_ago(conn, "rates.ust_real_10y", real_cur[0], end_day) if real_cur else None
        pce_cur, s3 = _latest_pot_obs(conn, "macro.us_core_pce_yoy", end_day, end_day, max_stale_days=max_stale_days)
        vix_cur, s4 = _latest_pot_obs(conn, "index.vix", end_day, end_day, max_stale_days=max_stale_days)
        ndx_cur, s5 = _latest_pot_obs(conn, "index.ndx", end_day, end_day, max_stale_days=max_stale_days)
        ndx_prev = _obs_90d_ago(conn, "index.ndx", ndx_cur[0], end_day) if ndx_cur else None
        for marker in (s1, s2, s3, s4, s5):
            if marker:
                stale_series.append(marker)
    finally:
        conn.close()

    meta["stale_series"] = stale_series
    u10_now = u10_cur[1] if u10_cur else None
    u10_d90 = (u10_cur[1] - u10_prev[1]) if (u10_cur and u10_prev) else None
    real_now = real_cur[1] if real_cur else None
    real_d90 = (real_cur[1] - real_prev[1]) if (real_cur and real_prev) else None
    core_pce = pce_cur[1] if pce_cur else None
    vix_now = vix_cur[1] if vix_cur else None
    ndx_ret_90d = (
        (ndx_cur[1] / ndx_prev[1] - 1.0)
        if (ndx_cur and ndx_prev and ndx_prev[1] > 0)
        else None
    )

    out: list[dict[str, Any]] = []
    rates_fact = _build_rates_signal(ym, end_day, u10_now, u10_d90, real_now, real_d90)
    if rates_fact is not None:
        out.append(rates_fact)
    vol_fact = _build_vol_signal(ym, end_day, core_pce, vix_now, ndx_ret_90d)
    if vol_fact is not None:
        out.append(vol_fact)
    return out, meta


def load_macro_regime_facts(
    macro_db_path: Path | None,
    start_date: str,
    end_date: str,
    *,
    max_stale_days: int = DEFAULT_MAX_STALE_DAYS,
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper returning only Grade-A macro regime facts."""
    facts, _ = load_macro_regime_facts_with_meta(
        macro_db_path, start_date, end_date, max_stale_days=max_stale_days
    )
    return facts
