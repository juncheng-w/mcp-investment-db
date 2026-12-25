"""Read-only L0 -> L1 deterministic PoT macro regime bridge for modules/intel_hub (RFC-009).

Splits epistemic domains strictly so physical/world macro readings are NEVER blended with
reflexive market pricing or implied-volatility indices:
  - `macro_l0_world_inflation`: pure `world` (`macro.us_core_pce_yoy`)
  - `macro_l0_rates`:           pure `market` (`rates.ust_10y`, `rates.ust_real_10y`)
  - `macro_l0_market_risk`:     pure `market` (`index.vix`, `index.ndx`, `credit.us_hy_oas`)

Every emitted bridge fact carries a `BridgeProvenance` nameplate (`origin_epistemic_domain`,
`origin_derivation_stage`, `origin_series_ids`) validated against `macro_ingestor.catalog`.
Reads `macro_series.sqlite` strictly with `?mode=ro`, `obs_date <= window_end`, and
`vintage_date <= window_end` (zero look-ahead bias, zero LLM cost).
"""

from __future__ import annotations

import json
import sqlite3
from functools import lru_cache
from pathlib import Path
from typing import Any

from modules.causal_ontology import build_bridge_provenance
from modules.macro_ingestor.registry import load_catalog

from .models import EXOGENOUS_RADARS

DEFAULT_MAX_STALE_DAYS = 120
VALID_EPISTEMIC_FILTERS: tuple[str, ...] = ("all", "world_only")
_LOOKBACK_MIN_DAYS = 84
_LOOKBACK_MAX_DAYS = 150

@lru_cache(maxsize=1)
def _get_series_domains() -> dict[str, str]:
    return {cid: defn.epistemic_domain for cid, defn in load_catalog().items()}


def _validate_filter(epistemic_filter: str) -> str:
    val = str(epistemic_filter or "all").strip().lower()
    if val not in VALID_EPISTEMIC_FILTERS:
        raise ValueError(
            f"Invalid epistemic_filter={epistemic_filter!r}; expected one of {VALID_EPISTEMIC_FILTERS}"
        )
    return val


def _latest_pot_obs(
    conn: sqlite3.Connection,
    canonical_id: str,
    max_obs_date: str,
    max_vintage_date: str,
    *,
    max_stale_days: int = DEFAULT_MAX_STALE_DAYS,
) -> tuple[tuple[str, float] | None, str | None]:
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
    return (str(row[0]), float(row[1])) if row is not None else None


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
    origin_series_ids: list[str],
) -> dict[str, Any]:
    prov = build_bridge_provenance(_get_series_domains(), origin_series_ids, stage="derived")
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
        "model_tag": "l0_macro_bridge_v2",
        "origin_epistemic_domain": prov.origin_epistemic_domain,
        "origin_derivation_stage": prov.origin_derivation_stage,
        "origin_series_ids": list(prov.origin_series_ids),
    }


def _build_world_inflation_signal(
    ym: str, end_day: str, core_pce: float | None
) -> dict[str, Any] | None:
    if core_pce is None:
        return None
    metrics_txt = f"Core PCE YoY {core_pce * 100:.2f}%"
    if core_pce >= 0.040:
        return _make_macro_fact(
            fact_id=f"macro_world_inflation_{ym}",
            source_provider="macro_l0_world_inflation",
            end_day=end_day,
            one_line_fact=f"L0 PoT World Macro: {metrics_txt} — elevated underlying inflation pressure.",
            signal_dimension="headwind_fade",
            direction_for_wind="headwind",
            materiality_tier="industry_moving",
            event_outcome="negative_setback",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra", "consumer_internet_media"],
            event_key=f"{ym}_l0_world_high_inflation",
            entities=["Core PCE"],
            origin_series_ids=["macro.us_core_pce_yoy"],
        )
    if core_pce <= 0.025:
        return _make_macro_fact(
            fact_id=f"macro_world_inflation_{ym}",
            source_provider="macro_l0_world_inflation",
            end_day=end_day,
            one_line_fact=f"L0 PoT World Macro: {metrics_txt} — benign underlying inflation backdrop.",
            signal_dimension="supply_policy",
            direction_for_wind="tailwind",
            materiality_tier="company_material",
            event_outcome="positive_expansion",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "consumer_internet_media"],
            event_key=f"{ym}_l0_world_benign_inflation",
            entities=["Core PCE"],
            origin_series_ids=["macro.us_core_pce_yoy"],
        )
    return _make_macro_fact(
        fact_id=f"macro_world_inflation_{ym}",
        source_provider="macro_l0_world_inflation",
        end_day=end_day,
        one_line_fact=f"L0 PoT World Macro: {metrics_txt} — moderate inflation range.",
        signal_dimension="supply_policy",
        direction_for_wind="neutral",
        materiality_tier="company_material",
        event_outcome="neutral_factual",
        novelty_tier="routine",
        affected_tracks=[],
        event_key=f"{ym}_l0_world_inflation_neutral",
        entities=["Core PCE"],
        origin_series_ids=["macro.us_core_pce_yoy"],
    )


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
    origin_ids: list[str] = []
    entities: list[str] = []
    if u10_now is not None:
        origin_ids.append("rates.ust_10y")
        entities.append("US Treasury 10Y")
        delta = f" ({u10_d90 * 10000:+.0f}bps)" if u10_d90 is not None else ""
        parts.append(f"10Y UST {u10_now * 100:.2f}%{delta}")
    if real_now is not None:
        origin_ids.append("rates.ust_real_10y")
        entities.append("TIPS Real Yields")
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
            one_line_fact=f"L0 PoT Market Rates (90d): {metrics_txt} — acute valuation liquidity tightening.",
            signal_dimension="supply_policy",
            direction_for_wind="headwind",
            materiality_tier="industry_moving",
            event_outcome="negative_setback",
            novelty_tier="breakthrough",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra", "digital_assets_ledgers"],
            event_key=f"{ym}_l0_real_rate_tightening",
            entities=entities,
            origin_series_ids=origin_ids,
        )
    if is_easing:
        return _make_macro_fact(
            fact_id=f"macro_rates_{ym}",
            source_provider="macro_l0_rates",
            end_day=end_day,
            one_line_fact=f"L0 PoT Market Rates (90d): {metrics_txt} — discount-rate easing relief.",
            signal_dimension="supply_policy",
            direction_for_wind="tailwind",
            materiality_tier="company_material",
            event_outcome="positive_expansion",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra"],
            event_key=f"{ym}_l0_rate_easing",
            entities=entities,
            origin_series_ids=origin_ids,
        )
    return _make_macro_fact(
        fact_id=f"macro_rates_{ym}",
        source_provider="macro_l0_rates",
        end_day=end_day,
        one_line_fact=f"L0 PoT Market Rates (90d): {metrics_txt} — rates rangebound.",
        signal_dimension="supply_policy",
        direction_for_wind="neutral",
        materiality_tier="company_material",
        event_outcome="neutral_factual",
        novelty_tier="routine",
        affected_tracks=[],
        event_key=f"{ym}_l0_rates_neutral",
        entities=entities,
        origin_series_ids=origin_ids,
    )


