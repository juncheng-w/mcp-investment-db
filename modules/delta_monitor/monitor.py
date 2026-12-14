"""delta_monitor 主调度器：批量检测异动、沿 Theme 双链传导、按需 AI 红线核查并同步 Obsidian。"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import date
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
from modules.qualitative_curator.llm_client import LlmClient
from modules.qualitative_curator.locale import normalize_output_lang, resolve_output_lang

from .detector import (
    DeltaMonitorError,
    detect_ticker_deltas,
    load_baseline,
    propagate_theme_ripples,
    save_baseline,
)
from .evaluator import evaluate_kill_criteria_with_llm

ProgressCallback = Callable[[str, str], None]

_SEV_BADGE_ZH = {
    "CRITICAL": "🔴 CRITICAL",
    "WARNING": "🟠 WARNING",
    "INFO": "🔵 INFO",
    "NONE": "🟢 无实质变化",
}

_SEV_BADGE_EN = {
    "CRITICAL": "CRITICAL",
    "WARNING": "WARNING",
    "INFO": "INFO",
    "NONE": "NONE",
}

_KILL_BADGE_ZH = {
    "TRIGGERED": "🔴 已触及 (TRIGGERED)",
    "APPROACHING": "🟠 逼近红线 (APPROACHING)",
    "SAFE": "🟢 安全 (SAFE)",
    "INSUFFICIENT_DATA": "⚪ 数据不足 (INSUFFICIENT_DATA)",
}

_KILL_BADGE_EN = {
    "TRIGGERED": "TRIGGERED",
    "APPROACHING": "APPROACHING",
    "SAFE": "SAFE",
    "INSUFFICIENT_DATA": "INSUFFICIENT_DATA",
}


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def render_delta_report_markdown(
    *,
    generated_at: str,
    ticker_results: list[dict[str, Any]],
    ripples: list[dict[str, Any]],
    ai_evaluations: dict[str, dict[str, Any]],
    committed_baselines: list[str],
    output_lang: str = "en",
) -> str:
    """Render holding-period delta and falsification monitor report in Markdown (en/zh)."""
    lang = normalize_output_lang(output_lang)
    any_material = any(r["has_material_delta"] for r in ticker_results)
    ticker_links = ", ".join(
        f"[[04_owner_notes/{r['ticker']}|{r['ticker']}]]" for r in ticker_results
    )

    if lang == "zh":
        lines = [
            "# 持有期增量异动与证伪红线监控（Delta Monitor）",
            "",
            f"- **巡检时间**：`{generated_at}` | **导航**：[[README|Vault 首页]] · [[03_curated_kb/evidence_links_readable|全局双链总索引]]",
            f"- **巡检标的**：{ticker_links}",
            f"- **总体状态**：{'⚠️ 检测到实质性异动或预警信号，请重点复核下方条目' if any_material else '✅ 无实质性基线变化（已自动过滤日常股价噪音，0 AI Token 消耗）'}",
            f"- **本次已更新基线**：{', '.join(f'`{t}`' for t in committed_baselines) if committed_baselines else '无（保留旧基线直至手动确认）'}",
            "",
            "---",
            "",
            "## 1. 巡检总览看板",
            "",
            "| 标的 | 原型 | 检测模式 | 最高级别 | 异动条数 (实质) | 导航 |",
            "| :--- | :--- | :---: | :---: | :---: | :--- |",
        ]

        for r in ticker_results:
            t = r["ticker"]
            mode_zh = "首次建基线" if r["mode"] == "initial_baseline" else "增量对比"
            lines.append(
                f"| **[[04_owner_notes/{t}|{t}]]** | `{r['archetype']}` | {mode_zh} | "
                f"{_SEV_BADGE_ZH.get(r['max_severity'], r['max_severity'])} | "
                f"{r['signals_count']} ({r['material_signals_count']}) | "
                f"[[03_curated_kb/{t}/knowledge_readable|定性档案]] · [[03_curated_kb/{t}/backlinks|双链]] |"
            )

        lines.extend(["", "---", "", "## 2. Theme 枢纽跨公司传导预警（Backlink Ripples）"])
        if not ripples:
            lines.append("- 本次巡检未触发跨公司主题传导预警。")
        else:
            for rp in ripples:
                lines.append(
                    f"- **⚠️ [[04_owner_notes/{rp['trigger_ticker']}|{rp['trigger_ticker']}]]**（`{rp['trigger_severity']}`：{rp['trigger_summary']}）  \n"
                    f"  ↳ 经由中继枢纽 [[03_curated_kb/evidence_links_readable#{rp['via_theme']}|{rp['via_theme']}]] "
                    f"波及关联标的 **[[04_owner_notes/{rp['affected_ticker']}|{rp['affected_ticker']}]]** "
                    f"（关联节点 `{rp['affected_anchor']}` / 关系 `{rp['affected_relation']}`）  \n"
                    f"  传导依据：{rp['affected_rationale']}"
                )

        lines.extend(["", "---", "", "## 3. 逐标的增量异动与红线核查明细"])
        for r in ticker_results:
            t = r["ticker"]
            lines.append(f"### [[04_owner_notes/{t}|{t}]] — {_SEV_BADGE_ZH.get(r['max_severity'], r['max_severity'])}")
            if not r["signals"]:
                lines.append("- ✅ 相比既有基线无实质性新公告、无关键财务跳变、无新增自主内部人交易。")
            else:
                for s in r["signals"]:
                    lines.append(f"- **[{s['severity']}] {s['title']}**：{s['detail']}")

            ev = ai_evaluations.get(t)
            if ev and ev.get("evaluations"):
                tier_label = "Triage 初筛 → Auditor 升级复核" if ev.get("escalated") else "Triage 轻量初筛"
                lines.append(
                    f"\n**证伪红线评估（{tier_label} · `{ev.get('model')}`）**：{ev.get('overall_risk_note')}"
                )
                for chk in ev["evaluations"]:
                    lines.append(
                        f"- {_KILL_BADGE_ZH.get(chk['status'], chk['status'])} **{chk['metric_or_event']}**（阈值：`{chk['threshold']}`）：{chk['evidence_note']}"
                    )
            lines.append("")

        return "\n".join(lines)

    lines = [
        "# Holding-Period Delta & Falsification Monitor",
        "",
        f"- **Checked At**: `{generated_at}` | **Links**: [[README|Vault Home]] · [[03_curated_kb/evidence_links_readable|Evidence Graph Index]]",
        f"- **Tickers**: {ticker_links}",
        f"- **Overall Status**: {'[ALERT] Material fundamental or filing deltas detected; review highlighted items below' if any_material else '[OK] No material baseline changes (routine price noise filtered, 0 AI tokens)'}",
        f"- **Committed Baselines**: {', '.join(f'`{t}`' for t in committed_baselines) if committed_baselines else 'None (prior baselines retained until confirmed)'}",
        "",
        "---",
        "",
        "## 1. Summary Matrix",
        "",
        "| Ticker | Archetype | Mode | Max Severity | Signals (Material) | Links |",
        "| :--- | :--- | :---: | :---: | :---: | :--- |",
    ]

    for r in ticker_results:
        t = r["ticker"]
        mode_en = "Initial Baseline" if r["mode"] == "initial_baseline" else "Incremental Diff"
        lines.append(
            f"| **[[04_owner_notes/{t}|{t}]]** | `{r['archetype']}` | {mode_en} | "
            f"`{_SEV_BADGE_EN.get(r['max_severity'], r['max_severity'])}` | "
            f"{r['signals_count']} ({r['material_signals_count']}) | "
            f"[[03_curated_kb/{t}/knowledge_readable|Qualitative]] · [[03_curated_kb/{t}/backlinks|Backlinks]] |"
        )

    lines.extend(["", "---", "", "## 2. Cross-Company Theme Ripples"])
    if not ripples:
        lines.append("- No cross-company theme propagation alerts triggered.")
    else:
        for rp in ripples:
            lines.append(
                f"- **[ALERT] [[04_owner_notes/{rp['trigger_ticker']}|{rp['trigger_ticker']}]]** (`{rp['trigger_severity']}`: {rp['trigger_summary']})  \n"
                f"  -> Via hub [[03_curated_kb/evidence_links_readable#{rp['via_theme']}|{rp['via_theme']}]] "
                f"affecting **[[04_owner_notes/{rp['affected_ticker']}|{rp['affected_ticker']}]]** "
                f"(anchor `{rp['affected_anchor']}` / relation `{rp['affected_relation']}`)  \n"
                f"  Rationale: {rp['affected_rationale']}"
            )

    lines.extend(["", "---", "", "## 3. Per-Ticker Delta & Kill-Criteria Details"])
    for r in ticker_results:
        t = r["ticker"]
        lines.append(f"### [[04_owner_notes/{t}|{t}]] — `{_SEV_BADGE_EN.get(r['max_severity'], r['max_severity'])}`")
        if not r["signals"]:
            lines.append("- No material new SEC filings, financial step-changes, or discretionary insider trades relative to baseline.")
        else:
            for s in r["signals"]:
                lines.append(f"- **[{s['severity']}] {s['title']}**: {s['detail']}")

        ev = ai_evaluations.get(t)
        if ev and ev.get("evaluations"):
            tier_label = "Triage -> Auditor Escalation" if ev.get("escalated") else "Triage Check"
            lines.append(
                f"\n**Falsification Assessment ({tier_label} · `{ev.get('model')}`)**: {ev.get('overall_risk_note')}"
            )
            for chk in ev["evaluations"]:
                lines.append(
                    f"- `{_KILL_BADGE_EN.get(chk['status'], chk['status'])}` **{chk['metric_or_event']}** (threshold: `{chk['threshold']}`): {chk['evidence_note']}"
                )
        lines.append("")

    return "\n".join(lines)


def run_delta_monitor(
    config: AppConfig,
    tickers: list[str],
    *,
    with_ai: bool = False,
    escalate_on_alert: bool = True,
    commit_baseline: bool = False,
    llm_client: LlmClient | None = None,
    as_of_date: date | None = None,
    output_lang: str | None = None,
    progress_cb: ProgressCallback | None = None,
) -> dict[str, Any]:
    """
    执行 Stage 6 持有期增量监控：
      - 默认纯确定性零 Token 对比；
      - 当 with_ai=True 且某标的检出实质性异动（WARNING/CRITICAL）时，先由轻量 Triage 模型（默认 fast）核查 Kill Criteria；
        仅在检出 APPROACHING/TRIGGERED 且 escalate_on_alert=True 时升级 Auditor 模型复核；
      - 首次运行自动落盘基线；后续运行仅在 commit_baseline=True 时推进新基线（防止未复核异动被静默吞掉）。
    """
    if not tickers:
        raise DeltaMonitorError("tickers 列表不能为空")

    logger = get_logger("delta_monitor")
    resolved_lang = resolve_output_lang(config, explicit=output_lang)
    init_workspace(config)
    norm_tickers = [validate_ticker(t) for t in tickers]

    run_ticker = norm_tickers[0] if len(norm_tickers) == 1 else None
    run_id = start_pipeline_run(config, "delta_monitor", ticker=run_ticker)

    def emit(stage: str, msg: str) -> None:
        logger.info("[%s] %s", stage, msg)
        if progress_cb is not None:
            progress_cb(stage, msg)

    try:
        ticker_results: list[dict[str, Any]] = []
        bundles_by_ticker: dict[str, dict[str, Any]] = {}
        committed_baselines: list[str] = []

        emit("detect", f"开始对 {len(norm_tickers)} 家标的执行确定性增量对比")
        for t in norm_tickers:
            bundle = gather_ticker_dossier_inputs(config, t)
            bundles_by_ticker[t] = bundle
            prev_base = load_baseline(config, t)
            res = detect_ticker_deltas(bundle, prev_base, as_of_date=as_of_date)
            ticker_results.append(res)

            # 首次运行自动建立基线；已有基线时仅在显式 commit_baseline=True 时推进
            if prev_base is None or commit_baseline:
                save_baseline(config, t, res["current_snapshot"])
                committed_baselines.append(t)

        # ADR-010: 沿 Theme 枢纽计算跨公司反链传导预警
        links_doc = load_evidence_links(config)
        ripples = propagate_theme_ripples(ticker_results, links_doc)

        # 按需调用分级 AI 核查证伪红线（无实质异动 0 Token 跳过；有异动先 Triage，仅预警时升级 Auditor）
        ai_evaluations: dict[str, dict[str, Any]] = {}
        if with_ai:
            targets = [r for r in ticker_results if r["has_material_delta"]]
            if targets:
                if llm_client is None:
                    req_creds = ["LLM_TRIAGE", "LLM_AUDITOR"] if escalate_on_alert else ["LLM_TRIAGE"]
                    config.require_credentials(req_creds)
                    llm_client = LlmClient(config)
                for r in targets:
                    t = r["ticker"]
                    emit("ai_kill_check", f"调用 Triage 模型对照 {t} 证伪红线进行初筛核查")
                    ev = evaluate_kill_criteria_with_llm(
                        llm_client,
                        ticker=t,
                        archetype=r["archetype"],
                        delta_result=r,
                        knowledge=bundles_by_ticker[t].get("knowledge"),
                        escalate_on_alert=escalate_on_alert,
                        output_lang=resolved_lang,
                    )
                    if ev.get("escalated"):
                        emit("ai_kill_escalate", f"{t} 检出红线预警，已升级 Auditor ({ev.get('auditor_model')}) 复核")
                    ai_evaluations[t] = ev

        # 汇总本次监控各层 LLM 消耗（0 调用时均为 0）
        agg_by_tier: dict[str, dict[str, Any]] = {}
        total_calls = 0
        total_prompt_tokens = 0
        total_completion_tokens = 0
        for ev in ai_evaluations.values():
            u = ev.get("llm_usage") or {}
            total_calls += int(u.get("total_calls") or 0)
            total_prompt_tokens += int(u.get("total_prompt_tokens") or 0)
            total_completion_tokens += int(u.get("total_completion_tokens") or 0)
            for t_name, t_stats in (u.get("by_tier") or {}).items():
                slot = agg_by_tier.setdefault(
                    t_name, {"calls": 0, "models": [], "prompt_tokens": 0, "completion_tokens": 0}
                )
                slot["calls"] += int(t_stats.get("calls") or 0)
                for m in t_stats.get("models") or []:
                    if m not in slot["models"]:
                        slot["models"].append(m)
                slot["prompt_tokens"] += int(t_stats.get("prompt_tokens") or 0)
                slot["completion_tokens"] += int(t_stats.get("completion_tokens") or 0)
        llm_usage = {
            "total_calls": total_calls,
            "total_prompt_tokens": total_prompt_tokens,
            "total_completion_tokens": total_completion_tokens,
            "by_tier": agg_by_tier,
        }
        escalated_tickers = sorted(t for t, ev in ai_evaluations.items() if ev.get("escalated"))

        generated_at = utc_now_iso()
        report_md = render_delta_report_markdown(
            generated_at=generated_at,
            ticker_results=ticker_results,
            ripples=ripples,
            ai_evaluations=ai_evaluations,
            committed_baselines=committed_baselines,
            output_lang=resolved_lang,
        )

        # 写入隔离运行目录 runs/ 与同步 Obsidian 视图 data/05_briefings/delta_monitor_latest.md
        run_dir = create_run_dir(config, "delta_monitor")
        report_md_path = run_dir / "delta_report.md"
        report_md_path.write_text(report_md, encoding="utf-8")

        data_payload = {
            "schema_version": "1.0.0",
            "generated_at": generated_at,
            "output_lang": resolved_lang,
            "tickers": norm_tickers,
            "committed_baselines": committed_baselines,
            "ticker_results": ticker_results,
            "theme_ripples": ripples,
            "ai_evaluations": ai_evaluations,
            "escalated_tickers": escalated_tickers,
            "llm_usage": llm_usage,
        }
        data_json_path = run_dir / "delta_data.json"
        data_json_path.write_text(
            json.dumps(data_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        obsidian_path = config.data_dir / "05_briefings" / "delta_monitor_latest.md"
        _atomic_write_text(obsidian_path, report_md)

        total_material = sum(r["material_signals_count"] for r in ticker_results)
        msg = (
            f"tickers={len(norm_tickers)}, material_signals={total_material}, "
            f"ripples={len(ripples)}, ai_checked={len(ai_evaluations)}"
        )
        finish_pipeline_run(
            config, run_id, "success", records_written=len(committed_baselines) + 1, message=msg
        )
        emit("done", msg)
        return {
            "run_id": run_id,
            "status": "success",
            "tickers": norm_tickers,
            "material_signals_total": total_material,
            "theme_ripples_count": len(ripples),
            "ai_checked_tickers": sorted(ai_evaluations.keys()),
            "escalated_tickers": escalated_tickers,
            "llm_usage": llm_usage,
            "committed_baselines": committed_baselines,
            "run_dir": str(run_dir),
            "delta_report_md": str(report_md_path),
            "delta_data_json": str(data_json_path),
            "obsidian_delta_md": str(obsidian_path),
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
