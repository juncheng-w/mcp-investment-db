"""core_store 命令行入口：支持 init 与 status 检查。"""

from __future__ import annotations

import argparse
import json
import sys

from .config import load_config
from .logging_utils import get_logger
from .storage import EXPECTED_TABLES, get_db_connection, init_workspace, seed_golden_samples


def _cmd_init(args: argparse.Namespace) -> int:
    logger = get_logger("core_store")
    config = load_config(project_root=args.project_root, env_file=args.env_file)
    result = init_workspace(config)
    logger.info("工作区目录与 Metrics DB 初始化完成: %s", result["metrics_db_path"])

    if args.seed_golden:
        seeded = seed_golden_samples(config)
        result["seeded_golden_samples"] = seeded
        logger.info("已写入黄金样本公司主表与初始笔记模板: %s", ", ".join(seeded))

    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    config = load_config(project_root=args.project_root, env_file=args.env_file)
    db_exists = config.metrics_db_path.is_file()
    table_counts: dict[str, int] = {}
    companies: list[dict[str, object]] = []

    if db_exists:
        conn = get_db_connection(config)
        try:
            for table in sorted(EXPECTED_TABLES):
                row = conn.execute(f"SELECT COUNT(*) AS cnt FROM {table}").fetchone()
                table_counts[table] = int(row["cnt"])
            comp_rows = conn.execute(
                "SELECT ticker, company_name, archetype, archetype_confirmed_by_owner FROM companies ORDER BY ticker"
            ).fetchall()
            companies = [dict(r) for r in comp_rows]
        finally:
            conn.close()

    payload = {
        "config": config.safe_summary(),
        "metrics_db_exists": db_exists,
        "table_row_counts": table_counts,
        "registered_companies": companies,
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m modules.core_store",
        description="初始化与检查美股投研数据库四层存储架构",
    )
    parser.add_argument("--project-root", default=None, help="项目根目录（默认自动定位）")
    parser.add_argument("--env-file", default=None, help="自定义 .env 文件路径")

    subparsers = parser.add_subparsers(dest="command", required=True)

    p_init = subparsers.add_parser("init", help="幂等创建四层数据目录并执行 SQLite 建表")
    p_init.add_argument(
        "--seed-golden",
        action="store_true",
        help="同时写入 V / MU / ORCL 黄金样本公司与初始 Owner Notes 模板（不覆盖已有笔记）",
    )
    p_init.set_defaults(func=_cmd_init)

    p_status = subparsers.add_parser("status", help="查看脱敏配置摘要、数据库表行数与已登记公司")
    p_status.set_defaults(func=_cmd_status)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
