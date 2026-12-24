"""Zero-LLM deterministic transparent 5-dimensional candidate wind rating engine.

Produces explainable reference rating cards (S / A / B / C / Watch) linked to real atomic
facts so human judgment remains firmly in control — never declares winners or buy/sell calls.
"""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path
from typing import Any

from .models import POSITIVE_DIMENSIONS, WindRatingCard
from .schema import load_atomic_facts_for_window, save_wind_snapshots

_GRADE_WEIGHT: dict[str, float] = {"A": 1.35, "B": 1.0, "C": 0.65}
_NOVELTY_WEIGHT: dict[str, float] = {"breakthrough": 1.45, "material_update": 1.0, "routine": 0.55}


def _fact_strength(fact: dict[str, Any]) -> float:
    gw = _GRADE_WEIGHT.get(str(fact.get("source_grade") or "B"), 1.0)
    nw = _NOVELTY_WEIGHT.get(str(fact.get("novelty_tier") or "material_update"), 1.0)
    eng = fact.get("engagement_score")
    eng_bonus = 1.0
    if eng is not None and float(eng) > 0:
        # Smoothly reward high organic HN points (250 -> ~1.15x, 1000 -> ~1.35x, capped at 1.45x)
        eng_bonus = min(1.45, 1.0 + 0.14 * math.log10(max(1.0, float(eng) / 20.0)))
    return gw * nw * eng_bonus


def _score_dim_intensity(weighted_sum: float) -> float:
    """Saturating 0..100 score per dimension (1 strong fact ~32, 3 strong facts ~69, 6+ ~90+)."""
    if weighted_sum <= 0:
        return 0.0
    return round(min(100.0, 100.0 * (1.0 - math.exp(-weighted_sum / 2.6))), 1)


def _classify_rating_tier(composite: float, active_dims: int, source_diversity: int) -> str:
    if composite >= 75.0 and active_dims >= 3 and source_diversity >= 2:
        return "S"
    if composite >= 55.0 and active_dims >= 2:
        return "A"
    if composite >= 35.0:
        return "B"
    if composite >= 18.0:
        return "C"
    return "Watch"


def rate_window(
    db_path: Path,
    start_date: str,
    end_date: str,
    *,
    save: bool = False,
) -> dict[str, Any]:
    """Compute transparent 5-dim wind rating cards strictly inside [start_date, end_date]."""
    s_day, e_day = start_date[:10], end_date[:10]
    facts = load_atomic_facts_for_window(db_path, s_day, e_day)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in facts:
        grouped[str(f["wind_slug"])].append(f)

    cards: list[WindRatingCard] = []
    for wind_slug, w_facts in grouped.items():
        # Pick representative display label (most frequent)
        label_counts: dict[str, int] = defaultdict(int)
        for f in w_facts:
            label_counts[str(f.get("wind_label") or wind_slug)] += 1
        wind_label = max(label_counts.items(), key=lambda kv: kv[1])[0]

        # Deduplicate near-identical cluster facts:
        #   - Only `tailwind` facts build positive dimension momentum (`neutral` = info-only, 0 boost!).
        #   - `headwind` facts (whether `headwind_fade` or restrictive `supply_policy`) add explicit penalty.
        #   - `top_facts` keeps only the single strongest item per `cluster_key`.
        #   - `source_diversity` counts distinct providers across non-neutral distinct clusters.
        dim_raw: dict[str, float] = {d: 0.0 for d in POSITIVE_DIMENSIONS}
        headwind_raw = 0.0
        headwind_count = 0
        seen_clusters: set[str] = set()
        cluster_best_fact: dict[str, dict[str, Any]] = {}
        sources_by_cluster: dict[str, set[str]] = defaultdict(set)
        all_directional_sources: set[str] = set()

        ordered_facts = sorted(w_facts, key=_fact_strength, reverse=True)
        for f in ordered_facts:
            prov = str(f.get("source_provider") or "")
            ck = str(f.get("cluster_key") or f.get("fact_id") or "")
            direction = str(f.get("direction_for_wind") or "neutral")
            dim = str(f.get("signal_dimension") or "")

            if ck not in cluster_best_fact:
                cluster_best_fact[ck] = f
            sources_by_cluster[ck].add(prov)

            if direction == "neutral":
                continue
            all_directional_sources.add(prov)

            dup_factor = 0.35 if ck in seen_clusters else 1.0
            seen_clusters.add(ck)
            strength = _fact_strength(f) * dup_factor
            if direction == "headwind" or dim == "headwind_fade":
                headwind_raw += strength
                headwind_count += 1
            elif dim in dim_raw:
                dim_raw[dim] += strength

        dim_scores = {d: _score_dim_intensity(dim_raw[d]) for d in POSITIVE_DIMENSIONS}
        active_dims = sum(1 for d in POSITIVE_DIMENSIONS if dim_raw[d] > 0)
        source_div = len(all_directional_sources)

        # Transparent composite:
        #   - Average top-3 dimension strength (rewards depth) * 0.50
        #   - Breadth across 5 dimensions (active_dims / 5 * 100) * 0.30
        #   - Source diversity (min(source_div, 4) / 4 * 100) * 0.20
        #   - Minus explicit headwind penalty (capped at 35 pts)
        top3_avg = sum(sorted(dim_scores.values(), reverse=True)[:3]) / 3.0
        breadth_score = (active_dims / 5.0) * 100.0
        diversity_score = (min(source_div, 4) / 4.0) * 100.0
        headwind_penalty = round(min(35.0, headwind_raw * 6.5), 1)
        raw_composite = 0.50 * top3_avg + 0.30 * breadth_score + 0.20 * diversity_score - headwind_penalty
        composite = round(max(0.0, min(100.0, raw_composite)), 1)
        tier = _classify_rating_tier(composite, active_dims, source_div)

        top_facts = [
            {
                "fact_id": str(f["fact_id"]),
                "published_at": str(f["published_at"])[:10],
                "source_provider": str(f["source_provider"]),
                "source_grade": str(f["source_grade"]),
                "signal_dimension": str(f["signal_dimension"]),
                "direction_for_wind": str(f["direction_for_wind"]),
                "novelty_tier": str(f["novelty_tier"]),
                "engagement_score": f.get("engagement_score"),
                "corroboration_count": len(sources_by_cluster[ck]),
                "one_line_fact": str(f["one_line_fact"]),
                "url": str(f.get("url") or ""),
            }
            for ck, f in list(cluster_best_fact.items())[:6]
        ]

        cards.append(
            WindRatingCard(
                window_start=s_day,
                window_end=e_day,
                wind_slug=wind_slug,
                wind_label=wind_label,
                rating_tier=tier,
                composite_score=composite,
                dim_scores=dim_scores,
                active_dimensions=active_dims,
                source_diversity=source_div,
                fact_count=len(w_facts),
                headwind_count=headwind_count,
                headwind_penalty=headwind_penalty,
                top_facts=top_facts,
            )
        )

    cards.sort(key=lambda c: (c.composite_score, c.source_diversity, c.fact_count), reverse=True)
    saved = save_wind_snapshots(db_path, cards) if save else 0
    return {
        "window_start": s_day,
        "window_end": e_day,
        "facts_considered": len(facts),
        "winds_rated": len(cards),
        "saved_snapshots": saved,
        "cards": [c.to_dict() for c in cards],
    }


