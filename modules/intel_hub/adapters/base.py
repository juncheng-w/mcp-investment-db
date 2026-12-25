"""Shared adapter protocol, stdlib HTTP client, HTML cleaner, and WordPress window helper."""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from html.parser import HTMLParser
from typing import Any, Protocol

from modules.core_store.logging_utils import utc_now_iso

from ..models import RawIntelItem

DEFAULT_USER_AGENT = "ResearchHarness/3.1 (ops@researchharness.local)"
_RETRYABLE_CODES = frozenset({429, 500, 502, 503, 504})
_WS_RE = re.compile(r"\s+")


class IntelFetchError(RuntimeError):
    """Explicit failure raised by an intel adapter (never silently swallowed)."""


class IntelAdapter(Protocol):
    """Minimal contract for every pluggable historical/live intelligence source."""

    name: str
    source_grade: str

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 40
    ) -> list[RawIntelItem]:
        ...


class _PlainTextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {"script", "style", "noscript"}:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self._chunks.append(data)

    def get_text(self) -> str:
        return " ".join(self._chunks)


def strip_html_text(raw_html: str | None, *, max_chars: int = 2400) -> str:
    """Convert HTML fragment to compact plain text with entities decoded."""
    if not raw_html:
        return ""
    parser = _PlainTextParser()
    parser.feed(str(raw_html))
    parser.close()
    text = html.unescape(parser.get_text())
    text = _WS_RE.sub(" ", text).strip()
    if max_chars > 0 and len(text) > max_chars:
        return text[:max_chars].rstrip() + "..."
    return text


def make_item_id(provider: str, native_key: str) -> str:
    """Build stable deterministic raw item ID across repeated fetches."""
    digest = hashlib.sha256(f"{provider}|{native_key}".encode("utf-8")).hexdigest()[:16]
    return f"{provider}_{digest}"


def split_date_windows(
    start_date: str, end_date: str, *, slices: int = 4
) -> list[tuple[str, str]]:
    """Split [start_date, end_date] into evenly spaced non-overlapping inclusive date slices."""
    d_start = date.fromisoformat(start_date[:10])
    d_end = date.fromisoformat(end_date[:10])
    if d_end < d_start:
        raise ValueError(f"end_date {end_date} < start_date {start_date}")
    total_days = (d_end - d_start).days + 1
    if slices <= 1 or total_days <= slices:
        return [(d_start.isoformat(), d_end.isoformat())]
    windows: list[tuple[str, str]] = []
    for i in range(slices):
        s_off = (i * total_days) // slices
        e_off = ((i + 1) * total_days) // slices - 1
        if e_off < s_off:
            continue
        windows.append(
            (
                (d_start + timedelta(days=s_off)).isoformat(),
                (d_start + timedelta(days=e_off)).isoformat(),
            )
        )
    return windows


def http_get_json(
    url: str,
    *,
    timeout: float = 15.0,
    max_retries: int = 2,
    user_agent: str = DEFAULT_USER_AGENT,
) -> Any:
    """Fetch JSON over stdlib urllib with polite retry on 429/5xx."""
    headers = {"User-Agent": user_agent, "Accept": "application/json"}
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
                return json.loads(raw)
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in _RETRYABLE_CODES and attempt < max_retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise IntelFetchError(f"HTTP {exc.code} fetching {url}") from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise IntelFetchError(f"{type(exc).__name__} fetching {url}: {exc}") from exc
    raise IntelFetchError(f"Failed fetching {url}: {last_exc}")


def fetch_wp_posts_window(
    base_url: str,
    provider: str,
    source_grade: str,
    start_date: str,
    end_date: str,
    *,
    max_items: int = 40,
    slices: int = 4,
    max_body_chars: int = 2200,
    extra_params: dict[str, str] | None = None,
    http_get_fn: Any = http_get_json,
) -> list[RawIntelItem]:
    """Fetch WordPress REST posts evenly across [start_date, end_date] avoiding newest-first bias."""
    if max_items <= 0:
        return []
    sub_windows = split_date_windows(start_date, end_date, slices=slices)
    per_slice = max(1, (max_items + len(sub_windows) - 1) // len(sub_windows))
    fetched_at = utc_now_iso()
    seen_ids: set[str] = set()
    items: list[RawIntelItem] = []

    for idx, (s_d, e_d) in enumerate(sub_windows):
        if idx > 0:
            time.sleep(0.35)
        query_dict = {
            "after": f"{s_d}T00:00:00",
            "before": f"{e_d}T23:59:59",
            "per_page": str(min(per_slice, 50)),
            "_fields": "id,date_gmt,date,link,title,excerpt,content",
        }
        if extra_params:
            query_dict.update(extra_params)
        params = urllib.parse.urlencode(query_dict)
        data = http_get_fn(f"{base_url}?{params}")
        if not isinstance(data, list):
            raise IntelFetchError(f"Unexpected WP response payload from {provider}: {type(data).__name__}")
        for post in data:
            if not isinstance(post, dict):
                continue
            native_id = str(post.get("id") or post.get("link") or "").strip()
            if not native_id:
                continue
            item_id = make_item_id(provider, native_id)
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)
            raw_title = (post.get("title") or {}).get("rendered") if isinstance(post.get("title"), dict) else ""
            title = strip_html_text(str(raw_title or ""), max_chars=300)
            content_obj = post.get("content") if isinstance(post.get("content"), dict) else {}
            excerpt_obj = post.get("excerpt") if isinstance(post.get("excerpt"), dict) else {}
            body = strip_html_text(
                str(content_obj.get("rendered") or excerpt_obj.get("rendered") or ""),
                max_chars=max_body_chars,
            )
            pub_raw = str(post.get("date_gmt") or post.get("date") or s_d).strip()
            pub_iso = pub_raw[:10] if len(pub_raw) >= 10 else s_d
            items.append(
                RawIntelItem(
                    item_id=item_id,
                    source_provider=provider,
                    source_grade=source_grade,
                    published_at=pub_iso,
                    fetched_at=fetched_at,
                    url=str(post.get("link") or "").strip(),
                    title=title,
                    body_text=body,
                    engagement_score=None,
                    meta_json=json.dumps({"native_id": native_id}, ensure_ascii=False),
                )
            )
            if len(items) >= max_items:
                return items
    return items
