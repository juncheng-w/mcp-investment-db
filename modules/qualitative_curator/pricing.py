"""零依赖 LLM API 模型单价核算与持久化消费账本。

所有价格单位均为每 100 万（1M）Token 的费用：
- Google Gemini 系列以 USD 计价（Owner 提供费率截图）；
- DeepSeek 系列以 CNY 计价，按北京时间峰谷时段与缓存命中/未命中分别核算。
未录入单价表的模型绝不静默填 0，而是显式标注于 unpriced_models 供 Owner 核对补充。
"""

from __future__ import annotations

import json
import logging
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text

logger = logging.getLogger(__name__)

DEFAULT_USD_TO_CNY = 7.25
_CST_TZ = timezone(timedelta(hours=8))
_LEDGER_LOCK = threading.Lock()

DEFAULT_MODEL_PRICING: dict[str, dict[str, Any]] = {
    "google:gemini-4-neon": {
        "currency": "USD",
        "input_per_1m": 3.00,
        "input_cache_hit_per_1m": 0.15,
        "output_per_1m": 15.00,
    },
    "google:gemini-helium": {
        "currency": "USD",
        "input_per_1m": 1.50,
        "input_cache_hit_per_1m": 0.075,
        "output_per_1m": 7.50,
    },
    "google:gemini-4-hydrogen": {
        "currency": "USD",
        "input_per_1m": 1.50,
        "input_cache_hit_per_1m": 0.075,
        "output_per_1m": 7.50,
    },
    "google:gemini-3.5-flash-lite": {
        "currency": "USD",
        "input_per_1m": 0.30,
        "input_cache_hit_per_1m": 0.03,
        "output_per_1m": 2.50,
    },
    "google:gemini-decision-2": {
        "currency": "USD",
        "input_per_1m": 0.10,
        "output_per_1m": 0.00,
    },
    "google:gemini-decision-1": {
        "currency": "USD",
        "input_per_1m": 0.10,
        "output_per_1m": 0.00,
    },
    "deepseek:deepseek-flash": {
        "currency": "CNY",
        "peak": {
            "input_cache_hit_per_1m": 0.04,
            "input_per_1m": 2.00,
            "output_per_1m": 8.00,
        },
        "offpeak": {
            "input_cache_hit_per_1m": 0.02,
            "input_per_1m": 1.00,
            "output_per_1m": 4.00,
        },
    },
    "deepseek:deepseek-v4-pro": {
        "currency": "CNY",
        "peak": {
            "input_cache_hit_per_1m": 0.30,
            "input_per_1m": 9.00,
            "output_per_1m": 27.00,
        },
        "offpeak": {
            "input_cache_hit_per_1m": 0.15,
            "input_per_1m": 4.50,
            "output_per_1m": 13.50,
        },
    },
}


def pricing_file_path(state_dir: Path) -> Path:
    return state_dir / "llm_pricing.json"


def ledger_file_path(state_dir: Path) -> Path:
    return state_dir / "api_cost_ledger.jsonl"


def ensure_pricing_file(state_dir: Path) -> Path:
    """若价格配置文件不存在，落盘可读默认单价表供 Owner 随时微调。"""
    path = pricing_file_path(state_dir)
    if path.is_file():
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "1.0.0",
        "unit": "per_1m_tokens",
        "usd_to_cny": DEFAULT_USD_TO_CNY,
        "models": DEFAULT_MODEL_PRICING,
    }
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return path


