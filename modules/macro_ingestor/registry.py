"""Declarative catalog loader and deterministic derived-series calculator (L0)."""

from __future__ import annotations

import calendar
import json
from bisect import bisect_right
from pathlib import Path
from typing import Any

from .models import MacroIngestError, ProviderSpec, RawObservation, SeriesDefinition, validate_series_key

DEFAULT_CATALOG_PATH = Path(__file__).resolve().parent / "catalog.json"


def _parse_series_entry(raw: dict[str, Any]) -> SeriesDefinition:
    if not isinstance(raw, dict):
        raise MacroIngestError("Catalog series entry must be a JSON object")
    cid = validate_series_key(raw.get("canonical_id"))
    title = str(raw.get("title") or "").strip()
    category = str(raw.get("category") or "").strip()
    unit = str(raw.get("unit") or "").strip()
    frequency = str(raw.get("frequency") or "").strip()
    if not title or not category or not unit or not frequency:
        raise MacroIngestError(f"Catalog series {cid!r} missing required metadata fields")
    freshness_days = int(raw.get("freshness_days") or 30)
    if freshness_days < 1:
        raise MacroIngestError(f"Catalog series {cid!r} freshness_days must be >= 1")

    derived = raw.get("derived")
    providers: list[ProviderSpec] = []
    if derived is not None:
        if not isinstance(derived, dict) or derived.get("kind") not in ("yoy_pct", "ratio"):
            raise MacroIngestError(f"Catalog series {cid!r} has invalid derived spec: {derived!r}")
    else:
        raw_providers = raw.get("providers") or []
        if not isinstance(raw_providers, list) or not raw_providers:
            raise MacroIngestError(f"Catalog series {cid!r} must declare at least one provider")
        for p in raw_providers:
            if not isinstance(p, dict) or not str(p.get("provider") or "").strip():
                raise MacroIngestError(f"Catalog series {cid!r} has invalid provider entry: {p!r}")
            scale = float(p.get("scale", 1.0))
            if scale == 0:
                raise MacroIngestError(f"Catalog series {cid!r} provider scale cannot be 0")
            ref = p.get("ref") or {}
            if not isinstance(ref, dict):
                raise MacroIngestError(f"Catalog series {cid!r} provider ref must be an object")
            providers.append(ProviderSpec(provider=str(p["provider"]).strip(), ref=ref, scale=scale))

    return SeriesDefinition(
        canonical_id=cid,
        title=title,
        category=category,
        unit=unit,
        frequency=frequency,
        freshness_days=freshness_days,
        is_revised=bool(raw.get("is_revised", False)),
        release_lag_days=max(0, int(raw.get("release_lag_days") or 0)),
        providers=providers,
        derived=derived,
    )


def load_catalog(catalog_path: Path | None = None) -> dict[str, SeriesDefinition]:
    """Load and validate catalog.json into an ordered canonical_id -> SeriesDefinition dict."""
    path = catalog_path.resolve() if catalog_path is not None else DEFAULT_CATALOG_PATH
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise MacroIngestError(f"Failed to load macro catalog [{path}]: {exc}") from exc
    entries = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        raise MacroIngestError(f"Macro catalog [{path}] missing non-empty 'series' array")
    catalog: dict[str, SeriesDefinition] = {}
    for entry in entries:
        defn = _parse_series_entry(entry)
        if defn.canonical_id in catalog:
            raise MacroIngestError(f"Duplicate canonical_id in catalog: {defn.canonical_id}")
        catalog[defn.canonical_id] = defn
    return catalog


def list_canonical_ids(catalog_path: Path | None = None) -> list[str]:
    return list(load_catalog(catalog_path).keys())


def _shift_months_date(obs_date: str, months_back: int) -> str:
    year = int(obs_date[:4])
    month = int(obs_date[5:7]) - months_back
    day = int(obs_date[8:10])
    while month <= 0:
        year -= 1
        month += 12
    while month > 12:
        year += 1
        month -= 12
    max_day = calendar.monthrange(year, month)[1]
    return f"{year:04d}-{month:02d}-{min(day, max_day):02d}"


def _index_by_obs_date(observations: list[RawObservation]) -> dict[str, tuple[list[str], list[float]]]:
    grouped: dict[str, dict[str, float]] = {}
    for obs in observations:
        grouped.setdefault(obs.obs_date, {})[obs.vintage_date] = obs.value
    indexed: dict[str, tuple[list[str], list[float]]] = {}
    for od, vmap in grouped.items():
        vdates = sorted(vmap.keys())
        indexed[od] = (vdates, [vmap[v] for v in vdates])
    return indexed


def _value_as_of(indexed_entry: tuple[list[str], list[float]] | None, vintage_date: str) -> float | None:
    if indexed_entry is None:
        return None
    vdates, vals = indexed_entry
    pos = bisect_right(vdates, vintage_date) - 1
    if pos < 0:
        return None
    return vals[pos]


def compute_derived_observations(
    defn: SeriesDefinition,
    obs_by_series: dict[str, list[RawObservation]],
) -> list[RawObservation]:
    """Compute PoT-safe derived observations deterministically (never fabricate 0)."""
    spec = defn.derived
    if not spec:
        return []
    kind = spec["kind"]
    out: list[RawObservation] = []

    if kind == "yoy_pct":
        src_id = validate_series_key(spec.get("source"))
        lag_months = max(1, int(spec.get("lag_months") or 12))
        src_obs = obs_by_series.get(src_id) or []
        indexed = _index_by_obs_date(src_obs)
        for obs_date in sorted(indexed.keys()):
            prev_date = _shift_months_date(obs_date, lag_months)
            prev_entry = indexed.get(prev_date)
            if prev_entry is None:
                continue
            cur_vdates, _ = indexed[obs_date]
            prev_vdates, _ = prev_entry
            first_cur_v = cur_vdates[0]
            union_vintages = sorted(
                set(cur_vdates) | {v for v in prev_vdates if v >= first_cur_v}
            )
            for vd in union_vintages:
                cur_val = _value_as_of(indexed[obs_date], vd)
                prev_val = _value_as_of(prev_entry, vd)
                if cur_val is None or prev_val is None or prev_val <= 0:
                    continue
                out.append(
                    RawObservation(
                        obs_date=obs_date,
                        value=(cur_val / prev_val) - 1.0,
                        vintage_date=vd,
                        vintage_precision="derived",
                    )
                )
        return out

    if kind == "ratio":
        num_id = validate_series_key(spec.get("numerator"))
        den_id = validate_series_key(spec.get("denominator"))
        num_idx = _index_by_obs_date(obs_by_series.get(num_id) or [])
        den_idx = _index_by_obs_date(obs_by_series.get(den_id) or [])
        common_dates = sorted(set(num_idx.keys()) & set(den_idx.keys()))
        for od in common_dates:
            nv_dates, _ = num_idx[od]
            dv_dates, _ = den_idx[od]
            union_vintages = sorted(set(nv_dates) | set(dv_dates))
            for vd in union_vintages:
                num_val = _value_as_of(num_idx[od], vd)
                den_val = _value_as_of(den_idx[od], vd)
                if num_val is None or den_val is None or den_val == 0:
                    continue
                out.append(
                    RawObservation(
                        obs_date=od,
                        value=num_val / den_val,
                        vintage_date=vd,
                        vintage_precision="derived",
                    )
                )
        return out

    raise MacroIngestError(f"Unsupported derived kind: {kind!r}")
