"""Controlled vocabularies and immutable dataclasses for modules/intel_hub (V3.1.2)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

SOURCE_GRADES: tuple[str, ...] = ("A", "B", "C")

ENTITY_LAYERS: tuple[str, ...] = ("track", "exogenous")

SIGNAL_DIMENSIONS: tuple[str, ...] = (
    "tech_spark",
    "vc_capital",
    "organic_pmf",
    "incumbent_pivot",
    "supply_policy",
    "headwind_fade",
)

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

# Layer A: Investable industry tracks (ranked in Table 1)
INVESTABLE_TRACKS: dict[str, str] = {
    "generative_ai_models": "Generative AI, LLMs & Foundation Models",
    "ai_silicon_hardware": "AI Accelerators, GPUs & ML Compute Silicon",
    "memory_semiconductors": "Memory, HBM, DRAM, NAND & Leading-Edge Foundry/Packaging",
    "cloud_enterprise_it": "Cloud Hyperscalers, Data-Center Infra & Enterprise SaaS",
    "data_center_power": "Data Center Power, Grid & Thermal Cooling",
    "crypto_blockchain": "Crypto, Digital Assets & Blockchain",
    "metaverse_vr": "Metaverse, AR & VR",
    "autonomous_ev": "Autonomous Driving, Robotics & EVs",
    "cybersecurity": "Cybersecurity & Enterprise Security",
    "biotech_health": "Biotech, Pharma & Digital Health",
    "fintech_payments": "Fintech, Digital Banking & Payments",
    "consumer_internet": "Consumer Internet, Digital Ads & Social Platforms",
    "defense_aerospace": "Defense, Space & Dual-Use Tech",
    "climate_energy": "Clean Energy, Grid Transition & Industrial Decarbonization",
}

# Layer B: Exogenous macro / policy / capital radars (ranked in Table 2 & propagated via whitelist)
EXOGENOUS_RADARS: dict[str, str] = {
    "export_controls_geopolitics": "Export Controls, Trade Sanctions & Tech Geopolitics",
    "monetary_banking_macro": "Monetary Policy, Banking Stress & Macro Liquidity",
    "antitrust_platform_regulation": "Big-Tech Antitrust, Ad-Tech & Platform Privacy Regulation",
    "financial_crypto_enforcement": "Financial, Securities, Fintech & Crypto Enforcement",
    "industrial_env_policy": "Industrial, Energy, Environmental & Safety Compliance",
    "venture_capital_cycle": "Venture Capital & Private-Market Funding Cycle",
}

# SSOT hard allowlist & spillover weights (direct=0.65, indirect=0.30, unlisted=blocked)
EXOGENOUS_SPILLOVER_RULES: dict[str, dict[str, float]] = {
    "export_controls_geopolitics": {
        "ai_silicon_hardware": 0.65,
        "memory_semiconductors": 0.65,
        "defense_aerospace": 0.65,
        "cloud_enterprise_it": 0.30,
        "autonomous_ev": 0.30,
        "climate_energy": 0.30,
    },
    "monetary_banking_macro": {
        "fintech_payments": 0.65,
        "cloud_enterprise_it": 0.65,
        "crypto_blockchain": 0.65,
        "biotech_health": 0.30,
        "consumer_internet": 0.30,
        "autonomous_ev": 0.30,
    },
    "antitrust_platform_regulation": {
        "consumer_internet": 0.65,
        "generative_ai_models": 0.65,
        "cloud_enterprise_it": 0.30,
        "fintech_payments": 0.30,
    },
    "financial_crypto_enforcement": {
        "crypto_blockchain": 0.65,
        "fintech_payments": 0.65,
    },
    "industrial_env_policy": {
        "climate_energy": 0.65,
        "data_center_power": 0.65,
        "autonomous_ev": 0.65,
        "biotech_health": 0.30,
        "defense_aerospace": 0.30,
        "memory_semiconductors": 0.30,
    },
    "venture_capital_cycle": {
        "generative_ai_models": 0.30,
        "cloud_enterprise_it": 0.30,
        "fintech_payments": 0.30,
        "biotech_health": 0.30,
        "autonomous_ev": 0.30,
        "cybersecurity": 0.30,
        "ai_silicon_hardware": 0.30,
        "crypto_blockchain": 0.30,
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
