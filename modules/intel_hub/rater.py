"""Zero-LLM deterministic orthogonal rater for investable tracks & exogenous radars (V3.1.1).

Key guarantees:
  - Separates Table 1 (Investable Industry Tracks) from Table 2 (Exogenous Macro/Policy/Capital Radar).
  - Propagates exogenous facts onto affected investable tracks via `affected_tracks_json`.
  - High-slope, low-intercept, materiality-weighted formula (`industry_moving=2.2`, `company_material=1.0`).
  - Orthogonal `tailwind_score` (0..100), `headwind_alert` (0..100), and `net_index` (-70..+100).
  - Honestly separates `Unrated` (coverage gap < 2 directional facts) from `Risk-Alert` (active risk!).
  - 100% accounting consistency between table columns and Evidence Breakdown.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from .models import EXOGENOUS_RADARS, INVESTABLE_TRACKS, POSITIVE_DIMENSIONS, WindRatingCard
from .schema import load_atomic_facts_for_window, save_wind_snapshots

_GRADE_WEIGHT: dict[str, float] = {"A": 1.35, "B": 1.0, "C": 0.60}
_MATERIALITY_WEIGHT: dict[str, float] = {"industry_moving": 2.2, "company_material": 1.0, "micro_noise": 0.0}
_NOVELTY_WEIGHT: dict[str, float] = {"breakthrough": 1.35, "material_update": 1.0, "routine": 0.65}


def _fact_strength(fact: dict[str, Any]) -> float:
    gw = _GRADE_WEIGHT.get(str(fact.get("source_grade") or "B"), 1.0)
    mw = _MATERIALITY_WEIGHT.get(str(fact.get("materiality_tier") or "company_material"), 1.0)
    nw = _NOVELTY_WEIGHT.get(str(fact.get("novelty_tier") or "material_update"), 1.0)
    eng = fact.get("engagement_score")
    eng_bonus = 1.0
    if eng is not None and float(eng) > 0:
        eng_bonus = min(1.35, 1.0 + 0.12 * math.log10(max(1.0, float(eng) / 25.0)))
    return gw * mw * nw * eng_bonus


def _score_dim(weighted_sum: float, *, scale: float = 3.4) -> float:
    """Saturating 0..100 score (1 company_material ~25, 1 industry_moving ~48, 3 industry_moving ~86)."""
    if weighted_sum <= 0:
        return 0.0
    return round(min(100.0, 100.0 * (1.0 - math.exp(-weighted_sum / scale))), 1)


def _classify_tier(
    *,
    directional_count: int,
    tailwind_score: float,
    headwind_alert: float,
    net_index: float,
    d1: float,
    effective_active_dims: int,
    source_div: int,
) -> str:
    if directional_count < 2:
        return "Unrated"
    if headwind_alert >= 40.0 and headwind_alert > tailwind_score + 10.0:
        return "Risk-Alert"
    if net_index >= 70.0 and effective_active_dims >= 2 and source_div >= 2:
        return "S"
    if net_index >= 52.0 and (d1 >= 60.0 or effective_active_dims >= 2):
        return "A"
    if net_index >= 34.0:
        return "B"
    if net_index >= 18.0:
        return "C"
    return "Watch"


def _score_entity_group(
    s_day: str,
    e_day: str,
    entity_layer: str,
    wind_slug: str,
    wind_label: str,
    w_facts: list[dict[str, Any]],
) -> WindRatingCard:
    dim_raw: dict[str, float] = {d: 0.0 for d in POSITIVE_DIMENSIONS}
    headwind_raw = 0.0
    tailwind_count = 0
    headwind_count = 0
    neutral_count = 0
    seen_clusters: set[str] = set()
    dir_sources: set[str] = set()
    tw_sources: set[str] = set()
    cluster_best_dir: dict[str, dict[str, Any]] = {}
    sources_by_cluster: dict[str, set[str]] = defaultdict(set)
    background: list[dict[str, Any]] = []

    ordered = sorted(w_facts, key=_fact_strength, reverse=True)
    for f in ordered:
        prov = str(f.get("source_provider") or "")
        ck = str(f.get("cluster_key") or f.get("fact_id") or "")
        direction = str(f.get("direction_for_wind") or "neutral")
        dim = str(f.get("signal_dimension") or "")

        if direction == "neutral":
            neutral_count += 1
            background.append(
                {
                    "fact_id": str(f["fact_id"]),
                    "published_at": str(f["published_at"])[:10],
                    "source_provider": prov,
                    "source_grade": str(f["source_grade"]),
                    "materiality_tier": str(f.get("materiality_tier") or "company_material"),
                    "propagated_from": f.get("_propagated_from"),
                    "one_line_fact": str(f["one_line_fact"]),
                    "url": str(f.get("url") or ""),
                }
            )
            continue

        dir_sources.add(prov)
        sources_by_cluster[ck].add(prov)
        if ck not in cluster_best_dir:
            cluster_best_dir[ck] = f

        dup_factor = 0.35 if ck in seen_clusters else 1.0
        seen_clusters.add(ck)
        # Exogenous macro/policy/capital facts carry 0.55x spillover weight vs direct track events
        prop_factor = 0.55 if f.get("_propagated_from") else 1.0
        strength = _fact_strength(f) * dup_factor * prop_factor

        if direction == "headwind" or dim == "headwind_fade":
            headwind_raw += strength
            headwind_count += 1
        elif dim in dim_raw:
            dim_raw[dim] += strength
            tailwind_count += 1
            tw_sources.add(prov)

    dim_scores = {d: _score_dim(dim_raw[d], scale=3.4) for d in POSITIVE_DIMENSIONS}
    effective_active_dims = sum(1 for v in dim_scores.values() if v >= 35.0)
    top_dims = sorted(dim_scores.values(), reverse=True)
    d1, d2 = top_dims[0], top_dims[1]

    # High-slope dominant-dimension formula (eliminates weak multi-tag high-intercept distortion)
    tailwind_score = round(
        min(
            100.0,
            0.55 * d1
            + 0.25 * d2
            + 0.12 * (effective_active_dims / 5.0 * 100.0)
            + 0.08 * (min(len(tw_sources), 4) / 4.0 * 100.0),
        ),
        1,
    )
    headwind_alert = _score_dim(headwind_raw, scale=2.8)
    net_index = round(tailwind_score - 0.70 * headwind_alert, 1)
    dir_count = tailwind_count + headwind_count

    tier = _classify_tier(
        directional_count=dir_count,
        tailwind_score=tailwind_score,
        headwind_alert=headwind_alert,
        net_index=net_index,
        d1=d1,
        effective_active_dims=effective_active_dims,
        source_div=len(dir_sources),
    )

    top_facts = [
        {
            "fact_id": str(f["fact_id"]),
            "published_at": str(f["published_at"])[:10],
            "source_provider": str(f["source_provider"]),
            "source_grade": str(f["source_grade"]),
            "signal_dimension": str(f["signal_dimension"]),
            "direction_for_wind": str(f["direction_for_wind"]),
            "materiality_tier": str(f.get("materiality_tier") or "company_material"),
            "propagated_from": f.get("_propagated_from"),
            "engagement_score": f.get("engagement_score"),
            "corroboration_count": len(sources_by_cluster[ck]),
            "one_line_fact": str(f["one_line_fact"]),
            "url": str(f.get("url") or ""),
        }
        for ck, f in list(cluster_best_dir.items())[:6]
    ]

    return WindRatingCard(
        window_start=s_day,
        window_end=e_day,
        entity_layer=entity_layer,
        wind_slug=wind_slug,
        wind_label=wind_label,
        rating_tier=tier,
        tailwind_score=tailwind_score,
        headwind_alert=headwind_alert,
        net_index=net_index,
        dim_scores=dim_scores,
        active_dimensions=effective_active_dims,
        source_diversity=len(dir_sources),
        fact_count=len(w_facts),
        tailwind_count=tailwind_count,
        headwind_count=headwind_count,
        neutral_count=neutral_count,
        top_facts=top_facts,
        background_facts=background[:3],
    )


def _sort_key(card: WindRatingCard) -> tuple[int, float, float, int]:
    # Keep rated tracks/radars above Unrated blind spots
    is_rated = 1 if card.rating_tier != "Unrated" else 0
    return (is_rated, card.net_index, card.tailwind_score, card.source_diversity)


def rate_window(
    db_path: Path, start_date: str, end_date: str, *, save: bool = False
) -> dict[str, Any]:
    """Compute separate orthogonal rating tables for investable tracks and exogenous radars."""
    s_day, e_day = start_date[:10], end_date[:10]
    facts = load_atomic_facts_for_window(db_path, s_day, e_day)

    track_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    exog_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    propagated_edges = 0

    for f in facts:
        layer = str(f.get("entity_layer") or "track")
        slug = str(f.get("wind_slug") or "")
        if layer == "exogenous" and slug in EXOGENOUS_RADARS:
            exog_groups[slug].append(f)
            try:
                affected = json.loads(str(f.get("affected_tracks_json") or "[]"))
            except json.JSONDecodeError:
                affected = []
            for t_slug in affected:
                if t_slug in INVESTABLE_TRACKS:
                    prop_copy = dict(f)
                    prop_copy["_propagated_from"] = slug
                    track_groups[t_slug].append(prop_copy)
                    propagated_edges += 1
        elif slug in INVESTABLE_TRACKS:
            track_groups[slug].append(f)

    track_cards = [
        _score_entity_group(s_day, e_day, "track", slug, INVESTABLE_TRACKS[slug], g_facts)
        for slug, g_facts in track_groups.items()
    ]
    exog_cards = [
        _score_entity_group(s_day, e_day, "exogenous", slug, EXOGENOUS_RADARS[slug], g_facts)
        for slug, g_facts in exog_groups.items()
    ]
    track_cards.sort(key=_sort_key, reverse=True)
    exog_cards.sort(key=_sort_key, reverse=True)

    all_cards = track_cards + exog_cards
    saved = save_wind_snapshots(db_path, all_cards) if save else 0
    return {
        "window_start": s_day,
        "window_end": e_day,
        "facts_considered": len(facts),
        "propagated_exogenous_links": propagated_edges,
        "tracks_rated": len(track_cards),
        "exogenous_rated": len(exog_cards),
        "saved_snapshots": saved,
        "track_cards": [c.to_dict() for c in track_cards],
        "exogenous_cards": [c.to_dict() for c in exog_cards],
    }


def _render_cards_table(cards: list[dict[str, Any]], heading: str) -> list[str]:
    lines = [
        heading,
        "",
        "| Rank | Tier | Net | TW | HW Alert | Name | Tech | VC | PMF | Incumb | Supply/Pol | DirSrc | TW/HW/Neu |",
        "| :---: | :---: | :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for idx, c in enumerate(cards, start=1):
        ds = c["dim_scores"]
        lines.append(
            f"| {idx} | **{c['rating_tier']}** | `{c['net_index']:+.1f}` | `{c['tailwind_score']:.1f}` | `{c['headwind_alert']:.1f}` "
            f"| {c['wind_label']} (`{c['wind_slug']}`) "
            f"| {ds['tech_spark']:.0f} | {ds['vc_capital']:.0f} | {ds['organic_pmf']:.0f} "
            f"| {ds['incumbent_pivot']:.0f} | {ds['supply_policy']:.0f} "
            f"| {c['source_diversity']} | {c['tailwind_count']}/{c['headwind_count']}/{c['neutral_count']} |"
        )
    if not cards:
        lines.append("| — | — | — | — | — | *(no items)* | — | — | — | — | — | — | — |")
    lines.append("")
    return lines


def _render_evidence(cards: list[dict[str, Any]], heading: str, *, limit: int = 8) -> list[str]:
    lines = [heading, ""]
    for c in cards[:limit]:
        lines.append(
            f"### {c['rating_tier']} · Net `{c['net_index']:+.1f}` (TW `{c['tailwind_score']:.1f}` / HW `{c['headwind_alert']:.1f}`) — {c['wind_label']} (`{c['wind_slug']}`)"
        )
        if not c["top_facts"]:
            lines.append("- *(no directional facts scored; background only)*")
        for f in c["top_facts"]:
            sign = "+" if f["direction_for_wind"] == "tailwind" else "-"
            via = f" · via `{f['propagated_from']}`" if f.get("propagated_from") else ""
            mat = "★" if f.get("materiality_tier") == "industry_moving" else "·"
            corr = f" ×{f['corroboration_count']}" if f.get("corroboration_count", 1) > 1 else ""
            eng = f" · {int(f['engagement_score'])}pts" if f.get("engagement_score") else ""
            url = f" ([src]({f['url']}))" if f.get("url") else ""
            lines.append(
                f"- `{sign}` {mat} `{f['published_at']}` `{f['source_grade']}` `{f['source_provider']}` `{f['signal_dimension']}`{via}{corr}{eng}: {f['one_line_fact']}{url}"
            )
        if c.get("background_facts"):
            lines.append(f"- *Background (unscored, {c['neutral_count']} neutral)*: " + " | ".join(b["one_line_fact"] for b in c["background_facts"][:2]))
        lines.append("")
    return lines


def render_rating_board_markdown(rating_result: dict[str, Any]) -> str:
    """Render two separated, accounting-consistent rating tables with evidence breakdown."""
    lines = [
        f"# Intel Hub Rating Board V3.1.1 ({rating_result['window_start']} .. {rating_result['window_end']})",
        "",
        "> **Reference Only**: Transparent two-layer orthogonal rating (`Tailwind` vs `Headwind Alert`, `Unrated` = coverage gap < 2 directional facts) to support human judgment. Does **not** declare a mainline or give investment advice.",
        "",
        f"- **Facts Considered (PoT)**: `{rating_result['facts_considered']}` | **Exogenous→Track Links**: `{rating_result['propagated_exogenous_links']}`",
        "",
    ]
    lines.extend(_render_cards_table(rating_result["track_cards"], "## 1. Investable Industry Tracks"))
    lines.extend(_render_cards_table(rating_result["exogenous_cards"], "## 2. Exogenous Drivers Radar (Macro / Policy / Capital)"))
    lines.extend(_render_evidence(rating_result["track_cards"], "## 3. Track Evidence Breakdown (Directional Scored Only)", limit=10))
    lines.extend(_render_evidence(rating_result["exogenous_cards"], "## 4. Exogenous Radar Evidence", limit=4))
    return "\n".join(lines).rstrip() + "\n"
