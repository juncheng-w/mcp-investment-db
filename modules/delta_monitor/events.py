"""动态市场事件收件箱（Event Inbox）：幂等去重、免费 Yahoo 个股 RSS 采集与 0 Token 标题噪音过滤。"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text, file_lock
from modules.qualitative_curator.llm_client import urlopen_with_proxy_fallback
from modules.virtual_clock import ClockProtocol, assert_live_network_allowed, format_utc_iso

RSS_MAX_BYTES = 2 * 1024 * 1024

YAHOO_RSS_URL_TEMPLATE = (
    "https://feeds.finance.yahoo.com/rss/2.0/headline?s={ticker}&region=US&lang=en-US"
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_ALNUM_RE = re.compile(r"[^a-z0-9]+")

# 0 Token 确定性噪音标题黑名单（遵循 SPEC.md 2.4 拒绝情绪喊单/自媒体标题党杂音）
_NOISE_TITLE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "clickbait_invested_backtest",
        re.compile(r"(?i)\bif you (?:had )?invested\s*\$?\d|\bturn(?:ed)?\s*\$\d|\b\$?\d[\d,]*\s*investment\b"),
    ),
    (
        "stock_tip_listicle",
        re.compile(
            r"(?i)\b(?:\d+\s+(?:top|best|cheap|growth|value|ai|tech)\s+stocks?\s+to\s+buy|"
            r"better\s+buy:|should\s+you\s+buy|is\s+it\s+time\s+to\s+buy|is\s+.{1,40}\s+a\s+buy\b|"
            r"stocks?\s+to\s+buy\s+(?:right\s+now|hand\s+over\s+fist|before|in\s+202\d)|"
            r"millionaire[- ]maker|retire\s+a\s+millionaire|no[- ]brainer\s+stock)"
        ),
    ),
    (
        "generic_price_prediction",
        re.compile(
            r"(?i)\b(?:prediction:|where\s+will\s+.{1,40}\s+stock\s+be\s+in|"
            r"stock\s+price\s+prediction|here'?s\s+what\s+history\s+says|"
            r"history\s+suggests|wall\s+street\s+says\s+this\s+stock\s+could\s+soar)"
        ),
    ),
    (
        "intraday_noise_mover",
        re.compile(
            r"(?i)\b(?:why\s+.{1,40}\s+(?:stock|shares)\s+(?:is|are)\s+(?:up|down|moving|rising|falling|jumping|sinking)\s+today|"
            r"stock\s+market\s+today|premarket\s+movers|after[- ]hours\s+movers|"
            r"biggest\s+(?:gainers|losers)\s+today|unusual\s+options\s+activity|"
            r"trending\s+tickers?|jim\s+cramer)"
        ),
    ),
    (
        "promotional_or_zacks_auto",
        re.compile(r"(?i)\b(?:zacks\s+rank|bull\s+of\s+the\s+day|bear\s+of\s+the\s+day|sponsored\s+content)\b"),
    ),
)

# 高权重硬事件关键词（辅助排序与标记，即使伴随普通表述也能优先保留）
_HIGH_SIGNAL_RE = re.compile(
    r"(?i)\b(?:guidance|outlook|forecast|earnings|quarterly\s+results|revenue\s+miss|profit\s+warning|"
    r"sec\s+investigation|doj|antitrust|ftc|tariff|export\s+control|sanction|chips\s+act|"
    r"acquisition|acquire|merger|divestiture|spin[- ]off|debt\s+offering|senior\s+notes|convertible|"
    r"credit\s+rating|downgrade|moody'?s|s&p\s+global|fitch|default|covenant|"
    r"ceo\s+(?:resign|step|depart|exit)|cfo\s+(?:resign|step|depart|exit)|auditor|"
    r"capex|capital\s+expenditure|backlog|rpo|hbm|dram|nand|foundry|wafer|supply\s+constraint|"
    r"cyberattack|data\s+breach|lawsuit|settlement|injunction|recall)\b"
)


class EventInboxError(RuntimeError):
    """事件收件箱读取或采集异常。"""


def inbox_path_for(config: AppConfig, ticker: str) -> Path:
    return config.curated_kb_dir / validate_ticker(ticker) / "event_inbox.jsonl"


def inbox_lock_path(config: AppConfig, ticker: str) -> Path:
    return config.curated_kb_dir / validate_ticker(ticker) / ".event_inbox.lock"


def _clean_text(raw: str | None) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    stripped = _HTML_TAG_RE.sub(" ", unescaped)
    return _WS_RE.sub(" ", stripped).strip()


def compute_event_sha256(ticker: str, title: str, published_day: str = "") -> str:
    """按标准化 ticker + 标题（忽略大小写与标点差异）计算去重指纹，拦截跨媒体转载重复事件。"""
    norm_t = validate_ticker(ticker)
    norm_title = _ALNUM_RE.sub(" ", title.lower()).strip()
    key = f"{norm_t}|{norm_title}|{published_day[:10]}"
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def classify_event_noise(title: str, summary: str, source: str) -> str | None:
    """
    0 Token 确定性噪音分类器：
      - 仅对自动化 RSS 新闻流（如 yahoo_rss）过滤自媒体标题党与情绪噪音；
      - 人工或外部战略 AI 主动投喂的事件（manual / mcp / sec_8k）绝不自动丢弃；
      - 若命中硬基本面高权重关键词（如 guidance / DOJ / debt offering），优先放行防误杀。
    """
    if source not in ("yahoo_rss", "rss_auto"):
        return None
    clean_t = _clean_text(title)
    clean_s = _clean_text(summary)
    if not clean_t:
        return "empty_title"
    if _HIGH_SIGNAL_RE.search(clean_t):
        return None
    for reason, pat in _NOISE_TITLE_PATTERNS:
        if pat.search(clean_t):
            return reason
    # 纯短评无摘要且命中次级噪音短语
    if not clean_s and len(clean_t) < 20:
        return "too_short_no_summary"
    return None


def is_high_signal_event(title: str, summary: str) -> bool:
    text = f"{title} {summary}"
    return bool(_HIGH_SIGNAL_RE.search(text))


def _parse_rss_date(raw_date: str | None, *, clock: ClockProtocol | None = None) -> str:
    if not raw_date or not raw_date.strip():
        return format_utc_iso(clock.now_utc()) if clock is not None else utc_now_iso()
    try:
        dt = parsedate_to_datetime(raw_date.strip())
        if dt.tzinfo is not None:
            return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return raw_date.strip()[:32]


def parse_yahoo_rss_xml(
    ticker: str,
    xml_bytes: bytes,
    *,
    max_items: int = 15,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    """纯标准库解析 Yahoo Finance RSS XML，返回标准化候选事件列表。"""
    norm_t = validate_ticker(ticker)
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as exc:
        raise EventInboxError(f"{norm_t} RSS XML 解析失败: {exc}") from exc

    events: list[dict[str, Any]] = []
    for item in root.findall(".//item")[:max_items]:
        title = _clean_text(item.findtext("title"))
        summary = _clean_text(item.findtext("description"))
        link = (item.findtext("link") or "").strip()
        pub_at = _parse_rss_date(item.findtext("pubDate"), clock=clock)
        if not title:
            continue
        events.append(
            {
                "source": "yahoo_rss",
                "title": title[:300],
                "summary": summary[:1200],
                "url": link[:500] if link else None,
                "published_at": pub_at,
            }
        )
    return events


def fetch_yahoo_rss_events(
    ticker: str,
    *,
    max_items: int = 15,
    timeout_sec: float = 15.0,
    clock: ClockProtocol | None = None,
) -> list[dict[str, Any]]:
    """通过免费 Yahoo Finance 官方个股 RSS 抓取最新动态（零第三方依赖）。"""
    assert_live_network_allowed(clock, "yahoo_rss")
    norm_t = validate_ticker(ticker)
    url = YAHOO_RSS_URL_TEMPLATE.format(ticker=urllib.parse.quote(norm_t))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "USValueResearchDB/1.0",
            "Accept": "application/rss+xml, application/xml, text/xml",
        },
    )
    try:
        with urlopen_with_proxy_fallback(
            req, timeout=timeout_sec, logger_name="delta_monitor"
        ) as resp:
            raw = resp.read(RSS_MAX_BYTES + 1)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError) as exc:
        raise EventInboxError(f"抓取 {norm_t} Yahoo RSS 失败: {type(exc).__name__}: {exc}") from exc
    if len(raw) > RSS_MAX_BYTES:
        raise EventInboxError(f"{norm_t} Yahoo RSS 响应超过上限 ({RSS_MAX_BYTES} bytes)")
    return parse_yahoo_rss_xml(norm_t, raw, max_items=max_items, clock=clock)


def load_event_inbox(config: AppConfig, ticker: str) -> list[dict[str, Any]]:
    """读取单家标的的 JSONL 事件收件箱。"""
    path = inbox_path_for(config, ticker)
    if not path.is_file():
        return []
    records: list[dict[str, Any]] = []
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError as exc:
            raise EventInboxError(f"事件收件箱损坏 ({path}:{lineno}): {exc}") from exc
        if isinstance(obj, dict):
            records.append(obj)
    return records


def save_event_inbox_unlocked(config: AppConfig, ticker: str, records: list[dict[str, Any]]) -> Path:
    """内部无锁写回单家标的的事件收件箱（调用方须已持有 inbox_lock_path）。"""
    path = inbox_path_for(config, ticker)
    content = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records)
    atomic_write_text(path, content)
    return path


def save_event_inbox(config: AppConfig, ticker: str, records: list[dict[str, Any]]) -> Path:
    """原子写回单家标的的事件收件箱（持文件锁保护并发写）。"""
    norm_t = validate_ticker(ticker)
    with file_lock(inbox_lock_path(config, norm_t)):
        return save_event_inbox_unlocked(config, norm_t, records)


def ingest_events(
    config: AppConfig,
    ticker: str,
    raw_events: list[dict[str, Any]],
    *,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """
    将一批候选事件幂等写入标的收件箱：
      - 按标准化标题+日期指纹去重；
      - 自动对 RSS 流执行 0 Token 标题噪音过滤；
      - 有效新事件标记为 status='pending'，等待批量撞针。
    """
    norm_t = validate_ticker(ticker)
    if clock is not None and clock.is_virtual:
        clock.assert_write_target_allowed(config.curated_kb_dir, config.data_dir)
    added_pending: list[dict[str, Any]] = []
    filtered_noise: list[dict[str, Any]] = []
    duplicates_skipped = 0
    now_iso = format_utc_iso(clock.now_utc()) if clock is not None else utc_now_iso()

    with file_lock(inbox_lock_path(config, norm_t)):
        existing = load_event_inbox(config, norm_t)
        seen_hashes = {str(r.get("sha256") or "") for r in existing}

        for raw in raw_events:
            title = _clean_text(str(raw.get("title") or ""))
            if not title:
                continue
            summary = _clean_text(str(raw.get("summary") or ""))
            source = str(raw.get("source") or "manual").strip() or "manual"
            pub_at = str(raw.get("published_at") or now_iso).strip()
            url = raw.get("url")
            url_str = str(url).strip() if url else None

            sha = compute_event_sha256(norm_t, title, pub_at[:10])
            if sha in seen_hashes:
                duplicates_skipped += 1
                continue
            seen_hashes.add(sha)

            noise_reason = classify_event_noise(title, summary, source)
            status = "filtered_noise" if noise_reason else "pending"
            rec: dict[str, Any] = {
                "event_id": f"evt_{norm_t.lower()}_{sha[:12]}",
                "ticker": norm_t,
                "sha256": sha,
                "source": source,
                "title": title,
                "summary": summary,
                "url": url_str,
                "published_at": pub_at,
                "ingested_at": now_iso,
                "high_signal": is_high_signal_event(title, summary),
                "status": status,
                "noise_reason": noise_reason,
                "triage_result": None,
            }
            existing.append(rec)
            if status == "pending":
                added_pending.append(rec)
            else:
                filtered_noise.append(rec)

        path = save_event_inbox_unlocked(config, norm_t, existing)
        pending_total = sum(1 for r in existing if r.get("status") == "pending")
    return {
        "ticker": norm_t,
        "inbox_path": str(path),
        "added_pending_count": len(added_pending),
        "filtered_noise_count": len(filtered_noise),
        "duplicates_skipped": duplicates_skipped,
        "pending_total": pending_total,
        "added_pending": added_pending,
        "filtered_noise": filtered_noise,
    }


def ingest_manual_event(
    config: AppConfig,
    ticker: str,
    *,
    title: str,
    summary: str,
    source: str = "manual",
    url: str | None = None,
    published_at: str | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """人工或外部战略 AI（经由 MCP）投喂一条动态市场事件进入收件箱。"""
    if not title or not title.strip():
        raise EventInboxError("事件 title 不能为空")
    fallback_iso = format_utc_iso(clock.now_utc()) if clock is not None else utc_now_iso()
    return ingest_events(
        config,
        ticker,
        [
            {
                "source": source,
                "title": title,
                "summary": summary or "",
                "url": url,
                "published_at": published_at or fallback_iso,
            }
        ],
        clock=clock,
    )
