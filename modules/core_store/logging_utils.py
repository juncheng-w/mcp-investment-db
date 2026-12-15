"""统一日志与运行产物目录管理工具。"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from pathlib import Path

from .config import AppConfig

_SAFE_TASK_RE = re.compile(r"[^A-Za-z0-9_-]+")


def get_logger(name: str, level: int = logging.INFO) -> logging.Logger:
    """获取统一格式的日志记录器，避免重复挂接 Handler。"""
    logger = logging.getLogger(name)
    logger.setLevel(level)
    if not logger.handlers:
        handler = logging.StreamHandler()
        formatter = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    return logger


def utc_now_iso() -> str:
    """返回标准 UTC ISO-8601 时间戳（精确到秒）。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def create_run_dir(config: AppConfig, task_name: str) -> Path:
    """按时间戳创建独立运行目录，保障幂等性与不覆盖历史产出。"""
    cleaned = _SAFE_TASK_RE.sub("_", task_name.strip()).strip("_") or "run"
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    candidate = config.runs_dir / f"{ts}_{cleaned}"
    suffix = 1
    while True:
        try:
            candidate.mkdir(parents=True, exist_ok=False)
            return candidate
        except FileExistsError:
            candidate = config.runs_dir / f"{ts}_{cleaned}_{suffix}"
            suffix += 1
