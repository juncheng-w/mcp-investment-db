"""Data models and validation helpers for macro_ingestor (L0, zero LLM)."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_SERIES_KEY_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]+$")

VINTAGE_PRECISIONS: frozenset[str] = frozenset({"exact", "estimated", "derived"})


class MacroIngestError(RuntimeError):
    """Base error for macro_ingestor operations."""


class ProviderUnavailableError(MacroIngestError):
    """Raised when a provider is unavailable (e.g. missing API key)."""


class AdapterFetchError(MacroIngestError):
    """Raised when an adapter fails to fetch or parse upstream data."""


def validate_iso_date(raw: Any, field_name: str = "date") -> str:
    val = str(raw or "").strip()
    if not _ISO_DATE_RE.match(val):
        raise MacroIngestError(f"{field_name} must be YYYY-MM-DD, got {raw!r}")
    try:
        date.fromisoformat(val)
    except ValueError as exc:
        raise MacroIngestError(f"{field_name} is not a valid calendar date: {raw!r}") from exc
    return val


def validate_series_key(raw: Any) -> str:
    val = str(raw or "").strip().lower()
    if not _SERIES_KEY_RE.match(val):
        raise MacroIngestError(
            f"Invalid canonical series key {raw!r}; expected '<category>.<name>' (lowercase alphanumeric/underscore)"
        )
    return val


def parse_finite_float(raw: Any) -> float | None:
    """Parse upstream numeric string/value; return None for missing markers ('.', '', null)."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        text = raw.strip()
        if not text or text in {".", "-", "N/A", "NA", "null", "None", "nan", "NaN"}:
            return None
        text = text.replace(",", "")
        try:
            num = float(text)
        except ValueError:
            return None
    else:
        try:
            num = float(raw)
        except (TypeError, ValueError):
            return None
    if not math.isfinite(num):
        return None
    return num


@dataclass(frozen=True)
class RawObservation:
    """Single normalized bitemporal observation."""

    obs_date: str
    value: float
    vintage_date: str
    vintage_precision: str = "estimated"

    def __post_init__(self) -> None:
        validate_iso_date(self.obs_date, "obs_date")
        validate_iso_date(self.vintage_date, "vintage_date")
        if isinstance(self.value, bool) or not math.isfinite(float(self.value)):
            raise MacroIngestError(f"Observation value must be finite, got {self.value!r}")
        if self.vintage_precision not in VINTAGE_PRECISIONS:
            raise MacroIngestError(
                f"Invalid vintage_precision {self.vintage_precision!r}; expected {sorted(VINTAGE_PRECISIONS)}"
            )


@dataclass(frozen=True)
class FetchResult:
    """Adapter fetch output including optional raw payload for Layer 1 audit archival."""

    provider_id: str
    source_ref: str
    observations: list[RawObservation]
    raw_bytes: bytes | None = None
    raw_ext: str = "json"
    raw_meta: dict[str, Any] | None = None


@dataclass(frozen=True)
class ProviderSpec:
    """Single vendor binding within a canonical series fallback chain."""

    provider: str
    ref: dict[str, Any]
    scale: float = 1.0


@dataclass(frozen=True)
class SeriesDefinition:
    """Declarative specification for a canonical series (including RFC-009 ontology metadata)."""

    canonical_id: str
    title: str
    category: str
    unit: str
    frequency: str
    freshness_days: int
    is_revised: bool = False
    release_lag_days: int = 0
    providers: list[ProviderSpec] = field(default_factory=list)
    derived: dict[str, Any] | None = None
    epistemic_domain: str = "world"
    derivation_stage: str = "observed"
    computation_site: str = "external"
    data_shape: str = "scalar_ts"
    tradable: bool = False
    instrument_kind: str | None = None
    methodology_ref: str | None = None
    formula_version: str | None = None
    proxy_note: str | None = None
    requires_vintage: bool = True
    calendar: str = "macro_release"

    @property
    def is_derived(self) -> bool:
        return self.derived is not None

    @property
    def preferred_providers(self) -> list[str]:
        if self.is_derived:
            return ["derived"]
        return [p.provider for p in self.providers]

    def ontology_dict(self) -> dict[str, Any]:
        return {
            "epistemic_domain": self.epistemic_domain,
            "derivation_stage": self.derivation_stage,
            "computation_site": self.computation_site,
            "data_shape": self.data_shape,
            "tradable": self.tradable,
            "instrument_kind": self.instrument_kind,
            "methodology_ref": self.methodology_ref,
            "formula_version": self.formula_version,
            "proxy_note": self.proxy_note,
            "requires_vintage": self.requires_vintage,
            "calendar": self.calendar,
        }
