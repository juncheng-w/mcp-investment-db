"""delta_monitor: Stage 6 持有期增量异动监控、证伪红线检查与 Theme 双链传导预警（零第三方依赖）。

负责对比最新 Raw Vault / Metrics DB / Curated Knowledge 与既有基线，
过滤日常噪音，仅汇报实质性新增事实、逼近证伪指标的异动以及经由 Theme 枢纽传导的跨公司预警。
"""

from .detector import (
    DeltaMonitorError,
    build_ticker_snapshot,
    detect_ticker_deltas,
    load_baseline,
    propagate_theme_ripples,
    save_baseline,
)
from .events import (
    EventInboxError,
    classify_event_noise,
    fetch_yahoo_rss_events,
    ingest_events,
    ingest_manual_event,
    load_event_inbox,
    parse_yahoo_rss_xml,
)
from .monitor import run_delta_monitor
from .policy import (
    ALLOWED_TRACKING_TIERS,
    TrackingPolicyError,
    get_ticker_policy,
    load_tracking_policy,
    set_ticker_policy,
    set_tickers_policy_batch,
    should_escalate_ticker,
    sync_policy_with_db_companies,
)
from .tracker import run_tracking_cycle
from .triage import build_living_thesis_packet, triage_pending_events_for_ticker

__all__ = [
    "ALLOWED_TRACKING_TIERS",
    "DeltaMonitorError",
    "EventInboxError",
    "TrackingPolicyError",
    "build_living_thesis_packet",
    "build_ticker_snapshot",
    "classify_event_noise",
    "detect_ticker_deltas",
    "fetch_yahoo_rss_events",
    "get_ticker_policy",
    "ingest_events",
    "ingest_manual_event",
    "load_baseline",
    "load_event_inbox",
    "load_tracking_policy",
    "parse_yahoo_rss_xml",
    "propagate_theme_ripples",
    "run_delta_monitor",
    "run_tracking_cycle",
    "save_baseline",
    "set_ticker_policy",
    "set_tickers_policy_batch",
    "should_escalate_ticker",
    "sync_policy_with_db_companies",
    "triage_pending_events_for_ticker",
]
