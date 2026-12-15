"""Yahoo Finance v8 公开日线行情客户端（限流、超时、Gzip 解压与指数退避重试）。"""

from __future__ import annotations

import gzip
import json
import math
import shutil
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timezone
from typing import Any

from modules.core_store import get_logger

YAHOO_CHART_HOSTS = ("query2.finance.yahoo.com", "query1.finance.yahoo.com")
YAHOO_CHART_URL = "https://{host}/v8/finance/chart/{symbol}"
_CHROME_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})


class MarketIngestError(RuntimeError):
    """行情或手工底稿采集业务异常。"""


class MarketHttpError(MarketIngestError):
    """外部行情接口 HTTP 异常。"""

    def __init__(self, url: str, status_code: int | None, detail: str) -> None:
        self.url = url
        self.status_code = status_code
        super().__init__(f"行情请求失败 (status={status_code}) [{url}]: {detail}")


def to_yahoo_symbol(ticker: str) -> str:
    """Yahoo Finance 将带点美股代码（如 BRK.B）写作连字符（BRK-B）。"""
    return ticker.strip().upper().replace(".", "-")


def _epoch_to_date(ts: int | float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, 6)


def _clean_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


class YahooChartClient:
    """零依赖 Yahoo Finance v8 日线图接口客户端。"""

    def __init__(
        self,
        *,
        timeout_sec: float = 20.0,
        max_retries: int = 2,
        min_interval_sec: float = 0.5,
        backoff_base_sec: float = 1.0,
        allow_curl_fallback: bool = True,
    ) -> None:
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.min_interval_sec = min_interval_sec
        self.backoff_base_sec = backoff_base_sec
        self.allow_curl_fallback = allow_curl_fallback
        self._last_request_ts = 0.0

    @staticmethod
    def _parse_chart_json(raw: bytes, url: str, ticker: str) -> dict[str, Any]:
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise MarketIngestError(f"Yahoo 返回非合法 JSON [{url}]: {exc}") from exc
        if not isinstance(data, dict) or "chart" not in data:
            raise MarketIngestError(f"Yahoo 返回结构异常（缺少 chart）[{url}]")
        chart = data["chart"]
        if chart.get("error"):
            raise MarketIngestError(f"Yahoo 返回业务错误 [{ticker}]: {chart['error']}")
        results = chart.get("result") or []
        if not results:
            raise MarketIngestError(f"Yahoo 未返回行情数据 [{ticker}]")
        return results[0]

    def _fetch_via_curl_http2(
        self, ticker: str, yahoo_sym: str, params: str
    ) -> tuple[str, dict[str, Any]] | None:
        """
        当云端机房/代理 IP 下 Python urllib (HTTP/1.1) 遭 Yahoo Edge 429 拦截时，
        回退至系统原生 curl (HTTP/2 + libcurl TLS) 尝试拉取（零第三方 Python 依赖）。
        """
        curl_bin = shutil.which("curl")
        if not curl_bin:
            return None
        logger = get_logger("market_ingestor")
        for host in YAHOO_CHART_HOSTS:
            url = f"{YAHOO_CHART_URL.format(host=host, symbol=urllib.parse.quote(yahoo_sym, safe=''))}?{params}"
            self._throttle()
            cmd = [
                curl_bin,
                "-sS",
                "-L",
                "--http2",
                "--compressed",
                "--max-time",
                str(int(max(5, self.timeout_sec))),
                "-A",
                _CHROME_UA,
                "-H",
                "Accept: application/json,text/plain,*/*",
                "-H",
                "Accept-Language: en-US,en;q=0.9",
                "-w",
                "\n%{http_code}",
                url,
            ]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    timeout=self.timeout_sec + 5.0,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning("[%s] curl --http2 兜底执行失败 (%s): %s", ticker, host, exc)
                continue
            if proc.returncode != 0 or not proc.stdout:
                logger.warning("[%s] curl --http2 兜底返回异常码 %s (%s)", ticker, proc.returncode, host)
                continue
            body, _, code_bytes = proc.stdout.rpartition(b"\n")
            http_code = code_bytes.decode("ascii", errors="replace").strip()
            if http_code == "200" and body:
                # 若 Yahoo 已明确返回结构化业务错误（如摘牌/代码不存在），直接透传而非伪装成 429
                return url, self._parse_chart_json(body, url, ticker)
            logger.warning("[%s] curl --http2 兜底 HTTP=%s (%s)", ticker, http_code, host)
        return None

    def _throttle(self) -> None:
        if self.min_interval_sec <= 0:
            return
        elapsed = time.monotonic() - self._last_request_ts
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_request_ts = time.monotonic()

    def fetch_chart_raw(
        self, ticker: str, *, range_str: str = "10y", interval: str = "1d"
    ) -> tuple[str, dict[str, Any]]:
        yahoo_sym = to_yahoo_symbol(ticker)
        params = urllib.parse.urlencode(
            {"range": range_str, "interval": interval, "events": "div,splits"}
        )
        headers = {
            "User-Agent": _CHROME_UA,
            "Accept": "application/json,text/plain,*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip",
        }
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            host = YAHOO_CHART_HOSTS[attempt % len(YAHOO_CHART_HOSTS)]
            url = f"{YAHOO_CHART_URL.format(host=host, symbol=urllib.parse.quote(yahoo_sym, safe=''))}?{params}"
            self._throttle()
            req = urllib.request.Request(url, headers=headers)
            retry_after_sec: float | None = None
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
                    raw = resp.read()
                    encoding = (resp.headers.get("Content-Encoding") or "").lower()
                    if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    elif "deflate" in encoding:
                        try:
                            raw = zlib.decompress(raw)
                        except zlib.error:
                            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                    return url, self._parse_chart_json(raw, url, ticker)
            except urllib.error.HTTPError as exc:
                try:
                    preview = exc.read().decode("utf-8", errors="replace")[:200]
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    if ra:
                        try:
                            retry_after_sec = min(max(float(ra), 0.5), 15.0)
                        except ValueError:
                            retry_after_sec = None
                finally:
                    exc.close()
                last_error = MarketHttpError(url, exc.code, preview)
                if exc.code not in _RETRYABLE_STATUS or attempt >= self.max_retries:
                    if exc.code == 429 and self.allow_curl_fallback:
                        curl_res = self._fetch_via_curl_http2(ticker, yahoo_sym, params)
                        if curl_res is not None:
                            return curl_res
                    raise last_error from exc
            except (urllib.error.URLError, TimeoutError, OSError, EOFError, zlib.error) as exc:
                last_error = MarketHttpError(url, None, f"{type(exc).__name__}: {exc}")
                if attempt >= self.max_retries:
                    raise last_error from exc

            sleep_sec = (
                retry_after_sec
                if retry_after_sec is not None
                else self.backoff_base_sec * (2**attempt)
            )
            time.sleep(sleep_sec)

        assert last_error is not None
        raise last_error

    @staticmethod
    def normalize_chart(
        ticker: str, source_url: str, result: dict[str, Any], fetched_at: str
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """将 Yahoo chart 响应转为干净的日线历史结构与最新快照（缺失值保留 None，绝不填 0）。"""
        meta = result.get("meta") or {}
        timestamps = result.get("timestamp") or []
        indicators = result.get("indicators") or {}
        quote_list = indicators.get("quote") or [{}]
        quote = (quote_list[0] or {}) if quote_list else {}
        adj_list = indicators.get("adjclose") or [{}]
        adjclose = (adj_list[0] or {}).get("adjclose") or []

        opens = quote.get("open") or []
        highs = quote.get("high") or []
        lows = quote.get("low") or []
        closes = quote.get("close") or []
        volumes = quote.get("volume") or []

        # 按日期去重并升序排列（若同日出现盘中重复点，保留最新一条）
        bars_by_date: dict[str, dict[str, Any]] = {}
        for i, ts in enumerate(timestamps):
            if ts is None:
                continue
            d_str = _epoch_to_date(ts)
            close_val = _clean_float(closes[i]) if i < len(closes) else None
            # 跳过完全无收盘价的空交易日占位点
            if close_val is None:
                continue
            bars_by_date[d_str] = {
                "date": d_str,
                "open": _clean_float(opens[i]) if i < len(opens) else None,
                "high": _clean_float(highs[i]) if i < len(highs) else None,
                "low": _clean_float(lows[i]) if i < len(lows) else None,
                "close": close_val,
                "adj_close": _clean_float(adjclose[i]) if i < len(adjclose) else None,
                "volume": _clean_int(volumes[i]) if i < len(volumes) else None,
            }

        daily_bars = [bars_by_date[d] for d in sorted(bars_by_date)]
        if not daily_bars:
            raise MarketIngestError(f"解析后日线数据为空 [{ticker}]")

        events = result.get("events") or {}
        raw_divs = events.get("dividends") or {}
        dividends = sorted(
            [
                {
                    "date": _epoch_to_date(v["date"]),
                    "amount": _clean_float(v.get("amount")),
                }
                for v in raw_divs.values()
                if isinstance(v, dict) and v.get("date") is not None
            ],
            key=lambda x: x["date"],
        )

        raw_splits = events.get("splits") or {}
        splits = sorted(
            [
                {
                    "date": _epoch_to_date(v["date"]),
                    "numerator": _clean_float(v.get("numerator")),
                    "denominator": _clean_float(v.get("denominator")),
                    "split_ratio": v.get("splitRatio"),
                }
                for v in raw_splits.values()
                if isinstance(v, dict) and v.get("date") is not None
            ],
            key=lambda x: x["date"],
        )

        latest_bar = daily_bars[-1]
        reg_raw = _clean_float(meta.get("regularMarketPrice"))
        reg_price = reg_raw if (reg_raw is not None and reg_raw > 0) else latest_bar["close"]
        reg_time = (
            _epoch_to_date(meta["regularMarketTime"])
            if meta.get("regularMarketTime") is not None
            else latest_bar["date"]
        )

        history_doc = {
            "schema_version": "1.0.0",
            "ticker": ticker,
            "source": "yahoo_finance",
            "source_url": source_url,
            "fetched_at": fetched_at,
            "currency": meta.get("currency"),
            "exchange_name": meta.get("exchangeName"),
            "first_date": daily_bars[0]["date"],
            "last_date": latest_bar["date"],
            "trading_days": len(daily_bars),
            "daily_bars": daily_bars,
            "dividends": dividends,
            "splits": splits,
        }

        snapshot_doc = {
            "schema_version": "1.0.0",
            "ticker": ticker,
            "source": "yahoo_finance",
            "source_url": source_url,
            "fetched_at": fetched_at,
            "snapshot_date": reg_time,
            "currency": meta.get("currency"),
            "exchange_name": meta.get("exchangeName"),
            "price": reg_price,
            "latest_bar_close": latest_bar["close"],
            "chart_start_close": _clean_float(meta.get("chartPreviousClose")),
            "fifty_two_week_high": _clean_float(meta.get("fiftyTwoWeekHigh")),
            "fifty_two_week_low": _clean_float(meta.get("fiftyTwoWeekLow")),
            "history_first_date": daily_bars[0]["date"],
            "history_last_date": latest_bar["date"],
            "history_trading_days": len(daily_bars),
            "dividends_count": len(dividends),
            "splits_count": len(splits),
        }

        return history_doc, snapshot_doc
