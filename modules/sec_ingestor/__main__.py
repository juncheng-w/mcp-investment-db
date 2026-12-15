"""sec_ingestor 命令行入口：支持按代码列表批量采集 SEC 官方一手数据。"""

from __future__ import annotations

import argparse
import json
import sys

from modules.core_store import load_config

from .ingestor import DEFAULT_FORM_LIMITS, ingest_tickers


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.sec_ingestor",
        description="从 SEC EDGAR 官方接口采集美股 XBRL 财报事实与一手法律披露至 Raw Vault",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)
    p_fetch = subparsers.add_parser("fetch", help="拉取一个或多个股票代码的 SEC 一手数据")
    p_fetch.add_argument("tickers", nargs="+", help="美股代码列表，例如 V MU ORCL")
    p_fetch.add_argument("--10k", dest="limit_10k", type=int, default=DEFAULT_FORM_LIMITS["10-K"])
    p_fetch.add_argument("--20f", dest="limit_20f", type=int, default=DEFAULT_FORM_LIMITS["20-F"])
    p_fetch.add_argument("--40f", dest="limit_40f", type=int, default=DEFAULT_FORM_LIMITS["40-F"])
    p_fetch.add_argument("--10q", dest="limit_10q", type=int, default=DEFAULT_FORM_LIMITS["10-Q"])
    p_fetch.add_argument("--def14a", dest="limit_def14a", type=int, default=DEFAULT_FORM_LIMITS["DEF 14A"])
    p_fetch.add_argument("--8k", dest="limit_8k", type=int, default=DEFAULT_FORM_LIMITS["8-K"])
    p_fetch.add_argument("--6k", dest="limit_6k", type=int, default=DEFAULT_FORM_LIMITS["6-K"])
    p_fetch.add_argument("--form4", dest="limit_form4", type=int, default=DEFAULT_FORM_LIMITS["4"])
    p_fetch.add_argument("--force", action="store_true", help="忽略本地已有底稿强制重新下载")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = load_config(project_root=args.project_root, env_file=args.env_file)

    if args.command == "fetch":
        form_limits = {
            "10-K": args.limit_10k,
            "20-F": args.limit_20f,
            "40-F": args.limit_40f,
            "10-Q": args.limit_10q,
            "DEF 14A": args.limit_def14a,
            "8-K": args.limit_8k,
            "6-K": args.limit_6k,
            "4": args.limit_form4,
        }
        summary = ingest_tickers(
            config,
            args.tickers,
            form_limits=form_limits,
            force=args.force,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0 if summary["overall_status"] == "success" else 1

    return 2


if __name__ == "__main__":
    sys.exit(main())
