"""Semiconductor & server hardware WordPress REST adapters (HBM, packaging, GPUs, servers)."""

from __future__ import annotations

from typing import Any

from ..models import RawIntelItem
from .base import fetch_wp_posts_window, http_get_json

SEMIENGINEERING_WP_URL = "https://semiengineering.com/wp-json/wp/v2/posts"
SERVETHEHOME_WP_URL = "https://www.servethehome.com/wp-json/wp/v2/posts"


class SemiEngineeringAdapter:
    """Fetches full-text Semiconductor Engineering articles evenly across [start_date, end_date]."""

    name = "semiengineering_wp"
    source_grade = "B"

    def __init__(self, *, slices: int = 4, http_get_fn: Any = http_get_json) -> None:
        self.slices = slices
        self._http_get = http_get_fn

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 20
    ) -> list[RawIntelItem]:
        return fetch_wp_posts_window(
            SEMIENGINEERING_WP_URL,
            self.name,
            self.source_grade,
            start_date,
            end_date,
            max_items=max_items,
            slices=self.slices,
            http_get_fn=self._http_get,
        )


class ServeTheHomeAdapter:
    """Fetches full-text ServeTheHome server/accelerator articles evenly across [start_date, end_date]."""

    name = "servethehome_wp"
    source_grade = "B"

    def __init__(self, *, slices: int = 4, http_get_fn: Any = http_get_json) -> None:
        self.slices = slices
        self._http_get = http_get_fn

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 20
    ) -> list[RawIntelItem]:
        return fetch_wp_posts_window(
            SERVETHEHOME_WP_URL,
            self.name,
            self.source_grade,
            start_date,
            end_date,
            max_items=max_items,
            slices=self.slices,
            http_get_fn=self._http_get,
        )
