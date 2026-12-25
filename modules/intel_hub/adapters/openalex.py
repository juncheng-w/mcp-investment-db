"""OpenAlex corporate/industrial R&D literature Grade-B adapter (zero future citation leakage).

Strict PoT guarantee: filters ONLY by `publication_date` window, corporate/industrial affiliation
(`authorships.institutions.type:company`), applied-domain keywords, and `sort=publication_date:desc`.
NEVER uses `cited_by_count` anywhere in filtering or sorting to avoid look-ahead citation bias.
"""

from __future__ import annotations

import json
import re
import time
import urllib.parse
from typing import Any

from modules.core_store.logging_utils import utc_now_iso

from ..models import RawIntelItem
from .base import DEFAULT_USER_AGENT, IntelFetchError, http_get_json, make_item_id, split_date_windows

OPENALEX_WORKS_URL = "https://api.openalex.org/works"
DEFAULT_DOMAIN_QUERY = (
    '("phase 3" OR "phase iii" OR semiconductor OR transistor OR battery OR '
    '"solid-state" OR "foundation model" OR "language model" OR turbine OR "power grid")'
)
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# 0-Token academic-fluff title filter (purely structural paper types; zero test-set case leakage).
_LOW_SIGNAL_TITLE_RE = re.compile(
    r"\b(?:systematic\s+review|updated\s+review|meta-analysis|literature\s+review|review\s+article|"
    r"a\s+review|review\s+of|review\s+on|overview\s+of|tutorial|roadmap|survey\s+of|"
    r"feasibility\s+assessment|prediction\s+model|prediction\s+algorithm|modelling\s+framework|"
    r"modeling\s+framework|simulation\s+study|conceptual\s+framework|editorial|commentary|"
    r"past\s+insights|benchmarking|post-hoc)\b",
    re.IGNORECASE,
)


def _extract_mailto(user_agent: str | None) -> str | None:
    if not user_agent or ".local" in user_agent.lower():
        return None
    m = _EMAIL_RE.search(user_agent)
    return m.group(0) if m else None


def _norm_title(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(title or "").lower()).strip()


def reconstruct_abstract(inverted_index: dict[str, list[int]] | None, *, max_chars: int = 1800) -> str:
    """Rebuild plain-text abstract from OpenAlex abstract_inverted_index."""
    if not isinstance(inverted_index, dict) or not inverted_index:
        return ""
    pos_map: dict[int, str] = {}
    for word, positions in inverted_index.items():
        if not isinstance(positions, list):
            continue
        for pos in positions:
            if isinstance(pos, int) and not isinstance(pos, bool) and pos >= 0:
                pos_map.setdefault(pos, str(word))
    if not pos_map:
        return ""
    text = " ".join(pos_map[i] for i in sorted(pos_map))
    if max_chars > 0 and len(text) > max_chars:
        return text[:max_chars].rstrip() + "..."
    return text


def _extract_company_affiliations(work: dict[str, Any]) -> list[str]:
    names: list[str] = []
    seen: set[str] = set()
    for auth in work.get("authorships") or []:
        if not isinstance(auth, dict):
            continue
        for inst in auth.get("institutions") or []:
            if not isinstance(inst, dict) or inst.get("type") != "company":
                continue
            name = str(inst.get("display_name") or "").strip()
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return names[:6]


class OpenAlexAdapter:
    """Fetches corporate/industrial applied R&D papers strictly by `publication_date`."""

    name = "openalex"
    source_grade = "B"

    def __init__(
        self,
        *,
        domain_query: str = DEFAULT_DOMAIN_QUERY,
        slices: int = 2,
        user_agent: str = DEFAULT_USER_AGENT,
        http_get_fn: Any = None,
    ) -> None:
        self.domain_query = domain_query
        self.slices = int(slices)
        self.user_agent = user_agent or DEFAULT_USER_AGENT
        self._http_get_fn = http_get_fn

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 20
    ) -> list[RawIntelItem]:
        if max_items <= 0:
            return []
        get_json = self._http_get_fn or (lambda u: http_get_json(u, user_agent=self.user_agent))
        s_bound, e_bound = start_date[:10], end_date[:10]
        sub_windows = split_date_windows(s_bound, e_bound, slices=self.slices)
        per_slice = max(1, (max_items + len(sub_windows) - 1) // len(sub_windows))
        fetched_at = utc_now_iso()
        seen_ids: set[str] = set()
        seen_titles: set[str] = set()
        mailto = _extract_mailto(self.user_agent)
        items: list[RawIntelItem] = []

        for idx, (s_d, e_d) in enumerate(sub_windows):
            if idx > 0:
                time.sleep(0.25)
            flt = (
                f"from_publication_date:{s_d},to_publication_date:{e_d},"
                "authorships.institutions.type:company,has_abstract:true,type:article|preprint,"
                f"title_and_abstract.search:{self.domain_query}"
            )
            q_params = {
                "filter": flt,
                "sort": "publication_date:desc",
                "per-page": str(min(max(per_slice * 2, 10), 50)),
            }
            if mailto:
                q_params["mailto"] = mailto
            params = urllib.parse.urlencode(q_params)
            url = f"{OPENALEX_WORKS_URL}?{params}"
            try:
                data = get_json(url)
            except IntelFetchError as exc:
                safe_msg = re.sub(r"mailto=[^&\s]+", "mailto=<redacted>", str(exc))
                raise IntelFetchError(safe_msg) from exc
            if not isinstance(data, dict):
                raise IntelFetchError(f"Unexpected OpenAlex payload: {type(data).__name__}")
            added = 0
            for work in data.get("results") or []:
                if not isinstance(work, dict):
                    continue
                native_id = str(work.get("id") or work.get("doi") or "").strip()
                pub_date = str(work.get("publication_date") or "")[:10]
                if not native_id or not pub_date or pub_date < s_bound or pub_date > e_bound:
                    continue
                item_id = make_item_id(self.name, native_id)
                if item_id in seen_ids:
                    continue
                title = " ".join(str(work.get("title") or "").split()).strip()
                t_key = _norm_title(title)
                if not title or t_key in seen_titles or _LOW_SIGNAL_TITLE_RE.search(title):
                    continue
                abstract = reconstruct_abstract(work.get("abstract_inverted_index"), max_chars=1600)
                if len(abstract) < 60:
                    continue
                seen_ids.add(item_id)
                seen_titles.add(t_key)
                companies = _extract_company_affiliations(work)
                if not companies:
                    continue
                venue = str(
                    (((work.get("primary_location") or {}).get("source") or {}).get("display_name")) or ""
                ).strip()
                prefix = f"[{', '.join(companies[:3])}" + (f" · {venue}] " if venue else "] ") if companies else (f"[{venue}] " if venue else "")
                doc_url = str(work.get("doi") or work.get("id") or "").strip()
                items.append(
                    RawIntelItem(
                        item_id=item_id,
                        source_provider=self.name,
                        source_grade=self.source_grade,
                        published_at=pub_date,
                        fetched_at=fetched_at,
                        url=doc_url,
                        title=title[:300],
                        body_text=f"{prefix}{abstract}"[:2200],
                        engagement_score=None,
                        meta_json=json.dumps(
                            {
                                "openalex_id": native_id,
                                "companies": companies,
                                "venue": venue,
                                "work_type": work.get("type"),
                            },
                            ensure_ascii=False,
                        ),
                    )
                )
                added += 1
                if len(items) >= max_items:
                    return items
                if added >= per_slice:
                    break
        return items
