"""SEC EDGAR HTTP 客户端（带合规 User-Agent、限流、超时、Gzip 解压与指数退避重试）。"""

from __future__ import annotations

import gzip
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik10}.json"
SEC_COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik10}.json"
SEC_ARCHIVE_DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc_name}"
SEC_ARCHIVE_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/index.json"

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_EX99_1_RE = re.compile(r"(?:ex(?:hibit)?[-_.]?99[-_.]?1|99[-_.]?1|q[1-4].*press|earnings.*release)", re.IGNORECASE)
_TEXT_DOC_EXTS = (".htm", ".html", ".txt")


class SecIngestError(RuntimeError):
    """SEC 数据采集业务错误。"""


class SecHttpError(SecIngestError):
    """SEC HTTP 请求失败（携带状态码与 URL 以便排障）。"""

    def __init__(self, url: str, status_code: int | None, detail: str) -> None:
        self.url = url
        self.status_code = status_code
        super().__init__(f"SEC 请求失败 (status={status_code}) [{url}]: {detail}")


def strip_xslt_prefix(primary_document: str) -> str:
    """SEC Form 4 的 primaryDocument 常含 xslF345X05/ 前缀；去除后可拿到纯净原始 XML。"""
    cleaned = primary_document.strip().lstrip("/")
    if "/" in cleaned:
        first, rest = cleaned.split("/", 1)
        if first.lower().startswith("xsl") and rest:
            return rest
    return cleaned


