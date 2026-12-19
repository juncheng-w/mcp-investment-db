"""零依赖 Google Decisions API（POST /v1beta/decisions）原生客户端。

专为结构化判别任务设计（零输出 Token、单次共享上下文并发评估多达 1,000 题、返回校准概率与置信度）：
- 支持 `noul`（是非）、`choice`（多选）、`score`（有序评分）三类题型；
- 复用 `AppConfig.resolve_llm_tier_chain` 隐私边界与 `EndpointCooldownRegistry` 429 切链冷却；
- 统一向 `observe_llm_responses` 与 `summarize_llm_responses` 汇报 Token 用量（output=0），直接纳入账本。
"""

from __future__ import annotations

import gzip
import http.client
import json
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from modules.core_store import AppConfig, LlmEndpoint, get_logger
from modules.core_store.logging_utils import utc_now_iso

from .failover import (
    GLOBAL_ENDPOINT_COOLDOWN,
    EndpointCooldownRegistry,
    assert_endpoint_privacy,
    classify_failover_error,
    decode_http_error_body,
    scrub_chain_secrets,
)
from .llm_client import (
    _RETRYABLE_STATUS,
    _USAGE_LOCAL,
    LlmClientError,
    LlmResponse,
    summarize_llm_responses,
    urlopen_with_proxy_fallback,
)

ALLOWED_DECISION_QTYPES: frozenset[str] = frozenset({"noul", "choice", "score"})


class DecisionsClientError(LlmClientError):
    """Google Decisions API 调用或响应解析失败时抛出的显式异常（密钥已脱敏）。"""


@dataclass(frozen=True)
class DecisionQuestion:
    """单个结构化判别题定义。"""

    question_id: str
    qtype: str
    instructions: str
    criteria: dict[str, str] | None = None
    levels: int | list[str] | None = None

    def to_api_dict(self) -> dict[str, Any]:
        qt = self.qtype.strip().lower()
        if qt not in ALLOWED_DECISION_QTYPES:
            raise ValueError(f"不支持的 Decisions 题型: {self.qtype!r}")
        item: dict[str, Any] = {
            "type": qt,
            "instructions": self.instructions,
        }
        if qt == "choice":
            if not self.criteria or len(self.criteria) < 2:
                raise ValueError(f"choice 题 {self.question_id!r} 至少需要 2 个 criteria 选项")
            item["criteria"] = dict(self.criteria)
        elif qt == "score" and self.levels is not None:
            item["levels"] = self.levels
        return item


@dataclass(frozen=True)
class DecisionAnswer:
    """单个判别题的校准概率结果。"""

    question_id: str
    qtype: str
    noul: float | None = None
    choice: str | None = None
    score: float | None = None
    probabilities: dict[str, float] = field(default_factory=dict)
    confidence: float = 0.0


@dataclass(frozen=True)
class DecisionResponse:
    """一次 Decisions API 批量判别响应（始终 0 输出 Token）。"""

    tier: str
    provider: str
    model: str
    answers: dict[str, DecisionAnswer]
    input_tokens: int | None = None
    cached_tokens: int | None = None
    output_tokens: int = 0
    created_at: str = field(default_factory=utc_now_iso)

    @property
    def model_tag(self) -> str:
        return f"{self.provider}:{self.model}"

    def to_llm_response(self) -> LlmResponse:
        """转换为标准 LlmResponse 以便与既有 llm_usage / 费用账本无缝聚合。"""
        return LlmResponse(
            tier=self.tier,
            provider=self.provider,
            model=self.model,
            content="",
            prompt_tokens=self.input_tokens,
            completion_tokens=0,
            cached_tokens=self.cached_tokens or 0,
            created_at=self.created_at,
        )


def _normalize_decisions_url(endpoint: LlmEndpoint) -> str:
    url = endpoint.base_url.rstrip("/")
    if url.endswith("/v1beta/openai"):
        url = url[: -len("/openai")]
    if url.endswith("/decisions"):
        return url
    return f"{url}/decisions"


