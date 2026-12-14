"""metrics_engine 命令行入口：计算硬指标入 SQLite 并导出 Excel 审计 CSV。"""

from __future__ import annotations

import argparse
import json
import sys

from modules.core_store import load_config

from .engine import compute_tickers_metrics


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.metrics_engine",
        description="纯确定性美股财务指标、历史周期估值分位与内部人交易计算引擎（零 AI）",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)
    p_run = subparsers.add_parser("compute", help="计算一个或多个美股代码的硬指标并导出 CSV")
    p_run.add_argument("tickers", nargs="+", help="美股代码列表，例如 V MU ORCL")
    p_run.add_argument("--min-year", type=int, default=2014, help="起始财年（默认 2014）")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "compute":
        summary = compute_tickers_metrics(config, args.tickers, min_year=args.min_year)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["overall_status"] == "success" else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
