"""TechCrunch WordPress REST adapter filtered to high-signal institutional/tech categories."""

from __future__ import annotations

from typing import Any

from ..models import RawIntelItem
from .base import fetch_wp_posts_window, http_get_json

TECHCRUNCH_WP_URL = "https://techcrunch.com/wp-json/wp/v2/posts"

# Verified category IDs: venture, fundraising, artificial-intelligence, enterprise,
# cryptocurrency, fintech, government-policy, climate, robotics
TECHCRUNCH_SIGNAL_CATEGORIES = (
    "577030455,577234943,577047203,449557044,576601119,577030453,577065682,576957003,577123751"
)


class TechCrunchAdapter:
    """Fetches category-filtered full-text TechCrunch posts evenly across [start_date, end_date]."""

    name = "techcrunch_wp"
    source_grade = "B"

    def __init__(
        self,
        *,
        slices: int = 4,
        categories: str = TECHCRUNCH_SIGNAL_CATEGORIES,
        http_get_fn: Any = http_get_json,
    ) -> None:
        self.slices = slices
        self.categories = categories
        self._http_get = http_get_fn

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 40
    ) -> list[RawIntelItem]:
        extra = {"categories": self.categories} if self.categories else None
        return fetch_wp_posts_window(
            TECHCRUNCH_WP_URL,
            self.name,
            self.source_grade,
            start_date,
            end_date,
            max_items=max_items,
            slices=self.slices,
            extra_params=extra,
            http_get_fn=self._http_get,
        )
