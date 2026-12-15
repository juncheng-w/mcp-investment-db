"""briefing_engine: 按《研究委托单》+ 持有周期生成决策简报、信源置信度体检与双链证据网。

本模块仅使用 Python 3.12+ 标准库，复用 core_store 与 qualitative_curator.LlmClient。
绝不给出买卖建议或目标价，所有数据严格分为 Grade A 确定性事实、Grade B/C 管理层口径与红队反证三区。
"""

from .briefing import generate_briefing, sync_obsidian_views
from .confidence import (
    STANDARD_THEME_HUBS,
    build_anchor_catalog,
    build_confidence_audit,
    build_theme_hub_catalog,
    compute_period_alignment,
    estimate_upcoming_catalysts,
    evaluate_hard_exclusions,
    extract_theme_mentions,
    gather_ticker_dossier_inputs,
    load_layered_owner_notes,
    normalize_theme_id,
)
from .links import (
    EvidenceLinkError,
    load_evidence_links,
    query_links_for_anchor,
    query_links_for_ticker,
    validate_and_merge_links,
)
from .mandate import MandateValidationError, load_mandate, validate_mandate

__all__ = [
    "EvidenceLinkError",
    "MandateValidationError",
    "STANDARD_THEME_HUBS",
    "build_anchor_catalog",
    "build_confidence_audit",
    "build_theme_hub_catalog",
    "compute_period_alignment",
    "estimate_upcoming_catalysts",
    "evaluate_hard_exclusions",
    "extract_theme_mentions",
    "gather_ticker_dossier_inputs",
    "generate_briefing",
    "load_evidence_links",
    "load_layered_owner_notes",
    "load_mandate",
    "normalize_theme_id",
    "query_links_for_anchor",
    "query_links_for_ticker",
    "sync_obsidian_views",
    "validate_and_merge_links",
    "validate_mandate",
]