class SecClient:
    """遵守 SEC EDGAR 访问礼仪的轻量同步客户端（<= 5 req/s，显式超时与有限次重试）。"""

    def __init__(
        self,
        user_agent: str,
        *,
        timeout_sec: float = 30.0,
        max_retries: int = 3,
        min_interval_sec: float = 0.22,
        backoff_base_sec: float = 1.0,
    ) -> None:
        if not user_agent or not user_agent.strip():
            raise SecIngestError("SEC_USER_AGENT 不能为空（SEC 官方要求填写应用名与联系邮箱）")
        self.user_agent = user_agent.strip()
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.min_interval_sec = min_interval_sec
        self.backoff_base_sec = backoff_base_sec
        self._last_request_ts = 0.0

    def _throttle(self) -> None:
        if self.min_interval_sec <= 0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_request_ts = time.monotonic()

    def fetch_bytes(self, url: str) -> bytes:
        """带限流、Gzip 解压与有限重试的字节拉取。"""
        headers = {
            "User-Agent": self.user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Accept": "application/json, text/html, application/xml, text/plain, */*",
        }
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            self._throttle()
            req = urllib.request.Request(url, headers=headers)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    raw = resp.read()
                    encoding = (resp.headers.get("Content-Encoding") or "").lower()
                    if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    return raw
            except urllib.error.HTTPError as exc:
                body_preview = exc.read().decode("utf-8", errors="replace")[:200]
                last_error = SecHttpError(url, exc.code, body_preview)
                if exc.code not in _RETRYABLE_STATUS or attempt >= self.max_retries:
                    raise last_error from exc
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_error = SecHttpError(url, None, f"{type(exc).__name__}: {exc}")
                if attempt >= self.max_retries:
                    raise last_error from exc

            # 指数退避后重试
            sleep_sec = self.backoff_base_sec * (2**attempt)
            time.sleep(sleep_sec)

        assert last_error is not None
        raise last_error

    def fetch_json(self, url: str) -> Any:
        raw = self.fetch_bytes(url)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise SecIngestError(f"SEC 返回内容不是合法 JSON [{url}]: {exc}") from exc

    def load_ticker_to_cik_map(
        self, cache_path: Path, *, max_age_hours: float = 168.0, force_refresh: bool = False
    ) -> dict[str, str]:
        """拉取并本地缓存 SEC 官方 Ticker -> 10 位 CIK 映射表。"""
        use_cache = False
        if not force_refresh and cache_path.is_file():
            age_hours = (time.time() - cache_path.stat().st_mtime) / 3600.0
            if age_hours <= max_age_hours:
                use_cache = True

        if use_cache:
            raw_map = json.loads(cache_path.read_text(encoding="utf-8"))
        else:
            raw_map = self.fetch_json(SEC_TICKERS_URL)
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(
                json.dumps(raw_map, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

        if not isinstance(raw_map, dict):
            raise SecIngestError("SEC company_tickers.json 结构异常（期望字典）")

        mapping: dict[str, str] = {}
        for item in raw_map.values():
            if not isinstance(item, dict):
                continue
            ticker = str(item.get("ticker") or "").strip().upper()
            cik_val = item.get("cik_str")
            if ticker and cik_val is not None:
                mapping[ticker] = str(int(cik_val)).zfill(10)
        return mapping

    def fetch_submissions(self, cik10: str) -> tuple[str, dict[str, Any]]:
        url = SEC_SUBMISSIONS_URL.format(cik10=cik10)
        data = self.fetch_json(url)
        if not isinstance(data, dict) or "filings" not in data:
            raise SecIngestError(f"SEC submissions 返回缺少 filings 字段 [{url}]")
        return url, data

    def fetch_company_facts(self, cik10: str) -> tuple[str, dict[str, Any]]:
        url = SEC_COMPANY_FACTS_URL.format(cik10=cik10)
        data = self.fetch_json(url)
        if not isinstance(data, dict) or "facts" not in data:
            raise SecIngestError(f"SEC companyfacts 返回缺少 facts 字段 [{url}]")
        return url, data

    def build_filing_url(
        self, cik10: str, accession_number: str, primary_document: str, *, is_form4: bool = False
    ) -> str:
        cik_int = int(cik10)
        acc_nodash = accession_number.replace("-", "")
        doc_name = strip_xslt_prefix(primary_document) if is_form4 else primary_document.strip().lstrip("/")
        return SEC_ARCHIVE_DOC_URL.format(cik_int=cik_int, acc_nodash=acc_nodash, doc_name=doc_name)

    def _fetch_index_items(self, cik10: str, accession_number: str) -> list[dict[str, Any]]:
        """拉取单次披露目录 index.json 中的文件列表，失败时返回空列表。"""
        cik_int = int(cik10)
        acc_nodash = accession_number.replace("-", "")
        idx_url = SEC_ARCHIVE_INDEX_URL.format(cik_int=cik_int, acc_nodash=acc_nodash)
        try:
            idx_data = self.fetch_json(idx_url)
        except Exception:
            return []
        items = (idx_data.get("directory") or {}).get("item") or []
        return [it for it in items if isinstance(it, dict)]

    @staticmethod
    def _match_exhibit_99_1(items: list[dict[str, Any]], primary_l: str) -> str | None:
        candidates: list[tuple[int, str]] = []
        for it in items:
            name = str(it.get("name") or "").strip()
            low = name.lower()
            if not name or low == primary_l or "index" in low:
                continue
            if not low.endswith(_TEXT_DOC_EXTS):
                continue
            # 排除 XBRL 渲染碎片文件（如 R1.htm）
            if re.match(r"^r\d+\.htm", low):
                continue
            if "99" in low and ("1" in low or "01" in low):
                prio = 0 if re.search(r"99[-_.]?0?1(?:\D|$)", low) else 1
                candidates.append((prio, name))
            elif _EX99_1_RE.search(low):
                candidates.append((2, name))

        if not candidates:
            return None
        candidates.sort(key=lambda x: (x[0], len(x[1]), x[1]))
        return candidates[0][1]

    @staticmethod
    def _match_numbered_exhibits(
        items: list[dict[str, Any]],
        primary_l: str,
        *,
        slots: tuple[int, ...] = (1, 2, 3),
        min_bytes: int = 20_000,
    ) -> dict[int, str]:
        best_by_slot: dict[int, tuple[int, str]] = {}
        slot_set = set(slots)
        for it in items:
            name = str(it.get("name") or "").strip()
            low = name.lower()
            if not name or low == primary_l or "index" in low:
                continue
            if not low.endswith(_TEXT_DOC_EXTS):
                continue
            if re.match(r"^r\d+\.htm", low):
                continue
            raw_size = it.get("size")
            if raw_size is not None and str(raw_size).strip().isdigit():
                if int(str(raw_size).strip()) < min_bytes:
                    continue
            m = re.search(r"99[-_.d]?0?([123])(?:\D|$)", low)
            if not m:
                continue
            slot = int(m.group(1))
            if slot not in slot_set:
                continue
            cand = (len(name), name)
            if slot not in best_by_slot or cand < best_by_slot[slot]:
                best_by_slot[slot] = cand
        return {slot: val[1] for slot, val in best_by_slot.items()}

    def find_exhibit_99_1(
        self, cik10: str, accession_number: str, primary_document: str
    ) -> str | None:
        """查询 8-K 目录 index.json，定位 Exhibit 99.1 新闻稿/融资附件文件名。"""
        items = self._fetch_index_items(cik10, accession_number)
        return self._match_exhibit_99_1(items, primary_document.strip().lower())

    def find_40f_exhibits(
        self,
        cik10: str,
        accession_number: str,
        primary_document: str,
        *,
        max_exhibits: int = 3,
    ) -> list[tuple[str, str]]:
        """查询加拿大 40-F 目录 index.json，定位主要 Exhibit 99.1/99.2/99.3（AIF/财务报表/MD&A）。"""
        items = self._fetch_index_items(cik10, accession_number)
        matched = self._match_numbered_exhibits(
            items, primary_document.strip().lower(), slots=(1, 2, 3), min_bytes=20_000
        )
        return [(f"ex99_{slot}", matched[slot]) for slot in sorted(matched)[:max_exhibits]]

    def find_6k_supplements(
        self,
        cik10: str,
        accession_number: str,
        primary_document: str,
        *,
        min_secondary_bytes: int = 20_000,
        min_xbrl_bytes: int = 50_000,
    ) -> dict[str, Any]:
        """单次读取 6-K 目录 index.json，提取 EX-99.1、大体积 EX-99.2/99.3（MD&A/财报）与 XBRL 实例文件。"""
        items = self._fetch_index_items(cik10, accession_number)
        primary_l = primary_document.strip().lower()
        exhibits_map: dict[int, str] = {}

        ex1 = self._match_exhibit_99_1(items, primary_l)
        if ex1:
            exhibits_map[1] = ex1
        for slot, fname in self._match_numbered_exhibits(
            items, primary_l, slots=(2, 3), min_bytes=min_secondary_bytes
        ).items():
            exhibits_map[slot] = fname

        xbrl_candidates: list[tuple[int, int, str]] = []
        for it in items:
            name = str(it.get("name") or "").strip()
            low = name.lower()
            if not low.endswith(".xml"):
                continue
            if (
                low == "filingsummary.xml"
                or low.endswith(("_cal.xml", "_def.xml", "_lab.xml", "_pre.xml"))
                or "index" in low
                or "xsl" in low
                or re.match(r"^r\d+\.xml", low)
            ):
                continue
            raw_size = it.get("size")
            size_int = int(str(raw_size).strip()) if (raw_size is not None and str(raw_size).strip().isdigit()) else None
            if size_int is not None and size_int < min_xbrl_bytes:
                continue
            if low.endswith("_htm.xml"):
                xbrl_candidates.append((0, len(name), name))
            elif size_int is not None and size_int >= min_xbrl_bytes:
                xbrl_candidates.append((1, len(name), name))

        xbrl_xml = min(xbrl_candidates)[2] if xbrl_candidates else None
        return {
            "exhibits": [(f"ex99_{slot}", exhibits_map[slot]) for slot in sorted(exhibits_map)],
            "xbrl_xml": xbrl_xml,
        }
