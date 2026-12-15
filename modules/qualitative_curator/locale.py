"""Zero-dependency locale, timezone, and archetype prompt guidance helpers."""

from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from modules.core_store import AppConfig
from modules.core_store.config import _parse_dotenv

_FIXED_OFFSET_RE = re.compile(
    r"^(?:UTC|GMT)?\s*([+-])\s*(\d{1,2})(?::?(\d{2}))?$",
    re.IGNORECASE,
)

ARCHETYPE_GUIDANCE_EN: dict[str, dict[str, Any]] = {
    "compounder": {
        "label": "High-Quality Compounder / Asset-Light Franchise",
        "qualitative_focus": [
            "Changes in network effects, pricing power, and customer switching costs",
            "Signs of take-rate, fee, or margin compression",
            "True SBC dilution and whether buybacks offset equity grants",
            "Management M&A discipline and capital allocation incentives (DEF 14A CD&A)",
        ],
        "red_team_themes": [
            "Antitrust scrutiny, regulatory pricing caps, or adverse legislation",
            "Structural moat erosion from emerging technology platforms or alternative distribution rails",
            "Valuation multiple compression triggered by modest deceleration from elevated multiples",
        ],
    },
    "cyclical": {
        "label": "Capital-Intensive / Inventory & Capacity Cycle",
        "qualitative_focus": [
            "Sequential changes (delta) in management commentary on end-demand, pricing, and channel inventory",
            "CapEx discipline, capacity expansion, and utilization rates across company and peers",
            "Through-cycle liquidity cushion and balance-sheet resilience during downturns",
        ],
        "red_team_themes": [
            "False recovery driven by downstream restocking rather than final end-demand",
            "Industry-wide counter-cyclical capacity expansion preventing supply discipline",
            "High fixed-cost operating leverage colliding with a double-dip pricing downturn or liquidity squeeze",
        ],
    },
    "transition_capex": {
        "label": "CapEx-Heavy Transition / Leveraged Expansion",
        "qualitative_focus": [
            "Backlog / RPO scale, contract duration, take-or-pay protections, and unit margins behind elevated CapEx",
            "Cash-generation durability of legacy core businesses funding transition spend",
            "Debt maturity schedule, refinancing rate sensitivity, and credit-rating thresholds",
        ],
        "red_team_themes": [
            "CapEx intensity driving future depreciation faster than incremental ROIC exceeds cost of capital",
            "Customer concentration or counterparty cancellation/default risk in long-dated backlog",
            "Elevated leverage combined with negative FCF constraining capital returns or triggering refinancing stress",
        ],
    },
    "deep_value": {
        "label": "Turnaround / Asset Discount",
        "qualitative_focus": [
            "Whether headwinds reflect a temporary cyclical trough or secular business-model impairment",
            "Execution timeline and milestones for non-core divestitures, cost reductions, or restructuring",
            "Open-market insider purchases (Form 4) at depressed valuations",
        ],
        "red_team_themes": [
            "Value trap: structural revenue shrinkage paired with balance-sheet asset write-down risk",
            "Capital misallocation or reluctance to exit value-destructive legacy segments",
            "Debt covenant breach or highly dilutive equity issuance near trough prices",
        ],
    },
    "real_asset_royalty": {
        "label": "Asset-Light Real-Asset Royalty / Streaming Franchise",
        "qualitative_focus": [
            "Underlying physical volume trends (attributable production units) separated from commodity spot-price tailwinds",
            "Reserve life, depletion profile, Tier-1 jurisdiction mix, and royalty/water/mineral tax or suspension risk",
            "Balance-sheet discipline on new royalty/streaming acquisitions: incremental ROIC, leverage, and equity dilution",
            "Cost insulation from direct operating, labor, and sustaining CapEx inflation borne by asset operators",
        ],
        "red_team_themes": [
            "Spot commodity strength masking secular volume depletion across producing royalty assets",
            "Sovereign, permitting, royalty-rate, or minimum-tax regime shocks shutting in or repricing core assets",
            "Overpaying with debt or equity near cycle-peak commodity prices, pushing incremental ROIC below cost of capital",
        ],
    },
    "cyclical_compounder": {
        "label": "High-ROIC Cyclical Compounder / Bottleneck Equipment & Engineering",
        "qualitative_focus": [
            "Customer CapEx cycle positioning and visibility from backlog/orders into realized revenue and operating margin",
            "Through-cycle average ROIC, technological or supply-chain bottlenecks, and true pricing power durability",
            "Working-capital swings (customer prepayments, contract liabilities, inventory) separating steady-state FCF from peak inflows",
            "Expansion CapEx intensity, labor/supply cost inflation, and fixed-price contract execution discipline",
        ],
        "red_team_themes": [
            "Mistaking peak-cycle margins and elevated valuation percentiles (EV/EBITDA, EV/Sales) for a low-multiple compounder",
            "Concentrated customer CapEx moderation compressing backlog growth, utilization, and valuation simultaneously",
            "Order slowdown triggering working-capital outflows that expose steady-state FCF well below headline cash conversion",
        ],
    },
}