def render_rating_board_markdown(rating_result: dict[str, Any]) -> str:
    """Render an objective, human-readable 5-dimensional rating board with evidence links."""
    lines = [
        f"# Candidate Venture & Cycle Winds — Transparent Rating Board ({rating_result['window_start']} .. {rating_result['window_end']})",
        "",
        "> **Reference Only**: Automated aggregation & transparent 5-dimensional scoring to support human judgment. Does **not** declare a mandatory mainline or give investment advice.",
        "",
        f"- **Facts Considered (PoT)**: `{rating_result['facts_considered']}` | **Candidate Winds**: `{rating_result['winds_rated']}`",
        "",
        "| Rank | Tier | Score | Wind | Tech | VC | PMF | Incumbent | Supply/Policy | Penalty | Sources | Facts (HW) |",
        "| :---: | :---: | :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    cards = rating_result.get("cards") or []
    for idx, c in enumerate(cards, start=1):
        ds = c["dim_scores"]
        lines.append(
            f"| {idx} | **{c['rating_tier']}** | `{c['composite_score']:.1f}` | {c['wind_label']} (`{c['wind_slug']}`) "
            f"| {ds['tech_spark']:.0f} | {ds['vc_capital']:.0f} | {ds['organic_pmf']:.0f} "
            f"| {ds['incumbent_pivot']:.0f} | {ds['supply_policy']:.0f} | -{c['headwind_penalty']:.1f} "
            f"| {c['source_diversity']} | {c['fact_count']} ({c['headwind_count']}) |"
        )
    lines.append("")
    lines.append("## Evidence Breakdown (Top Winds)")
    lines.append("")
    for c in cards[:8]:
        lines.append(
            f"### {c['rating_tier']} · `{c['composite_score']:.1f}` — {c['wind_label']} (`{c['wind_slug']}`)"
        )
        for f in c["top_facts"]:
            eng = f" · {int(f['engagement_score'])} pts" if f.get("engagement_score") else ""
            url = f" ([source]({f['url']}))" if f.get("url") else ""
            lines.append(
                f"- `{f['published_at']}` · `{f['source_grade']}` · `{f['source_provider']}` · `{f['signal_dimension']}`{eng}: {f['one_line_fact']}{url}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"