def load_pricing_config(
    state_dir: Path | None = None,
    *,
    usd_to_cny_override: float | None = None,
) -> dict[str, Any]:
    """加载内置单价表并合并 data/_mcp_state/llm_pricing.json 中的自定义覆盖。"""
    models: dict[str, dict[str, Any]] = {k: dict(v) for k, v in DEFAULT_MODEL_PRICING.items()}
    usd_to_cny = DEFAULT_USD_TO_CNY
    source = "builtin"

    if state_dir is not None:
        cfg_path = ensure_pricing_file(state_dir)
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                if isinstance(raw.get("usd_to_cny"), (int, float)) and raw["usd_to_cny"] > 0:
                    usd_to_cny = float(raw["usd_to_cny"])
                custom_models = raw.get("models")
                if isinstance(custom_models, dict):
                    for k, v in custom_models.items():
                        if isinstance(v, dict):
                            key_s = str(k)
                            base_rule = models.get(key_s)
                            if isinstance(base_rule, dict):
                                merged = dict(base_rule)
                                for rk, rv in v.items():
                                    if (
                                        rk in ("peak", "offpeak")
                                        and isinstance(rv, dict)
                                        and isinstance(merged.get(rk), dict)
                                    ):
                                        merged[rk] = {**merged[rk], **rv}
                                    else:
                                        merged[rk] = rv
                                models[key_s] = merged
                            else:
                                models[key_s] = dict(v)
                    source = str(cfg_path)
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed to load custom pricing config %s; using builtin defaults: %s", cfg_path, exc)

    env_rate = os.environ.get("LLM_USD_TO_CNY")
    if env_rate:
        try:
            parsed_rate = float(env_rate)
            if parsed_rate > 0:
                usd_to_cny = parsed_rate
        except ValueError:
            pass
    if usd_to_cny_override is not None and usd_to_cny_override > 0:
        usd_to_cny = float(usd_to_cny_override)

    return {"usd_to_cny": usd_to_cny, "models": models, "source": source}


_FREE_TIER_RULE: dict[str, Any] = {
    "currency": "USD",
    "input_per_1m": 0.0,
    "input_cache_hit_per_1m": 0.0,
    "output_per_1m": 0.0,
    "billing_tier": "free",
}


def is_free_model_tag(model_tag: str) -> bool:
    """判断模型标签是否属于免费层提供商（google_free:*）。"""
    return str(model_tag or "").strip().lower().startswith("google_free:")