def normalize_output_lang(raw: str | None) -> str:
    """Normalize language codes to 'en' or 'zh' (defaults to 'en')."""
    if not raw:
        return "en"
    val = raw.strip().lower()
    if val in ("zh", "zh-cn", "zh-hans", "zh_cn", "chinese", "cn"):
        return "zh"
    if val in ("en", "en-us", "en-gb", "english"):
        return "en"
    return "en"


def _read_dotenv_value(config: AppConfig | None, key: str) -> str | None:
    if config is None:
        return None
    dotenv_path: Path = config.project_root / ".env"
    if not dotenv_path.is_file():
        return None
    try:
        values = _parse_dotenv(dotenv_path)
    except Exception:
        return None
    raw = values.get(key)
    if raw is None:
        return None
    s = raw.strip()
    return s or None


def resolve_output_lang(
    config: AppConfig | None = None,
    *,
    explicit: str | None = None,
) -> str:
    """Resolve OUTPUT_LANG with priority: explicit > env > .env > 'en'."""
    if explicit is not None and explicit.strip():
        return normalize_output_lang(explicit)
    env_val = os.environ.get("OUTPUT_LANG")
    if env_val and env_val.strip():
        return normalize_output_lang(env_val)
    dotenv_val = _read_dotenv_value(config, "OUTPUT_LANG")
    if dotenv_val:
        return normalize_output_lang(dotenv_val)
    return "en"


def resolve_timezone(
    tz_spec: str | None = None,
    *,
    config: AppConfig | None = None,
) -> tuple[tzinfo, str]:
    """Resolve NOTIFY_TIMEZONE to (tzinfo, display_label); defaults to (UTC, 'UTC')."""
    raw = tz_spec.strip() if tz_spec and tz_spec.strip() else None
    if raw is None:
        env_val = os.environ.get("NOTIFY_TIMEZONE")
        if env_val and env_val.strip():
            raw = env_val.strip()
    if raw is None:
        raw = _read_dotenv_value(config, "NOTIFY_TIMEZONE")
    if not raw:
        return timezone.utc, "UTC"

    upper = raw.upper()
    if upper in ("UTC", "Z", "GMT"):
        return timezone.utc, "UTC"
    if upper == "CST":
        return timezone(timedelta(hours=8)), "CST"

    m = _FIXED_OFFSET_RE.fullmatch(raw)
    if m:
        sign = 1 if m.group(1) == "+" else -1
        hours = int(m.group(2))
        minutes = int(m.group(3) or 0)
        if hours <= 23 and minutes < 60:
            delta = timedelta(hours=hours, minutes=minutes) * sign
            label = f"UTC{m.group(1)}{hours:02d}:{minutes:02d}" if minutes else f"UTC{m.group(1)}{hours}"
            return timezone(delta), label

    try:
        zi = ZoneInfo(raw)
        abbr = datetime.now(zi).tzname() or raw
        return zi, abbr
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return timezone.utc, "UTC"


def narrative_language_instruction(output_lang: str) -> str:
    """Return an LLM directive separating English reasoning/citations from output prose locale."""
    lang = normalize_output_lang(output_lang)
    if lang == "zh":
        return (
            "Perform all analysis rigorously against the English source filings, and write all "
            "narrative string values (summaries, rationales, assessments, notes, and risk descriptions) "
            "in concise, neutral, professional Simplified Chinese—free of colloquial metaphors or "
            "sensationalist phrasing. Keep all JSON keys, enum tokens, Anchor IDs, and verbatim "
            "`quote_snippet` citations strictly in original English."
        )
    return (
        "Write all narrative string values (summaries, rationales, assessments, notes, and risk "
        "descriptions) in concise, neutral, evidence-first institutional English—free of colloquialisms, "
        "dramatic adjectives, or speculation. Keep all JSON keys, enum tokens, Anchor IDs, and "
        "verbatim `quote_snippet` citations strictly in original English."
    )


def get_archetype_prompt_guidance(
    archetype: str, archetype_cfg: dict[str, Any]
) -> dict[str, Any]:
    """Return clean English archetype guidance for standard archetypes, falling back to config."""
    en_entry = ARCHETYPE_GUIDANCE_EN.get(archetype)
    if en_entry is not None:
        return {
            "label": en_entry["label"],
            "qualitative_focus": list(en_entry["qualitative_focus"]),
            "red_team_themes": list(en_entry["red_team_themes"]),
        }
    return {
        "label": str(archetype_cfg.get("label_en") or archetype_cfg.get("label_zh") or archetype),
        "qualitative_focus": list(archetype_cfg.get("qualitative_focus") or []),
        "red_team_themes": list(archetype_cfg.get("red_team_themes") or []),
    }


