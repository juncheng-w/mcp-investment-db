"""零依赖 OpenAI 兼容分层 LLM 客户端（支持 DeepSeek 与 Google Gemini 双提供商）。"""

from __future__ import annotations

import gzip
import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from modules.core_store import AppConfig, LlmEndpoint, get_logger
from modules.core_store.logging_utils import utc_now_iso

from .failover import (
    GLOBAL_ENDPOINT_COOLDOWN,
    EndpointCooldownRegistry,
    assert_endpoint_privacy,
    build_chat_payload,
    classify_failover_error,
    decode_http_error_body,
    is_google_provider,
    resolve_candidate_chain,
    scrub_chain_secrets,
    strip_unsupported_param_on_400,
)

_RETRYABLE_STATUS = frozenset({429, 500, 502, 503, 504})
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
_CST_TZ = timezone(timedelta(hours=8))
_USAGE_LOCAL = threading.local()


class LlmClientError(RuntimeError):
    """LLM API 调用或返回解析失败时抛出的显式异常（绝不泄露明文密钥）。"""


@dataclass(frozen=True)
class LlmResponse:
    tier: str
    provider: str
    model: str
    content: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    created_at: str | None = None

    @property
    def model_tag(self) -> str:
        return f"{self.provider}:{self.model}"


@contextmanager
def observe_llm_responses(callback: Callable[[LlmResponse], None]) -> Iterator[None]:
    """在当前线程作用域内监听每一次 LLM 调用响应（用于实时统计进度与中途失败记账）。"""
    observers = getattr(_USAGE_LOCAL, "observers", None)
    if observers is None:
        observers = []
        _USAGE_LOCAL.observers = observers
    observers.append(callback)
    try:
        yield
    finally:
        observers.pop()


@contextmanager
def observe_llm_stream_progress(callback: Callable[[dict[str, Any]], None]) -> Iterator[None]:
    """在当前线程作用域内监听 SSE 流式生成进度（已接收字符数/思考字符数/已耗时）。"""
    observers = getattr(_USAGE_LOCAL, "stream_observers", None)
    if observers is None:
        observers = []
        _USAGE_LOCAL.stream_observers = observers
    observers.append(callback)
    try:
        yield
    finally:
        observers.pop()


def _is_timeout_error(exc: BaseException) -> bool:
    if isinstance(exc, TimeoutError):
        return True
    reason = getattr(exc, "reason", None)
    if isinstance(reason, TimeoutError):
        return True
    return "timed out" in str(exc).lower() or "timeout" in type(exc).__name__.lower()


def is_deepseek_offpeak_cst(utc_iso: str | None) -> bool:
    """判断 UTC ISO 时间戳是否处于北京时间 DeepSeek 空闲半价时段。

    DeepSeek 官方高峰时段为工作日（周一至周五）北京时间 09:00-12:00 与 14:00-18:00；
    其余时段及周末全天为空闲半价时段。缺少时间戳时保守按高峰时段处理。
    """
    if not utc_iso:
        return False
    try:
        raw = utc_iso.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cst = dt.astimezone(_CST_TZ)
    except ValueError:
        return False
    if cst.weekday() >= 5:
        return True
    hour = cst.hour
    if 9 <= hour < 12 or 14 <= hour < 18:
        return False
    return True


def _extract_cached_tokens(usage: dict[str, Any]) -> int | None:
    if usage.get("prompt_cache_hit_tokens") is not None:
        try:
            return int(usage["prompt_cache_hit_tokens"])
        except (TypeError, ValueError):
            return None
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict) and details.get("cached_tokens") is not None:
        try:
            return int(details["cached_tokens"])
        except (TypeError, ValueError):
            return None
    return None


def _configured_proxy_for_url(url: str) -> tuple[str, int] | None:
    parsed = urlparse(url)
    scheme = (parsed.scheme or "https").lower()
    host = parsed.hostname or ""
    if not host or urllib.request.proxy_bypass(host):
        return None
    proxy_url = (
        os.environ.get(f"{scheme.upper()}_PROXY")
        or os.environ.get(f"{scheme}_proxy")
        or os.environ.get("ALL_PROXY")
        or os.environ.get("all_proxy")
    )
    if not proxy_url:
        return None
    p = urlparse(proxy_url if "://" in proxy_url else f"http://{proxy_url}")
    if not p.hostname:
        return None
    return p.hostname, int(p.port or (443 if p.scheme == "https" else 80))


