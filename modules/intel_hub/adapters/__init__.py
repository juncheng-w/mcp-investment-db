"""Adapter registry for pluggable real-world historical and live intel sources."""

from __future__ import annotations

from .base import (
    IntelAdapter,
    IntelFetchError,
    fetch_wp_posts_window,
    make_item_id,
    split_date_windows,
    strip_html_text,
)
from .federal_register import FederalRegisterAdapter
from .hn_algolia import HnAlgoliaAdapter
from .manual_drop import build_manual_item
from .openalex import OpenAlexAdapter
from .sec_form_d import SecFormDAdapter
from .semi_hw_wp import SemiEngineeringAdapter, ServeTheHomeAdapter
from .siliconangle_wp import SiliconAngleAdapter
from .techcrunch_wp import TechCrunchAdapter


def build_default_adapters(*, sec_user_agent: str | None = None) -> dict[str, IntelAdapter]:
    """Return all built-in zero-fee adapters keyed by canonical source_provider."""
    adapters: list[IntelAdapter] = [
        HnAlgoliaAdapter(),
        TechCrunchAdapter(),
        SiliconAngleAdapter(),
        SemiEngineeringAdapter(),
        ServeTheHomeAdapter(),
        FederalRegisterAdapter(),
        SecFormDAdapter(user_agent=sec_user_agent),
        OpenAlexAdapter(user_agent=sec_user_agent or ""),
    ]
    return {a.name: a for a in adapters}


__all__ = [
    "FederalRegisterAdapter",
    "HnAlgoliaAdapter",
    "IntelAdapter",
    "IntelFetchError",
    "OpenAlexAdapter",
    "SecFormDAdapter",
    "SemiEngineeringAdapter",
    "ServeTheHomeAdapter",
    "SiliconAngleAdapter",
    "TechCrunchAdapter",
    "build_default_adapters",
    "build_manual_item",
    "fetch_wp_posts_window",
    "make_item_id",
    "split_date_windows",
    "strip_html_text",
]
