"""briefing_engine 命令行入口：支持下发研究委托单生成简报与按标的查询反向链接。"""

from __future__ import annotations

import argparse
import json
import sys

from modules.core_store import load_config

from .briefing import generate_briefing, sync_obsidian_views
from .links import load_evidence_links, query_links_for_anchor, query_links_for_ticker
from .mandate import load_mandate


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.briefing_engine",
        description="按《研究委托单》生成三分区决策简报、信源置信度体检与双链证据网",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_run = subparsers.add_parser("run", help="执行《研究委托单》生成完整简报与横评矩阵")
    p_run.add_argument("--mandate", default=None, help="研究委托单 JSON 文件路径")
    p_run.add_argument("--id", dest="mandate_id", default=None, help="命令行直接构造委托单时的编号")
    p_run.add_argument("--domain", default=None, help="目标领域/赛道")
    p_run.add_argument("--tickers", nargs="+", default=None, help="股票代码列表，如 V MU ORCL")
    p_run.add_argument(
        "--horizon", choices=["short", "medium", "long"], default=None, help="预期持有周期"
    )
    p_run.add_argument("--thesis", default=None, help="Owner 对本轮周期的核心假设")
    p_run.add_argument("--focus", action="append", default=[], help="重点想看清的问题（可多次传入）")
    p_run.add_argument("--min-mcap", type=float, default=None, help="硬排雷：最低市值（美元）")
    p_run.add_argument("--max-nd-ebitda", type=float, default=None, help="硬排雷：Net Debt/EBITDA 上限")

    p_bl = subparsers.add_parser("backlinks", help="查询某只股票或特定 Anchor ID 的正向与反向证据链")
    p_bl.add_argument("target", help="股票代码（如 MU）或完整 Anchor ID（如 ORCL:metric:FY2026:capex_to_dep）")

    subparsers.add_parser("sync-obsidian", help="零成本将简报、双链与公司索引同步至 data/ Obsidian Vault")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "run":
        if args.mandate:
            mandate = load_mandate(args.mandate)
        else:
            mandate = {
                "schema_version": "1.0.0",
                "mandate_id": args.mandate_id,
                "domain": args.domain,
                "tickers": args.tickers or [],
                "holding_horizon": args.horizon,
                "cycle_thesis": args.thesis,
                "hard_exclusions": {
                    "min_market_cap_usd": args.min_mcap,
                    "max_net_debt_to_ebitda": args.max_nd_ebitda,
                },
                "focus_questions": args.focus or [],
            }
        summary = generate_briefing(config, mandate)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    if args.command == "backlinks":
        links_doc = load_evidence_links(config)
        if ":" in args.target:
            res = query_links_for_anchor(links_doc, args.target)
        else:
            res = query_links_for_ticker(links_doc, args.target)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.command == "sync-obsidian":
        res = sync_obsidian_views(config)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
