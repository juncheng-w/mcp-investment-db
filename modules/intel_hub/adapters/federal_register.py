"""US Federal Register official Grade-A adapter (export controls, AI policy, semiconductors)."""

from __future__ import annotations

import json
import time
import urllib.parse
from typing import Any

from modules.core_store.logging_utils import utc_now_iso

from ..models import RawIntelItem
from .base import IntelFetchError, http_get_json, make_item_id, split_date_windows, strip_html_text

FEDERAL_REGISTER_URL = "https://www.federalregister.gov/api/v1/documents.json"
DEFAULT_TERMS: tuple[str, ...] = ("semiconductor", "artificial intelligence", "export controls")
HIGH_SIGNAL_DOC_TYPES = frozenset({"Rule", "Proposed Rule", "Presidential Document"})


class FederalRegisterAdapter:
    """Fetches official US federal regulatory documents evenly across [start_date, end_date]."""

    name = "federal_register"
    source_grade = "A"

    def __init__(
        self,
        *,
        terms: tuple[str, ...] = DEFAULT_TERMS,
        slices: int = 2,
        http_get_fn: Any = http_get_json,
    ) -> None:
        self.terms = terms
        self.slices = slices
        self._http_get = http_get_fn

    def fetch_window(
        self, start_date: str, end_date: str, *, max_items: int = 20
    ) -> list[RawIntelItem]:
        if max_items <= 0:
            return []
        sub_windows = split_date_windows(start_date, end_date, slices=self.slices)
        per_slice = max(4, (max_items + len(sub_windows) - 1) // len(sub_windows))
        per_term = max(2, (per_slice + len(self.terms) - 1) // len(self.terms))
        fetched_at = utc_now_iso()
        seen_docs: set[str] = set()
        items: list[RawIntelItem] = []

        for s_idx, (s_d, e_d) in enumerate(sub_windows):
            for t_idx, term in enumerate(self.terms):
                if s_idx > 0 or t_idx > 0:
                    time.sleep(0.25)
                params = urllib.parse.urlencode(
                    {
                        "conditions[term]": term,
                        "conditions[publication_date][gte]": s_d,
                        "conditions[publication_date][lte]": e_d,
                        "per_page": str(min(per_term * 2, 20)),
                        "order": "newest",
                    }
                )
                data = self._http_get(f"{FEDERAL_REGISTER_URL}?{params}")
                if not isinstance(data, dict):
                    raise IntelFetchError(f"Unexpected Federal Register payload: {type(data).__name__}")
                results = list(data.get("results") or [])
                # Prefer substantive Rule / Proposed Rule / Presidential Document over routine Notice
                results.sort(
                    key=lambda d: 0 if str((d or {}).get("type") or "") in HIGH_SIGNAL_DOC_TYPES else 1
                )
                added_for_term = 0
                for doc in results:
                    if not isinstance(doc, dict):
                        continue
                    doc_num = str(doc.get("document_number") or doc.get("html_url") or "").strip()
                    if not doc_num or doc_num in seen_docs:
                        continue
                    seen_docs.add(doc_num)
                    title = strip_html_text(str(doc.get("title") or ""), max_chars=300)
                    if not title:
                        continue
                    doc_type = str(doc.get("type") or "Notice").strip()
                    # Routine notices & corrections carry lower reliability weight than binding rules
                    eff_grade = "A" if doc_type in HIGH_SIGNAL_DOC_TYPES else "C"
                    abstract = strip_html_text(str(doc.get("abstract") or ""), max_chars=2000)
                    agencies = [
                        str(a.get("name") or "")
                        for a in (doc.get("agencies") or [])
                        if isinstance(a, dict) and a.get("name")
                    ]
                    pub_day = str(doc.get("publication_date") or s_d)[:10]
                    body = abstract or f"Official Federal Register document ({doc_type}) matched term '{term}'."
                    items.append(
                        RawIntelItem(
                            item_id=make_item_id(self.name, doc_num),
                            source_provider=self.name,
                            source_grade=eff_grade,
                            published_at=pub_day,
                            fetched_at=fetched_at,
                            url=str(doc.get("html_url") or "").strip(),
                            title=title,
                            body_text=body,
                            engagement_score=None,
                            meta_json=json.dumps(
                                {
                                    "document_number": doc_num,
                                    "doc_type": doc_type,
                                    "agencies": agencies,
                                    "query_term": term,
                                },
                                ensure_ascii=False,
                            ),
                        )
                    )
                    added_for_term += 1
                    if len(items) >= max_items:
                        return items
                    if added_for_term >= per_term:
                        break
        return items