def _build_market_risk_signal(
    ym: str,
    end_day: str,
    vix_now: float | None,
    ndx_ret_90d: float | None,
    hy_oas_now: float | None,
) -> dict[str, Any] | None:
    if vix_now is None and ndx_ret_90d is None and hy_oas_now is None:
        return None
    parts: list[str] = []
    origin_ids: list[str] = []
    entities: list[str] = []
    if vix_now is not None:
        origin_ids.append("index.vix")
        entities.append("VIX")
        parts.append(f"VIX {vix_now:.1f}")
    if ndx_ret_90d is not None:
        origin_ids.append("index.ndx")
        entities.append("NDX")
        parts.append(f"NDX 90d {ndx_ret_90d * 100:+.1f}%")
    if hy_oas_now is not None:
        origin_ids.append("credit.us_hy_oas")
        entities.append("HY OAS")
        parts.append(f"HY OAS {hy_oas_now * 100:.2f}%")
    metrics_txt = ", ".join(parts)

    is_panic = (vix_now is not None and ndx_ret_90d is not None and vix_now >= 30.0 and ndx_ret_90d <= -0.05)
    is_credit_stress = hy_oas_now is not None and hy_oas_now >= 0.060
    is_calm_risk_on = (
        vix_now is not None
        and ndx_ret_90d is not None
        and vix_now <= 15.0
        and ndx_ret_90d >= 0.04
        and (hy_oas_now is None or hy_oas_now <= 0.038)
    )

    if is_panic or is_credit_stress:
        lbl = (
            "acute equity volatility & credit stress"
            if (is_panic and is_credit_stress)
            else ("acute equity volatility & market-selloff stress" if is_panic else "high-yield credit spread stress")
        )
        return _make_macro_fact(
            fact_id=f"macro_market_risk_{ym}",
            source_provider="macro_l0_market_risk",
            end_day=end_day,
            one_line_fact=f"L0 PoT Market Risk: {metrics_txt} — {lbl}.",
            signal_dimension="headwind_fade",
            direction_for_wind="headwind",
            materiality_tier="industry_moving",
            event_outcome="negative_setback",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "fintech_financial_infra", "consumer_internet_media"],
            event_key=f"{ym}_l0_market_risk_stress",
            entities=entities,
            origin_series_ids=origin_ids,
        )
    if is_calm_risk_on:
        return _make_macro_fact(
            fact_id=f"macro_market_risk_{ym}",
            source_provider="macro_l0_market_risk",
            end_day=end_day,
            one_line_fact=f"L0 PoT Market Risk: {metrics_txt} — calm volatility & supportive risk appetite.",
            signal_dimension="supply_policy",
            direction_for_wind="tailwind",
            materiality_tier="company_material",
            event_outcome="positive_expansion",
            novelty_tier="material_update",
            affected_tracks=["cloud_network_infra", "consumer_internet_media"],
            event_key=f"{ym}_l0_market_risk_on",
            entities=entities,
            origin_series_ids=origin_ids,
        )
    return _make_macro_fact(
        fact_id=f"macro_market_risk_{ym}",
        source_provider="macro_l0_market_risk",
        end_day=end_day,
        one_line_fact=f"L0 PoT Market Risk: {metrics_txt} — neutral market risk pricing.",
        signal_dimension="supply_policy",
        direction_for_wind="neutral",
        materiality_tier="company_material",
        event_outcome="neutral_factual",
        novelty_tier="routine",
        affected_tracks=[],
        event_key=f"{ym}_l0_market_risk_neutral",
        entities=entities,
        origin_series_ids=origin_ids,
    )


