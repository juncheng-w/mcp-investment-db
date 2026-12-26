"""L2 read-only external overlay contract, PoT validator & provider registry (RFC-013, 0-LLM).

Strictly enforces:
  - Controlled enums for reference levels/zones (forbids trading-command words).
  - `epistemic_domain` restricted to {"market", "mixed"} (never "world" per ADR-034).
  - `derivation_stage` restricted to subset of `causal_ontology.vocab.DERIVATION_STAGES`.
  - Strict PoT cutoff: `known_at <= as_of`, `start_date <= as_of`, `end_date` clamped to `as_of`.
  - Scale safety: non-"price" `custom_series` are forced to `pane="sub"`.
  - Lab isolation: `LocalJsonOverlayProvider` NEVER reads live `03_curated_kb/chart_overlays/` in Lab mode.
"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Protocol

from modules.causal_ontology import DERIVATION_STAGES, normalize_iso_date
from modules.core_store import AppConfig

OVERLAY_SCHEMA_VERSION = "1.0"
PRICE_LEVEL_KINDS: frozenset[str] = frozenset({"support", "resistance", "reference_level", "pivot"})
PRICE_ZONE_KINDS: frozenset[str] = frozenset({"support_zone", "resistance_zone", "reference_zone"})
OVERLAY_ALLOWED_DOMAINS: frozenset[str] = frozenset({"market", "mixed"})
OVERLAY_ALLOWED_STAGES: frozenset[str] = frozenset(DERIVATION_STAGES) & frozenset({"derived", "system_metric"})
CUSTOM_SERIES_UNITS: frozenset[str] = frozenset({"price", "percent", "days", "ratio", "raw"})
LINE_STYLES: frozenset[str] = frozenset({"solid", "dashed", "dotted"})

_SAFE_SYMBOL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,39}$")
_SAFE_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def empty_overlays_payload() -> dict[str, Any]:
    """Return canonical empty `pane_overlays` container."""
    return {
        "schema_version": OVERLAY_SCHEMA_VERSION,
        "providers": [],
        "price_levels": [],
        "price_zones": [],
        "custom_series": [],
    }


def _finite_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _opt_date(val: Any, field_name: str) -> str | None:
    if val is None or str(val).strip() == "":
        return None
    return normalize_iso_date(str(val).strip(), field_name=field_name)


def _clean_color(val: Any, default: str) -> str:
    s = str(val or "").strip()
    return s if _SAFE_COLOR_RE.match(s) else default


def _default_level_color(kind: str) -> str:
    if kind in ("support", "support_zone"):
        return "#10b981"
    if kind in ("resistance", "resistance_zone"):
        return "#f59e0b"
    if kind == "pivot":
        return "#a78bfa"
    return "#38bdf8"


def _bump(reasons: dict[str, int], reason: str) -> None:
    reasons[reason] = reasons.get(reason, 0) + 1


def _validate_common_meta(item: dict[str, Any], as_of: str) -> tuple[dict[str, Any] | None, str | None]:
    dom = str(item.get("epistemic_domain") or "").strip().lower()
    if dom not in OVERLAY_ALLOWED_DOMAINS:
        return None, f"invalid_epistemic_domain:{(dom or 'missing')[:24]}"
    stage = str(item.get("derivation_stage") or "").strip().lower()
    if stage not in OVERLAY_ALLOWED_STAGES:
        return None, f"invalid_derivation_stage:{(stage or 'missing')[:24]}"
    src_sys = str(item.get("source_system") or "").strip()
    if not src_sys:
        return None, "missing_source_system"
    try:
        known_at = normalize_iso_date(str(item.get("known_at") or "").strip(), field_name="known_at")
    except ValueError:
        return None, "invalid_known_at"
    if known_at > as_of:
        return None, "_future_hidden"
    try:
        start_d = _opt_date(item.get("start_date"), "start_date")
        end_d = _opt_date(item.get("end_date"), "end_date")
    except ValueError:
        return None, "invalid_date_bound"
    if start_d and end_d and start_d > end_d:
        return None, "invalid_date_range"
    if start_d and start_d > as_of:
        return None, "_future_hidden"
    if end_d and end_d > as_of:
        end_d = as_of
    return {
        "epistemic_domain": dom,
        "derivation_stage": stage,
        "source_system": src_sys[:64],
        "known_at": known_at,
        "start_date": start_d,
        "end_date": end_d,
        "note": str(item.get("note") or "")[:300],
        "locked": True,
    }, None


def validate_and_filter_overlays(
    raw_payload: dict[str, Any],
    *,
    as_of: str,
    source_hint: str = "",
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Validate overlay dict against contract and apply strict PoT `<= as_of` cutoff."""
    cutoff = normalize_iso_date(as_of, field_name="as_of")
    out: dict[str, list[dict[str, Any]]] = {"price_levels": [], "price_zones": [], "custom_series": []}
    reasons: dict[str, int] = {}
    caveats: list[str] = []

    if not isinstance(raw_payload, dict):
        return out, [f"已跳过不合规外部参考位文件({source_hint or 'overlay'}): 根节点须为 JSON 对象"]

    seen_level_ids: set[str] = set()
    seen_zone_ids: set[str] = set()
    seen_series_ids: set[str] = set()
    id_prefix = re.sub(r"[^A-Za-z0-9_]+", "_", str(source_hint or "ov")).strip("_")[:20] or "ov"

    # 1. price_levels
    raw_levels = raw_payload.get("price_levels")
    if raw_levels is not None and not isinstance(raw_levels, list):
        _bump(reasons, "price_levels_not_list")
    for idx, item in enumerate(raw_levels if isinstance(raw_levels, list) else []):
        if not isinstance(item, dict):
            _bump(reasons, "level_not_object")
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in PRICE_LEVEL_KINDS:
            _bump(reasons, f"invalid_level_kind:{(kind or 'missing')[:24]}")
            continue
        price = _finite_float(item.get("price"))
        if price is None or price <= 0:
            _bump(reasons, "invalid_level_price")
            continue
        meta, err = _validate_common_meta(item, cutoff)
        if err:
            if err != "_future_hidden":
                _bump(reasons, err)
            continue
        oid = str(item.get("overlay_id") or f"{id_prefix}_lvl_{idx}").strip()[:80]
        if oid in seen_level_ids:
            _bump(reasons, "duplicate_level_id")
            continue
        seen_level_ids.add(oid)
        label = str(item.get("label") or kind).strip()[:80]
        lstyle = str(item.get("line_style") or "dashed").strip().lower()
        if lstyle not in LINE_STYLES:
            lstyle = "dashed"
        out["price_levels"].append({
            "overlay_id": oid,
            "kind": kind,
            "label": label,
            "price": round(price, 4),
            "line_style": lstyle,
            "color": _clean_color(item.get("color"), _default_level_color(kind)),
            **meta,
        })

    # 2. price_zones
    raw_zones = raw_payload.get("price_zones")
    if raw_zones is not None and not isinstance(raw_zones, list):
        _bump(reasons, "price_zones_not_list")
    for idx, item in enumerate(raw_zones if isinstance(raw_zones, list) else []):
        if not isinstance(item, dict):
            _bump(reasons, "zone_not_object")
            continue
        kind = str(item.get("kind") or "").strip().lower()
        if kind not in PRICE_ZONE_KINDS:
            _bump(reasons, f"invalid_zone_kind:{(kind or 'missing')[:24]}")
            continue
        plow = _finite_float(item.get("price_low"))
        phigh = _finite_float(item.get("price_high"))
        if plow is None or phigh is None or plow <= 0 or plow >= phigh:
            _bump(reasons, "invalid_zone_range")
            continue
        meta, err = _validate_common_meta(item, cutoff)
        if err:
            if err != "_future_hidden":
                _bump(reasons, err)
            continue
        oid = str(item.get("overlay_id") or f"{id_prefix}_zone_{idx}").strip()[:80]
        if oid in seen_zone_ids:
            _bump(reasons, "duplicate_zone_id")
            continue
        seen_zone_ids.add(oid)
        label = str(item.get("label") or kind).strip()[:80]
        out["price_zones"].append({
            "overlay_id": oid,
            "kind": kind,
            "label": label,
            "price_low": round(plow, 4),
            "price_high": round(phigh, 4),
            "color": _clean_color(item.get("color"), _default_level_color(kind)),
            **meta,
        })

    # 3. custom_series
    raw_series = raw_payload.get("custom_series")
    if raw_series is not None and not isinstance(raw_series, list):
        _bump(reasons, "custom_series_not_list")
    for idx, item in enumerate(raw_series if isinstance(raw_series, list) else []):
        if not isinstance(item, dict):
            _bump(reasons, "series_not_object")
            continue
        dom = str(item.get("epistemic_domain") or "").strip().lower()
        if dom not in OVERLAY_ALLOWED_DOMAINS:
            _bump(reasons, f"invalid_epistemic_domain:{(dom or 'missing')[:24]}")
            continue
        stage = str(item.get("derivation_stage") or "").strip().lower()
        if stage not in OVERLAY_ALLOWED_STAGES:
            _bump(reasons, f"invalid_derivation_stage:{(stage or 'missing')[:24]}")
            continue
        unit = str(item.get("unit") or "").strip().lower()
        if unit not in CUSTOM_SERIES_UNITS:
            _bump(reasons, f"invalid_series_unit:{(unit or 'missing')[:24]}")
            continue
        src_sys = str(item.get("source_system") or "").strip()
        if not src_sys:
            _bump(reasons, "missing_source_system")
            continue
        sid = str(item.get("series_id") or f"{id_prefix}_ext_{idx}").strip()[:80]
        if sid in seen_series_ids:
            _bump(reasons, "duplicate_series_id")
            continue
        req_pane = str(item.get("pane") or ("main" if unit == "price" else "sub")).strip().lower()
        pane = "main" if (req_pane == "main" and unit == "price") else "sub"
        if req_pane == "main" and unit != "price":
            caveats.append(f"外部曲线 {sid[:40]} 非 price 量纲({unit})，已强制归入独立副图")
        raw_pts = item.get("points")
        if not isinstance(raw_pts, list):
            _bump(reasons, "series_points_not_list")
            continue
        clean_pts: list[dict[str, Any]] = []
        for pt in raw_pts:
            if not isinstance(pt, dict):
                _bump(reasons, "invalid_series_point")
                continue
            val = _finite_float(pt.get("value"))
            if val is None:
                _bump(reasons, "invalid_series_point")
                continue
            try:
                t_iso = normalize_iso_date(str(pt.get("time") or "").strip(), field_name="time")
                k_iso = normalize_iso_date(str(pt.get("known_at") or "").strip(), field_name="known_at")
            except ValueError:
                _bump(reasons, "invalid_series_point_date")
                continue
            if t_iso > cutoff or k_iso > cutoff:
                continue
            clean_pts.append({"time": t_iso, "value": round(val, 4), "known_at": k_iso})
        if not clean_pts:
            continue
        clean_pts.sort(key=lambda x: (x["time"], x["known_at"]))
        seen_series_ids.add(sid)
        ltype = str(item.get("line_type") or "solid").strip().lower()
        if ltype not in LINE_STYLES:
            ltype = "solid"
        out["custom_series"].append({
            "series_id": sid,
            "label": str(item.get("label") or f"Custom {idx}").strip()[:80],
            "pane": pane,
            "unit": unit,
            "line_type": ltype,
            "color": _clean_color(item.get("color"), "#38bdf8"),
            "epistemic_domain": dom,
            "derivation_stage": stage,
            "source_system": src_sys[:64],
            "points": clean_pts,
        })

    if reasons:
        total = sum(reasons.values())
        tag = f" ({source_hint})" if source_hint else ""
        detail = ", ".join(f"{k}×{v}" for k, v in sorted(reasons.items())[:6])
        caveats.append(f"已跳过 {total} 条不合规外部参考位{tag}: {detail}")
    return out, caveats


