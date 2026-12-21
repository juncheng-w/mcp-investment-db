"""Shared exceptions, MCP annotations, ToolGroup protocol, and dispatch helpers."""

from __future__ import annotations

from typing import Any, Protocol

from modules.core_store import AppConfig, validate_ticker

from ..jobs import JobManager
from ..notifier import format_duration

_ANNOT_READ_ONLY = {
    "readOnlyHint": True,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_ANNOT_LOCAL_WRITE = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": False,
}
_ANNOT_LOCAL_IDEMPOTENT = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": False,
}
_ANNOT_EVENT_INGEST = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": True,
    "openWorldHint": True,
}
_ANNOT_EXTERNAL_OP = {
    "readOnlyHint": False,
    "destructiveHint": False,
    "idempotentHint": False,
    "openWorldHint": True,
}


class ToolExecutionError(ValueError):
    """Raised when MCP tool validation or business preconditions fail (returned with isError=true)."""


class ToolGroup(Protocol):
    """Unified plugin interface for MCP tool domain groups (RFC-005 / RFC-002 seam)."""

    TOOL_NAMES: frozenset[str]

    def list_tool_definitions(self, config: AppConfig) -> list[dict[str, Any]]: ...

    def dispatch_tool(
        self,
        name: str,
        args: dict[str, Any],
        *,
        config: AppConfig,
        jobs: JobManager,
    ) -> dict[str, Any]: ...


def _safe_tickers(raw: Any) -> list[str]:
    if not isinstance(raw, list) or not raw:
        raise ToolExecutionError(
            "tickers must be a non-empty array of ticker symbols, e.g. ['AAPL', 'MSFT']"
        )
    return [validate_ticker(str(t)) for t in raw]


def _merge_llm_usage_dicts(chunks: list[dict[str, Any]]) -> dict[str, Any]:
    by_tier: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    total_calls = 0
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    for u in chunks:
        if not isinstance(u, dict):
            continue
        total_calls += int(u.get("total_calls") or 0)
        total_prompt += int(u.get("total_prompt_tokens") or 0)
        total_cached += int(u.get("total_cached_tokens") or 0)
        total_completion += int(u.get("total_completion_tokens") or 0)
        for tier_name, stats in (u.get("by_tier") or {}).items():
            slot = by_tier.setdefault(
                tier_name,
                {
                    "calls": 0,
                    "models": [],
                    "prompt_tokens": 0,
                    "cached_tokens": 0,
                    "completion_tokens": 0,
                },
            )
            slot["calls"] += int(stats.get("calls") or 0)
            for m in stats.get("models") or []:
                if m not in slot["models"]:
                    slot["models"].append(m)
            slot["prompt_tokens"] += int(stats.get("prompt_tokens") or 0)
            slot["cached_tokens"] += int(stats.get("cached_tokens") or 0)
            slot["completion_tokens"] += int(stats.get("completion_tokens") or 0)
        for m_tag, ms in (u.get("by_model") or {}).items():
            m_slot = by_model.setdefault(
                m_tag,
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
            for k in m_slot:
                m_slot[k] += int(ms.get(k) or 0)
    return {
        "total_calls": total_calls,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "total_completion_tokens": total_completion,
        "by_tier": by_tier,
        "by_model": by_model,
    }


def _attach_dispatch_hints(snap: dict[str, Any], jobs: JobManager) -> dict[str, Any]:
    notifier = getattr(jobs, "_notifier", None)
    email_enabled = bool(notifier is not None and notifier.enabled)
    eta_txt = format_duration(
        snap.get("eta_remaining_sec") or snap.get("estimated_total_sec"), lang="en"
    )
    finish_at = snap.get("estimated_finish_at") or snap.get("estimated_finish_at_cst") or "-"
    snap["notification_enabled"] = email_enabled
    snap["assistant_action"] = "STOP_POLLING_AND_REPLY_TO_OWNER"
    if snap.get("deduplicated"):
        snap["assistant_hint"] = (
            f"An identical job {snap.get('job_id')} is already active ({snap.get('progress_summary')}) "
            "and was reused automatically. Report this status to the user and end your turn immediately. "
            "Do not resubmit, split, or poll in a loop."
        )
        return snap
    notify_note = (
        "SMTP email notifications are enabled for job start and completion."
        if email_enabled
        else "Wait until the estimated completion time before querying get_job_status in a subsequent turn."
    )
    snap["assistant_hint"] = (
        f"Job {snap.get('job_id')} is queued (estimated duration {eta_txt}, estimated completion {finish_at}). "
        "Report the job_id and ETA to the user and end your turn immediately. "
        "Do not poll get_job_status in a loop or run downstream check_deltas prematurely. "
        + notify_note
    )
    return snap
