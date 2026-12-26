"""Immutable L0 dataclasses for the 3-axis epistemic ontology contract (RFC-009)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
import re
from typing import Any

from .vocab import PROVENANCE_BASES

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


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


@dataclass(frozen=True)
class ProvenanceSpec:
    """Mandatory provenance record for CausalEdge and BusinessUnitMapping (Schema 2.0.0)."""

    knowledge_basis: str
    authored_with_hindsight: bool
    evidence_ref: str | None = None
    evidence_date: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _validate_prov_iso(raw: Any, field_name: str) -> str:
    val = str(raw or "").strip()
    if not _ISO_DATE_RE.fullmatch(val):
        raise OntologyValidationError(f"Invalid {field_name}={raw!r}; expected strict YYYY-MM-DD")
    try:
        date.fromisoformat(val)
    except ValueError as exc:
        raise OntologyValidationError(f"Invalid {field_name}={raw!r}; expected valid YYYY-MM-DD") from exc
    return val


def validate_provenance_spec(
    owner: str,
    prov: Any,
    *,
    max_evidence_date: str | None = None,
) -> ProvenanceSpec:
    """Enforce Schema 2.0.0 provenance invariants (no silent gaps, no look-ahead evidence_date)."""
    if not isinstance(prov, ProvenanceSpec):
        raise OntologyValidationError(f"{owner} requires a valid ProvenanceSpec")
    if prov.knowledge_basis not in PROVENANCE_BASES:
        raise OntologyValidationError(
            f"{owner} invalid knowledge_basis={prov.knowledge_basis!r}; expected {PROVENANCE_BASES}"
        )
    if not isinstance(prov.authored_with_hindsight, bool):
        raise OntologyValidationError(f"{owner} authored_with_hindsight must be a boolean")

    ev_ref = str(prov.evidence_ref).strip() if prov.evidence_ref is not None else None
    if ev_ref == "":
        ev_ref = None
    ev_date: str | None = None
    if prov.evidence_date is not None:
        ev_date = _validate_prov_iso(prov.evidence_date, f"{owner}.provenance.evidence_date")

    if prov.knowledge_basis != "analyst_inference":
        if not ev_ref:
            raise OntologyValidationError(
                f"{owner} knowledge_basis={prov.knowledge_basis!r} requires non-empty evidence_ref"
            )
        if not ev_date:
            raise OntologyValidationError(
                f"{owner} knowledge_basis={prov.knowledge_basis!r} requires valid evidence_date"
            )

    if ev_date is not None and max_evidence_date is not None:
        cutoff = max_evidence_date[:10]
        if ev_date > cutoff:
            raise OntologyValidationError(
                f"{owner} provenance.evidence_date ({ev_date}) > disclosed_at ({cutoff}); look-ahead rejected"
            )
    return prov


def parse_provenance_dict(owner: str, raw: Any) -> ProvenanceSpec:
    """Parse mandatory JSON provenance object into a ProvenanceSpec."""
    if not isinstance(raw, dict):
        raise OntologyValidationError(f"{owner} missing mandatory 'provenance' object (Schema 2.0.0)")
    hindsight = raw.get("authored_with_hindsight")
    if not isinstance(hindsight, bool):
        raise OntologyValidationError(f"{owner} provenance.authored_with_hindsight must be a boolean")
    return ProvenanceSpec(
        knowledge_basis=str(raw.get("knowledge_basis") or "").strip(),
        authored_with_hindsight=hindsight,
        evidence_ref=raw.get("evidence_ref"),
        evidence_date=raw.get("evidence_date"),
    )
