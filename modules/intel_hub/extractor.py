"""Two-phase atomic-fact extractor strictly following docs/PROMPT_ENGINEERING.md (V3.1.3).

Zero test-set leakage: prompt and prefilter regex contain ONLY abstract buy-side principles,
generic financial/regulatory keywords, and synthetic placeholders (no real test-window entities).
Supports 3 layers: era-neutral `INVESTABLE_TRACKS`, `EXOGENOUS_RADARS`, and open-ended `emerging`.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses

from .models import (
    EMERGING_TRACK_SLUG,
    ENTITY_LAYERS,
    EVENT_OUTCOMES,
    EXOGENOUS_RADARS,
    EXOGENOUS_SPILLOVER_RULES,
    IMPACT_SCOPES,
    INVESTABLE_TRACKS,
    LLM_SIGNAL_DIMENSIONS,
    LLM_TO_DB_SIGNAL_DIM,
    MATERIALITY_TIERS,
    NOVELTY_TIERS,
    WIND_DIRECTIONS,
    AtomicFact,
)
from .schema import apply_extraction_results, load_raw_items_for_window

_PROMO_OR_GEEK_FLUFF: tuple[str, ...] = (
    "techcrunch disrupt",
    "week in review:",
    "dear sophie:",
    "podcast:",
    "equity podcast",
    "strictlyvc:",
    "extra crunch live",
    "giveaway",
    "early bird tickets",
    "event promo",
    "register now for",
    "newsletter:",
    "weekend crunch",
    "mini pc",
    "desktop nas",
    "all-flash desktop",
    "nas review",
    "home server review",
    "earbuds",
    "laptop review",
    "motherboard",
    "game review",
    "console review",
    "in memoriam",
    "has died",
    "obituary",
    "how to ",
    "guide to ",
)
_ROUNDUP_PREFIX_RE = re.compile(r"^\s*daily crunch:\s*", re.IGNORECASE)
_HIGH_SIGNAL_KEEP_RE = re.compile(
    r"\b(raises|raised|funding|series [a-f]|ipo|acquir\w*|merger|buyout|earnings|revenue|guidance|"
    r"ban|banned|sanction\w*|export|tariff\w*|antitrust|lawsuit|regulation|regulatory|probe|"
    r"investigation|enforcement|sec|ftc|doj|fed|central bank|interest rate|bank|collapse|"
    r"insolvenc\w*|default|bailout|rescue|layoff\w*|restructur\w*|launch\w*|release\w*|"
    r"chip\w*|semiconductor\w*|cloud|software|hardware|device\w*|network|energy|grid|battery|"
    r"biotech|clinical|approval|fda|\$\d+(?:\.\d+)?[mbk])\b",
    re.IGNORECASE,
)

_BLOCKED_URL_SEGMENTS: tuple[str, ...] = ("/podcast/", "/podcasts/", "/video/", "/events/")

_SLUG_CLEAN_RE = re.compile(r"[^a-z0-9]+")
_NON_WORD_RE = re.compile(r"[^a-z0-9 ]+")


def _build_system_prompt() -> str:
    layers_str = "|".join(ENTITY_LAYERS)
    dims_str = "|".join(LLM_SIGNAL_DIMENSIONS)
    dirs_str = "|".join(WIND_DIRECTIONS)
    mats_str = "|".join(MATERIALITY_TIERS)
    scopes_str = "|".join(IMPACT_SCOPES)
    outs_str = "|".join(EVENT_OUTCOMES)
    novs_str = "|".join(NOVELTY_TIERS)
    return f"""You are a neutral buy-side investment-intelligence analyst extracting atomic factual signals from public technology, enterprise, venture, hardware, and regulatory sources.

Rules:
1. Extract ONLY concrete, verifiable facts (who + what concrete action, release, funding, policy, supply shift, or adoption metric). No hindsight bias, no buy/sell advice.
2. Separate signal materiality strictly:
   - `industry_moving`: >=$50M funding/M&A/fund, major incumbent strategic or CapEx pivot, flagship platform/hardware/standard launch, major national or multinational regulatory rule/ban/export control, systemic financial failure, peer-reviewed Phase 2/3 clinical efficacy readout with major therapeutic impact, or broad market-defining industrial/energy/compute breakthrough.
   - `company_material`: meaningful single-company product, enterprise adoption, $20M-$49M funding, corporate R&D milestone in applied science/engineering, or supply-chain shift affecting peers.
   - `micro_noise`: <$20M seed rounds, hobby libraries, minor OS utility tweaks, consumer gadget/desktop-hardware reviews, pure basic-science papers without near-term commercial/industrial relevance, PR flaps, obituaries, conference dates, routine administrative notices, community backlash with negligible enterprise revenue impact, localized protest censorship outages, or minor foreign small-business tax tweaks -> set is_hard_signal=false (or materiality_tier="micro_noise").
