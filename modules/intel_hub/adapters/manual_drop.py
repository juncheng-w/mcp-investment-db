"""Manual / external-AI article drop builder for intel_hub."""

from __future__ import annotations

import json
from datetime import date

from modules.core_store.logging_utils import utc_now_iso

from ..models import SOURCE_GRADES, RawIntelItem
from .base import make_item_id, strip_html_text


def build_manual_item(
    title: str,
    body_text: str,
    published_at: str,
    *,
    url: str = "",
    source_grade: str = "B",
    source_label: str = "manual_drop",
) -> RawIntelItem:
    """Create a validated RawIntelItem from a user- or external-AI-submitted article."""
    clean_title = strip_html_text(title, max_chars=300)
    if not clean_title:
        raise ValueError("Manual drop title must be non-empty")
    clean_body = strip_html_text(body_text, max_chars=4000)
    if len(clean_body) < 15:
        raise ValueError("Manual drop body_text must be at least 15 characters")
    pub_day = str(published_at or "").strip()[:10]
    date.fromisoformat(pub_day)
    grade = str(source_grade or "B").strip().upper()
    if grade not in SOURCE_GRADES:
        raise ValueError(f"Invalid source_grade={source_grade!r}; expected one of {SOURCE_GRADES}")
    native_key = f"{pub_day}|{url.strip()}|{clean_title}"
    return RawIntelItem(
        item_id=make_item_id(source_label, native_key),
        source_provider=source_label,
        source_grade=grade,
        published_at=pub_day,
        fetched_at=utc_now_iso(),
        url=url.strip(),
        title=clean_title,
        body_text=clean_body,
        engagement_score=None,
        meta_json=json.dumps({"manual": True}, ensure_ascii=False),
    )
