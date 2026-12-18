"""标的动态跟踪优先级与高阶模型预算门控配置（严格隔离于 04_owner_notes/，遵守 ADR-011/013）。"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from modules.core_store import AppConfig, get_db_connection, validate_ticker
from modules.core_store.logging_utils import utc_now_iso
from modules.core_store.manifest import atomic_write_text, file_lock

ALLOWED_TRACKING_TIERS = frozenset({"core", "strike_zone", "watchlist", "archived", "excluded"})
INACTIVE_TRACKING_TIERS = frozenset({"archived", "excluded"})

_DEFAULT_ENTRY_BY_TIER: dict[str, dict[str, Any]] = {
    "core": {
        "tier": "core",
        "patrol_enabled": True,
        "rss_enabled": True,
        "auto_escalate": True,
        "strike_zone_val_pctile": None,
        "notes": "",
    },
    "strike_zone": {
        "tier": "strike_zone",
        "patrol_enabled": True,
        "rss_enabled": True,
        "auto_escalate": False,
        "strike_zone_val_pctile": 0.30,
        "notes": "",
    },
    "watchlist": {
        "tier": "watchlist",
        "patrol_enabled": True,
        "rss_enabled": True,
        "auto_escalate": False,
        "strike_zone_val_pctile": None,
        "notes": "",
    },
    "archived": {
        "tier": "archived",
        "patrol_enabled": False,
        "rss_enabled": False,
        "auto_escalate": False,
        "strike_zone_val_pctile": None,
        "notes": "",
    },
    "excluded": {
        "tier": "excluded",
        "patrol_enabled": False,
        "rss_enabled": False,
        "auto_escalate": False,
        "strike_zone_val_pctile": None,
        "notes": "",
    },
}


class TrackingPolicyError(ValueError):
    """动态跟踪优先级配置不合法或文件损坏时抛出。"""


def policy_path_for(config: AppConfig) -> Path:
    """运行期调度策略文件放在 Layer 3 元数据位置，绝不混入 Layer 4 人类主观笔记。"""
    return config.curated_kb_dir / "tracking_policy.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


def _normalize_entry(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return dict(_DEFAULT_ENTRY_BY_TIER["watchlist"])
    tier = str(raw.get("tier") or "watchlist").strip().lower()
    if tier not in ALLOWED_TRACKING_TIERS:
        raise TrackingPolicyError(
            f"未知跟踪级别 {tier!r}（仅支持 core / strike_zone / watchlist / archived / excluded）"
        )
    base = dict(_DEFAULT_ENTRY_BY_TIER[tier])
    if "patrol_enabled" in raw and raw["patrol_enabled"] is not None:
        base["patrol_enabled"] = False if tier in INACTIVE_TRACKING_TIERS else bool(raw["patrol_enabled"])
    if "rss_enabled" in raw and raw["rss_enabled"] is not None:
        base["rss_enabled"] = bool(raw["rss_enabled"])
    if "auto_escalate" in raw and raw["auto_escalate"] is not None:
        base["auto_escalate"] = bool(raw["auto_escalate"])
    if "strike_zone_val_pctile" in raw:
        val = raw["strike_zone_val_pctile"]
        if val is None or val == "":
            base["strike_zone_val_pctile"] = None
        else:
            fval = float(val)
            if not (0.0 < fval <= 1.0):
                raise TrackingPolicyError(
                    f"strike_zone_val_pctile 必须在 (0, 1] 区间内，当前为 {val!r}"
                )
            base["strike_zone_val_pctile"] = round(fval, 4)
    if "notes" in raw and raw["notes"] is not None:
        base["notes"] = str(raw["notes"]).strip()
    return base


def load_tracking_policy(config: AppConfig) -> dict[str, Any]:
    """加载动态跟踪策略；文件尚不存在时返回空默认结构，文件损坏时显式报错。"""
    path = policy_path_for(config)
    if not path.is_file():
        return {
            "schema_version": "1.0.0",
            "updated_at": utc_now_iso(),
            "default_tier": "watchlist",
            "tickers": {},
        }
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise TrackingPolicyError(f"tracking_policy.json 损坏 ({path}): {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("tickers"), dict):
        raise TrackingPolicyError(f"tracking_policy.json 结构不合法 ({path})")
    norm_tickers = {
        validate_ticker(k): _normalize_entry(v) for k, v in data["tickers"].items()
    }
    return {
        "schema_version": str(data.get("schema_version") or "1.0.0"),
        "updated_at": str(data.get("updated_at") or utc_now_iso()),
        "default_tier": str(data.get("default_tier") or "watchlist"),
        "tickers": norm_tickers,
    }


def _save_tracking_policy_unlocked(config: AppConfig, policy_doc: dict[str, Any]) -> Path:
    path = policy_path_for(config)
    out = {
        "schema_version": "1.0.0",
        "updated_at": utc_now_iso(),
        "default_tier": str(policy_doc.get("default_tier") or "watchlist"),
        "tickers": {
            validate_ticker(k): _normalize_entry(v)
            for k, v in sorted((policy_doc.get("tickers") or {}).items())
        },
    }
    _atomic_write_json(path, out)
    return path


def save_tracking_policy(config: AppConfig, policy_doc: dict[str, Any]) -> Path:
    with file_lock(config.curated_kb_dir / ".tracking_policy.lock"):
        return _save_tracking_policy_unlocked(config, policy_doc)


def get_ticker_policy(policy_doc: dict[str, Any], ticker: str) -> dict[str, Any]:
    norm_t = validate_ticker(ticker)
    raw = (policy_doc.get("tickers") or {}).get(norm_t)
    if raw is None:
        default_tier = str(policy_doc.get("default_tier") or "watchlist")
        return dict(_DEFAULT_ENTRY_BY_TIER.get(default_tier, _DEFAULT_ENTRY_BY_TIER["watchlist"]))
    return _normalize_entry(raw)


def _apply_policy_patch(
    curr: dict[str, Any],
    *,
    tier: str | None = None,
    patrol_enabled: bool | None = None,
    auto_escalate: bool | None = None,
    rss_enabled: bool | None = None,
    strike_zone_val_pctile: float | None = None,
    clear_strike_zone_pctile: bool = False,
    notes: str | None = None,
) -> dict[str, Any]:
    """对单条标的策略应用增量变更并返回规范化结果（不直接写盘）。"""
    updated = dict(curr)
    prev_tier = str(updated.get("tier") or "watchlist")

    if tier is not None:
        t_low = tier.strip().lower()
        if t_low not in ALLOWED_TRACKING_TIERS:
            raise TrackingPolicyError(
                f"未知跟踪级别 {tier!r}（仅支持 core / strike_zone / watchlist / archived / excluded）"
            )
        updated["tier"] = t_low
        # 若调用方未显式指定 patrol_enabled：进入/退出非活跃档位时同步开关，活跃档位间切换则保留原巡检开关
        if patrol_enabled is None:
            if t_low in INACTIVE_TRACKING_TIERS:
                updated["patrol_enabled"] = False
            elif prev_tier in INACTIVE_TRACKING_TIERS:
                updated["patrol_enabled"] = True
            else:
                updated["patrol_enabled"] = bool(updated.get("patrol_enabled", True))
        # 若调用方未显式指定 auto_escalate / rss_enabled，切换级别时自动同步该级别的默认门控
        if auto_escalate is None:
            updated["auto_escalate"] = bool(_DEFAULT_ENTRY_BY_TIER[t_low]["auto_escalate"])
        if rss_enabled is None:
            updated["rss_enabled"] = bool(_DEFAULT_ENTRY_BY_TIER[t_low]["rss_enabled"])
        if t_low != "strike_zone" and strike_zone_val_pctile is None:
            updated["strike_zone_val_pctile"] = None
        elif (
            t_low == "strike_zone"
            and updated.get("strike_zone_val_pctile") is None
            and strike_zone_val_pctile is None
            and not clear_strike_zone_pctile
        ):
            updated["strike_zone_val_pctile"] = _DEFAULT_ENTRY_BY_TIER["strike_zone"]["strike_zone_val_pctile"]

    if patrol_enabled is not None:
        if updated["tier"] in INACTIVE_TRACKING_TIERS and bool(patrol_enabled):
            raise TrackingPolicyError(
                f"tier={updated['tier']} 时不可开启每日巡检，请先将分类切换为 core / strike_zone / watchlist"
            )
        updated["patrol_enabled"] = bool(patrol_enabled)
    if auto_escalate is not None:
        updated["auto_escalate"] = bool(auto_escalate)
    if rss_enabled is not None:
        updated["rss_enabled"] = bool(rss_enabled)
    if clear_strike_zone_pctile:
        updated["strike_zone_val_pctile"] = None
    elif strike_zone_val_pctile is not None:
        updated["strike_zone_val_pctile"] = strike_zone_val_pctile
    if notes is not None:
        updated["notes"] = notes.strip()

    return _normalize_entry(updated)


def set_ticker_policy(
    config: AppConfig,
    ticker: str,
    *,
    tier: str | None = None,
    patrol_enabled: bool | None = None,
    auto_escalate: bool | None = None,
    rss_enabled: bool | None = None,
    strike_zone_val_pctile: float | None = None,
    clear_strike_zone_pctile: bool = False,
    notes: str | None = None,
) -> dict[str, Any]:
    """更新单家标的的动态跟踪策略并原子落盘。"""
    norm_t = validate_ticker(ticker)
    with file_lock(config.curated_kb_dir / ".tracking_policy.lock"):
        doc = load_tracking_policy(config)
        curr = get_ticker_policy(doc, norm_t)
        normalized = _apply_policy_patch(
            curr,
            tier=tier,
            patrol_enabled=patrol_enabled,
            auto_escalate=auto_escalate,
            rss_enabled=rss_enabled,
            strike_zone_val_pctile=strike_zone_val_pctile,
            clear_strike_zone_pctile=clear_strike_zone_pctile,
            notes=notes,
        )
        doc["tickers"][norm_t] = normalized
        path = _save_tracking_policy_unlocked(config, doc)
    return {
        "ticker": norm_t,
        "policy": normalized,
        "policy_path": str(path),
    }


def set_tickers_policy_batch(
    config: AppConfig,
    tickers: list[str],
    *,
    tier: str | None = None,
    patrol_enabled: bool | None = None,
    auto_escalate: bool | None = None,
    rss_enabled: bool | None = None,
    strike_zone_val_pctile: float | None = None,
    clear_strike_zone_pctile: bool = False,
    notes: str | None = None,
) -> dict[str, Any]:
    """在同一文件锁内批量更新多家标的的分类或巡检开关，保证原子性。"""
    if not tickers:
        raise TrackingPolicyError("批量更新需要至少 1 家标的")
    norm_tickers = list(dict.fromkeys(validate_ticker(t) for t in tickers))
    updated_policies: dict[str, dict[str, Any]] = {}
    with file_lock(config.curated_kb_dir / ".tracking_policy.lock"):
        doc = load_tracking_policy(config)
        for norm_t in norm_tickers:
            curr = get_ticker_policy(doc, norm_t)
            normalized = _apply_policy_patch(
                curr,
                tier=tier,
                patrol_enabled=patrol_enabled,
                auto_escalate=auto_escalate,
                rss_enabled=rss_enabled,
                strike_zone_val_pctile=strike_zone_val_pctile,
                clear_strike_zone_pctile=clear_strike_zone_pctile,
                notes=notes,
            )
            doc["tickers"][norm_t] = normalized
            updated_policies[norm_t] = normalized
        path = _save_tracking_policy_unlocked(config, doc)
    return {
        "updated_count": len(norm_tickers),
        "tickers": norm_tickers,
        "policies": updated_policies,
        "policy_path": str(path),
    }


def sync_policy_with_db_companies(config: AppConfig) -> dict[str, Any]:
    """确保 Metrics DB 中所有已建档标的都在 tracking_policy.json 中登记（默认 watchlist，不覆盖已有设置）。"""
    added: list[str] = []
    with file_lock(config.curated_kb_dir / ".tracking_policy.lock"):
        doc = load_tracking_policy(config)
        if config.metrics_db_path.is_file():
            conn = get_db_connection(config)
            try:
                rows = conn.execute("SELECT ticker FROM companies ORDER BY ticker").fetchall()
            finally:
                conn.close()
            for r in rows:
                t = validate_ticker(str(r["ticker"]))
                if t not in doc["tickers"]:
                    doc["tickers"][t] = dict(_DEFAULT_ENTRY_BY_TIER["watchlist"])
                    added.append(t)
        path = _save_tracking_policy_unlocked(config, doc)
    return {
        "policy_path": str(path),
        "added_tickers": added,
        "total_tickers": len(doc["tickers"]),
        "tickers": doc["tickers"],
    }


def should_escalate_ticker(
    policy_entry: dict[str, Any],
    valuation_snapshot: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    """
    确定性高阶模型预算门控：
      - archived -> 永远拦截（冷处理冻存：停投日常巡检预算，保留资产供按需单点读取）
      - excluded -> 永远拦截（已排除/淘汰：停投预算，默认亦关闭 RSS 与定时巡检）
      - core -> 按 auto_escalate=True 无条件放行
      - strike_zone -> 若配置了 strike_zone_val_pctile，严格以 P/B 或 EV/EBITDA 分位落入阈值为门控开关；否则看 auto_escalate
      - watchlist -> 若显式开启 auto_escalate 或命中 strike_zone_val_pctile 阈值则放行，其余停留在轻量 Triage
    """
    tier = str(policy_entry.get("tier") or "watchlist")
    auto_esc = bool(policy_entry.get("auto_escalate", False))
    sz_thresh = policy_entry.get("strike_zone_val_pctile")

    if tier == "archived":
        return False, "tier=archived (冷处理归档：停投日常巡检预算，保留按需读取)"

    if tier == "excluded":
        return False, "tier=excluded (已排除淘汰：停投预算且不作为候选标的)"

    if tier == "core":
        if auto_esc:
            return True, "tier=core (auto_escalate=True)"
        return False, "tier=core (auto_escalate=False)"

    if tier == "strike_zone":
        if sz_thresh is not None:
            if valuation_snapshot:
                for k, lbl in (
                    ("pb_hist_percentile", "P/B分位"),
                    ("ev_ebitda_hist_percentile", "EV/EBITDA分位"),
                ):
                    v = valuation_snapshot.get(k)
                    if v is not None and float(v) <= float(sz_thresh):
                        return (
                            True,
                            f"估值落入击球区 ({lbl}={float(v)*100:.0f}% <= {float(sz_thresh)*100:.0f}%)",
                        )
            return (
                False,
                f"tier=strike_zone (估值尚未跌破 {float(sz_thresh)*100:.0f}% 分位阈值，暂留在轻量 Triage)",
            )
        if auto_esc:
            return True, "tier=strike_zone (无分位阈值限制，auto_escalate=True)"
        return False, "tier=strike_zone (未设估值阈值且未开启 auto_escalate)"

    if auto_esc:
        return True, f"tier={tier} (显式开启 auto_escalate)"

    if sz_thresh is not None and valuation_snapshot:
        for k, lbl in (
            ("pb_hist_percentile", "P/B分位"),
            ("ev_ebitda_hist_percentile", "EV/EBITDA分位"),
        ):
            v = valuation_snapshot.get(k)
            if v is not None and float(v) <= float(sz_thresh):
                return (
                    True,
                    f"估值落入击球区 ({lbl}={float(v)*100:.0f}% <= {float(sz_thresh)*100:.0f}%)",
                )

    return False, f"tier={tier} (预算门控：仅停留在轻量 Triage，不自动调用高阶 Auditor)"