def _parse_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _parse_int_opt(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _parse_decision_answers(raw_answers: Any) -> dict[str, DecisionAnswer]:
    if not isinstance(raw_answers, dict):
        raise DecisionsClientError("Decisions API 响应缺少合法的 answers 对象")
    parsed: dict[str, DecisionAnswer] = {}
    for qid, item in raw_answers.items():
        if not isinstance(item, dict):
            continue
        qtype = str(item.get("type") or "").strip().lower()
        raw_probs = item.get("probabilities")
        probs: dict[str, float] = {}
        if isinstance(raw_probs, dict):
            for k, v in raw_probs.items():
                probs[str(k)] = _parse_float(v, 0.0)
        noul_val = _parse_float(item["noul"]) if item.get("noul") is not None else None
        score_val = _parse_float(item["score"]) if item.get("score") is not None else None
        choice_val = str(item["choice"]) if item.get("choice") is not None else None
        conf_val = _parse_float(item.get("confidence"), 0.0)
        if not qtype:
            if choice_val is not None:
                qtype = "choice"
            elif noul_val is not None:
                qtype = "noul"
            elif score_val is not None:
                qtype = "score"
        parsed[str(qid)] = DecisionAnswer(
            question_id=str(qid),
            qtype=qtype,
            noul=noul_val,
            choice=choice_val,
            score=score_val,
            probabilities=probs,
            confidence=conf_val,
        )
    return parsed


def _extract_usage_tokens(data: dict[str, Any]) -> tuple[int | None, int | None]:
    """兼容提取 Decisions API 的 usage / usageMetadata 字段（同时兼容 snake_case 与 camelCase）。"""
    meta = data.get("usage") or data.get("usageMetadata") or data.get("usage_metadata") or {}
    if not isinstance(meta, dict):
        return None, None
    in_tok: int | None = None
    for key in (
        "total_input_tokens",
        "totalInputTokens",
        "initial_input_tokens",
        "initialInputTokens",
        "inputTokenCount",
        "input_token_count",
        "promptTokenCount",
        "prompt_token_count",
    ):
        if meta.get(key) is not None:
            in_tok = _parse_int_opt(meta.get(key))
            break
    ca_tok: int | None = None
    for key in (
        "total_cached_tokens",
        "totalCachedTokens",
        "cachedContentTokenCount",
        "cached_tokens",
    ):
        if meta.get(key) is not None:
            ca_tok = _parse_int_opt(meta.get(key))
            break
    return in_tok, ca_tok


class DecisionsClient:
    """调用 Google Decisions API（/v1beta/decisions）的零依赖同步客户端。"""

    def __init__(
        self,
        config: AppConfig,
        *,
        timeout_sec: float = 45.0,
        max_retries: int = 2,
        backoff_base_sec: float = 1.5,
        default_privacy_scope: str = "public",
        cooldown_registry: EndpointCooldownRegistry | None = None,
    ) -> None:
        self.config = config
        self.timeout_sec = timeout_sec
        self.max_retries = max_retries
        self.backoff_base_sec = backoff_base_sec
        self.default_privacy_scope = default_privacy_scope.strip().lower()
        self.cooldown_registry = cooldown_registry or GLOBAL_ENDPOINT_COOLDOWN
        self.call_history: list[LlmResponse] = []

    def usage_summary(self) -> dict[str, Any]:
        return summarize_llm_responses(self.call_history)

    def _post_decision(
        self,
        endpoint: LlmEndpoint,
        payload: dict[str, Any],
        *,
        has_fallback: bool = False,
    ) -> dict[str, Any]:
        url = _normalize_decisions_url(endpoint)
        headers = {
            "x-goog-api-key": endpoint.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Accept-Encoding": "gzip, deflate",
            "User-Agent": "USValueResearchDB/1.0",
        }
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last_err: Exception | None = None
        logger = get_logger("qualitative_curator")

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            retry_after_sec: float | None = None
            try:
                with urlopen_with_proxy_fallback(
                    req, timeout=self.timeout_sec, logger_name="qualitative_curator"
                ) as resp:
                    raw = resp.read()
                    encoding = (resp.headers.get("Content-Encoding") or "").lower()
                    if "gzip" in encoding or raw[:2] == b"\x1f\x8b":
                        raw = gzip.decompress(raw)
                    elif "deflate" in encoding:
                        try:
                            raw = zlib.decompress(raw)
                        except zlib.error:
                            raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                    data = json.loads(raw.decode("utf-8"))
                    if not isinstance(data, dict):
                        raise DecisionsClientError("Decisions API 顶层响应不是 JSON 对象")
                    return data
            except urllib.error.HTTPError as exc:
                try:
                    enc = exc.headers.get("Content-Encoding", "") if exc.headers else ""
                    err_body = decode_http_error_body(exc.read(), enc)[:300]
                    ra = exc.headers.get("Retry-After") if exc.headers else None
                    if ra:
                        try:
                            retry_after_sec = min(max(float(ra), 0.5), 10.0)
                        except ValueError:
                            retry_after_sec = None
                finally:
                    exc.close()
                err_body = err_body.replace(endpoint.api_key, "***")
                last_err = DecisionsClientError(
                    f"Decisions API 请求失败 [{endpoint.provider}:{endpoint.model}] HTTP {exc.code}: {err_body}"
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
                last_err = DecisionsClientError(
                    f"Decisions API 网络异常 [{endpoint.provider}:{endpoint.model}]: {type(exc).__name__}: {safe_msg}"
                )
                if attempt >= self.max_retries:
                    raise last_err from exc

            sleep_sec = (
                retry_after_sec
                if retry_after_sec is not None
                else self.backoff_base_sec * (2**attempt)
            )
            logger.warning(
                "Decisions API 请求失败，%.1fs 后进行第 %d/%d 次重试: %s",
                sleep_sec,
                attempt + 1,
                self.max_retries,
                last_err,
            )
            time.sleep(sleep_sec)

        assert last_err is not None
        raise last_err

    def evaluate(
        self,
        shared_input: str,
        questions: Mapping[str, DecisionQuestion],
        *,
        tier: str = "decision",
        privacy_scope: str | None = None,
    ) -> DecisionResponse:
        if not questions:
            raise ValueError("DecisionsClient.evaluate 至少需要 1 道题")
        if len(questions) > 1000:
            raise ValueError(f"单次 Decisions API 请求最多支持 1000 题，实际传入 {len(questions)}")

        scope = (privacy_scope or self.default_privacy_scope).strip().lower()
        chain = self.cooldown_registry.order_candidates(
            self.config.resolve_llm_tier_chain(tier, privacy_scope=scope)
        )
        questions_payload = {qid: q.to_api_dict() for qid, q in questions.items()}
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
            payload = {
                "model": cand.model,
                "input": shared_input,
                "questions": questions_payload,
            }
            try:
                data = self._post_decision(cand, payload, has_fallback=has_live_fallback)
                endpoint = cand
                break
            except DecisionsClientError as exc:
                should_failover, cooldown_sec = classify_failover_error(cand, str(exc))
                if not should_failover or not has_next:
                    if failover_errors:
                        failover_errors.append(str(exc))
                        combined = scrub_chain_secrets(" | ".join(failover_errors), chain)
                        raise DecisionsClientError(
                            f"Decisions 降级链全部节点失败 (tier={tier}): {combined}"
                        ) from exc
                    raise
                self.cooldown_registry.mark_cooldown(cand, cooldown_sec)
                failover_errors.append(str(exc))
                next_ep = chain[idx + 1]
                logger.warning(
                    "Decisions 节点 [%s:%s] 触发限流/故障（冷却 %.0fs），自动切至下一顺位 [%s:%s]: %s",
                    cand.provider,
                    cand.model,
                    cooldown_sec,
                    next_ep.provider,
                    next_ep.model,
                    exc,
                )

        assert data is not None
        answers = _parse_decision_answers(data.get("answers"))
        in_tok, ca_tok = _extract_usage_tokens(data)
        dec_resp = DecisionResponse(
            tier=endpoint.tier,
            provider=endpoint.provider,
            model=endpoint.model,
            answers=answers,
            input_tokens=in_tok,
            cached_tokens=ca_tok,
            output_tokens=0,
            created_at=utc_now_iso(),
        )
        llm_resp = dec_resp.to_llm_response()
        self.call_history.append(llm_resp)
        for obs in list(getattr(_USAGE_LOCAL, "observers", ())):
            try:
                obs(llm_resp)
            except Exception as obs_exc:
                logger.warning("Decisions 用量监听回调异常（已忽略）: %s", obs_exc)
        return dec_resp