def _resolve_model_rule(model_tag: str, models: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    if is_free_model_tag(model_tag):
        return _FREE_TIER_RULE
    if model_tag in models:
        return models[model_tag]
    low = model_tag.lower()
    for k, v in models.items():
        if k.lower() == low:
            return v
    if ":" in low:
        bare = low.split(":", 1)[1]
        for k, v in models.items():
            k_bare = k.lower().split(":", 1)[1] if ":" in k else k.lower()
            if k_bare == bare:
                return v
    return None


def _calc_bucket_native_cost(
    rule_bucket: dict[str, Any],
    *,
    prompt_tokens: int,
    cached_tokens: int,
    completion_tokens: int,
) -> float:
    p_tok = max(int(prompt_tokens), 0)
    ca_tok = min(max(int(cached_tokens), 0), p_tok)
    miss_tok = max(p_tok - ca_tok, 0)
    c_tok = max(int(completion_tokens), 0)

    input_rate = float(rule_bucket.get("input_per_1m") or 0.0)
    hit_rate = (
        float(rule_bucket["input_cache_hit_per_1m"])
        if rule_bucket.get("input_cache_hit_per_1m") is not None
        else input_rate
    )
    output_rate = float(rule_bucket.get("output_per_1m") or 0.0)
    return (
        (ca_tok / 1_000_000.0) * hit_rate
        + (miss_tok / 1_000_000.0) * input_rate
        + (c_tok / 1_000_000.0) * output_rate
    )


def _extract_model_buckets(llm_usage: dict[str, Any]) -> dict[str, dict[str, int]]:
    by_model = llm_usage.get("by_model")
    if isinstance(by_model, dict) and by_model:
        out: dict[str, dict[str, int]] = {}
        for model_tag, stats in by_model.items():
            if not isinstance(stats, dict):
                continue
            out[str(model_tag)] = {
                "calls": int(stats.get("calls") or 0),
                "prompt_tokens": int(stats.get("prompt_tokens") or 0),
                "cached_tokens": int(stats.get("cached_tokens") or 0),
                "completion_tokens": int(stats.get("completion_tokens") or 0),
                "peak_prompt_tokens": int(
                    stats.get("peak_prompt_tokens")
                    if stats.get("peak_prompt_tokens") is not None
                    else (stats.get("prompt_tokens") or 0)
                ),
                "peak_cached_tokens": int(
                    stats.get("peak_cached_tokens")
                    if stats.get("peak_cached_tokens") is not None
                    else (stats.get("cached_tokens") or 0)
                ),
                "peak_completion_tokens": int(
                    stats.get("peak_completion_tokens")
                    if stats.get("peak_completion_tokens") is not None
                    else (stats.get("completion_tokens") or 0)
                ),
                "offpeak_prompt_tokens": int(stats.get("offpeak_prompt_tokens") or 0),
                "offpeak_cached_tokens": int(stats.get("offpeak_cached_tokens") or 0),
                "offpeak_completion_tokens": int(stats.get("offpeak_completion_tokens") or 0),
            }
        return out

    # 兼容仅含 by_tier 的旧格式（若同一层登记多个模型则只映射首个或合并为多模型标签）
    out_legacy: dict[str, dict[str, int]] = {}
    for stats in (llm_usage.get("by_tier") or {}).values():
        if not isinstance(stats, dict):
            continue
        models = stats.get("models") or []
        label = str(models[0]) if len(models) == 1 else (",".join(str(m) for m in models) or "unknown")
        slot = out_legacy.setdefault(
            label,
            {
                "calls": 0,
                "prompt_tokens": 0,
                "cached_tokens": 0,
                "completion_tokens": 0,
                "peak_prompt_tokens": 0,
                "peak_cached_tokens": 0,
                "peak_completion_tokens": 0,
                "offpeak_prompt_tokens": 0,
                "offpeak_cached_tokens": 0,
                "offpeak_completion_tokens": 0,
            },
        )
        p_tok = int(stats.get("prompt_tokens") or 0)
        ca_tok = int(stats.get("cached_tokens") or 0)
        c_tok = int(stats.get("completion_tokens") or 0)
        slot["calls"] += int(stats.get("calls") or 0)
        slot["prompt_tokens"] += p_tok
        slot["cached_tokens"] += ca_tok
        slot["completion_tokens"] += c_tok
        slot["peak_prompt_tokens"] += p_tok
        slot["peak_cached_tokens"] += ca_tok
        slot["peak_completion_tokens"] += c_tok
    return out_legacy


def calculate_usage_cost(
    llm_usage: dict[str, Any] | None,
    *,
    state_dir: Path | None = None,
    pricing_cfg: dict[str, Any] | None = None,
    usd_to_cny: float | None = None,
) -> dict[str, Any]:
    """根据 Token 明细计算美元与人民币估算开销，绝不为未定价模型静默填 0。"""
    cfg = pricing_cfg or load_pricing_config(state_dir, usd_to_cny_override=usd_to_cny)
    rate = float(cfg["usd_to_cny"])
    rules = cfg["models"]

    usage = llm_usage or {}
    model_buckets = _extract_model_buckets(usage)

    total_calls = int(usage.get("total_calls") or 0)
    total_prompt = int(usage.get("total_prompt_tokens") or 0)
    total_cached = int(usage.get("total_cached_tokens") or 0)
    total_completion = int(usage.get("total_completion_tokens") or 0)

    total_usd = 0.0
    total_cny = 0.0
    unpriced: list[str] = []
    by_model_cost: dict[str, dict[str, Any]] = {}

    for model_tag, stats in model_buckets.items():
        rule = _resolve_model_rule(model_tag, rules)
        entry: dict[str, Any] = {
            "calls": stats["calls"],
            "prompt_tokens": stats["prompt_tokens"],
            "cached_tokens": stats["cached_tokens"],
            "completion_tokens": stats["completion_tokens"],
            "priced": rule is not None,
            "cost_usd": None,
            "cost_cny": None,
        }
        if rule is None:
            unpriced.append(model_tag)
            by_model_cost[model_tag] = entry
            continue

        currency = str(rule.get("currency") or "USD").upper()
        if "peak" in rule or "offpeak" in rule:
            peak_rule = rule.get("peak") or rule
            offpeak_rule = rule.get("offpeak") or peak_rule
            native_cost = _calc_bucket_native_cost(
                peak_rule,
                prompt_tokens=stats["peak_prompt_tokens"],
                cached_tokens=stats["peak_cached_tokens"],
                completion_tokens=stats["peak_completion_tokens"],
            ) + _calc_bucket_native_cost(
                offpeak_rule,
                prompt_tokens=stats["offpeak_prompt_tokens"],
                cached_tokens=stats["offpeak_cached_tokens"],
                completion_tokens=stats["offpeak_completion_tokens"],
            )
            entry["peak_prompt_tokens"] = stats["peak_prompt_tokens"]
            entry["offpeak_prompt_tokens"] = stats["offpeak_prompt_tokens"]
        else:
            native_cost = _calc_bucket_native_cost(
                rule,
                prompt_tokens=stats["prompt_tokens"],
                cached_tokens=stats["cached_tokens"],
                completion_tokens=stats["completion_tokens"],
            )

        if currency == "CNY":
            c_cny = native_cost
            c_usd = native_cost / rate
        else:
            c_usd = native_cost
            c_cny = native_cost * rate

        entry["billing_tier"] = str(rule.get("billing_tier") or "paid")
        entry["native_currency"] = currency
        entry["cost_usd"] = round(c_usd, 6)
        entry["cost_cny"] = round(c_cny, 4)
        total_usd += c_usd
        total_cny += c_cny
        by_model_cost[model_tag] = entry

    return {
        "total_calls": total_calls,
        "total_prompt_tokens": total_prompt,
        "total_cached_tokens": total_cached,
        "total_completion_tokens": total_completion,
        "cost_usd": round(total_usd, 6) if (total_calls == 0 or len(unpriced) < len(model_buckets)) else None,
        "cost_cny": round(total_cny, 4) if (total_calls == 0 or len(unpriced) < len(model_buckets)) else None,
        "usd_to_cny": rate,
        "pricing_complete": len(unpriced) == 0,
        "unpriced_models": sorted(unpriced),
        "by_model": by_model_cost,
        "pricing_source": cfg.get("source", "builtin"),
    }


def _to_cst_date_str(utc_iso: str) -> tuple[str, str]:
    try:
        raw = utc_iso.strip()
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        cst = dt.astimezone(_CST_TZ)
    except ValueError:
        cst = datetime.now(_CST_TZ)
    return cst.strftime("%Y-%m-%d"), cst.strftime("%Y-%m")


def record_cost_ledger_entry(
    state_dir: Path,
    *,
    source: str,
    job_id: str | None,
    job_type: str,
    tickers: list[str],
    status: str,
    llm_usage: dict[str, Any] | None,
    duration_sec: float | None = None,
) -> dict[str, Any] | None:
    """将产生 LLM 调用的任务消耗追加写入持久化 JSONL 账本（仅记录 calls > 0 的运行）。"""
    cost_summary = calculate_usage_cost(llm_usage, state_dir=state_dir)
    if cost_summary["total_calls"] <= 0:
        return None

    now_iso = utc_now_iso()
    cst_date, cst_month = _to_cst_date_str(now_iso)
    entry = {
        "recorded_at": now_iso,
        "cst_date": cst_date,
        "cst_month": cst_month,
        "source": source,
        "job_id": job_id,
        "job_type": job_type,
        "tickers": tickers,
        "status": status,
        "duration_sec": round(duration_sec, 1) if duration_sec is not None else None,
        "total_calls": cost_summary["total_calls"],
        "total_prompt_tokens": cost_summary["total_prompt_tokens"],
        "total_cached_tokens": cost_summary["total_cached_tokens"],
        "total_completion_tokens": cost_summary["total_completion_tokens"],
        "cost_usd": cost_summary["cost_usd"],
        "cost_cny": cost_summary["cost_cny"],
        "pricing_complete": cost_summary["pricing_complete"],
        "unpriced_models": cost_summary["unpriced_models"],
        "by_model": cost_summary["by_model"],
    }

    path = ledger_file_path(state_dir)
    with _LEDGER_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def _empty_bucket() -> dict[str, Any]:
    return {
        "runs": 0,
        "calls": 0,
        "prompt_tokens": 0,
        "cached_tokens": 0,
        "completion_tokens": 0,
        "cost_usd": 0.0,
        "cost_cny": 0.0,
        "pricing_complete": True,
        "unpriced_models": [],
    }


def _accumulate_bucket(bucket: dict[str, Any], row: dict[str, Any]) -> None:
    bucket["runs"] += 1
    bucket["calls"] += int(row.get("total_calls") or 0)
    bucket["prompt_tokens"] += int(row.get("total_prompt_tokens") or 0)
    bucket["cached_tokens"] += int(row.get("total_cached_tokens") or 0)
    bucket["completion_tokens"] += int(row.get("total_completion_tokens") or 0)
    if row.get("cost_usd") is not None:
        bucket["cost_usd"] = round(bucket["cost_usd"] + float(row["cost_usd"]), 6)
    if row.get("cost_cny") is not None:
        bucket["cost_cny"] = round(bucket["cost_cny"] + float(row["cost_cny"]), 4)
    if not row.get("pricing_complete", True):
        bucket["pricing_complete"] = False
    for m in row.get("unpriced_models") or []:
        if m not in bucket["unpriced_models"]:
            bucket["unpriced_models"].append(m)


def summarize_cost_ledger(
    state_dir: Path,
    *,
    days: int = 30,
    limit: int = 10,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """按北京时间汇总今日、近 N 天、本月及历史累计 API 开销。"""
    pricing_cfg = load_pricing_config(state_dir)
    path = ledger_file_path(state_dir)

    now = now_utc or datetime.now(timezone.utc)
    cst_now = now.astimezone(_CST_TZ)
    today_str = cst_now.strftime("%Y-%m-%d")
    month_str = cst_now.strftime("%Y-%m")
    cutoff_date_7d = (cst_now - timedelta(days=6)).strftime("%Y-%m-%d")
    cutoff_date_nd = (cst_now - timedelta(days=max(days - 1, 0))).strftime("%Y-%m-%d")

    today_b = _empty_bucket()
    last_7d_b = _empty_bucket()
    window_b = _empty_bucket()
    month_b = _empty_bucket()
    all_b = _empty_bucket()
    by_model_month: dict[str, dict[str, Any]] = {}
    entries: list[dict[str, Any]] = []

    if path.is_file():
        with _LEDGER_LOCK:
            raw_lines = path.read_text(encoding="utf-8").splitlines()
        for line in raw_lines:
            s = line.strip()
            if not s:
                continue
            try:
                row = json.loads(s)
            except json.JSONDecodeError as exc:
                logger.warning("Skipping corrupt JSONL line in %s: %s", path, exc)
                continue
            if not isinstance(row, dict):
                continue
            entries.append(row)
            r_date = str(row.get("cst_date") or "")
            r_month = str(row.get("cst_month") or "")
            _accumulate_bucket(all_b, row)
            if r_date == today_str:
                _accumulate_bucket(today_b, row)
            if r_date >= cutoff_date_7d:
                _accumulate_bucket(last_7d_b, row)
            if r_date >= cutoff_date_nd:
                _accumulate_bucket(window_b, row)
            if r_month == month_str:
                _accumulate_bucket(month_b, row)
                for m_tag, ms in (row.get("by_model") or {}).items():
                    if not isinstance(ms, dict):
                        continue
                    slot = by_model_month.setdefault(
                        m_tag,
                        {
                            "calls": 0,
                            "prompt_tokens": 0,
                            "cached_tokens": 0,
                            "completion_tokens": 0,
                            "cost_usd": 0.0,
                            "cost_cny": 0.0,
                            "priced": bool(ms.get("priced", False)),
                        },
                    )
                    slot["calls"] += int(ms.get("calls") or 0)
                    slot["prompt_tokens"] += int(ms.get("prompt_tokens") or 0)
                    slot["cached_tokens"] += int(ms.get("cached_tokens") or 0)
                    slot["completion_tokens"] += int(ms.get("completion_tokens") or 0)
                    slot["priced"] = bool(slot["priced"] and ms.get("priced", False))
                    if ms.get("cost_usd") is not None:
                        slot["cost_usd"] = round(slot["cost_usd"] + float(ms["cost_usd"]), 6)
                    if ms.get("cost_cny") is not None:
                        slot["cost_cny"] = round(slot["cost_cny"] + float(ms["cost_cny"]), 4)

    recent = list(reversed(entries[-max(limit, 0):])) if limit > 0 else []
    return {
        "cst_today": today_str,
        "cst_month": month_str,
        "usd_to_cny": pricing_cfg["usd_to_cny"],
        "pricing_table_path": str(pricing_file_path(state_dir)),
        "ledger_path": str(path),
        "today": today_b,
        "last_7_days": last_7d_b,
        f"last_{days}_days": window_b,
        "this_month": month_b,
        "all_time": all_b,
        "by_model_this_month": by_model_month,
        "recent_entries": recent,
    }
