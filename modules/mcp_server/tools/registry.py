"""Plugin-based MCP tool registry aggregating domain ToolGroups with O(1) dispatch."""

from __future__ import annotations

from typing import Any, Sequence

from modules.core_store import AppConfig

from .. import clock_tools, forward_ledger_tools, live_cards_tools, vcs_tools
from ..jobs import JobManager
from . import group_dispatch, group_notes, group_query, group_tracking
from .common import ToolExecutionError, ToolGroup

_TOOL_GROUPS: tuple[ToolGroup, ...] = (
    group_query,
    group_notes,
    group_dispatch,
    group_tracking,
    vcs_tools,
    clock_tools,
    forward_ledger_tools,
    live_cards_tools,
)

# Canonical ordering preserving exact v2.1.0 list_tools() sequence;
# any future ToolGroup tools (e.g. RFC-002 clock_tools) append cleanly after these.
_CANONICAL_TOOL_ORDER: tuple[str, ...] = (
    "list_companies",
    "get_decision_dossier",
    "get_owner_notes",
    "search_raw_filings",
    "get_evidence_links",
    "get_latest_briefing",
    "check_deltas",
    "propose_owner_note_update",
    "commit_owner_note_update",
    "rollback_owner_note",
    "dispatch_ingest_and_metrics",
    "dispatch_curate",
    "dispatch_briefing",
    "get_job_status",
    "manage_tracking_policy",
    "ingest_market_event",
    "dispatch_tracking_cycle",
    "get_api_cost_summary",
    "get_logic_history",
    "diff_logic_commits",
    "time_travel_logic",
    "tag_logic_state",
    "sync_manual_logic_notes",
)
_ORDER_INDEX: dict[str, int] = {name: idx for idx, name in enumerate(_CANONICAL_TOOL_ORDER)}


class McpToolRegistry:
    """暴露给 MCP Server (HTTP & stdio) 的工具清单与路由。"""

    def __init__(
        self,
        config: AppConfig,
        job_manager: JobManager,
        *,
        tool_groups: Sequence[ToolGroup] | None = None,
    ) -> None:
        self.config = config
        self.jobs = job_manager
        self._tool_groups: tuple[ToolGroup, ...] = (
            tuple(tool_groups) if tool_groups is not None else _TOOL_GROUPS
        )
        self._dispatch_map: dict[str, ToolGroup] = {}
        for grp in self._tool_groups:
            for tname in sorted(grp.TOOL_NAMES):
                if tname in self._dispatch_map:
                    raise ValueError(
                        f"Duplicate MCP tool name registered across ToolGroups: {tname!r}"
                    )
                self._dispatch_map[tname] = grp

    def list_tools(self) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        seen: set[str] = set()
        for grp in self._tool_groups:
            for item in grp.list_tool_definitions(self.config):
                tname = str(item.get("name") or "")
                if not tname:
                    raise ValueError("ToolGroup returned a tool definition without a name")
                if tname in seen:
                    raise ValueError(
                        f"Duplicate MCP tool definition returned by ToolGroups: {tname!r}"
                    )
                if tname not in grp.TOOL_NAMES:
                    raise ValueError(
                        f"Tool definition {tname!r} is missing from its ToolGroup.TOOL_NAMES"
                    )
                seen.add(tname)
                collected.append(item)

        missing_defs = set(self._dispatch_map.keys()) - seen
        if missing_defs:
            raise ValueError(
                f"ToolGroup.TOOL_NAMES declared tool(s) missing definitions: {sorted(missing_defs)}"
            )

        indexed = list(enumerate(collected))
        indexed.sort(
            key=lambda pair: (
                0 if pair[1]["name"] in _ORDER_INDEX else 1,
                _ORDER_INDEX.get(pair[1]["name"], pair[0]),
            )
        )
        return [item for _, item in indexed]

    def call_tool(self, name: str, arguments: dict[str, Any] | None) -> dict[str, Any]:
        args = arguments if isinstance(arguments, dict) else {}
        grp = self._dispatch_map.get(name)
        if grp is None:
            raise ToolExecutionError(f"Unknown tool: {name}")
        return grp.dispatch_tool(name, args, config=self.config, jobs=self.jobs)
