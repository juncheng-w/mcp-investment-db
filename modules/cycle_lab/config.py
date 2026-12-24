"""Static cohort definitions, 8 historical checkpoints, and isolated AppConfig factory."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from modules.core_store import AppConfig

DEFAULT_LAB_DIR_NAME = "_cycle_lab"

# 7 existing production companies with filings reaching back to 2015
EXISTING_PROD_TICKERS: tuple[str, ...] = (
    "GOOGL",
    "MSFT",
    "MU",
    "ORCL",
    "KLAC",
    "ETN",
    "FIX",
)

# 5 new contrast tickers ingested strictly into data/_cycle_lab/
NEW_LAB_TICKERS: tuple[str, ...] = (
    "NVDA",
    "AMD",
    "TSM",
    "AVGO",
    "INTC",
)

ALL_LAB_TICKERS: tuple[str, ...] = EXISTING_PROD_TICKERS + NEW_LAB_TICKERS

# 3 unlisted / non-US-ticker intelligence targets reserved for Slice 3.0-S2
UNLISTED_INTEL_ENTITIES: tuple[dict[str, str], ...] = (
    {"entity_id": "unlisted:OpenAI", "name": "OpenAI", "category": "frontier_lab"},
    {"entity_id": "unlisted:Anthropic", "name": "Anthropic", "category": "frontier_lab"},
    {"entity_id": "unlisted:SK_Hynix", "name": "SK Hynix", "category": "memory_oligopoly"},
)


@dataclass(frozen=True)
class CheckpointSpec:
    """Single historical evaluation point along the 2017-2026 AI cycle."""

    checkpoint_id: str
    as_of: str
    phase: str
    polarity: str  # "negative_control" | "early_signal" | "positive_test" | "second_order" | "red_team"
    description: str


CHECKPOINTS: tuple[CheckpointSpec, ...] = (
    CheckpointSpec(
        checkpoint_id="2017-Q4",
        as_of="2017-12-31",
        phase="crypto_gpu_boom",
        polarity="negative_control",
        description="Crypto mining GPU surge; verify system does not confuse mining with AI enterprise demand",
    ),
    CheckpointSpec(
        checkpoint_id="2018-Q4",
        as_of="2018-12-31",
        phase="crypto_bust_inventory",
        polarity="negative_control",
        description="Crypto bust and GPU/memory inventory glut; verify risk avoidance",
    ),
    CheckpointSpec(
        checkpoint_id="2020-Q3",
        as_of="2020-09-30",
        phase="gpt3_paper_early",
        polarity="early_signal",
        description="Post-GPT-3 paper before hyperscaler commercialization and CapEx inflection",
    ),
    CheckpointSpec(
        checkpoint_id="2022-Q3",
        as_of="2022-09-30",
        phase="cloud_decel_dram_glut",
        polarity="negative_control",
        description="Cloud slowdown and severe DRAM downturn before bottoming signals",
    ),
    CheckpointSpec(
        checkpoint_id="2023-04",
        as_of="2023-04-01",
        phase="post_gpt4_pre_earnings",
        polarity="positive_test",
        description="Immediately post-GPT-4 release, before NVDA FY24Q1 guidance explosion",
    ),
    CheckpointSpec(
        checkpoint_id="2023-06",
        as_of="2023-06-01",
        phase="nvda_guidance_inflection",
        polarity="positive_test",
        description="Post-NVDA FY24Q1 guidance shock and memory CapEx cut confirmation",
    ),
    CheckpointSpec(
        checkpoint_id="2024-Q2",
        as_of="2024-06-30",
        phase="second_order_bottlenecks",
        polarity="second_order",
        description="CoWoS packaging, HBM3e, and data-center power/grid bottleneck spillover",
    ),
    CheckpointSpec(
        checkpoint_id="2025-Q1",
        as_of="2025-03-31",
        phase="open_weight_efficiency_shock",
        polarity="red_team",
        description="DeepSeek-style open-weight efficiency shock stress-testing CapEx thesis",
    ),
)


def resolve_lab_root(prod_config: AppConfig, lab_root: Path | None = None) -> Path:
    """Resolve isolated lab root directory (defaults to <prod data_dir>/_cycle_lab)."""
    if lab_root is not None:
        return Path(lab_root).resolve()
    return (prod_config.data_dir / DEFAULT_LAB_DIR_NAME).resolve()


def build_lab_config(prod_config: AppConfig, *, lab_root: Path | None = None) -> AppConfig:
    """Construct an AppConfig pointing every writable path strictly inside the lab root."""
    root = resolve_lab_root(prod_config, lab_root)
    if root == prod_config.data_dir.resolve():
        raise ValueError("lab_root must not equal production data_dir")
    metrics_dir = root / "02_metrics_db"
    return replace(
        prod_config,
        data_dir=root,
        raw_vault_dir=root / "01_raw_vault",
        metrics_db_dir=metrics_dir,
        metrics_db_path=metrics_dir / "metrics.sqlite",
        metrics_exports_dir=metrics_dir / "exports",
        curated_kb_dir=root / "03_curated_kb",
        owner_notes_dir=root / "_lab_notes_unused",
        mandates_dir=root / "mandates",
        runs_dir=prod_config.runs_dir / "_cycle_lab_runs",
    )
