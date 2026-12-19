"""共享 LLM / Decisions 端点故障转移、进程内冷却表与隐私作用域二次校验。"""

from __future__ import annotations

import gzip
import threading
import time
import zlib
from collections.abc import Sequence

from modules.core_store import PRIVACY_SCOPES, AppConfig, ConfigError, LlmEndpoint

_ORIG_RESOLVE_LLM_TIER = AppConfig.resolve_llm_tier

_QUOTA_EXHAUSTED_MARKERS: tuple[str, ...] = (
    "resource_exhausted",
    "quota",
    "daily",
    "rpd",
    "rate limit",
    "too many requests",
)


def is_google_provider(provider: str) -> bool:
    """判断提供商是否属于 Google Gemini 系列（付费 google 或免费 google_free）。"""
    return str(provider or "").strip().lower() in ("google", "google_free")


def assert_endpoint_privacy(endpoint: LlmEndpoint, privacy_scope: str) -> None:
    """在发起任何网络请求前做二次隐私隔离硬断言，杜绝私有数据流入免费端点。"""
    scope_l = str(privacy_scope or "public").strip().lower()
    if scope_l not in PRIVACY_SCOPES:
        raise ConfigError(
            f"非法 privacy_scope: {privacy_scope!r}（仅允许 {' / '.join(PRIVACY_SCOPES)}）"
        )
    if scope_l == "private" and (
        not endpoint.allows_private_data
        or endpoint.is_free_tier
        or str(endpoint.provider or "").strip().lower() == "google_free"
    ):
        raise ConfigError(
            f"隐私拦截：拒绝在 private 作用域向免费端点 {endpoint.provider}:{endpoint.model} 发送私有数据"
        )


def classify_failover_error(
    endpoint: LlmEndpoint, error_message: str
) -> tuple[bool, float]:
    """
    判定一次端点调用失败是否允许切至降级链下一节点，并返回建议冷却秒数。

    - 400 / 401 / 403 / 404 属于请求参数或密钥配置错误，严禁静默吞掉切链；
    - 429 / 500 / 502 / 503 / 504 及网络超时允许切链，其中免费层 429 给予更长冷却窗。
    """
    msg_low = str(error_message or "").lower()
    for hard_code in ("http 400", "http 401", "http 403", "http 404"):
        if hard_code in msg_low:
            return False, 0.0

    if "http 429" in msg_low or "resource_exhausted" in msg_low:
        if endpoint.is_free_tier and any(m in msg_low for m in _QUOTA_EXHAUSTED_MARKERS):
            return True, 300.0
        return True, 120.0 if endpoint.is_free_tier else 60.0

    if any(
        code in msg_low
        for code in ("http 500", "http 502", "http 503", "http 504", "unavailable", "overloaded")
    ):
        return True, 30.0

    if any(tok in msg_low for tok in ("网络异常", "timed out", "timeout", "connection")):
        return True, 30.0

    return False, 0.0


class EndpointCooldownRegistry:
    """线程安全的进程内 (provider, model) 冷却表，避免批量任务反复撞已耗尽的免费额度。"""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._until: dict[tuple[str, str], float] = {}

    @staticmethod
    def _key(endpoint: LlmEndpoint) -> tuple[str, str]:
        return (endpoint.provider, endpoint.model)

    def mark_cooldown(self, endpoint: LlmEndpoint, seconds: float) -> None:
        if seconds <= 0:
            return
        deadline = self._clock() + float(seconds)
        k = self._key(endpoint)
        with self._lock:
            prev = self._until.get(k, 0.0)
            if deadline > prev:
                self._until[k] = deadline

    def is_cooling_down(self, endpoint: LlmEndpoint) -> bool:
        now = self._clock()
        k = self._key(endpoint)
        with self._lock:
            deadline = self._until.get(k)
            if deadline is None:
                return False
            if now >= deadline:
                self._until.pop(k, None)
                return False
            return True

    def order_candidates(self, endpoints: Sequence[LlmEndpoint]) -> list[LlmEndpoint]:
        """将未冷却节点排在前列，已冷却节点按原序排在末尾作为最后保底。"""
        now = self._clock()
        ready: list[LlmEndpoint] = []
        cooling: list[LlmEndpoint] = []
        with self._lock:
            for ep in endpoints:
                k = self._key(ep)
                deadline = self._until.get(k)
                if deadline is not None and now >= deadline:
                    self._until.pop(k, None)
                    deadline = None
                if deadline is None:
                    ready.append(ep)
                else:
                    cooling.append(ep)
        return ready + cooling

    def reset(self) -> None:
        with self._lock:
            self._until.clear()


