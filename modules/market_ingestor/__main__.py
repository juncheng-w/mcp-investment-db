"""market_ingestor 命令行入口：支持拉取长周期免费行情与登记手工电话会文本。"""

from __future__ import annotations

import argparse
import json
import sys

from modules.core_store import load_config

from .ingestor import ingest_market_tickers, register_manual_transcript


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.market_ingestor",
        description="免费美股长周期日线行情采集与手工电话会底稿登记工具",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_fetch = subparsers.add_parser("fetch", help="拉取一个或多个美股代码的 10 年历史日线行情")
    p_fetch.add_argument("tickers", nargs="+", help="美股代码列表，例如 V MU ORCL")
    p_fetch.add_argument("--range", dest="range_str", default="10y", help="历史窗口（默认 10y）")

    p_reg = subparsers.add_parser(
        "register-transcript", help="将手工准备的电话会文本规范导入 Raw Vault 并登记 manifest"
    )
    p_reg.add_argument("ticker", help="美股代码，例如 MU")
    p_reg.add_argument("file", help="本地电话会 .txt / .md 文件路径")
    p_reg.add_argument("--period", required=True, help="财季编号，格式 FY<年>Q<季>，例如 FY2026Q4")
    p_reg.add_argument("--period-end", default=None, help="财季截止日 YYYY-MM-DD（可选）")
    p_reg.add_argument("--call-date", default=None, help="电话会召开日 YYYY-MM-DD（可选）")
    p_reg.add_argument("--source-note", default=None, help="来源备注（可选）")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "fetch":
        summary = ingest_market_tickers(config, args.tickers, range_str=args.range_str)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["overall_status"] == "success" else 1

    if args.command == "register-transcript":
        res = register_manual_transcript(
            config,
            args.ticker,
            args.file,
            fiscal_period=args.period,
            period_end_date=args.period_end,
            call_date=args.call_date,
            source_note=args.source_note,
        )
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
