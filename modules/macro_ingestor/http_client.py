"""Self-contained L0 HTTP client with secret scrubbing, bounded decompression, and proxy fallback."""

from __future__ import annotations

import errno
import http.client
import os
import re
import socket
import time
import urllib.error
import urllib.request
import zlib
from urllib.parse import urlparse

from modules.core_store import AppConfig, get_logger
from modules.core_store.config import parse_dotenv

from .models import AdapterFetchError

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_SECRET_QS_RE = re.compile(
    r"([?&](?:api_key|apikey|key|token)=)[^&\s\]\"')>]+", re.IGNORECASE
)
_DEFAULT_UA = "HarnessMacroIngestor/1.0 (+local-research-db)"
_PROXY_ENV_KEYS = ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy")


def scrub_url_secrets(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Redact API keys/tokens in query strings and any configured bare secret values."""
    out = _SECRET_QS_RE.sub(r"\1***", str(text or ""))
    for secret in extra_secrets:
        if secret and len(secret) >= 6:
            out = out.replace(secret, "***")
    return out


def load_macro_env(config: AppConfig) -> dict[str, str]:
    """Load .env + process environment (process env wins). Never logs values."""
    values: dict[str, str] = {}
    dotenv_path = config.project_root / ".env"
    if dotenv_path.is_file():
        values.update(parse_dotenv(dotenv_path))
    for k, v in os.environ.items():
        if v is not None and v.strip() != "":
            values[k] = v.strip()
    return values


def apply_proxy_env_if_missing(config: AppConfig) -> list[str]:
    """Inject proxy vars from .env into os.environ only when unset (for YahooChartClient/curl)."""
    dotenv_path = config.project_root / ".env"
    if not dotenv_path.is_file():
        return []
    dotenv_vals = parse_dotenv(dotenv_path)
    injected: list[str] = []
    for key in _PROXY_ENV_KEYS:
        val = dotenv_vals.get(key)
        if val and val.strip() and key not in os.environ:
            os.environ[key] = val.strip()
            injected.append(key)
    return injected


def _configured_proxy_for_url(url: str) -> tuple[str, int] | None:
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        return None
    proxies = urllib.request.getproxies()
    if urllib.request.proxy_bypass(parsed.hostname or ""):
        return None
    proxy_url = proxies.get(scheme) or proxies.get("http")
    if not proxy_url:
        return None
    if "://" not in proxy_url:
        proxy_url = f"http://{proxy_url}"
    p = urlparse(proxy_url)
    if not p.hostname:
        return None
    return p.hostname, p.port or (443 if p.scheme == "https" else 80)


def _is_proxy_unreachable(exc: urllib.error.URLError, proxy_hp: tuple[str, int] | None) -> bool:
    if proxy_hp is None:
        return False
    host, _ = proxy_hp
    if host not in ("127.0.0.1", "localhost", "::1"):
        return False
    reason = exc.reason
    if isinstance(reason, ConnectionRefusedError):
        return True
    if isinstance(reason, OSError) and reason.errno in (errno.ECONNREFUSED, errno.EHOSTUNREACH):
        return True
    if isinstance(reason, socket.error) and "refused" in str(reason).lower():
        return True
    return "connection refused" in str(reason).lower()


def _urlopen_with_proxy_fallback(req: urllib.request.Request, *, timeout: float):
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as exc:
        proxy_hp = _configured_proxy_for_url(req.full_url)
        if not _is_proxy_unreachable(exc, proxy_hp):
            raise
        assert proxy_hp is not None
        get_logger("macro_ingestor").warning(
            "Local proxy %s:%s unreachable; retrying direct connection for %s",
            proxy_hp[0],
            proxy_hp[1],
            urlparse(req.full_url).hostname or "upstream",
        )
        direct_req = urllib.request.Request(
            req.full_url,
            data=req.data,
            headers=dict(req.header_items()),
            method=req.get_method(),
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(direct_req, timeout=timeout)


class HttpFetcher:
    """Throttled, bounded, retrying HTTP GET fetcher with safe decompression and secret scrubbing."""

    def __init__(
        self,
        *,
        timeout_sec: float = 25.0,
        max_retries: int = 2,
        min_interval_sec: float = 0.6,
        backoff_base_sec: float = 1.0,
        max_bytes: int = 10 * 1024 * 1024,
        user_agent: str = _DEFAULT_UA,
        secrets: tuple[str, ...] = (),
    ) -> None:
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.min_interval_sec = min_interval_sec
        self.backoff_base_sec = backoff_base_sec
        self.max_bytes = max_bytes
        self.user_agent = user_agent
        self._secrets: tuple[str, ...] = tuple(s for s in secrets if s and len(s) >= 6)
        self._last_request_ts_by_host: dict[str, float] = {}

    def scrub(self, text: str) -> str:
        return scrub_url_secrets(text, self._secrets)

    def _throttle(self, host: str, min_interval: float) -> None:
        if min_interval <= 0:
            return
        last_ts = self._last_request_ts_by_host.get(host, 0.0)
        elapsed = time.monotonic() - last_ts
        if elapsed < min_interval:
            time.sleep(min_interval - elapsed)
        self._last_request_ts_by_host[host] = time.monotonic()

    def _read_bounded(self, resp, *, cap_bytes: int | None = None) -> bytes:
        limit = self.max_bytes if cap_bytes is None else cap_bytes
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                if cap_bytes is None:
                    raise AdapterFetchError(f"Response exceeded {limit} bytes safety cap")
                chunks.append(chunk[: max(0, limit - (total - len(chunk)))])
                break
            chunks.append(chunk)
        return b"".join(chunks)

    def _decompress(self, raw: bytes, encoding: str) -> bytes:
        enc = (encoding or "").lower()
        is_gzip = "gzip" in enc or raw[:2] == b"\x1f\x8b"
        if is_gzip:
            decomp = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif "deflate" in enc:
            decomp = zlib.decompressobj(zlib.MAX_WBITS)
        else:
            return raw
        try:
            out = decomp.decompress(raw, self.max_bytes + 1)
            out += decomp.flush(self.max_bytes + 1) if len(out) <= self.max_bytes else b""
        except zlib.error:
            if "deflate" in enc and not is_gzip:
                decomp = zlib.decompressobj(-zlib.MAX_WBITS)
                out = decomp.decompress(raw, self.max_bytes + 1)
            else:
                raise
        if len(out) > self.max_bytes or decomp.unconsumed_tail:
            raise AdapterFetchError(
                f"Decompressed response exceeded {self.max_bytes} bytes safety cap"
            )
        return out

    def get_bytes(
        self,
        url: str,
        *,
        accept: str = "application/json, text/csv, text/plain, */*",
        min_interval_sec: float | None = None,
    ) -> bytes:
        safe_url = self.scrub(url)
        host = urlparse(url).hostname or "unknown"
        interval = self.min_interval_sec if min_interval_sec is None else min_interval_sec
        headers = {
            "User-Agent": self.user_agent,
            "Accept": accept,
            "Accept-Encoding": "gzip",
        }
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            self._throttle(host, interval)
            req = urllib.request.Request(url, headers=headers)
            retry_after_sec: float | None = None
            try:
                with _urlopen_with_proxy_fallback(req, timeout=self.timeout_sec) as resp:
                    raw = self._read_bounded(resp)
                    encoding = resp.headers.get("Content-Encoding") or ""
                    return self._decompress(raw, encoding)
            except urllib.error.HTTPError as exc:
                try:
                    raw_err = self._read_bounded(exc, cap_bytes=65536)
                    err_enc = exc.headers.get("Content-Encoding") if exc.headers else ""
                    try:
                        raw_err = self._decompress(raw_err, err_enc or "")
                    except (OSError, zlib.error, AdapterFetchError):
                        pass
                    preview = self.scrub(raw_err.decode("utf-8", errors="replace")[:200])
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    if ra:
                        try:
                            retry_after_sec = min(max(float(ra), 0.5), 20.0)
                        except ValueError:
                            retry_after_sec = None
                finally:
                    exc.close()
                last_error = AdapterFetchError(f"HTTP {exc.code} [{safe_url}]: {preview}")
                if exc.code not in _RETRYABLE_STATUS or attempt >= self.max_retries:
                    raise last_error from None
            except AdapterFetchError:
                raise
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                TimeoutError,
                OSError,
                EOFError,
                zlib.error,
            ) as exc:
                detail = self.scrub(f"{type(exc).__name__}: {exc}")
                last_error = AdapterFetchError(f"Request error [{safe_url}]: {detail}")
                if attempt >= self.max_retries:
                    raise last_error from None

            sleep_sec = (
                retry_after_sec
                if retry_after_sec is not None
                else self.backoff_base_sec * (2**attempt)
            )
            time.sleep(sleep_sec)

        assert last_error is not None
        raise last_error