class CockpitOverlayProvider(Protocol):
    """Pluggable read-only overlay provider seam for Cycle Cockpit & future Quant lens."""

    name: str

    def fetch(
        self,
        config: AppConfig,
        *,
        mode: str,
        instrument_type: str,
        symbol: str,
        as_of: str,
    ) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
        ...


class LocalJsonOverlayProvider:
    """Default read-only JSON provider reading `<overlay_dir>/<SYMBOL>.json` in Live mode."""

    name = "local_json_overlays"

    def __init__(self, overlay_dir: Path | None = None) -> None:
        self._overlay_dir = overlay_dir

    def fetch(
        self,
        config: AppConfig,
        *,
        mode: str,
        instrument_type: str,
        symbol: str,
        as_of: str,
    ) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
        empty = {"price_levels": [], "price_zones": [], "custom_series": []}
        # Lab mode MUST NEVER read live 03_curated_kb/chart_overlays/
        if mode == "lab" and self._overlay_dir is None:
            return empty, []
        safe_sym = str(symbol or "").strip()
        if not _SAFE_SYMBOL_RE.match(safe_sym) or ".." in safe_sym:
            return empty, []
        base_dir = (self._overlay_dir if self._overlay_dir is not None else (config.curated_kb_dir / "chart_overlays")).resolve()
        if not base_dir.is_dir():
            return empty, []
        target = base_dir / f"{safe_sym}.json"
        if target.is_symlink():
            return empty, [f"已拒绝符号链接外部参考位文件: {safe_sym}.json"]
        if not target.is_file():
            return empty, []
        try:
            resolved = target.resolve()
            resolved.relative_to(base_dir)
        except ValueError:
            return empty, [f"已拒绝越界外部参考位文件: {safe_sym}.json"]
        try:
            raw = json.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            return empty, [f"外部参考位文件 {safe_sym}.json 读取/解析失败: {type(exc).__name__}"]
        return validate_and_filter_overlays(raw, as_of=as_of, source_hint=f"{safe_sym}.json")


