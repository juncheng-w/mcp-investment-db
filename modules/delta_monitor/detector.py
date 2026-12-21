"""确定性增量变化检测器、基线快照管理与 ADR-010 Theme 中继反链传导引擎（零 AI）。"""

from __future__ import annotations

import json
import os
from datetime import date
from pathlib import Path
from typing import Any

from modules.briefing_engine.confidence import estimate_upcoming_catalysts
from modules.core_store import AppConfig
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text, file_lock
from modules.virtual_clock import ClockProtocol, format_utc_iso


def merge_llm_usage_dicts(usages: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合多个子任务的 LLM 用量字典，完整保留 by_tier、by_model 与 cached/peak/offpeak 明细。"""
    by_tier: dict[str, dict[str, Any]] = {}
    by_model: dict[str, dict[str, Any]] = {}
    total_calls = 0
    total_prompt = 0
    total_cached = 0
    total_completion = 0
    _model_int_keys = (
        "calls",
        "prompt_tokens",
        "cached_tokens",
        "completion_tokens",
        "peak_calls",
        "peak_prompt_tokens",
        "peak_cached_tokens",
        "peak_completion_tokens",
        "offpeak_calls",
        "offpeak_prompt_tokens",
        "offpeak_cached_tokens",
        "offpeak_completion_tokens",
    )
    for u in usages:
        if not u:
            continue
        total_calls += int(u.get("total_calls") or 0)
        total_prompt += int(u.get("total_prompt_tokens") or 0)
        total_cached += int(u.get("total_cached_tokens") or 0)
        total_completion += int(u.get("total_completion_tokens") or 0)
        for tier_name, stats in (u.get("by_tier") or {}).items():
            if not isinstance(stats, dict):
                continue
            slot = by_tier.setdefault(
                tier_name,
                {"calls": 0, "models": [], "prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0},
            )
            slot["calls"] += int(stats.get("calls") or 0)
            for m in stats.get("models") or []:
                if m not in slot["models"]:
                    slot["models"].append(m)
            slot["prompt_tokens"] += int(stats.get("prompt_tokens") or 0)
            slot["cached_tokens"] += int(stats.get("cached_tokens") or 0)
            slot["completion_tokens"] += int(stats.get("completion_tokens") or 0)
        for m_tag, ms in (u.get("by_model") or {}).items():
            if not isinstance(ms, dict):
                continue
            m_slot = by_model.setdefault(m_tag, {k: 0 for k in _model_int_keys})
            for k in _model_int_keys:
                m_slot[k] += int(ms.get(k) or 0)
    return {
        "total_calls": total_calls,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "total_completion_tokens": total_completion,
        "by_tier": by_tier,
        "by_model": by_model,
    }

# 确定性异动触发阈值（透明可审计，避免日常微幅波动造成噪音轰炸）
THRESHOLDS = {
    "margin_shift_pct": 0.025,       # 单季毛利率/营业利润率环比变化 >= 2.5 个百分点
    "dio_shift_days": 15.0,          # 单季存货周转天数变化 >= 15 天
    "capex_to_dep_shift": 0.50,      # 单季 CapEx/折旧比变化 >= 0.50x
    "nd_ebitda_shift": 0.50,         # Net Debt/EBITDA 变化 >= 0.50x
    "rpo_change_pct": 0.10,          # RPO 变化 >= 10%
    "val_pctile_shift": 0.15,        # 历史估值分位变化 >= 15 个百分点
    "high_leverage_warn": 3.50,      # Net Debt/EBITDA >= 3.5x 预警线
    "low_int_cov_warn": 3.50,        # 利息覆盖 <= 3.5x 预警线
}


class DeltaMonitorError(RuntimeError):
    """持有期异动监控业务异常。"""


def baseline_path_for(config: AppConfig, ticker: str) -> Path:
    return config.curated_kb_dir / ticker / "monitor_baseline.json"


def load_baseline(config: AppConfig, ticker: str) -> dict[str, Any] | None:
    path = baseline_path_for(config, ticker)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise DeltaMonitorError(f"基线文件损坏 ({path}): {exc}") from exc
    if not isinstance(data, dict) or data.get("ticker") != ticker:
        raise DeltaMonitorError(f"基线文件结构不合法 ({path})")
    return data


def save_baseline(config: AppConfig, ticker: str, snapshot: dict[str, Any]) -> Path:
    path = baseline_path_for(config, ticker)
    content = json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n"
    with file_lock(path.parent / ".baseline.lock"):
        atomic_write_text(path, content)
    return path


def build_ticker_snapshot(
    bundle: dict[str, Any],
    *,
    as_of_date: date | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """从四层数据库聚合结果中抽取确定性状态快照，用于基线存档与后续 Diff。"""
    ticker = bundle["ticker"]
    manifest = bundle.get("manifest") or {}
    ok_arts = [a for a in manifest.get("artifacts", []) if a.get("status") == "ok"]
    artifact_ids = sorted(
        a["artifact_id"]
        for a in ok_arts
        if a.get("doc_type") in ("sec_10k", "sec_10q", "sec_8k", "sec_def14a", "manual_transcript")
    )
    high_priority_artifact_ids = sorted(
        a["artifact_id"]
        for a in ok_arts
        if a.get("doc_type") in ("sec_10k", "sec_10q", "manual_transcript")
        or str(a.get("artifact_id") or "").startswith(
            ("sec_10k", "sec_10q", "sec_20f", "sec_40f", "manual_transcript")
        )
    )

    ann = (bundle.get("annuals") or [None])[0]
    qtrs = bundle.get("quarterlies") or []
    latest_q = qtrs[0] if len(qtrs) >= 1 else None
    prev_q = qtrs[1] if len(qtrs) >= 2 else None
    snap = bundle.get("valuation_snapshot") or {}
    rpo = bundle.get("latest_rpo") or {}
    pa = bundle.get("period_alignment") or {}
    kb = bundle.get("knowledge") or {}

    trades = bundle.get("insider_trades") or []
    trade_uids = sorted(str(t["trade_uid"]) for t in trades if t.get("trade_uid"))

    def _q_metrics(row: dict[str, Any] | None) -> dict[str, Any] | None:
        if row is None:
            return None
        return {
            "fiscal_year": row.get("fiscal_year"),
            "fiscal_period": row.get("fiscal_period"),
            "period_end_date": row.get("period_end_date"),
            "revenue": row.get("revenue"),
            "gross_margin": row.get("gross_margin"),
            "operating_margin": row.get("operating_margin"),
            "capex": row.get("capex"),
            "capex_to_dep": row.get("capex_to_dep"),
            "fcf_ex_sbc": row.get("fcf_ex_sbc"),
            "dio": row.get("dio"),
            "net_debt_to_ebitda": row.get("net_debt_to_ebitda"),
            "interest_coverage": row.get("interest_coverage"),
        }

    eff_date = as_of_date or (clock.today() if clock is not None else None)
    return {
        "schema_version": "1.0.0",
        "ticker": ticker,
        "archetype": (bundle.get("company") or {}).get("archetype"),
        "captured_at": format_utc_iso(clock.now_utc()) if clock is not None else utc_now_iso(),
        "artifact_ids": artifact_ids,
        "high_priority_artifact_ids": high_priority_artifact_ids,
        "insider_trade_uids": trade_uids,
        "latest_annual_end": ann.get("period_end_date") if ann else None,
        "latest_annual_metrics": {
            "fiscal_year": ann.get("fiscal_year"),
            "roic": ann.get("roic"),
            "net_debt_to_ebitda": ann.get("net_debt_to_ebitda"),
            "interest_coverage": ann.get("interest_coverage"),
            "capex_to_dep": ann.get("capex_to_dep"),
            "fcf_ex_sbc": ann.get("fcf_ex_sbc"),
        }
        if ann
        else None,
        "latest_quarter": _q_metrics(latest_q),
        "prior_quarter": _q_metrics(prev_q),
        "ttm_fcf_ex_sbc": pa.get("ttm_fcf_ex_sbc"),
        "latest_rpo": {
            "rpo_backlog": rpo.get("rpo_backlog"),
            "period_end_date": rpo.get("period_end_date"),
        }
        if rpo
        else None,
        "valuation": {
            "snapshot_date": snap.get("snapshot_date"),
            "price": snap.get("price"),
            "pb": snap.get("pb"),
            "pb_hist_percentile": snap.get("pb_hist_percentile"),
            "ev_ebitda": snap.get("ev_ebitda"),
            "ev_ebitda_hist_percentile": snap.get("ev_ebitda_hist_percentile"),
            "fcf_yield_ex_sbc": snap.get("fcf_yield_ex_sbc"),
        }
        if snap
        else None,
        "knowledge_updated_at": kb.get("updated_at"),
        "upcoming_catalysts": estimate_upcoming_catalysts(bundle, as_of_date=eff_date, clock=clock),
    }


def _severity_rank(sev: str) -> int:
    return {"INFO": 1, "WARNING": 2, "CRITICAL": 3}.get(sev, 0)


def detect_ticker_deltas(
    bundle: dict[str, Any],
    baseline: dict[str, Any] | None,
    *,
    as_of_date: date | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """
    核心确定性 Diff 引擎：
      - 若无历史基线（首次监控）：建立基线并执行最新两季 QoQ 内部变动 + 杠杆红线体检；
      - 若有历史基线：逐项对比新增公告、新增 Form 4 自主交易、指标跳变与估值分位迁移。
    """
    current = build_ticker_snapshot(bundle, as_of_date=as_of_date, clock=clock)
    ticker = current["ticker"]
    signals: list[dict[str, Any]] = []

    def add_sig(category: str, severity: str, title: str, detail: str) -> None:
        signals.append(
            {
                "category": category,
                "severity": severity,
                "title": title,
                "detail": detail,
            }
        )

    is_initial = baseline is None

    if not is_initial:
        # 1. 新增 SEC 公告或手工电话会底稿
        prev_arts = set(baseline.get("artifact_ids") or [])
        new_arts = [aid for aid in current["artifact_ids"] if aid not in prev_arts]
        if new_arts:
            curr_high = set(current.get("high_priority_artifact_ids") or [])
            has_major = any(
                aid in curr_high
                or aid.startswith(("sec_10k", "sec_10q", "sec_20f", "sec_40f", "manual_transcript"))
                for aid in new_arts
            )
            add_sig(
                "new_filings",
                "WARNING" if has_major else "INFO",
                f"新增 {len(new_arts)} 份一手披露/底稿",
                "新入库文档: " + ", ".join(new_arts[:8]),
            )

        # 2. 新增 Form 4 内部人交易（重点区分自主买卖 vs 10b5-1）
        prev_uids = set(baseline.get("insider_trade_uids") or [])
        new_trades = [
            t
            for t in (bundle.get("insider_trades") or [])
            if t.get("trade_uid") and str(t.get("trade_uid")) not in prev_uids
        ]
        if new_trades:
            auto_buys = [
                t for t in new_trades if str(t.get("transaction_type") or "").startswith("P")
            ]
            auto_sells = [
                t
                for t in new_trades
                if str(t.get("transaction_type") or "").startswith("S") and t.get("is_10b5_1") != 1
            ]
            planned_sells = [
                t
                for t in new_trades
                if str(t.get("transaction_type") or "").startswith("S") and t.get("is_10b5_1") == 1
            ]
            if auto_buys:
                tot = sum(float(t.get("total_value") or 0) for t in auto_buys)
                add_sig(
                    "insider_trade",
                    "WARNING",
                    f"新增 {len(auto_buys)} 笔高管自主买入 (P-Purchase)",
                    f"合计金额约 ${tot/1e6:.2f}M，属于高置信度内部人看多信号。",
                )
            if auto_sells:
                tot = sum(float(t.get("total_value") or 0) for t in auto_sells)
                add_sig(
                    "insider_trade",
                    "WARNING",
                    f"新增 {len(auto_sells)} 笔非 10b5-1 自主卖出",
                    f"合计金额约 ${tot/1e6:.2f}M，建议核对是否与管理层口头看多口径背离。",
                )
            if planned_sells and not auto_buys and not auto_sells:
                add_sig(
                    "insider_trade",
                    "INFO",
                    f"新增 {len(planned_sells)} 笔 10b5-1 预设自动计划卖出",
                    "属于预设交易计划，信号强度低于自主卖出。",
                )

        # 3. 对比基线以来的核心估值分位与 RPO 变动
        prev_val = baseline.get("valuation") or {}
        curr_val = current.get("valuation") or {}
        for metric_k, label in (
            ("pb_hist_percentile", "P/B 历史分位"),
            ("ev_ebitda_hist_percentile", "EV/EBITDA 历史分位"),
        ):
            pv = prev_val.get(metric_k)
            cv = curr_val.get(metric_k)
            if pv is not None and cv is not None and abs(cv - pv) >= THRESHOLDS["val_pctile_shift"]:
                direction = "上移" if cv > pv else "下移"
                add_sig(
                    "valuation_shift",
                    "WARNING",
                    f"{label}{direction} {abs(cv-pv)*100:.1f} 个百分点",
                    f"由基线 {pv*100:.0f}% 变动至 {cv*100:.0f}%（最新股价 ${curr_val.get('price')}）。",
                )

        prev_rpo = (baseline.get("latest_rpo") or {}).get("rpo_backlog")
        curr_rpo = (current.get("latest_rpo") or {}).get("rpo_backlog")
        if prev_rpo and curr_rpo and prev_rpo > 0:
            chg = (curr_rpo - prev_rpo) / prev_rpo
            if abs(chg) >= THRESHOLDS["rpo_change_pct"]:
                add_sig(
                    "metric_shift",
                    "CRITICAL" if chg < -0.10 else "WARNING",
                    f"RPO 积压订单变动 {chg*100:+.1f}%",
                    f"由基线 ${prev_rpo/1e6:.0f}M 变动至 ${curr_rpo/1e6:.0f}M。",
                )

        # 4. 对比基线是否推进到了更新的财季
        prev_q_end = (baseline.get("latest_quarter") or {}).get("period_end_date")
        curr_q_end = (current.get("latest_quarter") or {}).get("period_end_date")
        if prev_q_end and curr_q_end and curr_q_end > prev_q_end:
            add_sig(
                "new_quarter",
                "WARNING",
                f"已推进至新财季 ({current['latest_quarter']['fiscal_year']}{current['latest_quarter']['fiscal_period']})",
                f"财季截止日由 {prev_q_end} 更新为 {curr_q_end}，建议检查单季边际变化并更新定性时间线。",
            )

    # 5. 单季 QoQ 边际异动检查（首次建基线或进入新财季时均执行，捕捉真实经营拐点）
    lq = current.get("latest_quarter")
    pq = current.get("prior_quarter")
    should_check_qoq = is_initial or (
        baseline is not None
        and (baseline.get("latest_quarter") or {}).get("period_end_date")
        != (lq or {}).get("period_end_date")
    )
    if should_check_qoq and lq and pq:
        q_tag = f"{lq['fiscal_year']}{lq['fiscal_period']} vs {pq['fiscal_year']}{pq['fiscal_period']}"
        # 毛利率环比异动
        if lq.get("gross_margin") is not None and pq.get("gross_margin") is not None:
            diff_gm = lq["gross_margin"] - pq["gross_margin"]
            if abs(diff_gm) >= THRESHOLDS["margin_shift_pct"]:
                sev = "CRITICAL" if diff_gm <= -0.05 else ("WARNING" if diff_gm < 0 else "INFO")
                add_sig(
                    "qoq_margin",
                    sev,
                    f"单季毛利率环比变动 {diff_gm*100:+.2f}pct ({q_tag})",
                    f"由 {pq['gross_margin']*100:.2f}% 变动至 {lq['gross_margin']*100:.2f}%。",
                )
        # 单季 DIO 环比异动
        if lq.get("dio") is not None and pq.get("dio") is not None:
            diff_dio = lq["dio"] - pq["dio"]
            if abs(diff_dio) >= THRESHOLDS["dio_shift_days"]:
                sev = "WARNING" if diff_dio > 0 else "INFO"
                add_sig(
                    "qoq_dio",
                    sev,
                    f"单季库存周转天数 DIO 环比变动 {diff_dio:+.1f} 天 ({q_tag})",
                    f"由 {pq['dio']:.1f} 天变动至 {lq['dio']:.1f} 天（需结合备货/季节性核查，切忌机械归因）。",
                )
        # 单季 CapEx/折旧 加速异动
        if lq.get("capex_to_dep") is not None and pq.get("capex_to_dep") is not None:
            diff_cd = lq["capex_to_dep"] - pq["capex_to_dep"]
            if abs(diff_cd) >= THRESHOLDS["capex_to_dep_shift"]:
                sev = "WARNING" if (diff_cd > 0 and lq["capex_to_dep"] >= 2.5) else "INFO"
                add_sig(
                    "qoq_capex",
                    sev,
                    f"单季 CapEx/折旧 环比变动 {diff_cd:+.2f}x ({q_tag})",
                    f"由 {pq['capex_to_dep']:.2f}x 变动至 {lq['capex_to_dep']:.2f}x（当季 CapEx ${(lq.get('capex') or 0)/1e6:.0f}M）。",
                )

    # 6. 绝对杠杆与偿债红线静态守卫（仅在首次建基线或有基线变动时触发，不重复刷屏）
    ann_m = current.get("latest_annual_metrics") or {}
    nd_e = ann_m.get("net_debt_to_ebitda")
    ic = ann_m.get("interest_coverage")
    prev_nd = ((baseline or {}).get("latest_annual_metrics") or {}).get("net_debt_to_ebitda")
    if nd_e is not None and nd_e >= THRESHOLDS["high_leverage_warn"]:
        if is_initial or prev_nd is None or nd_e > prev_nd + 0.1:
            add_sig(
                "leverage_guard",
                "CRITICAL",
                f"净杠杆突破警戒线 (Net Debt/EBITDA = {nd_e:.2f}x)",
                f"已超过 {THRESHOLDS['high_leverage_warn']:.1f}x 警戒线，需密切监控利息覆盖与再融资风险。",
            )
    if ic is not None and ic <= THRESHOLDS["low_int_cov_warn"]:
        prev_ic = ((baseline or {}).get("latest_annual_metrics") or {}).get("interest_coverage")
        if is_initial or prev_ic is None or ic < prev_ic - 0.2:
            add_sig(
                "leverage_guard",
                "CRITICAL",
                f"利息覆盖跌破安全垫 ({ic:.2f}x)",
                f"低于 {THRESHOLDS['low_int_cov_warn']:.1f}x 安全阈值，偿债安全边际收窄。",
            )

    # 7. 近 30 天极近财报窗口提醒（始终保留，便于交易前避坑）
    for cat in current["upcoming_catalysts"]:
        if cat["urgency"] == "IMMINENT":
            add_sig(
                "catalyst_window",
                "INFO",
                f"极近财报窗口：{cat['estimated_date']}（{cat['days_until']} 天）",
                cat["basis"],
            )

    # 判定本标的最高告警级别与是否存在“实质性新变化”
    material_signals = [s for s in signals if s["severity"] in ("WARNING", "CRITICAL")]
    max_sev = "NONE"
    for s in signals:
        if _severity_rank(s["severity"]) > _severity_rank(max_sev):
            max_sev = s["severity"]

    # 仅在已有基线且没有任何 WARNING/CRITICAL（且无新文档/新交易）时视作静默无变化
    has_material_delta = (not is_initial and len(material_signals) > 0) or (
        is_initial and len(material_signals) > 0
    )

    return {
        "ticker": ticker,
        "archetype": current["archetype"],
        "mode": "initial_baseline" if is_initial else "incremental_diff",
        "max_severity": max_sev,
        "has_material_delta": has_material_delta,
        "signals_count": len(signals),
        "material_signals_count": len(material_signals),
        "signals": signals,
        "current_snapshot": current,
    }


def propagate_theme_ripples(
    ticker_results: list[dict[str, Any]],
    links_doc: dict[str, Any],
) -> list[dict[str, Any]]:
    """
    ADR-009/010 核心能力：当某家公司触发 WARNING/CRITICAL 异动时，
    沿 evidence_links.json 中的 Theme:<slug> 中继枢纽反向查找所有暴露于同一主题的关联公司，
    输出跨公司传导预警（O(N) 复杂度，无 O(N^2) 噪音）。
    """
    all_links = links_doc.get("links") or []
    if not all_links:
        return []

    # 建立 Theme -> 连接到该 Theme 的边列表
    theme_to_edges: dict[str, list[dict[str, Any]]] = {}
    for l in all_links:
        if not isinstance(l, dict):
            continue
        if l.get("target_ticker") == "THEME" and l.get("target_id"):
            theme_to_edges.setdefault(l["target_id"], []).append(l)
        if l.get("source_ticker") == "THEME" and l.get("source_id"):
            theme_to_edges.setdefault(l["source_id"], []).append(l)

    ripples: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()

    for res in ticker_results:
        if res["max_severity"] not in ("WARNING", "CRITICAL"):
            continue
        src_ticker = res["ticker"]
        top_titles = [
            s["title"] for s in res["signals"] if s["severity"] in ("WARNING", "CRITICAL")
        ][:3]

        # 找 src_ticker 连接到的所有 Theme 枢纽
        for theme_id, edges in theme_to_edges.items():
            src_connected = any(
                e.get("source_ticker") == src_ticker or e.get("target_ticker") == src_ticker
                for e in edges
            )
            if not src_connected:
                continue

            # 找出挂载在同一 Theme 枢纽上的其他公司
            for peer_edge in edges:
                peer_t = (
                    peer_edge.get("source_ticker")
                    if peer_edge.get("source_ticker") != "THEME"
                    else peer_edge.get("target_ticker")
                )
                if not peer_t or peer_t == src_ticker or peer_t == "THEME":
                    continue
                peer_anchor = (
                    peer_edge.get("source_id")
                    if peer_edge.get("source_ticker") == peer_t
                    else peer_edge.get("target_id")
                )
                if not peer_anchor:
                    continue
                key = (src_ticker, theme_id, peer_t)
                if key in seen:
                    continue
                seen.add(key)
                ripples.append(
                    {
                        "trigger_ticker": src_ticker,
                        "trigger_severity": res["max_severity"],
                        "trigger_summary": "；".join(top_titles),
                        "via_theme": theme_id,
                        "affected_ticker": peer_t,
                        "affected_anchor": peer_anchor,
                        "affected_relation": peer_edge.get("relation") or "",
                        "affected_rationale": peer_edge.get("rationale") or "",
                    }
                )

    return ripples
