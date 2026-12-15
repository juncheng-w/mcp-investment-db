"""SEC HTML / Inline-XBRL 财报正文清洗工具（纯标准库，保留段落结构与审计头）。"""

from __future__ import annotations

import re
from html.parser import HTMLParser

_SKIP_TAGS = frozenset({"script", "style", "noscript", "ix:header", "ix:hidden", "head"})
_BLOCK_TAGS = frozenset(
    {
        "p",
        "div",
        "br",
        "tr",
        "li",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "section",
        "article",
        "table",
        "hr",
    }
)
_CELL_TAGS = frozenset({"td", "th"})
_MULTI_SPACE_RE = re.compile(r"[ \t\xa0]+")
_MULTI_NEWLINE_RE = re.compile(r"\n{3,}")
_HTML_SNIFF_RE = re.compile(
    r"<(?:html|body|div|p|table|tr|td|font|ix:|!doctype)\b", re.IGNORECASE
)


class _SecHtmlTextExtractor(HTMLParser):
    """剥离 Inline-XBRL 隐藏元数据与脚本样式，提取人类与 LLM 可读的干净文本。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_stack: list[str] = []
        self._chunks: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag_l = tag.lower()
        # 若 HTML 省略 </head> 直接进入 <body>，自动退出 <head> 跳过状态
        if tag_l == "body" and self._skip_stack == ["head"]:
            self._skip_stack.clear()
        if tag_l in _SKIP_TAGS:
            self._skip_stack.append(tag_l)
            return
        if self._skip_stack:
            return
        if tag_l in _BLOCK_TAGS:
            self._chunks.append("\n")
        elif tag_l in _CELL_TAGS:
            self._chunks.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        tag_l = tag.lower()
        if tag_l in _SKIP_TAGS:
            if tag_l in self._skip_stack:
                idx = len(self._skip_stack) - 1 - self._skip_stack[::-1].index(tag_l)
                del self._skip_stack[idx:]
            return
        if self._skip_stack:
            return
        if tag_l in _BLOCK_TAGS:
            self._chunks.append("\n")

    def handle_data(self, data: str) -> None:
        if self._skip_stack:
            return
        if data:
            self._chunks.append(data)

    def get_text(self) -> str:
        raw = "".join(self._chunks)
        lines = []
        for line in raw.splitlines():
            cleaned = _MULTI_SPACE_RE.sub(" ", line).strip()
            # 清理表格首尾多余分隔符
            cleaned = cleaned.strip("|").strip()
            lines.append(cleaned)
        joined = "\n".join(lines)
        return _MULTI_NEWLINE_RE.sub("\n\n", joined).strip()


def extract_clean_text(
    raw_bytes: bytes,
    *,
    ticker: str,
    form: str,
    filing_date: str,
    report_date: str | None,
    accession_number: str,
    source_url: str,
) -> str:
    """将 SEC 原始 HTML/文本字节转换为带审计元数据头的干净 UTF-8 文本。"""
    decoded = raw_bytes.decode("utf-8", errors="replace")
    if _HTML_SNIFF_RE.search(decoded[:16384]):
        parser = _SecHtmlTextExtractor()
        parser.feed(decoded)
        parser.close()
        body = parser.get_text()
    else:
        body = _MULTI_NEWLINE_RE.sub("\n\n", decoded.replace("\r\n", "\n")).strip()

    header = "\n".join(
        [
            "=== SEC FILING METADATA ===",
            f"Ticker: {ticker}",
            f"Form: {form}",
            f"FilingDate: {filing_date}",
            f"ReportDate: {report_date or 'N/A'}",
            f"AccessionNumber: {accession_number}",
            f"SourceURL: {source_url}",
            "===========================",
            "",
        ]
    )
    return header + body + "\n"