def build_chat_payload(
    endpoint: LlmEndpoint,
    system_prompt: str,
    user_prompt: str,
    *,
    json_mode: bool,
    max_tokens: int,
    temperature: float | None,
    use_stream: bool,
) -> dict[str, object]:
    """构建 OpenAI 兼容聊天请求体（统一处理 DeepSeek/Google 思考流透传保活）。"""
    payload: dict[str, object] = {
        "model": endpoint.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "max_tokens": max_tokens,
    }
    if temperature is not None and "reasoner" not in endpoint.model.lower():
        payload["temperature"] = temperature
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if use_stream:
        payload["stream"] = True
        payload["stream_options"] = {"include_usage": True}
        if is_google_provider(endpoint.provider):
            payload["google"] = {"thinking_config": {"include_thoughts": True}}
    return payload


def strip_unsupported_param_on_400(payload: dict[str, object], err_text: str) -> bool:
    """当兼容端点返回 HTTP 400 时，按优先级剥离单个不被支持的可选参数；返回是否已修改。"""
    if "HTTP 400" not in err_text:
        return False
    err_low = err_text.lower()
    if payload.get("stream_options") and "stream_options" in err_low:
        payload.pop("stream_options", None)
        return True
    if payload.get("response_format") and "response_format" in err_low:
        payload.pop("response_format", None)
        return True
    if "temperature" in payload and "temperature" in err_low:
        payload.pop("temperature", None)
        return True
    google_cfg = payload.get("google")
    if isinstance(google_cfg, dict):
        tc = google_cfg.get("thinking_config")
        if isinstance(tc, dict) and "thinking_level" in tc and "thinking_level" in err_low:
            tc.pop("thinking_level", None)
            return True
        if any(k in err_low for k in ("google", "thinking_config", "include_thoughts", "extra_body")):
            payload.pop("google", None)
            return True
    if "reasoning_effort" in payload and ("reasoning_effort" in err_low or "reasoning" in err_low):
        payload.pop("reasoning_effort", None)
        return True
    if payload.get("stream") and "stream" in err_low:
        payload.pop("stream", None)
        payload.pop("stream_options", None)
        payload.pop("google", None)
        return True
    return False


def decode_http_error_body(raw_bytes: bytes, content_encoding: str = "") -> str:
    """安全解码可能经过 gzip/deflate 压缩的 HTTP 错误响应体。"""
    data = raw_bytes
    enc = str(content_encoding or "").lower()
    if "gzip" in enc or data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except OSError:
            pass
    elif "deflate" in enc:
        try:
            data = zlib.decompress(data)
        except zlib.error:
            try:
                data = zlib.decompress(data, -zlib.MAX_WBITS)
            except zlib.error:
                pass
    return data.decode("utf-8", errors="replace")


def scrub_chain_secrets(message: str, endpoints: Sequence[LlmEndpoint]) -> str:
    """脱敏组合错误信息中可能出现的全部候选端点密钥。"""
    cleaned = message
    for ep in endpoints:
        if ep.api_key:
            cleaned = cleaned.replace(ep.api_key, "***")
    return cleaned


def resolve_candidate_chain(
    config: AppConfig, tier: str, *, privacy_scope: str = "public"
) -> list[LlmEndpoint]:
    """解析有序候选链，同时向后兼容直接 mock/patch `resolve_llm_tier` 的单测。"""
    current_cls_fn = getattr(type(config), "resolve_llm_tier", None)
    if current_cls_fn is not _ORIG_RESOLVE_LLM_TIER:
        ep = config.resolve_llm_tier(tier)
        assert_endpoint_privacy(ep, privacy_scope)
        return [ep]
    return config.resolve_llm_tier_chain(tier, privacy_scope=privacy_scope)


GLOBAL_ENDPOINT_COOLDOWN = EndpointCooldownRegistry()
