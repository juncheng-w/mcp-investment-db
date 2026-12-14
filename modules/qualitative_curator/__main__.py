"""qualitative_curator 命令行入口：按原型分层调用 LLM 抽取定性档案并过门禁入库。"""

from __future__ import annotations

import argparse
import json
import sys

from modules.core_store import load_config

from .curator import curate_tickers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.qualitative_curator",
        description="按公司 Archetype 调用分层 LLM 抽取定性档案，经原文出处门禁校验后写入 Layer 3",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)
    p_curate = subparsers.add_parser("curate", help="为一个或多个股票代码抽取/增量更新定性知识库")
    p_curate.add_argument("tickers", nargs="+", help="美股代码列表，例如 V MU ORCL")
    p_curate.add_argument(
        "--no-fast-triage",
        action="store_true",
        help="跳过 Tier 1 (fast) 8-K/DEF 14A 预筛，仅使用 Tier 2 (curator)",
    )
    p_curate.add_argument(
        "--force-overwrite-timeline",
        action="store_true",
        help="允许覆盖既有历史 cycle_timeline（默认关闭以严格保护历史时间线）",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "curate":
        summary = curate_tickers(
            config,
            args.tickers,
            enable_fast_triage=not args.no_fast_triage,
            force_overwrite_timeline=args.force_overwrite_timeline,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["overall_status"] == "success" else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
