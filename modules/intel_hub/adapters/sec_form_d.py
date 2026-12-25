"""SEC EDGAR Form D / D-A Grade-A adapter (two-stage EFTS -> primary_doc.xml filter).

Fetches targeted non-real-estate industry filings via EFTS, then verifies actual offering/sold
amounts and pooled-fund classification from `primary_doc.xml`. Strictly PoT by `file_date`.
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

from modules.core_store.logging_utils import utc_now_iso

from ..models import RawIntelItem
from .base import IntelFetchError, http_get_json, make_item_id, split_date_windows

EFTS_SEARCH_URL = "https://efts.sec.gov/LATEST/search-index"
DEFAULT_INDUSTRY_QUERY = (
    '"Biotechnology" OR "Pharmaceuticals" OR "Health Care" OR '
    '"Energy" OR "Electric Utilities" OR "Technology" OR "Manufacturing"'
)
_EXCLUDED_INDUSTRIES = frozenset(
    {
        "real estate", "reits and finance", "residential", "commercial",
        "lodging and conventions", "other real estate", "construction",
    }
)
_RETRYABLE_CODES = frozenset({429, 500, 502, 503, 504})
_EMPTY_SENTINELS = frozenset({"", "none", "n/a", "null", "false"})


def _http_get_text(url: str, *, user_agent: str, timeout: float = 15.0, max_retries: int = 2) -> str:
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": user_agent, "Accept": "application/xml,text/xml"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            last_exc = exc
            if exc.code in _RETRYABLE_CODES and attempt < max_retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise IntelFetchError(f"HTTP {exc.code} fetching SEC XML {url}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            last_exc = exc
            if attempt < max_retries:
                time.sleep(1.2 * (attempt + 1))
                continue
            raise IntelFetchError(f"Error fetching SEC XML {url}: {exc}") from exc
    raise IntelFetchError(f"Failed fetching SEC XML {url}: {last_exc}")


def _strip_ns(root: ET.Element) -> ET.Element:
    for el in root.iter():
        if "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return root


def _xml_text(root: ET.Element, path: str) -> str:
    el = root.find(f".//{path}")
    return (el.text or "").strip() if el is not None and el.text else ""


def _parse_usd(raw: str) -> float | None:
    cleaned = str(raw or "").strip().replace(",", "")
    if not cleaned or cleaned.lower() in {"indefinite", "none", "n/a"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def parse_form_d_xml(xml_text: str) -> dict[str, Any]:
    """Parse key offering, industry, and pooled-fund fields (namespace-agnostic)."""
    try:
        root = _strip_ns(ET.fromstring(xml_text))
    except ET.ParseError as exc:
        raise IntelFetchError(f"Invalid Form D XML: {exc}") from exc
    pooled_raw = _xml_text(root, "pooledInvestmentFundType")
    ind_type = _xml_text(root, "industryGroupType")
    exemptions = [
        (el.text or "").strip()
        for el in root.findall(".//federalExemptionsExclusions/item")
        if (el.text or "").strip()
    ]
    is_pooled = (pooled_raw.lower() not in _EMPTY_SENTINELS) or ("pooled investment fund" in ind_type.lower())
    return {
        "entity_name": _xml_text(root, "entityName"),
        "industry_group": ind_type or "Unspecified",
        "is_pooled_fund": is_pooled,
        "pooled_fund_type": "" if pooled_raw.lower() in _EMPTY_SENTINELS else pooled_raw,
        "is_amendment": _xml_text(root, "isAmendment").lower() == "true",
        "date_of_first_sale": _xml_text(root, "dateOfFirstSale/value"),
        "total_offering_usd": _parse_usd(_xml_text(root, "totalOfferingAmount")),
        "total_sold_usd": _parse_usd(_xml_text(root, "totalAmountSold")),
        "exemptions": exemptions,
        "is_equity": _xml_text(root, "isEquityType").lower() == "true",
        "jurisdiction": _xml_text(root, "jurisdictionOfInc"),
    }


def _fmt_usd(val: float | None) -> str:
    if val is None:
        return "Indefinite"
    return f"${val / 1_000_000_000:.2f}B" if val >= 1_000_000_000 else f"${val / 1_000_000:.1f}M"


class SecFormDAdapter:
    """Fetches large institutional SEC Form D / D-A filings with strict PoT `file_date`."""

    name = "sec_form_d"
    source_grade = "A"

    def __init__(
        self,
        *,
        user_agent: str | None = None,
        min_amount_usd: float = 50_000_000.0,
        min_sold_usd: float = 20_000_000.0,
        min_pooled_fund_usd: float = 250_000_000.0,
        max_xml_fetches: int = 36,
        slices: int = 2,
        http_get_fn: Any = None,
        http_get_text_fn: Any = None,
    ) -> None:
        self.user_agent = (user_agent or "").strip()
        self.min_amount_usd = float(min_amount_usd)
        self.min_sold_usd = float(min_sold_usd)
        self.min_pooled_fund_usd = float(min_pooled_fund_usd)
        self.max_xml_fetches = int(max_xml_fetches)
        self.slices = int(slices)
        self._http_get_fn = http_get_fn
        self._http_get_text_fn = http_get_text_fn

    def _require_ua(self) -> str:
        ua = self.user_agent
        if not ua or "@" not in ua or ".local" in ua.lower():
            raise IntelFetchError("SecFormDAdapter requires a valid SEC_USER_AGENT ('Name email@domain') in .env")
        return ua

    def fetch_window(self, start_date: str, end_date: str, *, max_items: int = 20) -> list[RawIntelItem]:
        if max_items <= 0:
            return []
        ua = self._require_ua()
        get_json = self._http_get_fn or (lambda u: http_get_json(u, user_agent=ua))
        get_text = self._http_get_text_fn or (lambda u: _http_get_text(u, user_agent=ua))

        s_bound, e_bound = start_date[:10], end_date[:10]
        sub_windows = split_date_windows(s_bound, e_bound, slices=self.slices)
        per_slice = max(1, (max_items + len(sub_windows) - 1) // len(sub_windows))
        per_slice_xml = max(1, (self.max_xml_fetches + len(sub_windows) - 1) // len(sub_windows))
        fetched_at = utc_now_iso()
        seen_adsh: set[str] = set()
        items: list[RawIntelItem] = []
        xml_calls = 0

        for idx, (s_d, e_d) in enumerate(sub_windows):
            if idx > 0:
                time.sleep(0.25)
            params = urllib.parse.urlencode({
                "q": DEFAULT_INDUSTRY_QUERY, "forms": "D,D/A", "dateRange": "custom",
                "startdt": s_d, "enddt": e_d, "from": "0", "size": "40",
            })
            data = get_json(f"{EFTS_SEARCH_URL}?{params}")
            if not isinstance(data, dict):
                raise IntelFetchError(f"Unexpected SEC EFTS payload: {type(data).__name__}")
            slice_added = 0
            slice_xml = 0
            for h in (data.get("hits") or {}).get("hits") or []:
                if len(items) >= max_items or xml_calls >= self.max_xml_fetches:
                    return items
                if slice_added >= per_slice or slice_xml >= per_slice_xml:
                    break
                src = h.get("_source") or {}
                file_date = str(src.get("file_date") or "")[:10]
                if not file_date or file_date < s_bound or file_date > e_bound:
                    continue
                adsh_raw = str(src.get("adsh") or str(h.get("_id") or "").split(":")[0]).strip()
                ciks = src.get("ciks") or []
                if not adsh_raw or not ciks or adsh_raw in seen_adsh or not str(ciks[0]).strip().isdigit():
                    continue
                seen_adsh.add(adsh_raw)
                cik_num = str(int(str(ciks[0])))
                xml_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{adsh_raw.replace('-', '')}/primary_doc.xml"
                if xml_calls > 0:
                    time.sleep(0.2)
                xml_calls += 1
                slice_xml += 1
                try:
                    parsed = parse_form_d_xml(get_text(xml_url))
                except IntelFetchError:
                    continue
                if parsed["industry_group"].strip().lower() in _EXCLUDED_INDUSTRIES:
                    continue
                sold_usd = parsed["total_sold_usd"] or 0.0
                eff_usd = max(sold_usd, parsed["total_offering_usd"] or 0.0)
                if parsed["is_pooled_fund"]:
                    # Pooled funds must show ACTUAL committed/sold capital (drops unfunded $250M shells with $0.1M sold).
                    if sold_usd < self.min_pooled_fund_usd:
                        continue
                elif eff_usd < self.min_amount_usd or sold_usd < self.min_sold_usd:
                    continue
                form_type = "D/A" if parsed["is_amendment"] else "D"
                name = parsed["entity_name"] or str((src.get("display_names") or ["Issuer"])[0])
                amt_lbl = f"{_fmt_usd(parsed['total_sold_usd'])} sold (indefinite offering)" if parsed["total_offering_usd"] is None else f"{_fmt_usd(eff_usd)} offering"
                title = f"SEC Form {form_type}: {name} ({parsed['industry_group']}) {amt_lbl}"
                body = (
                    f"{name} filed SEC Form {form_type} on {file_date} in industry '{parsed['industry_group']}' "
                    f"(pooled_fund={parsed['is_pooled_fund']}, equity={parsed['is_equity']}). "
                    f"Total offering: {_fmt_usd(parsed['total_offering_usd'])}; total sold: {_fmt_usd(parsed['total_sold_usd'])}; "
                    f"exemptions: {', '.join(parsed['exemptions']) or 'N/A'}; first sale: {parsed['date_of_first_sale'] or 'N/A'}."
                )
                items.append(RawIntelItem(
                    item_id=make_item_id(self.name, adsh_raw), source_provider=self.name, source_grade=self.source_grade,
                    published_at=file_date, fetched_at=fetched_at, url=xml_url, title=title[:300],
                    body_text=body[:2000], engagement_score=None,
                    meta_json=json.dumps({"adsh": adsh_raw, "cik": cik_num, **parsed}, ensure_ascii=False),
                ))
                slice_added += 1
        return items
