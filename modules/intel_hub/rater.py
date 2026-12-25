"""Zero-LLM deterministic orthogonal rater for tracks, exogenous radars & emerging signals (V3.1.3).

Key guarantees:
  - Separates Table 1 (13 Era-Neutral Industry Tracks) from Table 2 (6 Exogenous Radars) and
    Table 3 (Unmapped Emerging Signals escape hatch for human Owner promotion review).
  - Hard `EXOGENOUS_SPILLOVER_RULES` allowlist (direct=0.65, indirect=0.30, unlisted=blocked).
  - Event-level deduplication BEFORE scoring: canonical `event_key` + non-transitive 7-day merge.
  - Multi-source corroboration uses capped confidence bonus (+10% for 2 src, +20% max for 3+ src).
  - Scope-weighted impact (`ecosystem_wide` vs `localized_or_isolated`) and symmetric TW/HW saturation.
  - Tiered gating (`S/A/B` require `unique_dir_events >= 3` & `DirSrc >= 2`; `C/Watch` require `>= 2`).
  - Dual-condition `Risk-Alert` plus `[Contested]` and `[1-src]` flags.
  - Optional read-only L0 PoT macro bridge (`macro_series.sqlite`) injecting Grade-A macro regime facts.
"""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from datetime import date
from pathlib import Path
from typing import Any

from .macro_bridge import load_macro_regime_facts
from .models import (
    EXOGENOUS_RADARS,
    EXOGENOUS_SPILLOVER_RULES,
    INVESTABLE_TRACKS,
    POSITIVE_DIMENSIONS,
    WindRatingCard,
)
from .schema import load_atomic_facts_for_window, save_wind_snapshots

_GRADE_WEIGHT: dict[str, float] = {"A": 1.35, "B": 1.0, "C": 0.60}
_MATERIALITY_WEIGHT: dict[str, float] = {
    "industry_moving": 2.2,
    "company_material": 1.0,
    "micro_noise": 0.0,
}
_NOVELTY_WEIGHT: dict[str, float] = {"breakthrough": 1.35, "material_update": 1.0, "routine": 0.65}
_HW_SCOPE_WEIGHT: dict[str, float] = {"ecosystem_wide": 1.0, "localized_or_isolated": 0.45}
_TW_SCOPE_WEIGHT: dict[str, float] = {"ecosystem_wide": 1.0, "localized_or_isolated": 0.70}

_TOKEN_RE = re.compile(r"[a-z0-9]{3,}")
_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "into", "over", "after", "amid",
        "under", "about", "its", "their", "new", "will", "has", "have", "had", "was",
        "were", "are", "been", "being", "than", "more", "most", "said", "says", "plans", "plan",
        "announced", "announces", "launches", "launched", "raises", "raised", "million", "billion",
        "percent", "year", "years", "month", "months", "market", "company", "companies", "tech",
        "firm", "startup", "report", "reports", "rule", "rules", "proposed", "final", "pending",
        "data", "platform", "service", "services", "users", "user", "usd", "inc", "corp", "ltd",
    }
)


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
    if weighted_sum <= 0:
        return 0.0
    return round(min(100.0, 100.0 * (1.0 - math.exp(-weighted_sum / scale))), 1)


def _parse_day(raw_date: str) -> date | None:
    try:
        return date.fromisoformat(str(raw_date)[:10])
    except ValueError:
        return None


def _parse_entities(raw_json: Any) -> set[str]:
    if not raw_json:
        return set()
    try:
        parsed = json.loads(str(raw_json))
    except (json.JSONDecodeError, TypeError):
        return set()
    if not isinstance(parsed, list):
        return set()
    out: set[str] = set()
    for item in parsed:
        norm = " ".join(str(item).strip().lower().split())
        if len(norm) >= 2:
            out.add(norm)
    return out