def _is_proxy_unreachable_error(exc: BaseException, proxy_hp: tuple[str, int] | None) -> bool:
    if proxy_hp is None:
        return False
    reason = getattr(exc, "reason", None)
    is_refused = (
        isinstance(reason, ConnectionRefusedError)
        or "Connection refused" in str(exc)
        or "Errno 111" in str(exc)
    )
    if not is_refused:
        return False
    p_host, p_port = proxy_hp
    # 仅对本机回环代理端口不可达做直连降级，避免误判远端目标错误
    if p_host not in ("127.0.0.1", "localhost", "::1"):
        return False
    try:
        with socket.create_connection((p_host, p_port), timeout=0.25):
            return False
    except OSError:
        return True


def urlopen_with_proxy_fallback(
    req: urllib.request.Request,
    *,
    timeout: float,
    logger_name: str = "qualitative_curator",
) -> Any:
    """优先按环境变量代理请求；若本机代理端口离线拒连，则自动降级为直连重试一次。"""
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError:
        raise
    except urllib.error.URLError as exc:
        proxy_hp = _configured_proxy_for_url(req.full_url)
        if not _is_proxy_unreachable_error(exc, proxy_hp):
            raise
        assert proxy_hp is not None
        get_logger(logger_name).warning(
            "本地代理 %s:%s 不可达（可能电脑 VPN 已离线），自动降级为直连: %s",
            proxy_hp[0],
            proxy_hp[1],
            urlparse(req.full_url).hostname or req.full_url,
        )
        # 必须重建全新 Request：首次 urlopen 失败前 urllib.ProxyHandler 已原地改写 req.host 为代理地址
        direct_req = urllib.request.Request(
            req.full_url,
            data=req.data,
            headers=dict(req.header_items()),
            method=req.get_method(),
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        return opener.open(direct_req, timeout=timeout)


def _normalize_base_url(endpoint: LlmEndpoint) -> str:
    url = endpoint.base_url.rstrip("/")
    # 容错：若配置 Google 根域名而遗漏 /v1beta/openai，自动补齐
    if is_google_provider(endpoint.provider) and url == "https://generativelanguage.googleapis.com":
        return f"{url}/v1beta/openai"
    return url


_FENCE_BLOCK_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """从模型回复中安全提取顶层 JSON 对象（自动剥离 ```json 代码围栏及前后说明文字）。"""
    text = raw_text.strip()
    m_fence = _FENCE_BLOCK_RE.search(text)
    if m_fence:
        text = m_fence.group(1).strip()
    elif text.startswith("```"):
        text = _FENCE_RE.sub("", text).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder()
        parsed = None
        pos = 0
        while True:
            idx = text.find("{", pos)
            if idx == -1:
                break
            try:
                obj, _ = decoder.raw_decode(text, idx)
                if isinstance(obj, dict):
                    parsed = obj
                    break
            except json.JSONDecodeError:
                pass
            pos = idx + 1
        if parsed is None:
            raise LlmClientError(f"模型未返回合法 JSON 对象，前 200 字符: {raw_text[:200]!r}")

    if not isinstance(parsed, dict):
        raise LlmClientError(f"期望 JSON 顶层为对象 (dict)，实际为 {type(parsed).__name__}")
    return parsed


def summarize_llm_responses(responses: list[LlmResponse]) -> dict[str, Any]:
    """按任务层与模型（含缓存命中及峰谷时段拆分）聚合本次运行的模型调用次数与 Token 消耗。"""
    by_tier: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    for r in responses:
        p_tok = int(r.prompt_tokens or 0)
        ca_tok = min(max(int(r.cached_tokens or 0), 0), p_tok)
        c_tok = int(r.completion_tokens or 0)
        total_prompt += p_tok
        total_cached += ca_tok
        total_completion += c_tok

        slot = by_tier.setdefault(
            r.tier,
            {
                "calls": 0,
                "models": [],
                "prompt_tokens": 0,
                "cached_tokens": 0,
                "completion_tokens": 0,
            },
        )
        slot["calls"] += 1
        if r.model_tag not in slot["models"]:
            slot["models"].append(r.model_tag)
        slot["prompt_tokens"] += p_tok
        slot["cached_tokens"] += ca_tok
        slot["completion_tokens"] += c_tok

        m_slot = by_model.setdefault(
            r.model_tag,
            {
                "calls": 0,
                "prompt_tokens": 0,
                "cached_tokens": 0,
                "completion_tokens": 0,
                "peak_calls": 0,
                "peak_prompt_tokens": 0,
                "peak_cached_tokens": 0,
                "peak_completion_tokens": 0,
                "offpeak_calls": 0,
                "offpeak_prompt_tokens": 0,
                "offpeak_cached_tokens": 0,
                "offpeak_completion_tokens": 0,
            },
        )
        m_slot["calls"] += 1
        m_slot["prompt_tokens"] += p_tok
        m_slot["cached_tokens"] += ca_tok
        m_slot["completion_tokens"] += c_tok
        prefix = "offpeak_" if is_deepseek_offpeak_cst(r.created_at) else "peak_"
        m_slot[f"{prefix}calls"] += 1
        m_slot[f"{prefix}prompt_tokens"] += p_tok
        m_slot[f"{prefix}cached_tokens"] += ca_tok
        m_slot[f"{prefix}completion_tokens"] += c_tok

    return {
        "total_calls": len(responses),
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "total_completion_tokens": total_completion,
        "by_tier": by_tier,
        "by_model": by_model,
    }


class LlmClient:
    """按 AppConfig 任务级路由调用 LLM 的同步客户端（默认 SSE 流式保活、区分超时重试、脱敏报错与用量记录）。"""

    def __init__(
        self,
        config: AppConfig,
        *,
        timeout_sec: float = 120.0,
        total_timeout_sec: float = 600.0,
        max_retries: int = 3,
        max_timeout_retries: int = 1,
        backoff_base_sec: float = 2.0,
        stream_by_default: bool = True,
        default_privacy_scope: str = "public",
        cooldown_registry: EndpointCooldownRegistry | None = None,
    ) -> None:
        self.config = config
        self.timeout_sec = timeout_sec
        self.total_timeout_sec = total_timeout_sec
        self.max_retries = max_retries
        self.max_timeout_retries = max_timeout_retries
        self.backoff_base_sec = backoff_base_sec
        self.stream_by_default = stream_by_default
        self.default_privacy_scope = default_privacy_scope.strip().lower()
        self.cooldown_registry = cooldown_registry or GLOBAL_ENDPOINT_COOLDOWN
        self.call_history: list[LlmResponse] = []

    def with_privacy_scope(self, privacy_scope: str) -> LlmClient:
        """派生共享用量账本与冷却表、但锁定指定隐私作用域的轻量视图客户端。"""
        clone = LlmClient(
            self.config,
            timeout_sec=self.timeout_sec,
            total_timeout_sec=self.total_timeout_sec,
            max_retries=self.max_retries,
            max_timeout_retries=self.max_timeout_retries,
            backoff_base_sec=self.backoff_base_sec,
            stream_by_default=self.stream_by_default,
            default_privacy_scope=privacy_scope,
            cooldown_registry=self.cooldown_registry,
        )
        clone.call_history = self.call_history
        return clone

    def reset_usage(self) -> None:
        self.call_history.clear()

    def usage_summary(self) -> dict[str, Any]:
        return summarize_llm_responses(self.call_history)

    @staticmethod
    def _emit_stream_progress(
        endpoint: LlmEndpoint,
        *,
        content_chars: int,
        reasoning_chars: int,
        elapsed_sec: float,
    ) -> None:
        observers = getattr(_USAGE_LOCAL, "stream_observers", None)
        if not observers:
            return
        event = {
            "tier": endpoint.tier,
            "model": f"{endpoint.provider}:{endpoint.model}",
            "content_chars": content_chars,
            "reasoning_chars": reasoning_chars,
            "elapsed_sec": round(elapsed_sec, 1),
        }
        for obs in list(observers):
            try:
                obs(event)
            except Exception as obs_exc:
                get_logger("qualitative_curator").warning(
                    "LLM 流式进度监听回调异常（已忽略，不影响主流程）: %s",
                    obs_exc,
                )

    def _read_sse_response(
        self,
        resp: Any,
        endpoint: LlmEndpoint,
        started_monotonic: float,
    ) -> dict[str, Any]:
        """解析 OpenAI 兼容 SSE 流（text/event-stream），聚合为与非流式一致的响应结构。"""
        content_parts: list[str] = []
        content_chars = 0
        reasoning_chars = 0
        finish_reason: str | None = None
        saw_done = False
        final_usage: dict[str, Any] = {}
        last_emit_ts = started_monotonic
        last_emit_chars = 0
        first_chunk_emitted = False

        while True:
            try:
                raw_line = resp.readline()
            except TimeoutError as exc:
                raise TimeoutError(
                    f"{exc} (SSE 流式读取超时，已接收正文 {content_chars} 字 / 思考 {reasoning_chars} 字)"
                ) from exc
            if not raw_line:
                break
            now_mono = time.monotonic()
            if now_mono - started_monotonic > self.total_timeout_sec:
                raise TimeoutError(
                    f"流式响应总耗时超过 {self.total_timeout_sec:.0f}s 上限（已接收 {content_chars} 字）"
                )
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or line.startswith(":"):
                continue
            if not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if not data_str:
                continue
            if data_str == "[DONE]":
                saw_done = True
                break
            try:
                chunk = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if not isinstance(chunk, dict):
                continue
            if chunk.get("error"):
                err_txt = str(chunk["error"]).replace(endpoint.api_key, "***")
                raise LlmClientError(
                    f"LLM 流式返回错误 [{endpoint.provider}:{endpoint.model}]: {err_txt[:300]}"
                )

            chunk_usage = chunk.get("usage")
            if isinstance(chunk_usage, dict) and (
                chunk_usage.get("prompt_tokens") is not None
                or chunk_usage.get("completion_tokens") is not None
            ):
                final_usage = chunk_usage

            choices = chunk.get("choices") or []
            if choices and isinstance(choices[0], dict):
                c0 = choices[0]
                if c0.get("finish_reason"):
                    finish_reason = str(c0["finish_reason"])
                delta = c0.get("delta") or {}
                if isinstance(delta, dict):
                    piece = delta.get("content")
                    if isinstance(piece, str) and piece:
                        content_parts.append(piece)
                        content_chars += len(piece)
                    r_piece = (
                        delta.get("reasoning_content")
                        or delta.get("reasoning")
                        or delta.get("thought")
                    )
                    if isinstance(r_piece, str) and r_piece:
                        reasoning_chars += len(r_piece)

            total_chars = content_chars + reasoning_chars
            if total_chars > 0 and (
                not first_chunk_emitted
                or (now_mono - last_emit_ts >= 12.0)
                or (total_chars - last_emit_chars >= 2000)
            ):
                first_chunk_emitted = True
                last_emit_ts = now_mono
                last_emit_chars = total_chars
                self._emit_stream_progress(
                    endpoint,
                    content_chars=content_chars,
                    reasoning_chars=reasoning_chars,
                    elapsed_sec=now_mono - started_monotonic,
                )

        if not saw_done and finish_reason is None:
            raise http.client.IncompleteRead(
                "".join(content_parts).encode("utf-8", errors="replace")
            )

        return {
            "choices": [
                {
                    "message": {"role": "assistant", "content": "".join(content_parts)},
                    "finish_reason": finish_reason,
                    "_reasoning_chars": reasoning_chars,
                }
            ],
            "usage": final_usage,
        }

    @staticmethod
    def _apply_timeout_retry_downgrade(
        endpoint: LlmEndpoint,
        payload: dict[str, Any],
    ) -> bool:
        """Google 端点首次读超时重试时，将思考强度降为 medium 以缩短首包等待（避免与 reasoning_effort 并存）。"""
        if not is_google_provider(endpoint.provider):
            return False
        google_cfg = payload.get("google")
        if isinstance(google_cfg, dict):
            tc = google_cfg.setdefault("thinking_config", {})
            if isinstance(tc, dict) and "thinking_level" not in tc and "thinking_budget" not in tc:
                tc["thinking_level"] = "medium"
                return True
            return False
        if "reasoning_effort" not in payload:
            payload["reasoning_effort"] = "medium"
            return True
        return False

    def _post_chat(
        self,
        endpoint: LlmEndpoint,
        payload: dict[str, Any],
        *,
        has_fallback: bool = False,
    ) -> dict[str, Any]:
        url = f"{_normalize_base_url(endpoint)}/chat/completions"
        is_stream = bool(payload.get("stream"))
        headers = {
            "Authorization": f"Bearer {endpoint.api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json" if is_stream else "application/json",
            # 流式模式关闭 gzip 压缩，防止中间缓冲区攒包导致无法实时收块
            "Accept-Encoding": "identity" if is_stream else "gzip, deflate",
            "User-Agent": "USValueResearchDB/1.0",
        }
        last_err: Exception | None = None
        timeout_failures = 0

        logger = get_logger("qualitative_curator")
        for attempt in range(self.max_retries + 1):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            retry_after_sec: float | None = None
            downgrade_note = ""
            started_mono = time.monotonic()
            try:
                with urlopen_with_proxy_fallback(
                    req, timeout=self.timeout_sec, logger_name="qualitative_curator"
                ) as resp:
                    ctype = (resp.headers.get("Content-Type") or "").lower()
                    if is_stream and "text/event-stream" in ctype:
                        return self._read_sse_response(resp, endpoint, started_mono)
                    raw = resp.read()
                    encoding = (resp.headers.get("Content-Encoding") or "").lower()
                    if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    elif "deflate" in encoding:
                        try:
                            raw = zlib.decompress(raw)
                        except zlib.error:
                            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                    return json.loads(raw.decode("utf-8"))
            except urllib.error.HTTPError as exc:
                try:
                    enc = exc.headers.get("Content-Encoding", "") if exc.headers else ""
                    err_body = decode_http_error_body(exc.read(), enc)[:300]
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    if ra:
                        try:
                            retry_after_sec = min(max(float(ra), 0.5), 15.0)
                        except ValueError:
                            retry_after_sec = None
                finally:
                    exc.close()
                err_body = err_body.replace(endpoint.api_key, "***")
                last_err = LlmClientError(
                    f"LLM 请求失败 [{endpoint.provider}:{endpoint.model}] HTTP {exc.code}: {err_body}"
                )
                if (
                    exc.code not in _RETRYABLE_STATUS
                    or (has_fallback and exc.code == 429)
                    or attempt >= self.max_retries
                ):
                    raise last_err from exc
            except (
                urllib.error.URLError,
                TimeoutError,
                OSError,
                http.client.HTTPException,
                json.JSONDecodeError,
                EOFError,
                zlib.error,
            ) as exc:
                safe_msg = str(exc).replace(endpoint.api_key, "***")
                last_err = LlmClientError(
                    f"LLM 网络异常 [{endpoint.provider}:{endpoint.model}]: {type(exc).__name__}: {safe_msg}"
                )
                if _is_timeout_error(exc):
                    timeout_failures += 1
                    # 读超时不再盲目重试 3 次浪费 10 分钟，严格限制在 max_timeout_retries 次以内
                    if timeout_failures > self.max_timeout_retries or attempt >= self.max_retries:
                        raise last_err from exc
                    if self._apply_timeout_retry_downgrade(endpoint, payload):
                        downgrade_note = "（已自动降档推理强度至 medium）"
                elif attempt >= self.max_retries:
                    raise last_err from exc

            sleep_sec = (
                retry_after_sec
                if retry_after_sec is not None
                else self.backoff_base_sec * (2**attempt)
            )
            logger.warning(
                "LLM 请求失败，%.1fs 后进行第 %d/%d 次重试%s: %s",
                sleep_sec,
                attempt + 1,
                self.max_retries,
                downgrade_note,
                last_err,
            )
            time.sleep(sleep_sec)

        assert last_err is not None
        raise last_err

    def chat(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        json_mode: bool = False,
        max_tokens: int = 16384,
        temperature: float | None = 0.1,
        stream: bool | None = None,
        privacy_scope: str | None = None,
    ) -> LlmResponse:
        scope = (privacy_scope or self.default_privacy_scope).strip().lower()
        chain = self.cooldown_registry.order_candidates(
            resolve_candidate_chain(self.config, tier, privacy_scope=scope)
        )
        use_stream = self.stream_by_default if stream is None else bool(stream)
        logger = get_logger("qualitative_curator")
        failover_errors: list[str] = []
        endpoint = chain[0]
        data: dict[str, Any] | None = None

        for idx, cand in enumerate(chain):
            assert_endpoint_privacy(cand, scope)
            has_next = idx < len(chain) - 1
            has_live_fallback = any(
                not self.cooldown_registry.is_cooling_down(ep) for ep in chain[idx + 1 :]
            )
            payload = build_chat_payload(
                cand,
                system_prompt,
                user_prompt,
                json_mode=json_mode,
                max_tokens=max_tokens,
                temperature=temperature,
                use_stream=use_stream,
            )

            def _invoke_with_compat_fallbacks() -> dict[str, Any]:
                while True:
                    try:
                        return self._post_chat(cand, payload, has_fallback=has_live_fallback)
                    except LlmClientError as exc:
                        if strip_unsupported_param_on_400(payload, str(exc)):
                            continue
                        raise

            try:
                data = _invoke_with_compat_fallbacks()
                endpoint = cand
                break
            except LlmClientError as exc:
                should_failover, cooldown_sec = classify_failover_error(cand, str(exc))
                if not should_failover or not has_next:
                    if failover_errors:
                        failover_errors.append(str(exc))
                        combined = scrub_chain_secrets(" | ".join(failover_errors), chain)
                        raise LlmClientError(
                            f"LLM 降级链全部节点失败 (tier={tier}): {combined}"
                        ) from exc
                    raise
                self.cooldown_registry.mark_cooldown(cand, cooldown_sec)
                failover_errors.append(str(exc))
                next_ep = chain[idx + 1]
                logger.warning(
                    "LLM 节点 [%s:%s] 触发限流/故障（冷却 %.0fs），自动切至下一顺位 [%s:%s]: %s",
                    cand.provider,
                    cand.model,
                    cooldown_sec,
                    next_ep.provider,
                    next_ep.model,
                    exc,
                )

        assert data is not None

        choices = data.get("choices") or []
        if not choices:
            raise LlmClientError(
                f"LLM 未返回 choices [{endpoint.provider}:{endpoint.model}]"
            )
        msg = choices[0].get("message") or {}
        finish_reason = choices[0].get("finish_reason")
        content = (msg.get("content") or "").strip()
        reasoning_chars = int(
            choices[0].get("_reasoning_chars")
            or len(str(msg.get("reasoning_content") or msg.get("reasoning") or ""))
        )
        reasoning_hint = f"，思考 {reasoning_chars} 字符" if reasoning_chars > 0 else ""

        usage = data.get("usage") or {}
        llm_resp = LlmResponse(
            tier=endpoint.tier,
            provider=endpoint.provider,
            model=endpoint.model,
            content=content,
            prompt_tokens=usage.get("prompt_tokens"),
            completion_tokens=usage.get("completion_tokens"),
            cached_tokens=_extract_cached_tokens(usage),
            created_at=utc_now_iso(),
        )
        # 即使响应为空或被 max_tokens 截断，只要接口实际计费返回了 usage，也必须记入账本
        if (
            usage.get("prompt_tokens") is not None
            or usage.get("completion_tokens") is not None
            or (content and finish_reason != "length")
        ):
            self.call_history.append(llm_resp)
            for obs in list(getattr(_USAGE_LOCAL, "observers", ())):
                try:
                    obs(llm_resp)
                except Exception as obs_exc:
                    get_logger("qualitative_curator").warning(
                        "LLM 用量监听回调异常（已忽略，不影响主流程）: %s",
                        obs_exc,
                    )

        if not content:
            raise LlmClientError(
                f"LLM 返回空正文 [{endpoint.provider}:{endpoint.model}] (finish_reason={finish_reason}{reasoning_hint})"
            )
        if finish_reason == "length":
            raise LlmClientError(
                f"LLM 输出被 max_tokens={max_tokens} 截断 [{endpoint.provider}:{endpoint.model}]，"
                f"已输出 {len(content)} 字符{reasoning_hint}（请调大 max_tokens 或精简输出长度）"
            )

        return llm_resp

    def chat_json(
        self,
        tier: str,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int = 32768,
        privacy_scope: str | None = None,
    ) -> tuple[dict[str, Any], LlmResponse]:
        resp = self.chat(
            tier,
            system_prompt,
            user_prompt,
            json_mode=True,
            max_tokens=max_tokens,
            privacy_scope=privacy_scope,
        )
        return extract_json_object(resp.content), resp