3. Separate THREE classification layers strictly:
   - `entity_layer="track"`: directly about one of the era-neutral INVESTABLE_TRACKS slugs. Leave `affected_tracks=[]` and `emerging_theme_tag=""`.
   - `entity_layer="exogenous"`: macro/policy/capital radar using one of the 6 EXOGENOUS_RADARS slugs:
     * `export_controls_geopolitics`: trade sanctions, export controls, tariffs & geopolitical supply restrictions.
     * `monetary_banking_macro`: central-bank rates, liquidity, inflation & banking stress/rescues.
     * `antitrust_platform_regulation`: antitrust, digital advertising, privacy & platform-governance rules.
     * `financial_markets_regulation`: securities, payments, lending & digital-asset regulatory enforcement.
     * `industrial_env_policy`: energy, grid, environmental, chemical & industrial-safety compliance.
     * `venture_capital_cycle`: broad private-market fundraising, institutional fund launches & valuation cycles.
     Populate `affected_tracks` with 0..2 DIRECTLY revenue- or supply-chain-exposed INVESTABLE_TRACKS slugs ONLY (do not spill consumer-subscription rules into B2B cloud/software, or platform-privacy bills into cybersecurity). Leave `emerging_theme_tag=""`.
   - `entity_layer="emerging"`: escape hatch ONLY when a material signal represents a genuinely novel or cross-sector paradigm that clearly does NOT fit any INVESTABLE_TRACKS or EXOGENOUS_RADARS bucket. Set `wind_slug="{EMERGING_TRACK_SLUG}"`, `affected_tracks=[]`, and provide a concise lowercase `emerging_theme_tag` (e.g. `quantum_computing`, `synthetic_biology`, `novel_sensor_hw`).
4. Buy-Side Fundamental Polarity (judge net impact on `wind_slug` REVENUE, DEMAND, PRICING POWER, or MARGINS — NOT headline mood!):
   - `event_outcome="positive_expansion"` <-> `direction_for_wind="tailwind"` (never `signal_dimension="adverse_headwind"`).
   - `event_outcome="negative_setback"` <-> `direction_for_wind="headwind"` (use `"adverse_headwind"`, `"supply_policy"`, or `"vc_capital"`).
   - `event_outcome="neutral_factual"` <-> `direction_for_wind="neutral"` (informational, risk-stabilizing, or speculative market backdrop).
   - Abstract first-principles counter-examples:
     * Major enterprise cyberattack or vulnerability incident -> `tailwind` (`organic_pmf` or `supply_policy`) for `enterprise_cybersecurity` (raises defense spending demand), NOT headwind.
     * Government or central-bank rescue, bailout, or deposit backstop following a failure -> `neutral_factual`/`neutral` (risk stabilization), NOT stacked as a second collapse headwind.
     * Pure secondary-market asset price swings, rallies, or government auctions of seized assets -> `neutral_factual`/`neutral`, NOT `organic_pmf`.
     * Heavy operating losses paired with founder/insider emergency cash injections, down-rounds, or downsized IPOs -> `negative_setback`/`headwind` or `neutral`, NOT positive `vc_capital`.
     * Profitable large-cap workforce reductions framed as cost/margin discipline (without explicit demand collapse) -> `neutral_factual`/`neutral` (`incumbent_pivot`).
     * Mandatory platform age-gating, data-sharing bans, or ad-targeting restrictions -> `headwind` on `consumer_internet_media`, NOT tailwind and NOT affecting `enterprise_cybersecurity`.
5. `impact_scope`:
   - `ecosystem_wide`: global or major national structural shift, flagship/incumbent platform launch, systemic financial shock, >=$500M transaction.
   - `localized_or_isolated`: single non-core jurisdiction temporary order (e.g. Country Z blocking Vendor X), single sub-national/state bill, or single mid-size company incident.