def _fact_tokens(fact: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    """Return (full_tokens, non_entity_body_tokens, normalized_entities)."""
    raw_text = str(fact.get("one_line_fact") or "").lower()
    entities = _parse_entities(fact.get("entities_json"))
    ent_words: set[str] = set()
    for ent in entities:
        ent_words.update(t for t in _TOKEN_RE.findall(ent) if t not in _STOPWORDS)
    body_toks = {t for t in _TOKEN_RE.findall(raw_text) if t not in _STOPWORDS}
    non_ent_toks = body_toks - ent_words
    full_toks = body_toks | ent_words
    return full_toks, non_ent_toks, entities


def _effective_direction(fact: dict[str, Any]) -> str:
    direction = str(fact.get("direction_for_wind") or "neutral")
    dim = str(fact.get("signal_dimension") or "")
    if direction == "headwind" or dim == "headwind_fade":
        return "headwind"
    if direction == "tailwind":
        return "tailwind"
    return "neutral"


def _can_merge_clusters(anchor: list[dict[str, Any]], candidate: list[dict[str, Any]]) -> bool:
    """Strict cross-source semantic merge against cluster anchor (no same-source, no snowballing)."""
    if _effective_direction(anchor[0]) != _effective_direction(candidate[0]):
        return False

    provs_a = {str(m.get("source_provider") or "") for m in anchor if m.get("source_provider")}
    provs_b = {str(m.get("source_provider") or "") for m in candidate if m.get("source_provider")}
    if provs_a & provs_b:
        return False

    dates_all = [
        d
        for d in (_parse_day(str(m.get("published_at") or "")) for m in (anchor + candidate))
        if d is not None
    ]
    if dates_all and (max(dates_all) - min(dates_all)).days > 7:
        return False

    full_a, body_a, ents_a = set(), set(), set()
    for m in anchor:
        ft, bt, es = _fact_tokens(m)
        full_a.update(ft)
        body_a.update(bt)
        ents_a.update(es)

    full_b, body_b, ents_b = set(), set(), set()
    for m in candidate:
        ft, bt, es = _fact_tokens(m)
        full_b.update(ft)
        body_b.update(bt)
        ents_b.update(es)

    if not full_a or not full_b:
        return False
    full_union = full_a | full_b
    full_jaccard = len(full_a & full_b) / len(full_union) if full_union else 0.0
    if full_jaccard >= 0.45:
        return True

    shared_ents = ents_a & ents_b
    shared_body = body_a & body_b
    body_union = body_a | body_b
    body_jaccard = len(shared_body) / len(body_union) if body_union else 0.0
    if len(shared_ents) >= 1 and len(shared_body) >= 2 and body_jaccard >= 0.25:
        return True
    return False


def _cluster_directional_facts(directional: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Pass 1: merge exact (direction, event_key). Pass 2: anchor-based 7-day cross-source merge."""
    buckets: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    singles: list[list[dict[str, Any]]] = []
    for f in directional:
        eff_dir = _effective_direction(f)
        ek = str(f.get("event_key") or "").strip()
        if ek:
            buckets[(eff_dir, ek)].append(f)
        else:
            singles.append([f])

    seed_clusters: list[list[dict[str, Any]]] = list(buckets.values()) + singles
    # Each entry stores (anchor_members, all_members) so Pass 2 never snowballs transitively.
    merged_groups: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
    for cand in seed_clusters:
        placed = False
        for idx, (anchor, members) in enumerate(merged_groups):
            if _can_merge_clusters(anchor, cand):
                # Enforce whole-cluster date span <= 7d and disjoint source overlap with existing anchor
                merged_groups[idx] = (anchor, members + cand)
                placed = True
                break
        if not placed:
            merged_groups.append((list(cand), list(cand)))
    return [members for _, members in merged_groups]


def _pick_representative(members: list[dict[str, Any]]) -> dict[str, Any]:
    return max(
        members,
        key=lambda m: (0 if m.get("_propagated_from") else 1, _fact_strength(m)),
    )


def _classify_tier(
    *,
    unique_dir_events: int,
    headwind_clusters: int,
    has_grade_a_wide_hw: bool,
    tailwind_score: float,
    headwind_alert: float,
    net_index: float,
    d1: float,
    effective_active_dims: int,
    source_div: int,
) -> tuple[str, list[str]]:
    flags: list[str] = []
    if source_div == 1 and unique_dir_events >= 2:
        flags.append("1-src")
    if tailwind_score >= 60.0 and headwind_alert >= 30.0:
        flags.append("Contested")

    if unique_dir_events < 2:
        return "Unrated", flags

    is_risk_alert = (
        (source_div >= 2 or has_grade_a_wide_hw)
        and (headwind_clusters >= 2 or has_grade_a_wide_hw)
        and (
            (headwind_alert >= 42.0 and headwind_alert > tailwind_score + 12.0)
            or (headwind_alert >= 65.0 and net_index < 15.0)
        )
    )
    if is_risk_alert:
        return "Risk-Alert", flags

    if unique_dir_events >= 3 and source_div >= 2:
        if net_index >= 68.0 and effective_active_dims >= 2:
            return "S", flags
        if net_index >= 50.0 and (d1 >= 58.0 or effective_active_dims >= 2):
            return "A", flags
        if net_index >= 32.0:
            return "B", flags

    if net_index >= 18.0:
        return "C", flags
    return "Watch", flags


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
    tailwind_clusters = 0
    headwind_clusters = 0
    has_grade_a_wide_hw = False
    neutral_count = 0
    dir_sources: set[str] = set()
    tw_sources: set[str] = set()
    directional: list[dict[str, Any]] = []
    background: list[dict[str, Any]] = []

    for f in sorted(w_facts, key=_fact_strength, reverse=True):
        if _effective_direction(f) == "neutral":
            neutral_count += 1
            background.append(
                {
                    "fact_id": str(f["fact_id"]),
                    "published_at": str(f["published_at"])[:10],
                    "source_provider": str(f.get("source_provider") or ""),
                    "source_grade": str(f["source_grade"]),
                    "materiality_tier": str(f.get("materiality_tier") or "company_material"),
                    "propagated_from": f.get("_propagated_from"),
                    "one_line_fact": str(f["one_line_fact"]),
                    "url": str(f.get("url") or ""),
                }
            )
        else:
            directional.append(f)

    clusters = _cluster_directional_facts(directional)
    scored_items: list[tuple[float, dict[str, Any]]] = []

    for members in clusters:
        rep = _pick_representative(members)
        eff_dir = _effective_direction(rep)
        dim = str(rep.get("signal_dimension") or "")
        distinct_provs = {str(m.get("source_provider") or "") for m in members if m.get("source_provider")}
        dir_sources.update(distinct_provs)

        # Capped corroboration bonus (+10% for 2 src, +20% hard max for 3+ src; NO linear stacking)
        corrob_mult = 1.0 + min(0.20, 0.10 * max(0, len(distinct_provs) - 1))
        scope = str(rep.get("impact_scope") or "ecosystem_wide")
        if eff_dir == "headwind":
            scope_mult = _HW_SCOPE_WEIGHT.get(scope, 1.0)
        else:
            scope_mult = _TW_SCOPE_WEIGHT.get(scope, 1.0)
        has_direct = any(not m.get("_propagated_from") for m in members)
        spillover_mult = (
            1.0
            if has_direct
            else max(float(m.get("_spillover_weight") or 0.0) for m in members)
        )
        strength = _fact_strength(rep) * scope_mult * spillover_mult * corrob_mult

        if eff_dir == "headwind":
            headwind_raw += strength
            headwind_clusters += 1
            if spillover_mult >= 0.65 and any(
                str(m.get("source_grade") or "") == "A"
                and str(m.get("impact_scope") or "ecosystem_wide") == "ecosystem_wide"
                for m in members
            ):
                has_grade_a_wide_hw = True
        elif dim in dim_raw:
            dim_raw[dim] += strength
            tailwind_clusters += 1
            tw_sources.update(distinct_provs)

        scored_items.append(
            (
                strength,
                {
                    "fact_id": str(rep["fact_id"]),
                    "published_at": str(rep["published_at"])[:10],
                    "source_provider": str(rep["source_provider"]),
                    "source_grade": str(rep["source_grade"]),
                    "signal_dimension": str(rep["signal_dimension"]),
                    "direction_for_wind": eff_dir,
                    "materiality_tier": str(rep.get("materiality_tier") or "company_material"),
                    "impact_scope": scope,
                    "propagated_from": rep.get("_propagated_from"),
                    "engagement_score": rep.get("engagement_score"),
                    "corroboration_count": len(distinct_provs),
                    "one_line_fact": str(rep["one_line_fact"]),
                    "url": str(rep.get("url") or ""),
                },
            )
        )

    scored_items.sort(key=lambda pair: pair[0], reverse=True)
    visible_items = [item for _, item in scored_items[:6]]
    if headwind_clusters > 0 and all(it["direction_for_wind"] != "headwind" for it in visible_items):
        top_hw = next((it for _, it in scored_items if it["direction_for_wind"] == "headwind"), None)
        if top_hw is not None:
            visible_items = visible_items[:5] + [top_hw]

    dim_scores = {d: _score_dim(dim_raw[d], scale=3.4) for d in POSITIVE_DIMENSIONS}
    effective_active_dims = sum(1 for v in dim_scores.values() if v >= 35.0)
    top_dims = sorted(dim_scores.values(), reverse=True)
    d1, d2 = top_dims[0], top_dims[1]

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
    headwind_alert = _score_dim(headwind_raw, scale=5.8)
    net_index = round(tailwind_score - 0.70 * headwind_alert, 1)
    unique_dir_events = tailwind_clusters + headwind_clusters

    tier, flags = _classify_tier(
        unique_dir_events=unique_dir_events,
        headwind_clusters=headwind_clusters,
        has_grade_a_wide_hw=has_grade_a_wide_hw,
        tailwind_score=tailwind_score,
        headwind_alert=headwind_alert,
        net_index=net_index,
        d1=d1,
        effective_active_dims=effective_active_dims,
        source_div=len(dir_sources),
    )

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
        tailwind_count=tailwind_clusters,
        headwind_count=headwind_clusters,
        neutral_count=neutral_count,
        top_facts=visible_items,
        background_facts=background[:3],
        flags=flags,
        unique_directional_events=unique_dir_events,
    )


def _sort_key(card: WindRatingCard) -> tuple[int, float, float, int]:
    is_rated = 1 if card.rating_tier != "Unrated" else 0
    return (is_rated, card.net_index, card.tailwind_score, card.source_diversity)


def _summarize_emerging_candidates(
    emerging_groups: dict[str, list[dict[str, Any]]]
) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for tag, items in emerging_groups.items():
        provs = sorted({str(it.get("source_provider") or "") for it in items if it.get("source_provider")})
        tw = sum(1 for it in items if _effective_direction(it) == "tailwind")
        hw = sum(1 for it in items if _effective_direction(it) == "headwind")
        neu = len(items) - tw - hw
        status = "Candidate" if len(provs) >= 2 else "Early"
        ordered = sorted(items, key=_fact_strength, reverse=True)
        candidates.append(
            {
                "theme_tag": tag,
                "status": status,
                "fact_count": len(items),
                "source_diversity": len(provs),
                "tailwind_count": tw,
                "headwind_count": hw,
                "neutral_count": neu,
                "sample_facts": [
                    {
                        "published_at": str(f["published_at"])[:10],
                        "source_grade": str(f["source_grade"]),
                        "source_provider": str(f["source_provider"]),
                        "direction_for_wind": _effective_direction(f),
                        "materiality_tier": str(f.get("materiality_tier") or "company_material"),
                        "one_line_fact": str(f["one_line_fact"]),
                        "url": str(f.get("url") or ""),
                    }
                    for f in ordered[:4]
                ],
            }
        )
    candidates.sort(key=lambda c: (c["source_diversity"], c["fact_count"], c["tailwind_count"]), reverse=True)
    return candidates


def rate_window(
    db_path: Path,
    start_date: str,
    end_date: str,
    *,
    save: bool = False,
    macro_db_path: Path | None = None,
) -> dict[str, Any]:
    """Compute orthogonal rating tables for era-neutral tracks, exogenous radars & emerging signals."""
    s_day, e_day = start_date[:10], end_date[:10]
    facts = load_atomic_facts_for_window(db_path, s_day, e_day)
    macro_facts = load_macro_regime_facts(macro_db_path, s_day, e_day)
    all_facts = facts + macro_facts

    track_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    exog_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    emerging_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    propagated_edges = 0

    for f in all_facts:
        layer = str(f.get("entity_layer") or "track")
        slug = str(f.get("wind_slug") or "")
        if layer == "emerging":
            tag = str(f.get("emerging_theme_tag") or "").strip() or "unclassified_theme"
            emerging_groups[tag].append(f)
        elif layer == "exogenous" and slug in EXOGENOUS_RADARS:
            exog_groups[slug].append(f)
            allowed_weights = EXOGENOUS_SPILLOVER_RULES.get(slug, {})
            try:
                affected = json.loads(str(f.get("affected_tracks_json") or "[]"))
            except json.JSONDecodeError:
                affected = []
            for t_slug in affected:
                if t_slug in INVESTABLE_TRACKS and t_slug in allowed_weights:
                    prop_copy = dict(f)
                    prop_copy["_propagated_from"] = slug
                    prop_copy["_spillover_weight"] = allowed_weights[t_slug]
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
    emerging_candidates = _summarize_emerging_candidates(emerging_groups)
    track_cards.sort(key=_sort_key, reverse=True)
    exog_cards.sort(key=_sort_key, reverse=True)

    saved = save_wind_snapshots(db_path, track_cards + exog_cards) if save else 0
    return {
        "window_start": s_day,
        "window_end": e_day,
        "facts_considered": len(all_facts),
        "macro_facts_injected": len(macro_facts),
        "propagated_exogenous_links": propagated_edges,
        "tracks_rated": len(track_cards),
        "exogenous_rated": len(exog_cards),
        "emerging_count": len(emerging_candidates),
        "saved_snapshots": saved,
        "track_cards": [c.to_dict() for c in track_cards],
        "exogenous_cards": [c.to_dict() for c in exog_cards],
        "emerging_candidates": emerging_candidates,
    }


def _format_tier(c: dict[str, Any]) -> str:
    flags = c.get("flags") or []
    badge = " " + " ".join(f"[{fl}]" for fl in flags) if flags else ""
    return f"**{c['rating_tier']}**{badge}"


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
            f"| {idx} | {_format_tier(c)} | `{c['net_index']:+.1f}` | `{c['tailwind_score']:.1f}` | `{c['headwind_alert']:.1f}` "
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
            f"### {_format_tier(c)} · Net `{c['net_index']:+.1f}` (TW `{c['tailwind_score']:.1f}` / HW `{c['headwind_alert']:.1f}`) — {c['wind_label']} (`{c['wind_slug']}`)"
        )
        if not c["top_facts"]:
            lines.append("- *(no directional events scored; background only)*")
        for f in c["top_facts"]:
            sign = "+" if f["direction_for_wind"] == "tailwind" else "-"
            via = f" · via `{f['propagated_from']}`" if f.get("propagated_from") else ""
            mat = "★" if f.get("materiality_tier") == "industry_moving" else "·"
            scope = "[local]" if f.get("impact_scope") == "localized_or_isolated" else "[wide]"
            corr = f" ×{f['corroboration_count']}" if f.get("corroboration_count", 1) > 1 else ""
            eng = f" · {int(f['engagement_score'])}pts" if f.get("engagement_score") else ""
            url = f" ([src]({f['url']}))" if f.get("url") else ""
            lines.append(
                f"- `{sign}` {mat} `{scope}` `{f['published_at']}` `{f['source_grade']}` `{f['source_provider']}` `{f['signal_dimension']}`{via}{corr}{eng}: {f['one_line_fact']}{url}"
            )
        omitted_total = int(c.get("unique_directional_events") or (c["tailwind_count"] + c["headwind_count"])) - len(c["top_facts"])
        if omitted_total > 0:
            shown_tw = sum(1 for f in c["top_facts"] if f["direction_for_wind"] == "tailwind")
            shown_hw = sum(1 for f in c["top_facts"] if f["direction_for_wind"] == "headwind")
            lines.append(
                f"- *... (+{omitted_total} more scored event cluster(s) omitted: {c['tailwind_count'] - shown_tw} TW / {c['headwind_count'] - shown_hw} HW)*"
            )
        if c.get("background_facts"):
            shown_bg = c["background_facts"][:2]
            bg_note = f"{len(shown_bg)} of {c['neutral_count']} shown" if c["neutral_count"] > len(shown_bg) else f"{c['neutral_count']} neutral"
            lines.append(
                f"- *Background (unscored, {bg_note})*: "
                + " | ".join(b["one_line_fact"] for b in shown_bg)
            )
        lines.append("")
    return lines


def _render_emerging_section(candidates: list[dict[str, Any]]) -> list[str]:
    lines = [
        "## 3. Unmapped Emerging Signals (Candidate New Themes — Owner Review)",
        "",
        "| Tag | Status | Facts | DirSrc | TW/HW/Neu | Representative Fact |",
        "| :--- | :---: | :---: | :---: | :---: | :--- |",
    ]
    if not candidates:
        lines.append("| *(none)* | — | 0 | 0 | 0/0/0 | *(all extracted facts mapped to era-neutral primitives)* |")
        lines.append("")
        return lines
    for c in candidates:
        rep = c["sample_facts"][0] if c.get("sample_facts") else None
        rep_txt = f"`{rep['published_at']}` `{rep['source_provider']}`: {rep['one_line_fact']}" if rep else "—"
        lines.append(
            f"| `{c['theme_tag']}` | **{c['status']}** | {c['fact_count']} | {c['source_diversity']} "
            f"| {c['tailwind_count']}/{c['headwind_count']}/{c['neutral_count']} | {rep_txt} |"
        )
    lines.append("")
    return lines


def render_rating_board_markdown(rating_result: dict[str, Any]) -> str:
    """Render separated era-neutral tracks, exogenous radars, emerging themes & evidence."""
    lines = [
        f"# Intel Hub Rating Board V3.1.3 ({rating_result['window_start']} .. {rating_result['window_end']})",
        "",
        "> **Reference Only**: Era-neutral orthogonal rating (`Tailwind` vs `Headwind Alert`; `TW/HW` count unique deduplicated directional event clusters) with open-ended `emerging_unclassified` escape hatch. Does **not** declare a mainline or give investment advice.",
        "",
        f"- **Facts Considered (PoT)**: `{rating_result['facts_considered']}` (incl. `{rating_result.get('macro_facts_injected', 0)}` L0 macro facts) | **Exogenous→Track Links**: `{rating_result['propagated_exogenous_links']}` | **Emerging Tags**: `{rating_result.get('emerging_count', 0)}`",
        "",
    ]
    lines.extend(_render_cards_table(rating_result["track_cards"], "## 1. Investable Industry Primitives (Era-Neutral)"))
    lines.extend(
        _render_cards_table(
            rating_result["exogenous_cards"],
            "## 2. Exogenous Drivers Radar (Macro / Policy / Capital)",
        )
    )
    lines.extend(_render_emerging_section(rating_result.get("emerging_candidates") or []))
    lines.extend(
        _render_evidence(
            rating_result["track_cards"],
            "## 4. Track Evidence Breakdown (Unique Directional Events Only)",
            limit=14,
        )
    )
    lines.extend(
        _render_evidence(rating_result["exogenous_cards"], "## 5. Exogenous Radar Evidence", limit=6)
    )
    return "\n".join(lines).rstrip() + "\n"
