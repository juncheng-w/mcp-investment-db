"""Immutable L0 dataclasses for the 3-axis epistemic ontology contract (RFC-009)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


class OntologyValidationError(ValueError):
    """Raised when an epistemic descriptor, OHLCV bar, graph, or mapping violates an invariant."""


@dataclass(frozen=True)
class TemporalPolicy:
    """Point-in-Time alignment and revision requirements for a data asset."""

    requires_vintage: bool
    calendar: str
    adjustment_policy: str = "none"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LineageSpec:
    """Engineering provenance metadata distinguishing raw pulls, vendor math & local formulas."""

    inputs: tuple[str, ...] = ()
    formula_version: str | None = None
    methodology_ref: str | None = None
    params_schema: dict[str, Any] = field(default_factory=dict)
    proxy_note: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "inputs": list(self.inputs),
            "formula_version": self.formula_version,
            "methodology_ref": self.methodology_ref,
            "params_schema": dict(self.params_schema),
            "proxy_note": self.proxy_note,
        }


@dataclass(frozen=True)
class EpistemicDescriptor:
    """Complete 3-axis ontology tag attached to any series, event, bar, or graph asset."""

    epistemic_domain: str
    derivation_stage: str
    data_shape: str
    computation_site: str = "external"
    tradable: bool = False
    instrument_kind: str | None = None
    temporal: TemporalPolicy = field(
        default_factory=lambda: TemporalPolicy(requires_vintage=True, calendar="macro_release")
    )
    lineage: LineageSpec = field(default_factory=LineageSpec)

    def to_dict(self) -> dict[str, Any]:
        return {
            "epistemic_domain": self.epistemic_domain,
            "derivation_stage": self.derivation_stage,
            "data_shape": self.data_shape,
            "computation_site": self.computation_site,
            "tradable": self.tradable,
            "instrument_kind": self.instrument_kind,
            "temporal": self.temporal.to_dict(),
            "lineage": self.lineage.to_dict(),
        }


@dataclass(frozen=True)
class BridgeProvenance:
    """Immutable nameplate carried when scalar_ts metrics cross into discrete_event intel feeds."""

    origin_epistemic_domain: str
    origin_derivation_stage: str
    origin_series_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "origin_epistemic_domain": self.origin_epistemic_domain,
            "origin_derivation_stage": self.origin_derivation_stage,
            "origin_series_ids": list(self.origin_series_ids),
        }