6. `event_key`: canonical lowercase slug `YYYY-MM_<subject>_<action>` (e.g. `202X-MM_countryz_service_ban`, `202X-MM_bankb_failure`, `202X-MM_vendorx_regulator_notice`) so multiple outlets covering the same event converge into one cluster.
7. Return STRICT JSON ONLY matching:
{{
  "results": [
    {{
      "item_id": "<exact input item_id>",
      "is_hard_signal": true,
      "discard_reason": "",
      "one_line_fact": "<=160 chars neutral factual sentence",
      "entity_layer": "{layers_str}",
      "wind_slug": "<exact slug from INVESTABLE_TRACKS if track, EXOGENOUS_RADARS if exogenous, or {EMERGING_TRACK_SLUG} if emerging>",
      "emerging_theme_tag": "<lowercase slug only when entity_layer=emerging, else empty string>",
      "affected_tracks": ["<0..2 directly exposed slugs from INVESTABLE_TRACKS>"],
      "signal_dimension": "{dims_str}",
      "event_outcome": "{outs_str}",
      "direction_for_wind": "{dirs_str}",
      "materiality_tier": "{mats_str}",
      "impact_scope": "{scopes_str}",
      "novelty_tier": "{novs_str}",
      "event_key": "<YYYY-MM_subject_action>",
      "entities": ["Entity1", "Entity2"]
    }}
  ]
}}"""


def prefilter_raw_item(item: dict[str, Any]) -> tuple[bool, str]:
    """0-Token deterministic filter dropping promos, podcast/video URLs, homelab fluff, and tiny blurbs."""
    title = str(item.get("title") or "").strip()
    body = str(item.get("body_text") or "").strip()
    url = str(item.get("url") or "").strip().lower()
    provider = str(item.get("source_provider") or "").strip()
    if any(seg in url for seg in _BLOCKED_URL_SEGMENTS):
        return False, "prefilter_media_format"
    if not title or len(title) < 3:
        return False, "prefilter_empty_title"
    lower_t = title.lower()
    if _ROUNDUP_PREFIX_RE.match(title):
        if _HIGH_SIGNAL_KEEP_RE.search(title):
            return True, ""
        return False, "prefilter_promo:daily crunch"
    for marker in _PROMO_OR_GEEK_FLUFF:
        if marker in lower_t:
            return False, f"prefilter_noise:{marker.strip().rstrip(':')}"
    if provider != "hn_algolia" and len(body) < 40:
        return False, "prefilter_short_body"
    return True, ""


def _normalize_slug(raw_slug: str) -> str:
    return _SLUG_CLEAN_RE.sub("_", str(raw_slug or "").strip().lower()).strip("_")[:64]


def _normalize_event_key(raw_key: str, published_at: str, entities: list[str], one_line: str) -> str:
    norm = _normalize_slug(raw_key)
    if len(norm) >= 6:
        return norm[:64]
    ym = published_at[:7] if len(published_at) >= 7 else "0000-00"
    if entities:
        stem = _normalize_slug("_".join(entities[:2]))[:32]
    else:
        words = _NON_WORD_RE.sub(" ", one_line.lower()).split()[:4]
        stem = "_".join(words)[:32]
    return f"{ym}_{stem}".strip("_")


def _compute_cluster_key(event_key: str, wind_slug: str, signal_dim: str) -> str:
    return hashlib.sha256(f"{event_key}|{wind_slug}|{signal_dim}".encode("utf-8")).hexdigest()[:12]


def _make_fact_id(item_id: str, one_line_fact: str) -> str:
    return f"fct_{hashlib.sha256(f'{item_id}|{one_line_fact}'.encode('utf-8')).hexdigest()[:14]}"


def validate_and_normalize_extraction(
    raw_batch: dict[str, dict[str, Any]],
    llm_results: list[dict[str, Any]],
    *,
    model_tag: str,
    observed_at: str,
) -> tuple[
    list[AtomicFact],
    list[tuple[str, str, str | None]],
    dict[str, int],
    list[dict[str, Any]],
    list[str],
]:
    """Enforce strict taxonomy, materiality drop, and triple-field polarity cross-check."""
    facts: list[AtomicFact] = []
    status_updates: list[tuple[str, str, str | None]] = []
    rejected_entries: list[dict[str, Any]] = []
    stats = {
        "extracted": 0,
        "discarded": 0,
        "discarded_micro_noise": 0,
        "rejected_hallucinated_id": 0,
        "rejected_invalid_enum": 0,
        "rejected_invalid_wind_slug": 0,
        "rejected_polarity_mismatch": 0,
        "rejected_empty_fact": 0,
        "missing_from_llm": 0,
    }
    seen_ids: set[str] = set()

    for entry in llm_results:
        if not isinstance(entry, dict):
            continue
        item_id = str(entry.get("item_id") or "").strip()
        if item_id not in raw_batch:
            stats["rejected_hallucinated_id"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_hallucinated_id", "raw": entry})
            continue
        if item_id in seen_ids:
            continue
        seen_ids.add(item_id)
        src = raw_batch[item_id]

        if not bool(entry.get("is_hard_signal")):
            reason = str(entry.get("discard_reason") or "llm_non_signal").strip()[:120]
            status_updates.append((item_id, "discarded", reason))
            stats["discarded"] += 1
            continue

        layer = str(entry.get("entity_layer") or "").strip().lower()
        raw_dim = str(entry.get("signal_dimension") or "").strip().lower()
        outcome = str(entry.get("event_outcome") or "").strip().lower()
        direction = str(entry.get("direction_for_wind") or "").strip().lower()
        materiality = str(entry.get("materiality_tier") or "").strip().lower()
        impact_scope = str(entry.get("impact_scope") or "").strip().lower()
        novelty = str(entry.get("novelty_tier") or "").strip().lower()

        if (
            layer not in ENTITY_LAYERS
            or raw_dim not in LLM_TO_DB_SIGNAL_DIM
            or outcome not in EVENT_OUTCOMES
            or direction not in WIND_DIRECTIONS
            or materiality not in MATERIALITY_TIERS
            or impact_scope not in IMPACT_SCOPES
            or novelty not in NOVELTY_TIERS
        ):
            status_updates.append((item_id, "rejected", "rejected_invalid_enum"))
            stats["rejected_invalid_enum"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_invalid_enum", "raw": entry})
            continue

        # Deterministically translate LLM boundary enum (adverse_headwind) to internal DB enum.
        dim = LLM_TO_DB_SIGNAL_DIM[raw_dim]

        # Hard drop micro noise so small seeds/gadgets/utilities never pollute industry rankings
        if materiality == "micro_noise":
            status_updates.append((item_id, "discarded", "gate_micro_noise"))
            stats["discarded"] += 1
            stats["discarded_micro_noise"] += 1
            continue

        # Triple-field polarity & outcome cross-check
        outcome_expected_dir = {
            "positive_expansion": "tailwind",
            "negative_setback": "headwind",
            "neutral_factual": "neutral",
        }[outcome]
        if (
            direction != outcome_expected_dir
            or (dim == "headwind_fade" and direction != "headwind")
            or (dim not in {"headwind_fade", "supply_policy", "vc_capital"} and direction == "headwind")
        ):
            status_updates.append((item_id, "rejected", "rejected_polarity_mismatch"))
            stats["rejected_polarity_mismatch"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_polarity_mismatch", "raw": entry})
            continue

        wind_slug = _normalize_slug(str(entry.get("wind_slug") or ""))
        emerging_theme_tag = ""
        if layer == "emerging":
            raw_tag = _normalize_slug(str(entry.get("emerging_theme_tag") or ""))
            if not raw_tag or len(raw_tag) < 3:
                raw_tag = _normalize_slug(wind_slug) if wind_slug and wind_slug != EMERGING_TRACK_SLUG else "unclassified_theme"
            emerging_theme_tag = raw_tag[:48]
            wind_slug = EMERGING_TRACK_SLUG
            wind_label = f"Emerging: {emerging_theme_tag}"
        else:
            allowed_map = INVESTABLE_TRACKS if layer == "track" else EXOGENOUS_RADARS
            if wind_slug not in allowed_map:
                status_updates.append((item_id, "rejected", "rejected_invalid_wind_slug"))
                stats["rejected_invalid_wind_slug"] += 1
                rejected_entries.append({"item_id": item_id, "reason": "rejected_invalid_wind_slug", "raw": entry})
                continue
            wind_label = allowed_map[wind_slug]

        one_line = " ".join(str(entry.get("one_line_fact") or "").split()).strip()
        if len(one_line) < 12:
            status_updates.append((item_id, "rejected", "rejected_empty_fact"))
            stats["rejected_empty_fact"] += 1
            rejected_entries.append({"item_id": item_id, "reason": "rejected_empty_fact", "raw": entry})
            continue
        if len(one_line) > 200:
            one_line = one_line[:197].rstrip() + "..."

        raw_affected = entry.get("affected_tracks") if isinstance(entry.get("affected_tracks"), list) else []
        if layer == "exogenous":
            allowed_tracks = EXOGENOUS_SPILLOVER_RULES.get(wind_slug, {})
            affected_tracks = [
                s
                for s in dict.fromkeys(_normalize_slug(str(x)) for x in raw_affected)
                if s in INVESTABLE_TRACKS and s in allowed_tracks
            ][:2]
        else:
            affected_tracks = []
        raw_entities = entry.get("entities") if isinstance(entry.get("entities"), list) else []
        entities = [str(e).strip()[:50] for e in raw_entities if str(e).strip()][:6]
        event_key = _normalize_event_key(
            str(entry.get("event_key") or ""), str(src["published_at"]), entities, one_line
        )

        # System metadata ALWAYS overrides any LLM output
        facts.append(
            AtomicFact(
                fact_id=_make_fact_id(item_id, one_line),
                item_id=item_id,
                source_provider=str(src["source_provider"]),
                source_grade=str(src["source_grade"]),
                published_at=str(src["published_at"]),
                observed_at=observed_at,
                one_line_fact=one_line,
                entity_layer=layer,
                signal_dimension=dim,
                direction_for_wind=direction,
                materiality_tier=materiality,
                event_outcome=outcome,
                wind_slug=wind_slug,
                wind_label=wind_label,
                affected_tracks_json=json.dumps(affected_tracks, ensure_ascii=False),
                entities_json=json.dumps(entities, ensure_ascii=False),
                novelty_tier=novelty,
                engagement_score=float(src["engagement_score"]) if src.get("engagement_score") is not None else None,
                cluster_key=_compute_cluster_key(event_key, wind_slug, dim),
                impact_scope=impact_scope,
                event_key=event_key,
                emerging_theme_tag=emerging_theme_tag,
                url=str(src.get("url") or ""),
                model_tag=model_tag,
            )
        )
        status_updates.append((item_id, "extracted", None))
        stats["extracted"] += 1

    missing_ids = [iid for iid in raw_batch if iid not in seen_ids]
    stats["missing_from_llm"] = len(missing_ids)
    return facts, status_updates, stats, rejected_entries, missing_ids


def _build_user_prompt(batch: list[dict[str, Any]], start_date: str, end_date: str) -> str:
    tracks_txt = "\n".join(f"- `{k}`: {v}" for k, v in INVESTABLE_TRACKS.items())
    exog_txt = "\n".join(f"- `{k}`: {v}" for k, v in EXOGENOUS_RADARS.items())
    payload = [
        {
            "item_id": str(it["item_id"]),
            "source_provider": str(it["source_provider"]),
            "source_grade": str(it["source_grade"]),
            "published_at": str(it["published_at"])[:10],
            "engagement_score": it.get("engagement_score"),
            "title": str(it["title"]),
            "excerpt": str(it.get("body_text") or "")[:950],
        }
        for it in batch
    ]
    return (
        f"Window: {start_date} to {end_date}\n\n"
        f"INVESTABLE_TRACKS (use when entity_layer='track', or inside affected_tracks):\n{tracks_txt}\n\n"
        f"EXOGENOUS_RADARS (use when entity_layer='exogenous'):\n{exog_txt}\n\n"
        f"EMERGING ESCAPE HATCH (use when entity_layer='emerging' for novel themes outside all tracks above):\n"
        f"- wind_slug=`{EMERGING_TRACK_SLUG}`, plus concise lowercase `emerging_theme_tag`.\n\n"
        f"Items to classify (return exactly one entry per item_id):\n"
        f"{json.dumps(payload, ensure_ascii=False, indent=2)}"
    )


def _render_extract_summary_md(report: dict[str, Any]) -> str:
    st = report["stats"]
    usage = report.get("llm_usage") or {}
    lines = [
        f"# Intel Hub Extraction Report V3.1.3 ({report['window_start']} .. {report['window_end']})",
        "",
        f"- **DB Path**: `{report['db_path']}` | **Dry Run**: `{report['dry_run']}`",
        f"- **Pending**: `{st['pending_loaded']}` | **Prefilter Dropped**: `{st['prefilter_dropped']}` | **Micro-Noise Dropped**: `{st['discarded_micro_noise']}`",
        f"- **Extracted**: `{st['extracted']}` | **Discarded Total**: `{st['discarded']}`",
        f"- **Rejected**: hallucinated=`{st['rejected_hallucinated_id']}`, enum=`{st['rejected_invalid_enum']}`, slug=`{st['rejected_invalid_wind_slug']}`, polarity=`{st['rejected_polarity_mismatch']}`, empty=`{st['rejected_empty_fact']}`",
        f"- **Missing (after 1x retry)**: `{st['missing_from_llm']}`",
        f"- **LLM Calls**: `{usage.get('total_calls', 0)}` | **Tokens**: `{usage.get('total_prompt_tokens', 0)}` in / `{usage.get('total_completion_tokens', 0)}` out",
        "",
        "## Sample Extracted Facts",
        "",
    ]
    for f in report["facts"][:25]:
        lines.append(
            f"- [{f['published_at'][:10]} · `{f['entity_layer']}` · `{f['materiality_tier']}` · `{f['wind_slug']}` · `{f['signal_dimension']}/{f['direction_for_wind']}`] {f['one_line_fact']}"
        )
    return "\n".join(lines).rstrip() + "\n"


def _run_batch_with_retry(
    client: LlmClient,
    system_prompt: str,
    batch: list[dict[str, Any]],
    start_date: str,
    end_date: str,
    *,
    tier: str,
    observed_at: str,
) -> tuple[list[AtomicFact], list[tuple[str, str, str | None]], dict[str, int], list[dict[str, Any]], list[Any]]:
    raw_map = {str(it["item_id"]): it for it in batch}
    responses: list[Any] = []
    parsed, resp = client.chat_json(
        tier, system_prompt, _build_user_prompt(batch, start_date[:10], end_date[:10]), max_tokens=32768, privacy_scope="public"
    )
    responses.append(resp)
    raw_results = parsed.get("results") if isinstance(parsed, dict) and isinstance(parsed.get("results"), list) else []
    facts, updates, stats, rejected, missing_ids = validate_and_normalize_extraction(
        raw_map, raw_results, model_tag=resp.model_tag, observed_at=observed_at
    )
    if missing_ids:
        retry_batch = [raw_map[mid] for mid in missing_ids]
        r_parsed, r_resp = client.chat_json(
            "repair", system_prompt, _build_user_prompt(retry_batch, start_date[:10], end_date[:10]), max_tokens=32768, privacy_scope="public"
        )
        responses.append(r_resp)
        r_results = r_parsed.get("results") if isinstance(r_parsed, dict) and isinstance(r_parsed.get("results"), list) else []
        r_facts, r_updates, r_stats, r_rejected, r_missing = validate_and_normalize_extraction(
            {str(it["item_id"]): it for it in retry_batch}, r_results, model_tag=r_resp.model_tag, observed_at=observed_at
        )
        facts.extend(r_facts)
        updates.extend(r_updates)
        rejected.extend(r_rejected)
        for k in stats:
            if k != "missing_from_llm":
                stats[k] += r_stats[k]
        stats["missing_from_llm"] = len(r_missing)
    return facts, updates, stats, rejected, responses


def extract_window(
    config: AppConfig,
    db_path: Path,
    start_date: str,
    end_date: str,
    *,
    batch_size: int = 8,
    tier: str = "extractor",
    dry_run: bool = True,
    llm_client: LlmClient | None = None,
    report_dir: Path | None = None,
    sources: list[str] | None = None,
) -> dict[str, Any]:
    """Run Phase 0 prefilter + Phase 1 public LLM extraction (`extractor` tier) + Phase 2 gate."""
    pending = load_raw_items_for_window(db_path, start_date, end_date, statuses=("pending",), sources=sources)
    to_extract: list[dict[str, Any]] = []
    status_updates: list[tuple[str, str, str | None]] = []
    rejected_entries: list[dict[str, Any]] = []
    stats = {
        "pending_loaded": len(pending),
        "prefilter_dropped": 0,
        "extracted": 0,
        "discarded": 0,
        "discarded_micro_noise": 0,
        "rejected_hallucinated_id": 0,
        "rejected_invalid_enum": 0,
        "rejected_invalid_wind_slug": 0,
        "rejected_polarity_mismatch": 0,
        "rejected_empty_fact": 0,
        "missing_from_llm": 0,
    }
    for it in pending:
        keep, reason = prefilter_raw_item(it)
        if keep:
            to_extract.append(it)
        else:
            status_updates.append((str(it["item_id"]), "discarded", reason))
            stats["prefilter_dropped"] += 1

    client = llm_client or LlmClient(config)
    system_prompt = _build_system_prompt()
    responses: list[Any] = []
    all_facts: list[AtomicFact] = []
    observed_at = utc_now_iso()

    for i in range(0, len(to_extract), max(1, batch_size)):
        batch = to_extract[i : i + max(1, batch_size)]
        b_facts, b_updates, b_stats, b_rej, b_resps = _run_batch_with_retry(
            client, system_prompt, batch, start_date, end_date, tier=tier, observed_at=observed_at
        )
        all_facts.extend(b_facts)
        status_updates.extend(b_updates)
        rejected_entries.extend(b_rej)
        responses.extend(b_resps)
        for k, v in b_stats.items():
            stats[k] += v

    usage_summary = summarize_llm_responses(responses) if responses else {"total_calls": 0}
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = (report_dir or (config.runs_dir / f"intel_extract_{ts}")).resolve()
    report_path = out_dir / "report.json"

    report: dict[str, Any] = {
        "schema_version": "2.2.0",
        "db_path": str(db_path.resolve()),
        "window_start": start_date[:10],
        "window_end": end_date[:10],
        "dry_run": bool(dry_run),
        "generated_at": observed_at,
        "stats": stats,
        "llm_usage": usage_summary,
        "status_updates": [{"item_id": iid, "status": st, "reason": rsn} for iid, st, rsn in status_updates],
        "rejected_entries": rejected_entries,
        "facts": [f.to_dict() for f in all_facts],
        "report_path": str(report_path),
    }

    atomic_write_text(report_path, json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    atomic_write_text(out_dir / "summary.md", _render_extract_summary_md(report))

    if not dry_run:
        report["applied"] = apply_extraction_results(db_path, facts=all_facts, status_updates=status_updates)
    return report


def apply_extraction_report(db_path: Path, report_path: Path) -> dict[str, Any]:
    """Commit a dry-run extraction report into SQLite with 0 LLM calls."""
    doc = json.loads(report_path.read_text(encoding="utf-8"))
    facts = [
        AtomicFact(
            fact_id=str(f["fact_id"]),
            item_id=str(f["item_id"]),
            source_provider=str(f["source_provider"]),
            source_grade=str(f["source_grade"]),
            published_at=str(f["published_at"]),
            observed_at=str(f["observed_at"]),
            one_line_fact=str(f["one_line_fact"]),
            entity_layer=str(f["entity_layer"]),
            signal_dimension=str(f["signal_dimension"]),
            direction_for_wind=str(f["direction_for_wind"]),
            materiality_tier=str(f["materiality_tier"]),
            event_outcome=str(f["event_outcome"]),
            wind_slug=str(f["wind_slug"]),
            wind_label=str(f["wind_label"]),
            affected_tracks_json=str(f.get("affected_tracks_json") or "[]"),
            entities_json=str(f.get("entities_json") or "[]"),
            novelty_tier=str(f["novelty_tier"]),
            engagement_score=float(f["engagement_score"]) if f.get("engagement_score") is not None else None,
            cluster_key=str(f["cluster_key"]),
            impact_scope=str(f.get("impact_scope") or "ecosystem_wide"),
            event_key=str(f.get("event_key") or ""),
            emerging_theme_tag=str(f.get("emerging_theme_tag") or ""),
            url=str(f.get("url") or ""),
            model_tag=str(f.get("model_tag") or ""),
        )
        for f in (doc.get("facts") or [])
    ]
    updates = [(str(u["item_id"]), str(u["status"]), u.get("reason")) for u in (doc.get("status_updates") or [])]
    res = apply_extraction_results(db_path, facts=facts, status_updates=updates)
    return {"status": "ok", "db_path": str(db_path.resolve()), "report_path": str(report_path.resolve()), **res}
