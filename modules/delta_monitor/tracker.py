"""动态实时跟踪总编排器（单并发串行、低内存安全、四关漏斗 + 预算门控 + Theme 跨公司传导）。"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from modules.briefing_engine.confidence import gather_ticker_dossier_inputs
from modules.briefing_engine.links import load_evidence_links
from modules.core_store import (
    AppConfig,
    create_run_dir,
    finish_pipeline_run,
    get_logger,
    init_workspace,
    start_pipeline_run,
    validate_ticker,
)
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text
from modules.market_ingestor import ingest_market_ticker
from modules.metrics_engine import compute_ticker_metrics
from modules.qualitative_curator.llm_client import LlmClient, summarize_llm_responses
from modules.qualitative_curator.locale import (
    normalize_output_lang,
    resolve_output_lang,
    resolve_timezone,
)
from modules.sec_ingestor import ingest_ticker
from modules.virtual_clock import ClockProtocol, assert_live_network_allowed, format_utc_iso

from .detector import (
    DeltaMonitorError,
    detect_ticker_deltas,
    load_baseline,
    merge_llm_usage_dicts,
    propagate_theme_ripples,
    save_baseline,
)
from .evaluator import evaluate_kill_criteria_with_llm
from .events import fetch_yahoo_rss_events, ingest_events
from .policy import (
    INACTIVE_TRACKING_TIERS,
    get_ticker_policy,
    load_tracking_policy,
    should_escalate_ticker,
    sync_policy_with_db_companies,
)
from .triage import triage_pending_events_for_ticker

ProgressCallback = Callable[[str, str], None]
RssFetcher = Callable[[str], list[dict[str, Any]]]

_TIER_BADGE_ZH = {
    "core": "⭐ core（核心持仓）",
    "strike_zone": "🎯 strike_zone（估值阈值区）",
    "watchlist": "👀 watchlist（观察池）",
    "archived": "🧊 archived（冷处理归档）",
    "excluded": "🚫 excluded（已排除淘汰）",
}

_TIER_BADGE_EN = {
    "core": "core",
    "strike_zone": "strike_zone",
    "watchlist": "watchlist",
    "archived": "archived",
    "excluded": "excluded",
}

_IMPACT_BADGE_ZH = {
    "KILL_TRIGGERED": "🔴 已触及红线 (KILL_TRIGGERED)",
    "THESIS_IMPAIRED": "🟠 假设实质受损 (THESIS_IMPAIRED)",
    "MONITOR": "🟡 持续观察 (MONITOR)",
    "FALSE_ALARM": "🟢 误报/噪音 (FALSE_ALARM)",
}

_IMPACT_BADGE_EN = {
    "KILL_TRIGGERED": "KILL_TRIGGERED",
    "THESIS_IMPAIRED": "THESIS_IMPAIRED",
    "MONITOR": "MONITOR",
    "FALSE_ALARM": "FALSE_ALARM",
}


def _atomic_write_text(path: Path, text: str) -> None:
    atomic_write_text(path, text)


def _merge_usage_dicts(usages: list[dict[str, Any]]) -> dict[str, Any]:
    return merge_llm_usage_dicts(usages)


def _build_tracker_archive_path(
    briefings_dir: Path,
    *,
    date_prefix: str,
    time_suffix: str,
    norm_tickers: list[str],
    is_subset_run: bool,
    challenged_tickers: list[str],
    material_delta_tickers: list[str],
) -> Path:
    """按方案 A 生成带日期与结果摘要的巡检简报归档路径，同日重跑自动追加时分秒防覆盖。"""
    if is_subset_run:
        slug = "_".join(norm_tickers[:4]) + (
            f"_plus{len(norm_tickers) - 4}" if len(norm_tickers) > 4 else ""
        )
        base = f"{date_prefix}_dynamic_tracker_subset_{slug}"
    else:
        alert_tickers = sorted(set(challenged_tickers) | set(material_delta_tickers))
        if alert_tickers:
            slug = "_".join(alert_tickers[:4]) + (
                f"_plus{len(alert_tickers) - 4}" if len(alert_tickers) > 4 else ""
            )
            base = f"{date_prefix}_dynamic_tracker_alert_{slug}"
        else:
            base = f"{date_prefix}_dynamic_tracker_{len(norm_tickers)}tickers_stable"

    candidate = briefings_dir / f"{base}.md"
    if candidate.exists():
        candidate = briefings_dir / f"{base}_{time_suffix}.md"
    return candidate


def render_tracking_report_markdown(
    *,
    generated_at: str,
    tickers: list[str],
    policy_by_ticker: dict[str, dict[str, Any]],
    rss_stats_by_ticker: dict[str, dict[str, Any]],
    delta_results: list[dict[str, Any]],
    event_triage_by_ticker: dict[str, dict[str, Any]],
    kill_eval_by_ticker: dict[str, dict[str, Any]],
    ripples: list[dict[str, Any]],
    refresh_issues: list[dict[str, str]],
    llm_usage: dict[str, Any],
    output_lang: str = "en",
    paused_tickers_skipped: list[str] | None = None,
    report_date_label: str | None = None,
) -> str:
    """Render dynamic market tracking & thesis triage report in Markdown (en/zh)."""
    lang = normalize_output_lang(output_lang)
    challenged_tickers = [
        t for t, tr in event_triage_by_ticker.items() if tr.get("challenges")
    ]
    material_delta_tickers = [
        r["ticker"] for r in delta_results if r.get("has_material_delta")
    ]
    alert_tickers = sorted(set(challenged_tickers) | set(material_delta_tickers))
    any_alert = bool(alert_tickers)
    date_lbl = report_date_label or generated_at[:10]

    total_noise_filtered = sum(
        int(s.get("filtered_noise_count") or 0) for s in rss_stats_by_ticker.values()
    )
    total_new_pending = sum(
        int(s.get("added_pending_count") or 0) for s in rss_stats_by_ticker.values()
    )
    total_triaged = sum(
        int(tr.get("triaged_count") or 0) for tr in event_triage_by_ticker.values()
    )
    delta_by_t = {r["ticker"]: r for r in delta_results}

    if lang == "zh":
        if alert_tickers:
            alert_brief = f"{len(alert_tickers)}家预警(" + ",".join(alert_tickers[:4]) + ("..." if len(alert_tickers) > 4 else "") + ")"
        else:
            alert_brief = "平稳"
        lines = [
            f"# 动态市场跟踪与假设验证简报｜{date_lbl}（{len(tickers)}家 · {alert_brief}）",
            "",
            f"- **巡检时间**：`{generated_at}` | **导航**：[[README|Vault 首页]] · [[05_briefings/delta_monitor_latest|财务异动基线]] · [[03_curated_kb/evidence_links_readable|全局双链总索引]]",
            f"- **总体状态**：{'⚠️ 检出实质异动或假设挑战信号，请重点复核下方高亮条目' if any_alert else '✅ 跟踪池平稳（无实质财务跳变，无新事件冲击既有投资假设）'}",
            f"- **漏斗降噪统计**：新入有效事件 `{total_new_pending}` 条 · 0 Token 拦截噪音标题 `{total_noise_filtered}` 条 · 批量事件初筛 `{total_triaged}` 条",
            f"- **本次 LLM 消耗**：共 `{llm_usage['total_calls']}` 次调用（输入 `{llm_usage['total_prompt_tokens']}` / 输出 `{llm_usage['total_completion_tokens']}` Token）",
        ]
        if llm_usage.get("by_tier"):
            tier_parts = [
                f"`{k}`: {v['calls']}次 ({', '.join(v['models'])})"
                for k, v in llm_usage["by_tier"].items()
            ]
            lines.append(f"- **分层模型明细**：{' | '.join(tier_parts)}")
        if paused_tickers_skipped:
            lines.append(
                f"- **已暂停巡检跳过**：{', '.join(paused_tickers_skipped)}（`patrol_enabled=false`）"
            )
        lines.extend(["", "---", "", "## 1. 跟踪池总览看板", ""])
        lines.append(
            "| 标的 | 优先级 | 财务/公告异动 | 新增事件 (滤噪) | 事件初筛 (挑战/印证/无关) | 高阶复核 | 导航 |"
        )
        lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")

        for t in tickers:
            pol = policy_by_ticker[t]
            dr = delta_by_t[t]
            rs = rss_stats_by_ticker.get(t) or {}
            tr = event_triage_by_ticker.get(t) or {}
            ke = kill_eval_by_ticker.get(t) or {}
            vc = tr.get("verdict_counts") or {}
            esc_flag = bool(tr.get("escalated") or ke.get("escalated"))
            esc_txt = "🔥 已升级" if esc_flag else ("⛔ 门控拦截" if tr.get("challenges") else "—")
            lines.append(
                f"| **[[04_owner_notes/{t}|{t}]]** | `{pol.get('tier', 'watchlist')}` | "
                f"`{dr['max_severity']}` ({dr['material_signals_count']}) | "
                f"{rs.get('added_pending_count', 0)} ({rs.get('filtered_noise_count', 0)}) | "
                f"**{vc.get('CHALLENGES', 0)}** / {vc.get('REINFORCES', 0)} / {vc.get('NO_IMPACT', 0)} | "
                f"{esc_txt} | [[03_curated_kb/{t}/knowledge_readable|档案]] · [[03_curated_kb/{t}/backlinks|双链]] |"
            )

        lines.extend(["", "---", "", "## 2. 跨公司 Theme 枢纽传导预警（ADR-010）"])
        if not ripples:
            lines.append("- 本次巡检未触发跨公司主题传导预警。")
        else:
            for rp in ripples:
                lines.append(
                    f"- **⚠️ [[04_owner_notes/{rp['trigger_ticker']}|{rp['trigger_ticker']}]]**（`{rp['trigger_severity']}`：{rp['trigger_summary']}）  \n"
                    f"  ↳ 经由中继枢纽 [[03_curated_kb/evidence_links_readable#{rp['via_theme']}|{rp['via_theme']}]] "
                    f"波及 **[[04_owner_notes/{rp['affected_ticker']}|{rp['affected_ticker']}]]**（`{rp['affected_relation']}`）"
                )

        lines.extend(["", "---", "", "## 3. 重点异动与假设验证详情"])
        highlighted = 0
        for t in tickers:
            dr = delta_by_t[t]
            tr = event_triage_by_ticker.get(t) or {}
            ke = kill_eval_by_ticker.get(t) or {}
            challenges = tr.get("challenges") or []
            reinforces = tr.get("reinforces") or []
            if not dr["has_material_delta"] and not challenges and not reinforces:
                continue
            highlighted += 1
            pol = policy_by_ticker[t]
            lines.append(f"### [[04_owner_notes/{t}|{t}]] — {_TIER_BADGE_ZH.get(pol['tier'], pol['tier'])}")
            if dr["signals"]:
                lines.append("- **财务/公告增量信号**：")
                for s in dr["signals"]:
                    lines.append(f"  - `[{s['severity']}]` **{s['title']}**：{s['detail']}")
            if ke and ke.get("evaluations"):
                mode_txt = "Triage → Auditor 复核" if ke.get("escalated") else "Triage 轻量初筛"
                lines.append(f"- **证伪红线核查（{mode_txt} · `{ke.get('model')}`）**：{ke.get('overall_risk_note')}")
                for chk in ke["evaluations"]:
                    lines.append(f"  - `{chk['status']}` **{chk['metric_or_event']}**：{chk['evidence_note']}")
            if challenges:
                lines.append(f"- **⚠️ 动态事件挑战既定假设（共 {len(challenges)} 条 CHALLENGES）**：")
                for c in challenges:
                    cres = c.get("triage_result") or {}
                    lines.append(
                        f"  - `[{cres.get('severity', 'WATCH')}]` **{c.get('title')}**（`{c.get('source')}` · `{str(c.get('published_at') or '')[:10]}`）  \n"
                        f"    命中准则/假设：`{cres.get('matched_criterion') or '通用基本面风险'}` — {cres.get('rationale')}"
                    )
                aud = tr.get("auditor_verdict")
                if aud:
                    lines.append(
                        f"- **🔥 高阶 Auditor 局部裁决（`{aud.get('model')}`）**："
                        f"{_IMPACT_BADGE_ZH.get(aud.get('thesis_impact_level', ''), aud.get('thesis_impact_level', ''))}  \n"
                        f"  {aud.get('summary')}  \n"
                        f"  建议下一步核查：{aud.get('suggested_next_check')}"
                    )
                else:
                    lines.append(
                        f"- **💰 预算门控提示**：未自动调用高阶 Auditor（原因：{tr.get('escalation_gate_reason')}）。"
                        f"若需深入分析，可将 `{t}` 调整为 `core` 或通过 MCP 手动请求复核。"
                    )
            if reinforces:
                lines.append(f"- **✅ 印证既有假设事件（共 {len(reinforces)} 条 REINFORCES）**：")
                for rf in reinforces:
                    rres = rf.get("triage_result") or {}
                    lines.append(f"  - **{rf.get('title')}**：{rres.get('rationale')}")
            lines.append("")

        if highlighted == 0:
            lines.append("- 本次巡检全部标的均无实质财务跳变与假设挑战事件。")
            lines.append("")

        if refresh_issues:
            lines.extend(["---", "", "## 4. 数据刷新异常记录（显式告警，绝不静默跳过）"])
            for iss in refresh_issues:
                lines.append(f"- **`{iss['ticker']}` ({iss['stage']})**：{iss['reason']}")
            lines.append("")

        return "\n".join(lines)

    # --- Default English Institutional Report ---
    if alert_tickers:
        en_brief = f"{len(alert_tickers)} alerted: " + ",".join(alert_tickers[:4]) + ("..." if len(alert_tickers) > 4 else "")
    else:
        en_brief = "stable"
    lines = [
        f"# Dynamic Market Tracking & Thesis Triage Report | {date_lbl} ({len(tickers)} tickers · {en_brief})",
        "",
        f"- **Checked At**: `{generated_at}` | **Links**: [[README|Vault Home]] · [[05_briefings/delta_monitor_latest|Delta Baseline]] · [[03_curated_kb/evidence_links_readable|Evidence Graph Index]]",
        f"- **Overall Status**: {'[ALERT] Material fundamental deltas or thesis-challenging events detected; review items below' if any_alert else '[OK] Watchlist stable (no material financial deltas or thesis challenges)'}",
        f"- **Event Funnel**: `{total_new_pending}` new events queued · `{total_noise_filtered}` noise headlines filtered (0 tokens) · `{total_triaged}` events triaged",
        f"- **LLM Usage**: `{llm_usage['total_calls']}` calls (`{llm_usage['total_prompt_tokens']}` prompt / `{llm_usage['total_completion_tokens']}` completion tokens)",
    ]
    if llm_usage.get("by_tier"):
        tier_parts = [
            f"`{k}`: {v['calls']} calls ({', '.join(v['models'])})"
            for k, v in llm_usage["by_tier"].items()
        ]
        lines.append(f"- **Model Tiers**: {' | '.join(tier_parts)}")
    if paused_tickers_skipped:
        lines.append(
            f"- **Paused Tickers Skipped**: {', '.join(paused_tickers_skipped)} (`patrol_enabled=false`)"
        )
    lines.extend(["", "---", "", "## 1. Tracking Overview Matrix", ""])
    lines.append(
        "| Ticker | Tier | Delta Severity | New Events (Filtered) | Triage (Challenges / Reinforces / No Impact) | Escalation | Links |"
    )
    lines.append("| :--- | :---: | :---: | :---: | :---: | :---: | :--- |")

    for t in tickers:
        pol = policy_by_ticker[t]
        dr = delta_by_t[t]
        rs = rss_stats_by_ticker.get(t) or {}
        tr = event_triage_by_ticker.get(t) or {}
        ke = kill_eval_by_ticker.get(t) or {}
        vc = tr.get("verdict_counts") or {}
        esc_flag = bool(tr.get("escalated") or ke.get("escalated"))
        esc_txt = "Escalated" if esc_flag else ("Gated" if tr.get("challenges") else "—")
        lines.append(
            f"| **[[04_owner_notes/{t}|{t}]]** | `{pol.get('tier', 'watchlist')}` | "
            f"`{dr['max_severity']}` ({dr['material_signals_count']}) | "
            f"{rs.get('added_pending_count', 0)} ({rs.get('filtered_noise_count', 0)}) | "
            f"**{vc.get('CHALLENGES', 0)}** / {vc.get('REINFORCES', 0)} / {vc.get('NO_IMPACT', 0)} | "
            f"{esc_txt} | [[03_curated_kb/{t}/knowledge_readable|Qualitative]] · [[03_curated_kb/{t}/backlinks|Backlinks]] |"
        )

    lines.extend(["", "---", "", "## 2. Cross-Company Theme Propagation Alerts"])
    if not ripples:
        lines.append("- No cross-company theme propagation alerts triggered.")
    else:
        for rp in ripples:
            lines.append(
                f"- **[ALERT] [[04_owner_notes/{rp['trigger_ticker']}|{rp['trigger_ticker']}]]** (`{rp['trigger_severity']}`: {rp['trigger_summary']})  \n"
                f"  -> Via hub [[03_curated_kb/evidence_links_readable#{rp['via_theme']}|{rp['via_theme']}]] "
                f"affecting **[[04_owner_notes/{rp['affected_ticker']}|{rp['affected_ticker']}]]** (`{rp['affected_relation']}`)"
            )

    lines.extend(["", "---", "", "## 3. Material Deltas & Event Triage Details"])
    highlighted = 0
    for t in tickers:
        dr = delta_by_t[t]
        tr = event_triage_by_ticker.get(t) or {}
        ke = kill_eval_by_ticker.get(t) or {}
        challenges = tr.get("challenges") or []
        reinforces = tr.get("reinforces") or []
        if not dr["has_material_delta"] and not challenges and not reinforces:
            continue
        highlighted += 1
        pol = policy_by_ticker[t]
        lines.append(f"### [[04_owner_notes/{t}|{t}]] — `{_TIER_BADGE_EN.get(pol['tier'], pol['tier'])}`")
        if dr["signals"]:
            lines.append("- **Financial & Filing Delta Signals**:")
            for s in dr["signals"]:
                lines.append(f"  - `[{s['severity']}]` **{s['title']}**: {s['detail']}")
        if ke and ke.get("evaluations"):
            mode_txt = "Triage -> Auditor Escalation" if ke.get("escalated") else "Triage Check"
            lines.append(f"- **Kill-Criteria Check ({mode_txt} · `{ke.get('model')}`)**: {ke.get('overall_risk_note')}")
            for chk in ke["evaluations"]:
                lines.append(f"  - `{chk['status']}` **{chk['metric_or_event']}**: {chk['evidence_note']}")
        if challenges:
            lines.append(f"- **Thesis-Challenging Events ({len(challenges)} CHALLENGES)**:")
            for c in challenges:
                cres = c.get("triage_result") or {}
                lines.append(
                    f"  - `[{cres.get('severity', 'WATCH')}]` **{c.get('title')}** (`{c.get('source')}` · `{str(c.get('published_at') or '')[:10]}`)  \n"
                    f"    Matched criterion: `{cres.get('matched_criterion') or 'General fundamental risk'}` — {cres.get('rationale')}"
                )
            aud = tr.get("auditor_verdict")
            if aud:
                lines.append(
                    f"- **Escalated Auditor Assessment (`{aud.get('model')}`)**: "
                    f"`{_IMPACT_BADGE_EN.get(aud.get('thesis_impact_level', ''), aud.get('thesis_impact_level', ''))}`  \n"
                    f"  {aud.get('summary')}  \n"
                    f"  Suggested next check: {aud.get('suggested_next_check')}"
                )
            else:
                lines.append(
                    f"- **Budget Gate Notice**: Escalated auditor skipped ({tr.get('escalation_gate_reason')}). "
                    f"Promote `{t}` to `core` or review manually via MCP if material."
                )
        if reinforces:
            lines.append(f"- **Thesis-Reinforcing Events ({len(reinforces)} REINFORCES)**:")
            for rf in reinforces:
                rres = rf.get("triage_result") or {}
                lines.append(f"  - **{rf.get('title')}**: {rres.get('rationale')}")
        lines.append("")

    if highlighted == 0:
        lines.append("- No material financial deltas or thesis-challenging events detected.")
        lines.append("")

    if refresh_issues:
        lines.extend(["---", "", "## 4. Data Refresh Errors (Explicitly Logged)"])
        for iss in refresh_issues:
            lines.append(f"- **`{iss['ticker']}` ({iss['stage']})**: {iss['reason']}")
        lines.append("")

    return "\n".join(lines)


def run_tracking_cycle(
    config: AppConfig,
    tickers: list[str] | None = None,
    *,
    refresh_market: bool = True,
    refresh_sec: bool = False,
    refresh_rss: bool = True,
    with_ai: bool = True,
    force_no_escalate: bool = False,
    commit_baseline: bool = False,
    max_events_per_ticker: int = 12,
    llm_client: LlmClient | None = None,
    rss_fetcher: RssFetcher | None = None,
    as_of_date: date | None = None,
    clock: ClockProtocol | None = None,
    output_lang: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """
    执行一次完整的单并发串行动态跟踪周期：
      1. 同步 tracking_policy.json（新公司默认 watchlist，零高阶模型自动开销）；
      2. 按需串行增量刷新 SEC / 行情 / 免费 Yahoo RSS（0 Token 噪音过滤 + 哈希去重入箱）；
      3. 运行确定性财务/公告 Diff；
      4. 按需运行轻量 Triage（flash-lite）批量初筛，仅对通过预算门控（core/阈值区）的 CHALLENGES 升级 Auditor 局部裁决；
      5. 合并财务异动与事件挑战沿 Theme 枢纽跨公司传导，输出隔离报告并同步 Obsidian 视图。
    """
    logger = get_logger("delta_monitor")
    resolved_lang = resolve_output_lang(config, explicit=output_lang)
    init_workspace(config)

    sync_res = sync_policy_with_db_companies(config)
    policy_doc = load_tracking_policy(config)
    all_policy_tickers = sorted((policy_doc.get("tickers") or {}).keys())
    all_active_tickers = [
        t
        for t in all_policy_tickers
        if get_ticker_policy(policy_doc, t).get("tier") not in INACTIVE_TRACKING_TIERS
        and bool(get_ticker_policy(policy_doc, t).get("patrol_enabled", True))
    ]
    paused_tickers_skipped = [
        t
        for t in all_policy_tickers
        if get_ticker_policy(policy_doc, t).get("tier") not in INACTIVE_TRACKING_TIERS
        and not bool(get_ticker_policy(policy_doc, t).get("patrol_enabled", True))
    ]
    archived_tickers_skipped = [
        t
        for t in all_policy_tickers
        if get_ticker_policy(policy_doc, t).get("tier") == "archived"
    ]
    excluded_tickers_skipped = [
        t
        for t in all_policy_tickers
        if get_ticker_policy(policy_doc, t).get("tier") == "excluded"
    ]

    if tickers:
        norm_tickers = [validate_ticker(t) for t in tickers]
        is_subset_run = set(norm_tickers) != set(all_active_tickers)
    else:
        if not all_policy_tickers:
            raise DeltaMonitorError("跟踪池为空：请先入库至少一家公司或显式传入 tickers")
        if not all_active_tickers:
            if paused_tickers_skipped:
                run_id = start_pipeline_run(config, "dynamic_tracker", ticker=None)
                msg = f"skipped_all_paused: paused={len(paused_tickers_skipped)}"
                finish_pipeline_run(config, run_id, "success", records_written=0, message=msg)
                logger.info("[tracker:done] %s", msg)
                return {
                    "run_id": run_id,
                    "status": "skipped_all_paused",
                    "is_subset_run": False,
                    "tickers": [],
                    "paused_tickers_skipped": paused_tickers_skipped,
                    "archived_tickers_skipped": archived_tickers_skipped,
                    "excluded_tickers_skipped": excluded_tickers_skipped,
                    "triaged_events_total": 0,
                    "filtered_noise_total": 0,
                    "challenged_tickers": [],
                    "escalated_tickers": [],
                    "theme_ripples_count": 0,
                    "refresh_issues_count": 0,
                    "refresh_issues": [],
                    "llm_usage": summarize_llm_responses([]),
                    "briefing_name": None,
                    "obsidian_tracker_md": None,
                    "obsidian_tracker_archive_md": None,
                }
            raise DeltaMonitorError("所有已登记标的均处于 archived/excluded，无活跃巡检标的")
        norm_tickers = list(all_active_tickers)
        is_subset_run = False

    run_ticker = norm_tickers[0] if len(norm_tickers) == 1 else None
    run_id = start_pipeline_run(config, "dynamic_tracker", ticker=run_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[tracker:%s] %s", stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        policy_by_ticker = {t: get_ticker_policy(policy_doc, t) for t in norm_tickers}
        rss_stats_by_ticker: dict[str, dict[str, Any]] = {}
        refresh_issues: list[dict[str, str]] = []

        def _filter_bundle_pit(b: dict[str, Any], cutoff: str) -> dict[str, Any]:
            mf = dict(b.get("manifest") or {})
            mf["artifacts"] = [a for a in (mf.get("artifacts") or []) if not a.get("filing_date") or str(a["filing_date"]) <= cutoff]
            vs = b.get("valuation_snapshot")
            return {
                **b,
                "manifest": mf,
                "annuals": [r for r in (b.get("annuals") or []) if r.get("filing_date") and str(r["filing_date"]) <= cutoff],
                "quarterlies": [r for r in (b.get("quarterlies") or []) if r.get("filing_date") and str(r["filing_date"]) <= cutoff],
                "insider_trades": [r for r in (b.get("insider_trades") or []) if r.get("filing_date") and str(r["filing_date"]) <= cutoff],
                "valuation_snapshot": vs if (isinstance(vs, dict) and str(vs.get("snapshot_date") or "") <= cutoff) else None,
            }

        # --- Phase 1: 单并发串行增量采集（单标的故障隔离，绝不拖垮整轮巡检） ---
        if clock is not None and clock.is_virtual:
            clock.assert_write_target_allowed(config.curated_kb_dir, config.data_dir)
            clock.assert_write_target_allowed(config.runs_dir, config.data_dir)
            if refresh_sec:
                assert_live_network_allowed(clock, "sec_ingestor")
            if refresh_market:
                assert_live_network_allowed(clock, "market_ingestor")
            if refresh_rss and rss_fetcher is None:
                assert_live_network_allowed(clock, "yahoo_rss")
        if refresh_sec or refresh_market or refresh_rss:
            emit(
                "refresh",
                f"开始串行增量刷新 {len(norm_tickers)} 家标的 "
                f"(sec={refresh_sec}, market={refresh_market}, rss={refresh_rss})",
            )
            fetch_fn = rss_fetcher or fetch_yahoo_rss_events
            for idx, t in enumerate(norm_tickers, start=1):
                need_recompute = False
                if refresh_sec:
                    try:
                        emit("refresh_sec", f"[{idx}/{len(norm_tickers)}] 增量刷新 {t} SEC 披露")
                        ingest_ticker(config, t)
                        need_recompute = True
                    except Exception as exc:
                        refresh_issues.append(
                            {"ticker": t, "stage": "sec_ingestor", "reason": f"{type(exc).__name__}: {exc}"}
                        )
                if refresh_market:
                    try:
                        emit("refresh_market", f"[{idx}/{len(norm_tickers)}] 增量刷新 {t} 行情")
                        ingest_market_ticker(config, t)
                        need_recompute = True
                    except Exception as exc:
                        refresh_issues.append(
                            {"ticker": t, "stage": "market_ingestor", "reason": f"{type(exc).__name__}: {exc}"}
                        )
                if need_recompute:
                    try:
                        compute_ticker_metrics(config, t)
                    except Exception as exc:
                        refresh_issues.append(
                            {"ticker": t, "stage": "metrics_engine", "reason": f"{type(exc).__name__}: {exc}"}
                        )
                if refresh_rss and policy_by_ticker[t].get("rss_enabled", True):
                    try:
                        raw_events = fetch_fn(t)
                        rss_stats_by_ticker[t] = ingest_events(config, t, raw_events, clock=clock)
                        if rss_fetcher is None and idx < len(norm_tickers):
                            time.sleep(0.4)
                    except Exception as exc:
                        refresh_issues.append(
                            {"ticker": t, "stage": "yahoo_rss", "reason": f"{type(exc).__name__}: {exc}"}
                        )
                        rss_stats_by_ticker[t] = {
                            "ticker": t,
                            "added_pending_count": 0,
                            "filtered_noise_count": 0,
                            "duplicates_skipped": 0,
                        }

        # --- Phase 2: 确定性财务/公告 Diff ---
        emit("detect", f"对 {len(norm_tickers)} 家标的执行确定性财务与公告增量对比")
        delta_results: list[dict[str, Any]] = []
        bundles_by_ticker: dict[str, dict[str, Any]] = {}
        pending_baselines: list[tuple[str, dict[str, Any]]] = []
        committed_baselines: list[str] = []
        eff_as_of = as_of_date or (clock.today() if clock is not None else None)
        for t in norm_tickers:
            bundle = gather_ticker_dossier_inputs(config, t, include_owner_notes=False)
            if clock is not None and clock.is_virtual and eff_as_of is not None:
                bundle = _filter_bundle_pit(bundle, eff_as_of.isoformat())
            bundles_by_ticker[t] = bundle
            prev_base = load_baseline(config, t)
            dr = detect_ticker_deltas(bundle, prev_base, as_of_date=eff_as_of, clock=clock)
            delta_results.append(dr)
            if prev_base is None or commit_baseline:
                pending_baselines.append((t, dr["current_snapshot"]))
                committed_baselines.append(t)

        # --- Phase 3: 分级 AI 撞针与预算门控复核 ---
        event_triage_by_ticker: dict[str, dict[str, Any]] = {}
        kill_eval_by_ticker: dict[str, dict[str, Any]] = {}
        usage_chunks: list[dict[str, Any]] = []

        if with_ai:
            active_llm = llm_client
            for dr in delta_results:
                t = dr["ticker"]
                pol = policy_by_ticker[t]
                bundle = bundles_by_ticker[t]

                # 3A. 事件收件箱批量初筛（无 pending 事件时 0 Token 跳过；单标的故障隔离）
                try:
                    tr_res = triage_pending_events_for_ticker(
                        config,
                        active_llm,
                        ticker=t,
                        bundle=bundle,
                        policy_entry=pol,
                        max_batch_size=max_events_per_ticker,
                        force_no_escalate=force_no_escalate,
                        output_lang=resolved_lang,
                    )
                    event_triage_by_ticker[t] = tr_res
                    usage_chunks.append(tr_res.get("llm_usage") or {})
                except Exception as exc:
                    logger.warning("[tracker:event_triage] %s failed: %s: %s", t, type(exc).__name__, exc)
                    refresh_issues.append(
                        {"ticker": t, "stage": "event_triage", "reason": f"{type(exc).__name__}: {exc}"}
                    )
                    event_triage_by_ticker[t] = {
                        "ticker": t,
                        "tier": pol.get("tier", "watchlist"),
                        "pending_before": 0,
                        "triaged_count": 0,
                        "remaining_pending": 0,
                        "verdict_counts": {"NO_IMPACT": 0, "REINFORCES": 0, "CHALLENGES": 0},
                        "challenges": [],
                        "reinforces": [],
                        "escalated": False,
                        "escalation_gate_reason": f"Error: {type(exc).__name__}",
                        "auditor_verdict": None,
                        "llm_usage": {},
                    }

                # 3B. 财务/公告实质异动红线评估（同样受标的优先级门控与单标的故障隔离约束）
                if dr["has_material_delta"]:
                    allowed_esc, _ = should_escalate_ticker(pol, bundle.get("valuation_snapshot"))
                    do_esc = allowed_esc and not force_no_escalate
                    try:
                        if active_llm is None:
                            req_creds = ["LLM_TRIAGE", "LLM_AUDITOR"] if do_esc else ["LLM_TRIAGE"]
                            config.require_credentials(req_creds)
                            active_llm = LlmClient(config)
                        emit("kill_check", f"Checking kill criteria for {t} (allow_escalate={do_esc})")
                        ke_res = evaluate_kill_criteria_with_llm(
                            active_llm,
                            ticker=t,
                            archetype=dr["archetype"],
                            delta_result=dr,
                            knowledge=bundle.get("knowledge"),
                            escalate_on_alert=do_esc,
                            output_lang=resolved_lang,
                        )
                        kill_eval_by_ticker[t] = ke_res
                        usage_chunks.append(ke_res.get("llm_usage") or {})
                    except Exception as exc:
                        logger.warning("[tracker:kill_eval] %s failed: %s: %s", t, type(exc).__name__, exc)
                        refresh_issues.append(
                            {"ticker": t, "stage": "kill_eval", "reason": f"{type(exc).__name__}: {exc}"}
                        )

        # --- Phase 4: 合并财务异动与动态 CHALLENGES 事件沿 Theme 枢纽跨公司传导 ---
        combined_triggers: list[dict[str, Any]] = []
        for dr in delta_results:
            t = dr["ticker"]
            tr = event_triage_by_ticker.get(t) or {}
            challenges = tr.get("challenges") or []
            if not challenges:
                combined_triggers.append(dr)
                continue
            extra_sigs = [
                {
                    "category": "dynamic_event",
                    "severity": "CRITICAL"
                    if (c.get("triage_result") or {}).get("severity") == "CRITICAL"
                    else "WARNING",
                    "title": f"动态事件挑战假设: {c.get('title')}",
                    "detail": (c.get("triage_result") or {}).get("rationale") or "",
                }
                for c in challenges
            ]
            merged_sev = dr["max_severity"]
            if any(s["severity"] == "CRITICAL" for s in extra_sigs):
                merged_sev = "CRITICAL"
            elif merged_sev not in ("WARNING", "CRITICAL"):
                merged_sev = "WARNING"
            combined_triggers.append(
                {
                    **dr,
                    "max_severity": merged_sev,
                    "signals": list(dr["signals"]) + extra_sigs,
                }
            )

        links_doc = load_evidence_links(config)
        ripples = propagate_theme_ripples(combined_triggers, links_doc)

        # --- Phase 5: 汇总落盘与同步 Obsidian ---
        llm_usage = _merge_usage_dicts(usage_chunks)
        generated_at = format_utc_iso(clock.now_utc()) if clock is not None else utc_now_iso()
        local_tz, _ = resolve_timezone(config=config)
        now_local = clock.now_utc().astimezone(local_tz) if clock is not None else datetime.now(local_tz)
        date_prefix = eff_as_of.strftime("%Y_%m_%d") if eff_as_of else now_local.strftime("%Y_%m_%d")
        date_label = eff_as_of.isoformat() if eff_as_of else now_local.strftime("%Y-%m-%d")
        time_suffix = now_local.strftime("%H%M%S")

        report_md = render_tracking_report_markdown(
            generated_at=generated_at,
            tickers=norm_tickers,
            policy_by_ticker=policy_by_ticker,
            rss_stats_by_ticker=rss_stats_by_ticker,
            delta_results=delta_results,
            event_triage_by_ticker=event_triage_by_ticker,
            kill_eval_by_ticker=kill_eval_by_ticker,
            ripples=ripples,
            refresh_issues=refresh_issues,
            llm_usage=llm_usage,
            output_lang=resolved_lang,
            paused_tickers_skipped=paused_tickers_skipped if not tickers else [],
            report_date_label=date_label,
        )

        # AI 撞针与报告生成全部完成后再正式提交基线
        for t, snap_to_save in pending_baselines:
            save_baseline(config, t, snap_to_save)

        run_dir = create_run_dir(config, "dynamic_tracker")
        report_md_path = run_dir / "tracking_report.md"
        report_md_path.write_text(report_md, encoding="utf-8")

        challenged_tickers = sorted(
            t for t, tr in event_triage_by_ticker.items() if tr.get("challenges")
        )
        material_delta_tickers = sorted(
            r["ticker"] for r in delta_results if r.get("has_material_delta")
        )
        escalated_tickers = sorted(
            {
                t
                for t in norm_tickers
                if (event_triage_by_ticker.get(t) or {}).get("escalated")
                or (kill_eval_by_ticker.get(t) or {}).get("escalated")
            }
        )

        briefings_dir = config.data_dir / "05_briefings"
        if is_subset_run:
            subset_name = (
                f"dynamic_tracker_subset_{'_'.join(norm_tickers)}.md"
                if len(norm_tickers) <= 3
                else f"dynamic_tracker_subset_{len(norm_tickers)}tickers.md"
            )
            obsidian_path = briefings_dir / subset_name
        else:
            obsidian_path = briefings_dir / "dynamic_tracker_latest.md"
        archive_path = _build_tracker_archive_path(
            briefings_dir,
            date_prefix=date_prefix,
            time_suffix=time_suffix,
            norm_tickers=norm_tickers,
            is_subset_run=is_subset_run,
            challenged_tickers=challenged_tickers,
            material_delta_tickers=material_delta_tickers,
        )

        data_payload = {
            "schema_version": "1.0.0",
            "generated_at": generated_at,
            "output_lang": resolved_lang,
            "briefing_name": archive_path.name,
            "obsidian_tracker_md": str(obsidian_path),
            "obsidian_tracker_archive_md": str(archive_path),
            "is_subset_run": is_subset_run,
            "tickers": norm_tickers,
            "paused_tickers_skipped": paused_tickers_skipped if not tickers else [],
            "archived_tickers_skipped": archived_tickers_skipped if not tickers else [],
            "excluded_tickers_skipped": excluded_tickers_skipped if not tickers else [],
            "policy_sync_added": sync_res["added_tickers"],
            "policy_by_ticker": policy_by_ticker,
            "rss_stats_by_ticker": rss_stats_by_ticker,
            "delta_results": delta_results,
            "event_triage_by_ticker": event_triage_by_ticker,
            "kill_eval_by_ticker": kill_eval_by_ticker,
            "theme_ripples": ripples,
            "refresh_issues": refresh_issues,
            "challenged_tickers": challenged_tickers,
            "escalated_tickers": escalated_tickers,
            "committed_baselines": committed_baselines,
            "llm_usage": llm_usage,
        }
        data_json_path = run_dir / "tracking_data.json"
        data_json_path.write_text(
            json.dumps(data_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        _atomic_write_text(obsidian_path, report_md)
        _atomic_write_text(archive_path, report_md)

        total_noise = sum(
            int(s.get("filtered_noise_count") or 0) for s in rss_stats_by_ticker.values()
        )
        total_triaged = sum(
            int(tr.get("triaged_count") or 0) for tr in event_triage_by_ticker.values()
        )
        total_decision_fast_dropped = sum(
            int(((tr.get("decision_gate") or {}).get("fast_dropped")) or 0)
            for tr in event_triage_by_ticker.values()
        )
        msg = (
            f"tickers={len(norm_tickers)}, triaged={total_triaged}, "
            f"decision_fast_dropped={total_decision_fast_dropped}, noise_filtered={total_noise}, "
            f"challenged={len(challenged_tickers)}, escalated={len(escalated_tickers)}, "
            f"ripples={len(ripples)}, llm_calls={llm_usage['total_calls']}"
        )
        finish_pipeline_run(
            config,
            run_id,
            "success",
            records_written=total_triaged + len(committed_baselines) + 1,
            message=msg,
        )
        emit("done", msg)
        return {
            "run_id": run_id,
            "status": "success",
            "is_subset_run": is_subset_run,
            "tickers": norm_tickers,
            "paused_tickers_skipped": paused_tickers_skipped if not tickers else [],
            "archived_tickers_skipped": archived_tickers_skipped if not tickers else [],
            "excluded_tickers_skipped": excluded_tickers_skipped if not tickers else [],
            "triaged_events_total": total_triaged,
            "filtered_noise_total": total_noise,
            "challenged_tickers": challenged_tickers,
            "escalated_tickers": escalated_tickers,
            "theme_ripples_count": len(ripples),
            "refresh_issues_count": len(refresh_issues),
            "refresh_issues": refresh_issues,
            "llm_usage": llm_usage,
            "briefing_name": archive_path.name,
            "run_dir": str(run_dir),
            "tracking_report_md": str(report_md_path),
            "tracking_data_json": str(data_json_path),
            "obsidian_tracker_md": str(obsidian_path),
            "obsidian_tracker_archive_md": str(archive_path),
        }
    except Exception as exc:
        finish_pipeline_run(
            config,
            run_id,
            "failed",
            records_written=0,
            message=f"{type(exc).__name__}: {exc}",
        )
        raise