RISK_TRAIT_GUIDANCE: dict[str, dict[str, Any]] = {
    "cyclical_demand": {
        "label": "Cyclical End-Demand / Backlog & Inventory Swing",
        "qualitative_focus": [
            "Book-to-bill trajectory, backlog conversion pace, and channel inventory restocking vs. destocking",
        ],
        "red_team_themes": [
            "Peak-cycle backlog normalization or customer order deferrals driving sharp operating deleverage",
        ],
    },
    "capex_surge": {
        "label": "Elevated CapEx Cycle / Capital Intensity Inflection",
        "qualitative_focus": [
            "Capital-expenditure intensity (CapEx/Depreciation), multi-year purchase commitments, and incremental ROIC payback",
        ],
        "red_team_themes": [
            "Sustained CapEx intensity depressing ex-SBC free cash flow and triggering a future depreciation cliff",
        ],
    },
    "commodity_royalty": {
        "label": "Commodity & Real-Asset Royalty / Streaming Exposure",
        "qualitative_focus": [
            "Realized price vs. organic volume/GEO growth, reserve depletion replacement, and operator jurisdiction/tax stability",
        ],
        "red_team_themes": [
            "Spot commodity windfalls masking organic production depletion, mine shutdowns, or royalty/tax hikes",
        ],
    },
    "prepayment_fcf": {
        "label": "Prepayment & Working-Capital-Driven Cash Conversion",
        "qualitative_focus": [
            "Decomposition of operating cash flow into recurring net earnings vs. customer prepayments and deferred-revenue inflows",
        ],
        "red_team_themes": [
            "Working-capital reversal draining apparent FCF conversion once new contract intake decelerates",
        ],
    },
    "leveraged_ma": {
        "label": "Debt-Funded M&A & Refinancing Leverage Risk",
        "qualitative_focus": [
            "Post-acquisition deleveraging milestones, goodwill/intangibles buildup, and debt maturity refinancing costs",
        ],
        "red_team_themes": [
            "Debt-funded acquisition goodwill diluting ROIC while elevated refinancing rates constrain shareholder returns",
        ],
    },
}

ALLOWED_RISK_TRAITS = frozenset(RISK_TRAIT_GUIDANCE.keys())


def infer_deterministic_risk_traits(metrics_ctx: dict[str, Any]) -> list[str]:
    """Infer secondary L0 risk traits strictly from deterministic metrics (never reads 04_owner_notes/)."""
    annuals = metrics_ctx.get("recent_annuals") or metrics_ctx.get("annuals") or []
    quarters = (
        metrics_ctx.get("recent_quarters")
        or metrics_ctx.get("recent_quarterlies")
        or metrics_ctx.get("quarterlies")
        or []
    )
    rows: list[dict[str, Any]] = []
    if annuals and isinstance(annuals[0], dict):
        rows.append(annuals[0])
    if quarters and isinstance(quarters[0], dict):
        rows.append(quarters[0])

    traits: set[str] = set()
    for row in rows:
        capex_dep = row.get("capex_to_dep")
        if capex_dep is not None and float(capex_dep) >= 2.0:
            traits.add("capex_surge")
        nd_ebitda = row.get("net_debt_to_ebitda")
        if nd_ebitda is not None and float(nd_ebitda) >= 2.5:
            traits.add("leveraged_ma")
        dio = row.get("dio")
        if dio is not None and float(dio) >= 100.0:
            traits.add("cyclical_demand")

    if annuals and isinstance(annuals[0], dict):
        ann0 = annuals[0]
        fcf_std = ann0.get("fcf_standard")
        net_inc = ann0.get("net_income")
        if (
            fcf_std is not None
            and net_inc is not None
            and float(net_inc) > 0
            and float(fcf_std) / float(net_inc) >= 1.5
        ):
            traits.add("prepayment_fcf")

    return sorted(traits)


def merge_archetype_and_trait_guidance(
    archetype: str,
    archetype_cfg: dict[str, Any],
    risk_traits: list[str] | None = None,
) -> dict[str, Any]:
    """Merge primary archetype guidance with validated secondary risk traits (deduplicated)."""
    base = get_archetype_prompt_guidance(archetype, archetype_cfg)
    focus = list(base["qualitative_focus"])
    themes = list(base["red_team_themes"])
    focus_seen = set(focus)
    theme_seen = set(themes)

    active_traits: list[str] = []
    trait_labels: list[str] = []
    for raw in risk_traits or []:
        tid = str(raw or "").strip().lower()
        spec = RISK_TRAIT_GUIDANCE.get(tid)
        if spec is None or tid in active_traits:
            continue
        active_traits.append(tid)
        trait_labels.append(spec["label"])
        for item in spec.get("qualitative_focus") or []:
            if item not in focus_seen:
                focus.append(item)
                focus_seen.add(item)
        for item in spec.get("red_team_themes") or []:
            if item not in theme_seen:
                themes.append(item)
                theme_seen.add(item)

    return {
        "label": base["label"],
        "qualitative_focus": focus,
        "red_team_themes": themes,
        "active_risk_traits": sorted(active_traits),
        "risk_trait_labels": trait_labels,
    }
