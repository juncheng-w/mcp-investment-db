"""Controlled vocabularies and immutable dataclasses for modules/intel_hub (V3.1.3).

Era-neutral technology/industry primitives + open-ended `emerging_unclassified` escape hatch
so historical backtests avoid hindsight taxonomy bias and future paradigms are never dropped.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SOURCE_GRADES: tuple[str, ...] = ("A", "B", "C")

ENTITY_LAYERS: tuple[str, ...] = ("track", "exogenous", "emerging")

EMERGING_TRACK_SLUG = "emerging_unclassified"

SIGNAL_DIMENSIONS: tuple[str, ...] = (
    "tech_spark",
    "vc_capital",
    "organic_pmf",
    "incumbent_pivot",
    "supply_policy",
    "headwind_fade",
)

# LLM boundary vocabulary (passes the "strip instructions" test per PROMPT_ENGINEERING.md Rule 1).
# Deterministically translated to internal DB SIGNAL_DIMENSIONS before storage.
LLM_SIGNAL_DIMENSIONS: tuple[str, ...] = (
    "tech_spark",
    "vc_capital",
    "organic_pmf",
    "incumbent_pivot",
    "supply_policy",
    "adverse_headwind",
)

LLM_TO_DB_SIGNAL_DIM: dict[str, str] = {
    d: ("headwind_fade" if d == "adverse_headwind" else d) for d in LLM_SIGNAL_DIMENSIONS
}

EMERGING_REGISTRY_STATUSES: tuple[str, ...] = ("candidate", "promoted", "dismissed")

POSITIVE_DIMENSIONS: tuple[str, ...] = (
    "tech_spark",
    "vc_capital",
    "organic_pmf",
    "incumbent_pivot",
    "supply_policy",
)

WIND_DIRECTIONS: tuple[str, ...] = ("tailwind", "headwind", "neutral")

MATERIALITY_TIERS: tuple[str, ...] = ("industry_moving", "company_material", "micro_noise")

IMPACT_SCOPES: tuple[str, ...] = ("ecosystem_wide", "localized_or_isolated")

EVENT_OUTCOMES: tuple[str, ...] = ("positive_expansion", "negative_setback", "neutral_factual")

NOVELTY_TIERS: tuple[str, ...] = ("breakthrough", "material_update", "routine")

RATING_TIERS: tuple[str, ...] = ("S", "A", "B", "C", "Risk-Alert", "Watch", "Unrated")

TRIAGE_STATUSES: tuple[str, ...] = ("pending", "extracted", "discarded", "rejected")

# Layer A: Era-neutral industry & technology primitives (ranked in Table 1; no hindsight sub-splits)
INVESTABLE_TRACKS: dict[str, str] = {
    "software_ai_analytics": "Software, Machine Learning & Data Analytics Platforms",
    "compute_logic_silicon": "Compute, Processors & Logic Semiconductors",
    "memory_storage_foundry": "Memory, Storage, Semiconductor Equipment & Foundry",
    "cloud_network_infra": "Cloud Infrastructure, Servers & Networking Equipment",
    "energy_power_utilities": "Energy, Power Generation, Grid & Thermal Infrastructure",
    "digital_assets_ledgers": "Digital Assets, Cryptography & Distributed Ledgers",
    "consumer_hardware_spatial": "Consumer Devices, Wearables & Spatial Computing",
    "robotics_mobility_auto": "Automotive, Mobility, Drones & Industrial Robotics",
    "enterprise_cybersecurity": "Cybersecurity, Identity & Network Defense",
    "biotech_life_sciences": "Biotech, Pharma, Diagnostics & Healthcare IT",
    "fintech_financial_infra": "Fintech, Payments, Banking & Capital Markets Infra",
    "consumer_internet_media": "Consumer Internet, Digital Advertising, Commerce & Media",
    "aerospace_defense_industrial": "Aerospace, Defense, Space & Heavy Industrials",
}

# Layer B: Exogenous macro / policy / capital radars (ranked in Table 2 & propagated via whitelist)
EXOGENOUS_RADARS: dict[str, str] = {
    "export_controls_geopolitics": "Export Controls, Trade Sanctions & Tech Geopolitics",
    "monetary_banking_macro": "Monetary Policy, Banking Stress & Macro Liquidity",
    "antitrust_platform_regulation": "Big-Tech Antitrust, Ad-Tech & Platform Privacy Regulation",
    "financial_markets_regulation": "Financial, Securities, Payments & Digital-Asset Regulation",
    "industrial_env_policy": "Industrial, Energy, Environmental & Safety Compliance",
    "venture_capital_cycle": "Venture Capital & Private-Market Funding Cycle",
}

# SSOT hard allowlist & spillover weights (direct=0.65, indirect=0.30, unlisted=blocked)
EXOGENOUS_SPILLOVER_RULES: dict[str, dict[str, float]] = {
    "export_controls_geopolitics": {
        "compute_logic_silicon": 0.65,
        "memory_storage_foundry": 0.65,
        "aerospace_defense_industrial": 0.65,
        "cloud_network_infra": 0.30,
        "robotics_mobility_auto": 0.30,
        "energy_power_utilities": 0.30,
    },
    "monetary_banking_macro": {
        "fintech_financial_infra": 0.65,
        "cloud_network_infra": 0.65,
        "digital_assets_ledgers": 0.65,
        "biotech_life_sciences": 0.30,
        "consumer_internet_media": 0.30,
        "robotics_mobility_auto": 0.30,
        "software_ai_analytics": 0.30,
    },
    "antitrust_platform_regulation": {
        "consumer_internet_media": 0.65,
        "software_ai_analytics": 0.65,
        "cloud_network_infra": 0.30,
        "fintech_financial_infra": 0.30,
        "compute_logic_silicon": 0.30,
    },
    "financial_markets_regulation": {
        "digital_assets_ledgers": 0.65,
        "fintech_financial_infra": 0.65,
    },
    "industrial_env_policy": {
        "energy_power_utilities": 0.65,
        "robotics_mobility_auto": 0.65,
        "aerospace_defense_industrial": 0.30,
        "biotech_life_sciences": 0.30,
        "memory_storage_foundry": 0.30,
    },
    "venture_capital_cycle": {
        "software_ai_analytics": 0.30,
        "cloud_network_infra": 0.30,
        "fintech_financial_infra": 0.30,
        "biotech_life_sciences": 0.30,
        "robotics_mobility_auto": 0.30,
        "enterprise_cybersecurity": 0.30,
        "compute_logic_silicon": 0.30,
        "digital_assets_ledgers": 0.30,
    },
}


@dataclass(frozen=True)
class RawIntelItem:
    """Normalized raw article, post, or regulatory filing before LLM extraction."""

    item_id: str
    source_provider: str
    source_grade: str
    published_at: str
    fetched_at: str
    url: str
    title: str
    body_text: str
    engagement_score: float | None = None
    meta_json: str = "{}"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AtomicFact:
    """Single validated, one-line bitemporal factual signal linked to a raw item."""

    fact_id: str
    item_id: str
    source_provider: str
    source_grade: str
    published_at: str
    observed_at: str
    one_line_fact: str
    entity_layer: str
    signal_dimension: str
    direction_for_wind: str
    materiality_tier: str
    event_outcome: str
    wind_slug: str
    wind_label: str
    affected_tracks_json: str
    entities_json: str
    novelty_tier: str
    engagement_score: float | None
    cluster_key: str
    url: str
    model_tag: str
    impact_scope: str = "ecosystem_wide"
    event_key: str = ""
    emerging_theme_tag: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WindRatingCard:
    """Transparent orthogonal rating card (tailwind, headwind alert, net index) for human judgment."""

    window_start: str
    window_end: str
    entity_layer: str
    wind_slug: str
    wind_label: str
    rating_tier: str
    tailwind_score: float
    headwind_alert: float
    net_index: float
    dim_scores: dict[str, float]
    active_dimensions: int
    source_diversity: int
    fact_count: int
    tailwind_count: int
    headwind_count: int
    neutral_count: int
    top_facts: list[dict[str, Any]]
    background_facts: list[dict[str, Any]]
    flags: list[str] = field(default_factory=list)
    unique_directional_events: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