def load_macro_regime_facts_with_meta(
    macro_db_path: Path | None,
    start_date: str,
    end_date: str,
    *,
    max_stale_days: int = DEFAULT_MAX_STALE_DAYS,
    epistemic_filter: str = "all",
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Query L0 macro_series.sqlite read-only (PoT) with separated world/market bridge tracks."""
    _ = start_date
    eff_filter = _validate_filter(epistemic_filter)
    meta: dict[str, Any] = {
        "stale_series": [],
        "epistemic_filter": eff_filter,
        "epistemic_breakdown": {"world": 0, "market": 0},
    }
    if macro_db_path is None:
        return [], meta
    resolved = Path(macro_db_path).resolve()
    if not resolved.is_file():
        return [], meta

    end_day = end_date[:10]
    ym = end_day[:7]
    stale_series: list[str] = []
    u10_cur = u10_prev = real_cur = real_prev = vix_cur = ndx_cur = ndx_prev = hy_cur = None

    conn = sqlite3.connect(f"{resolved.as_uri()}?mode=ro", uri=True, timeout=10.0)
    try:
        pce_cur, s_pce = _latest_pot_obs(conn, "macro.us_core_pce_yoy", end_day, end_day, max_stale_days=max_stale_days)
        if s_pce:
            stale_series.append(s_pce)
        if eff_filter == "all":
            u10_cur, s1 = _latest_pot_obs(conn, "rates.ust_10y", end_day, end_day, max_stale_days=max_stale_days)
            u10_prev = _obs_90d_ago(conn, "rates.ust_10y", u10_cur[0], end_day) if u10_cur else None
            real_cur, s2 = _latest_pot_obs(conn, "rates.ust_real_10y", end_day, end_day, max_stale_days=max_stale_days)
            real_prev = _obs_90d_ago(conn, "rates.ust_real_10y", real_cur[0], end_day) if real_cur else None
            vix_cur, s3 = _latest_pot_obs(conn, "index.vix", end_day, end_day, max_stale_days=max_stale_days)
            ndx_cur, s4 = _latest_pot_obs(conn, "index.ndx", end_day, end_day, max_stale_days=max_stale_days)
            ndx_prev = _obs_90d_ago(conn, "index.ndx", ndx_cur[0], end_day) if ndx_cur else None
            hy_cur, s5 = _latest_pot_obs(conn, "credit.us_hy_oas", end_day, end_day, max_stale_days=max_stale_days)
            for marker in (s1, s2, s3, s4, s5):
                if marker:
                    stale_series.append(marker)
    finally:
        conn.close()

    out: list[dict[str, Any]] = []
    world_fact = _build_world_inflation_signal(ym, end_day, pce_cur[1] if pce_cur else None)
    if world_fact is not None:
        out.append(world_fact)

    if eff_filter == "all":
        u10_d90 = (u10_cur[1] - u10_prev[1]) if (u10_cur and u10_prev) else None
        real_d90 = (real_cur[1] - real_prev[1]) if (real_cur and real_prev) else None
        ndx_ret_90d = (
            (ndx_cur[1] / ndx_prev[1] - 1.0)
            if (ndx_cur and ndx_prev and ndx_prev[1] > 0)
            else None
        )
        rates_fact = _build_rates_signal(
            ym, end_day, u10_cur[1] if u10_cur else None, u10_d90, real_cur[1] if real_cur else None, real_d90
        )
        if rates_fact is not None:
            out.append(rates_fact)
        risk_fact = _build_market_risk_signal(
            ym, end_day, vix_cur[1] if vix_cur else None, ndx_ret_90d, hy_cur[1] if hy_cur else None
        )
        if risk_fact is not None:
            out.append(risk_fact)

    breakdown = {
        "world": sum(1 for f in out if f.get("origin_epistemic_domain") == "world"),
        "market": sum(1 for f in out if f.get("origin_epistemic_domain") == "market"),
    }
    meta["stale_series"] = stale_series
    meta["epistemic_breakdown"] = breakdown
    return out, meta


def load_macro_regime_facts(
    macro_db_path: Path | None,
    start_date: str,
    end_date: str,
    *,
    max_stale_days: int = DEFAULT_MAX_STALE_DAYS,
    epistemic_filter: str = "all",
) -> list[dict[str, Any]]:
    """Backward-compatible wrapper returning separated Grade-A regime facts."""
    facts, _ = load_macro_regime_facts_with_meta(
        macro_db_path, start_date, end_date,
        max_stale_days=max_stale_days, epistemic_filter=epistemic_filter,
    )
    return facts
