"""MCP 工具注册表与确定性/异步业务适配器（遵循 ADR-011 四层隔离与两段式驾驶舱规范）。"""

from modules.briefing_engine import generate_briefing
from modules.delta_monitor import run_delta_monitor, run_tracking_cycle
from modules.market_ingestor import ingest_market_ticker
from modules.metrics_engine import compute_ticker_metrics
from modules.qualitative_curator import curate_ticker
from modules.sec_ingestor import ingest_ticker

from .common import ToolExecutionError, ToolGroup
from .dossier import _get_latest_briefing, _list_companies, _read_decision_dossier
from .filing_search import _search_raw_filings
from .registry import McpToolRegistry

__all__ = [
    "McpToolRegistry",
    "ToolExecutionError",
    "ToolGroup",
    "_get_latest_briefing",
    "_list_companies",
    "_read_decision_dossier",
    "_search_raw_filings",
    "compute_ticker_metrics",
    "curate_ticker",
    "generate_briefing",
    "ingest_market_ticker",
    "ingest_ticker",
    "run_delta_monitor",
    "run_tracking_cycle",
]