class CockpitOverlayRegistry:
    """Registry collecting validated overlays from one or more read-only providers."""

    def __init__(self) -> None:
        self._providers: list[CockpitOverlayProvider] = []

    def register(self, provider: CockpitOverlayProvider) -> None:
        if any(p.name == provider.name for p in self._providers):
            self._providers = [provider if p.name == provider.name else p for p in self._providers]
            return
        self._providers.append(provider)

    def collect(
        self,
        config: AppConfig,
        *,
        mode: str,
        instrument_type: str,
        symbol: str,
        as_of: str,
    ) -> tuple[dict[str, Any], list[str]]:
        merged = empty_overlays_payload()
        caveats: list[str] = []
        seen_ids: dict[str, set[str]] = {"price_levels": set(), "price_zones": set(), "custom_series": set()}
        id_fields = {"price_levels": "overlay_id", "price_zones": "overlay_id", "custom_series": "series_id"}
        dups: dict[str, int] = {}
        for p_idx, provider in enumerate(self._providers):
            chunk, prov_cavs = provider.fetch(
                config, mode=mode, instrument_type=instrument_type, symbol=symbol, as_of=as_of
            )
            caveats.extend(prov_cavs)
            has_any = False
            for key in ("price_levels", "price_zones", "custom_series"):
                id_key = id_fields[key]
                for item in (chunk.get(key) or []):
                    raw_id = str(item.get(id_key) or f"{provider.name}_{p_idx}_{len(merged[key])}")
                    if raw_id in seen_ids[key]:
                        dups[key] = dups.get(key, 0) + 1
                        continue
                    seen_ids[key].add(raw_id)
                    merged[key].append(item)
                    has_any = True
            if has_any:
                merged["providers"].append(provider.name)
        if dups:
            detail = ", ".join(f"{k}×{v}" for k, v in sorted(dups.items()))
            caveats.append(f"已跳过跨源重复 ID 外部参考位: {detail}")
        return merged, caveats


def default_overlay_registry() -> CockpitOverlayRegistry:
    reg = CockpitOverlayRegistry()
    reg.register(LocalJsonOverlayProvider())
    from modules.live_cards.overlay_provider import LiveCardsOverlayProvider
    reg.register(LiveCardsOverlayProvider())
    return reg
