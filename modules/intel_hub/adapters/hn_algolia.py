"""Hacker News Algolia historical/live adapter (organic developer/founder signal)."""

from __future__ import annotations

import json
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any

from modules.core_store.logging_utils import utc_now_iso

from ..models import RawIntelItem
from .base import IntelFetchError, http_get_json, make_item_id, split_date_windows, strip_html_text

HN_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"


def _date_to_unix_utc(date_str: str, *, end_of_day: bool = False) -> int:
    d = datetime.fromisoformat(date_str[:10])
    if end_of_day:
        dt = datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=timezone.utc)
    else:
        dt = datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=timezone.utc)
    return int(dt.timestamp())


class HnAlgoliaAdapter:
    """Fetches peak-engagement stories evenly across [start_date, end_date] using weekly slices."""

    name = "hn_algolia"
    source_grade = "B"

    def __init__(
        self,
        *,
        min_points: int = 250,
        max_pages: int = 2,
        slices: int = 4,
        http_get_fn: Any = http_get_json,
    ) -> None:
        self.min_points = min_points
        self.max_pages = max_pages
        self.slices = slices
        self._http_get = http_get_fn

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 40
    ) -> list[RawIntelItem]:
        fetched_at = utc_now_iso()
        sub_windows = split_date_windows(start_date, end_date, slices=self.slices)
        per_slice_cap = max(1, (max_items + len(sub_windows) - 1) // len(sub_windows))
        ranked_hits: list[dict[str, Any]] = []
        seen_oids: set[str] = set()

        for s_idx, (s_d, e_d) in enumerate(sub_windows):
            if s_idx > 0:
                time.sleep(0.25)
            start_ts = _date_to_unix_utc(s_d, end_of_day=False)
            end_ts = _date_to_unix_utc(e_d, end_of_day=True)
            slice_collected: dict[str, dict[str, Any]] = {}

            for page in range(self.max_pages):
                if page > 0:
                    time.sleep(0.25)
                params = urllib.parse.urlencode(
                    {
                        "tags": "story",
                        "numericFilters": f"created_at_i>={start_ts},created_at_i<={end_ts},points>={self.min_points}",
                        "hitsPerPage": "100",
                        "page": str(page),
                    }
                )
                data = self._http_get(f"{HN_SEARCH_URL}?{params}")
                if not isinstance(data, dict):
                    raise IntelFetchError(f"Unexpected HN Algolia payload: {type(data).__name__}")
                hits = data.get("hits") or []
                if not hits:
                    break
                for h in hits:
                    if not isinstance(h, dict):
                        continue
                    oid = str(h.get("objectID") or "").strip()
                    if oid and oid not in seen_oids:
                        slice_collected[oid] = h
                nb_pages = int(data.get("nbPages") or 1)
                if page + 1 >= nb_pages:
                    break

            top_slice = sorted(
                slice_collected.values(),
                key=lambda h: float(h.get("points") or 0),
                reverse=True,
            )[:per_slice_cap]
            for h in top_slice:
                oid = str(h.get("objectID") or "").strip()
                if oid:
                    seen_oids.add(oid)
                    ranked_hits.append(h)

        ranked = sorted(
            ranked_hits,
            key=lambda h: float(h.get("points") or 0),
            reverse=True,
        )[:max_items]

        items: list[RawIntelItem] = []
        for h in ranked:
            oid = str(h.get("objectID") or "").strip()
            title = strip_html_text(str(h.get("title") or ""), max_chars=300)
            if not title:
                continue
            points = float(h.get("points") or 0)
            num_comments = int(h.get("num_comments") or 0)
            story_text = strip_html_text(str(h.get("story_text") or ""), max_chars=1200)
            ext_url = str(h.get("url") or "").strip()
            hn_url = f"https://news.ycombinator.com/item?id={oid}"
            pub_day = str(h.get("created_at") or start_date)[:10]
            body = (
                story_text
                if story_text
                else f"HN discussion ({int(points)} points, {num_comments} comments) referencing {ext_url or hn_url}."
            )
            items.append(
                RawIntelItem(
                    item_id=make_item_id(self.name, oid),
                    source_provider=self.name,
                    source_grade=self.source_grade,
                    published_at=pub_day,
                    fetched_at=fetched_at,
                    url=ext_url or hn_url,
                    title=title,
                    body_text=body,
                    engagement_score=points,
                    meta_json=json.dumps(
                        {"object_id": oid, "num_comments": num_comments, "hn_url": hn_url},
                        ensure_ascii=False,
                    ),
                )
            )
        return items
