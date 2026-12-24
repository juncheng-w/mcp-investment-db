"""Controlled vocabularies and immutable dataclasses for modules/intel_hub."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

SOURCE_GRADES: tuple[str, ...] = ("A", "B", "C")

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

NOVELTY_TIERS: tuple[str, ...] = ("breakthrough", "material_update", "routine")

RATING_TIERS: tuple[str, ...] = ("S", "A", "B", "C", "Watch")

TRIAGE_STATUSES: tuple[str, ...] = ("pending", "extracted", "discarded", "rejected")

# Canonical candidate wind anchors injected into the extraction prompt to reduce slug fragmentation.
# The model may propose a new concise snake_case slug only when a story clearly belongs outside this set.
CANONICAL_WIND_ANCHORS: dict[str, str] = {
    "generative_ai_models": "Generative AI, LLMs & Foundation Models (training, inference, copilots, agents)",
    "ai_silicon_hardware": "AI Accelerators, GPUs & ML-Specific Compute Silicon (exclude generic PCs/mini-PCs/non-AI CPUs)",
    "memory_semiconductors": "Memory, HBM, DRAM, NAND & Leading-Edge Foundry/Packaging Supply Chain",
    "semiconductor_export_controls": "Semiconductor Export Controls, Sanctions & Industrial Policy (CHIPS Act, Entity List)",
    "cloud_enterprise_it": "Cloud Hyperscalers, Data-Center Infrastructure & Enterprise SaaS",
    "data_center_power": "Data Center Power, Grid, Transformers & Cooling",
    "crypto_blockchain": "Crypto, Blockchain & Web3",
    "metaverse_vr": "Metaverse, AR & VR",
    "autonomous_ev": "Autonomous Driving, Robotics & EVs",
    "cybersecurity": "Cybersecurity & Identity",
    "biotech_health": "Biotech, Pharma & Digital Health",
    "fintech_payments": "Fintech & Payments",
    "consumer_internet": "Consumer Internet, Gaming & Social Platforms",
    "defense_aerospace": "Defense, Space & Dual-Use Tech",
    "climate_energy": "Clean Energy & Industrial Decarbonization",
    "macro_regulation": "Macro Policy, Banking, Antitrust & General Regulation",
    "general_compute_pc": "General PCs, Consumer Hardware, OS & Non-AI Developer Tools",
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
    signal_dimension: str
    direction_for_wind: str
    wind_slug: str
    wind_label: str
    entities_json: str
    novelty_tier: str
    engagement_score: float | None
    cluster_key: str
    url: str
    model_tag: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class WindRatingCard:
    """Transparent 5-dimensional reference rating card for human judgment."""

    window_start: str
    window_end: str
    wind_slug: str
    wind_label: str
    rating_tier: str
    composite_score: float
    dim_scores: dict[str, float]
    active_dimensions: int
    source_diversity: int
    fact_count: int
    headwind_count: int
    headwind_penalty: float
    top_facts: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
