"""delta_monitor 命令行入口：持有期增量异动巡检、动态事件跟踪、优先级门控与基线管理。"""

from __future__ import annotations

import argparse
import json
import sys
import time

from modules.briefing_engine.confidence import gather_ticker_dossier_inputs
from modules.core_store import init_workspace, load_config, validate_ticker
from modules.mcp_server.config import apply_proxy_env_from_dotenv
from modules.qualitative_curator.llm_client import (
    LlmResponse,
    observe_llm_responses,
    summarize_llm_responses,
)
from modules.qualitative_curator.pricing import (
    calculate_usage_cost,
    record_cost_ledger_entry,
)

from .events import ingest_manual_event
from .monitor import run_delta_monitor
from .policy import (
    ALLOWED_TRACKING_TIERS,
    get_ticker_policy,
    load_tracking_policy,
    set_ticker_policy,
    sync_policy_with_db_companies,
)
from .tracker import run_tracking_cycle
from .triage import triage_pending_events_for_ticker


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.delta_monitor",
        description="持有期增量变化监控、动态实时跟踪、证伪红线核查与 Theme 双链传导预警",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)

    # 1. 原有 check 子命令（100% 向后兼容）
    p_check = subparsers.add_parser("check", help="对指定观察/持仓标的执行增量异动检查")
    p_check.add_argument("tickers", nargs="+", help="美股代码列表，例如 V MU ORCL")
    p_check.add_argument(
        "--with-ai",
        action="store_true",
        help="当检测到实质异动时，先由轻量 Triage 模型对照 Kill Criteria 判定 SAFE/APPROACHING/TRIGGERED，预警时按需升级 Auditor 复核",
    )
    p_check.add_argument(
        "--no-escalate",
        action="store_true",
        help="配合 --with-ai 使用：仅停留在轻量 Triage 层（默认 fast），即使检出红线预警也不自动升级高阶 Auditor",
    )
    p_check.add_argument(
        "--commit-baseline",
        action="store_true",
        help="将本次快照保存为新基线（首次运行自动保存，后续建议审阅异动后再显式推进基线）",
    )

    # 2. 动态跟踪总周期 track 子命令
    p_track = subparsers.add_parser(
        "track",
        help="执行单并发串行动态跟踪周期（增量行情/SEC/RSS -> 滤噪入箱 -> 批量撞针 -> 按优先级门控复核）",
    )
    p_track.add_argument(
        "tickers",
        nargs="*",
        help="可选：指定部分美股代码；省略时自动巡检库内全部已建档标的",
    )
    p_track.add_argument(
        "--with-sec",
        action="store_true",
        help="同时增量刷新 SEC 公告与 Form 4（幂等跳过旧文件，推荐用于每日盘后巡检）",
    )
    p_track.add_argument("--skip-market", action="store_true", help="跳过行情刷新")
    p_track.add_argument("--skip-rss", action="store_true", help="跳过 Yahoo 个股 RSS 抓取")
    p_track.add_argument("--no-ai", action="store_true", help="仅做 0 Token 采集、滤噪与确定性 Diff")
    p_track.add_argument(
        "--no-escalate",
        action="store_true",
        help="强制全部标的停留在轻量 Triage 层，不触发任何高阶 Auditor 调用",
    )
    p_track.add_argument(
        "--commit-baseline",
        action="store_true",
        help="推进所有巡检标的的监控基线快照",
    )
    p_track.add_argument(
        "--no-notify",
        action="store_true",
        help="Disable SMTP email notification on completion or failure",
    )

    # 3. 跟踪优先级与预算门控 policy 子命令
    p_pol = subparsers.add_parser("policy", help="管理各标的的跟踪优先级与预算门控（core/strike_zone/watchlist/archived/excluded）")
    pol_sub = p_pol.add_subparsers(dest="policy_action", required=True)
    pol_sub.add_parser("list", help="列出当前全部标的跟踪优先级")
    pol_sub.add_parser("sync", help="同步 Metrics DB 中全部公司至 tracking_policy.json（新标的默认 watchlist）")
    p_pset = pol_sub.add_parser("set", help="调整单家标的的跟踪优先级或击球区阈值")
    p_pset.add_argument("ticker", help="美股代码")
    p_pset.add_argument("--tier", choices=sorted(ALLOWED_TRACKING_TIERS), default=None)
    p_pset.add_argument("--patrol-enabled", dest="patrol_enabled", action="store_true", default=None)
    p_pset.add_argument("--no-patrol", dest="patrol_enabled", action="store_false")
    p_pset.add_argument("--auto-escalate", dest="auto_escalate", action="store_true", default=None)
    p_pset.add_argument("--no-auto-escalate", dest="auto_escalate", action="store_false")
    p_pset.add_argument("--rss-enabled", dest="rss_enabled", action="store_true", default=None)
    p_pset.add_argument("--no-rss", dest="rss_enabled", action="store_false")
    p_pset.add_argument("--strike-zone-pctile", type=float, default=None, help="估值击球区分位阈值，例如 0.25 表示 25%% 分位以下自动解锁复核")
    p_pset.add_argument("--clear-strike-zone", action="store_true", help="清除估值击球区阈值")
    p_pset.add_argument("--notes", default=None, help="运行调度备注")

    # 4. 手工投喂事件 ingest-event 子命令
    p_ev = subparsers.add_parser("ingest-event", help="手工向指定标的事件收件箱投喂一条突发新闻或行业信号")
    p_ev.add_argument("ticker", help="美股代码")
    p_ev.add_argument("--title", required=True, help="事件标题")
    p_ev.add_argument("--summary", default="", help="事件摘要或核心事实")
    p_ev.add_argument("--source", default="manual", help="来源标注（默认 manual）")
    p_ev.add_argument("--url", default=None, help="原文链接（可选）")
    p_ev.add_argument("--triage-now", action="store_true", help="入箱后立即调用轻量 Triage 撞针")
    p_ev.add_argument("--no-escalate", action="store_true", help="配合 --triage-now 禁止升级高阶模型")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    apply_proxy_env_from_dotenv(project_root=args.project_root, env_file=args.env_file)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "check":
        summary = run_delta_monitor(
            config,
            args.tickers,
            with_ai=args.with_ai,
            escalate_on_alert=not args.no_escalate,
            commit_baseline=args.commit_baseline,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.command == "track":
        state_dir = config.data_dir / "_mcp_state"
        observed: list[LlmResponse] = []
        t0 = time.monotonic()
        try:
            with observe_llm_responses(observed.append):
                summary = run_tracking_cycle(
                    config,
                    args.tickers or None,
                    refresh_market=not args.skip_market,
                    refresh_sec=args.with_sec,
                    refresh_rss=not args.skip_rss,
                    with_ai=not args.no_ai,
                    force_no_escalate=args.no_escalate,
                    commit_baseline=args.commit_baseline,
                )
            dur_sec = time.monotonic() - t0
            final_usage = summarize_llm_responses(observed) if observed else summary.get("llm_usage")
            cost_summary = calculate_usage_cost(final_usage, state_dir=state_dir)
            summary["cost_summary"] = cost_summary
            record_cost_ledger_entry(
                state_dir,
                source="daily_tracker",
                job_id=summary.get("run_id"),
                job_type="tracking_cycle",
                tickers=[str(t) for t in (summary.get("tickers") or [])],
                status="succeeded",
                llm_usage=final_usage,
                duration_sec=dur_sec,
            )
            if not args.no_notify:
                from modules.mcp_server.config import load_smtp_config
                from modules.mcp_server.notifier import EmailNotifier

                smtp_cfg = load_smtp_config(
                    project_root=args.project_root,
                    env_file=args.env_file,
                    app=config,
                )
                EmailNotifier(smtp_cfg, state_dir).send_daily_tracker_report(
                    summary,
                    cost_summary=cost_summary,
                    duration_sec=dur_sec,
                )
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            return 0
        except Exception as exc:
            dur_sec = time.monotonic() - t0
            partial_usage = summarize_llm_responses(observed) if observed else None
            cost_summary = calculate_usage_cost(partial_usage, state_dir=state_dir) if partial_usage else None
            if partial_usage:
                record_cost_ledger_entry(
                    state_dir,
                    source="daily_tracker",
                    job_id=None,
                    job_type="tracking_cycle",
                    tickers=list(args.tickers or []),
                    status="failed",
                    llm_usage=partial_usage,
                    duration_sec=dur_sec,
                )
            if not args.no_notify:
                from modules.mcp_server.config import load_smtp_config
                from modules.mcp_server.notifier import EmailNotifier

                smtp_cfg = load_smtp_config(
                    project_root=args.project_root,
                    env_file=args.env_file,
                    app=config,
                )
                EmailNotifier(smtp_cfg, state_dir).send_daily_tracker_report(
                    None,
                    cost_summary=cost_summary,
                    duration_sec=dur_sec,
                    error=f"{type(exc).__name__}: {exc}",
                )
            raise

    if args.command == "policy":
        init_workspace(config)
        if args.policy_action == "list":
            print(json.dumps(load_tracking_policy(config), ensure_ascii=False, indent=2))
            return 0
        if args.policy_action == "sync":
            print(json.dumps(sync_policy_with_db_companies(config), ensure_ascii=False, indent=2))
            return 0
        if args.policy_action == "set":
            res = set_ticker_policy(
                config,
                args.ticker,
                tier=args.tier,
                patrol_enabled=args.patrol_enabled,
                auto_escalate=args.auto_escalate,
                rss_enabled=args.rss_enabled,
                strike_zone_val_pctile=args.strike_zone_pctile,
                clear_strike_zone_pctile=args.clear_strike_zone,
                notes=args.notes,
            )
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return 0

    if args.command == "ingest-event":
        init_workspace(config)
        norm_t = validate_ticker(args.ticker)
        ing_res = ingest_manual_event(
            config,
            norm_t,
            title=args.title,
            summary=args.summary,
            source=args.source,
            url=args.url,
        )
        out: dict[str, object] = {"ingest": ing_res}
        if args.triage_now:
            policy_doc = load_tracking_policy(config)
            pol = get_ticker_policy(policy_doc, norm_t)
            bundle = gather_ticker_dossier_inputs(config, norm_t, include_owner_notes=False)
            out["triage"] = triage_pending_events_for_ticker(
                config,
                None,
                ticker=norm_t,
                bundle=bundle,
                policy_entry=pol,
                force_no_escalate=args.no_escalate,
            )
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
