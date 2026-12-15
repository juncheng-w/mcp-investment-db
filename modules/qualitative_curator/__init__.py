"""qualitative_curator: Layer 3 定性知识库抽取与强制原文溯源门禁模块（零第三方依赖）。

负责读取 Raw Vault 一手财报/公告/手工电话会与 Metrics DB 只读上下文，
按公司 Archetype 分层调用 LLM API 抽取结构化定性档案，
并强制通过 Schema + 原文引用存在性校验门禁（Validation Gate）后方可追加落盘。
"""

from .curator import PROMPT_VERSION, curate_ticker, curate_tickers
from .gate import (
    ValidationGateError,
    merge_append_only_knowledge,
    validate_knowledge_schema,
    verify_citations_against_vault,
)
from .llm_client import (
    LlmClient,
    LlmClientError,
    LlmResponse,
    observe_llm_responses,
    observe_llm_stream_progress,
    summarize_llm_responses,
)
from .locale import (
    ALLOWED_RISK_TRAITS,
    RISK_TRAIT_GUIDANCE,
    get_archetype_prompt_guidance,
    infer_deterministic_risk_traits,
    merge_archetype_and_trait_guidance,
    narrative_language_instruction,
    normalize_output_lang,
    resolve_output_lang,
    resolve_timezone,
)
from .pricing import (
    calculate_usage_cost,
    record_cost_ledger_entry,
    summarize_cost_ledger,
)

__all__ = [
    "ALLOWED_RISK_TRAITS",
    "LlmClient",
    "LlmClientError",
    "LlmResponse",
    "PROMPT_VERSION",
    "RISK_TRAIT_GUIDANCE",
    "ValidationGateError",
    "calculate_usage_cost",
    "curate_ticker",
    "curate_tickers",
    "get_archetype_prompt_guidance",
    "infer_deterministic_risk_traits",
    "merge_archetype_and_trait_guidance",
    "merge_append_only_knowledge",
    "narrative_language_instruction",
    "normalize_output_lang",
    "observe_llm_responses",
    "observe_llm_stream_progress",
    "record_cost_ledger_entry",
    "resolve_output_lang",
    "resolve_timezone",
    "summarize_cost_ledger",
    "summarize_llm_responses",
    "validate_knowledge_schema",
    "verify_citations_against_vault",
]
