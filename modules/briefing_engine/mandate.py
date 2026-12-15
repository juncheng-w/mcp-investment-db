"""《研究委托单》（Research Mandate）加载与契约校验，严格对齐 contracts/research_mandate.schema.json。"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, validate_ticker
from modules.core_store.manifest import atomic_write_text

ALLOWED_HORIZONS = frozenset({"short", "medium", "long"})
_MANDATE_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class MandateValidationError(ValueError):
    """研究委托单不符合契约时抛出的显式异常。"""


def validate_mandate(data: Any) -> dict[str, Any]:
    """校验并标准化《研究委托单》，返回干净副本。"""
    if not isinstance(data, dict):
        raise MandateValidationError("研究委托单必须为 JSON 对象")

    schema_ver = data.get("schema_version", "1.0.0")
    if schema_ver != "1.0.0":
        raise MandateValidationError(f"不支持的 schema_version: {schema_ver!r}，期望 '1.0.0'")

    mandate_id = str(data.get("mandate_id") or "").strip()
    if not mandate_id or not _MANDATE_ID_RE.match(mandate_id):
        raise MandateValidationError(
            f"mandate_id 必须为非空字母/数字/下划线/连字符组合: {mandate_id!r}"
        )

    domain = str(data.get("domain") or "").strip()
    if not domain:
        raise MandateValidationError("domain（目标领域/赛道）不能为空")

    raw_tickers = data.get("tickers")
    if not isinstance(raw_tickers, list) or len(raw_tickers) < 1:
        raise MandateValidationError("tickers 必须为至少包含 1 个美股代码的列表")

    norm_tickers: list[str] = []
    seen: set[str] = set()
    for t in raw_tickers:
        nt = validate_ticker(str(t))
        if nt not in seen:
            norm_tickers.append(nt)
            seen.add(nt)

    horizon = str(data.get("holding_horizon") or "").strip().lower()
    if horizon not in ALLOWED_HORIZONS:
        raise MandateValidationError(
            f"holding_horizon 非法: {horizon!r}，仅支持 short / medium / long"
        )

    cycle_thesis = str(data.get("cycle_thesis") or "").strip()
    if not cycle_thesis:
        raise MandateValidationError("cycle_thesis（核心周期/价值假设）不能为空")

    raw_ex = data.get("hard_exclusions") or {}
    if not isinstance(raw_ex, dict):
        raise MandateValidationError("hard_exclusions 必须为 JSON 对象")

    def _opt_num(key: str) -> float | None:
        v = raw_ex.get(key)
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise MandateValidationError(f"hard_exclusions.{key} 必须为数字或 null")
        f = float(v)
        if not math.isfinite(f):
            raise MandateValidationError(f"hard_exclusions.{key} 不能为 NaN/Inf")
        return f

    req_pos_fcf = raw_ex.get("require_positive_fcf_ex_sbc", False)
    if not isinstance(req_pos_fcf, bool):
        raise MandateValidationError("hard_exclusions.require_positive_fcf_ex_sbc 必须为布尔值")

    hard_exclusions = {
        "min_market_cap_usd": _opt_num("min_market_cap_usd"),
        "max_net_debt_to_ebitda": _opt_num("max_net_debt_to_ebitda"),
        "max_sbc_to_revenue": _opt_num("max_sbc_to_revenue"),
        "require_positive_fcf_ex_sbc": req_pos_fcf,
    }

    raw_questions = data.get("focus_questions") or []
    if not isinstance(raw_questions, list) or not all(
        isinstance(q, str) and q.strip() for q in raw_questions
    ):
        raise MandateValidationError("focus_questions 必须为非空字符串列表")

    return {
        "schema_version": "1.0.0",
        "mandate_id": mandate_id,
        "domain": domain,
        "tickers": norm_tickers,
        "holding_horizon": horizon,
        "cycle_thesis": cycle_thesis,
        "hard_exclusions": hard_exclusions,
        "focus_questions": [q.strip() for q in raw_questions],
    }


def load_mandate(path: str | Path) -> dict[str, Any]:
    p = Path(path).resolve()
    if not p.is_file():
        raise MandateValidationError(f"研究委托单文件不存在: {p}")
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise MandateValidationError(f"研究委托单 JSON 解析失败 ({p}): {exc}") from exc
    return validate_mandate(raw)


def save_mandate_if_missing(config: AppConfig, mandate: dict[str, Any]) -> Path:
    """将 CLI 构造的委托单留档至 Layer 4 mandates 目录（绝不覆写 Owner 已有同名委托单）。"""
    config.mandates_dir.mkdir(parents=True, exist_ok=True)
    target = config.mandates_dir / f"{mandate['mandate_id']}.json"
    if not target.exists():
        atomic_write_text(
            target,
            json.dumps(mandate, ensure_ascii=False, indent=2) + "\n",
        )
    return target
