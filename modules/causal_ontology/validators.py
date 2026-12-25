"""Deterministic validators enforcing the RFC-009 3-axis ontology invariants (L0)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence

from .models import BridgeProvenance, EpistemicDescriptor, OntologyValidationError
from .vocab import (
    ADJUSTMENT_POLICIES,
    CALENDAR_TYPES,
    COMPUTATION_SITES,
    DATA_SHAPES,
    DERIVATION_STAGES,
    EPISTEMIC_DOMAINS,
    INSTRUMENT_KINDS,
    infer_epistemic_domain,
)


def _check_enum(value: str, allowed: tuple[str, ...], field_name: str) -> None:
    if value not in allowed:
        raise OntologyValidationError(
            f"Invalid {field_name}={value!r}; expected one of {allowed}"
        )


def validate_epistemic_descriptor(
    desc: EpistemicDescriptor,
    *,
    input_domains: Iterable[str] | None = None,
) -> EpistemicDescriptor:
    """Validate an EpistemicDescriptor against all RFC-009 structural and causal invariants."""
    if desc.tradable is not True and desc.tradable is not False:
        raise OntologyValidationError(
            f"EpistemicDescriptor.tradable must be bool, got {desc.tradable!r}"
        )
    _check_enum(desc.epistemic_domain, EPISTEMIC_DOMAINS, "epistemic_domain")
    _check_enum(desc.derivation_stage, DERIVATION_STAGES, "derivation_stage")
    _check_enum(desc.data_shape, DATA_SHAPES, "data_shape")
    _check_enum(desc.computation_site, COMPUTATION_SITES, "computation_site")
    _check_enum(desc.temporal.calendar, CALENDAR_TYPES, "temporal.calendar")
    _check_enum(desc.temporal.adjustment_policy, ADJUSTMENT_POLICIES, "temporal.adjustment_policy")

    if desc.instrument_kind is not None:
        _check_enum(desc.instrument_kind, INSTRUMENT_KINDS, "instrument_kind")

    expected_calendar = {
        "world": "macro_release",
        "market": "market_trading",
        "mixed": "mixed_release_and_trading",
    }[desc.epistemic_domain]
    if desc.temporal.calendar != "event_timestamp" and desc.temporal.calendar != expected_calendar:
        raise OntologyValidationError(
            f"epistemic_domain={desc.epistemic_domain!r} requires calendar={expected_calendar!r} "
            f"(or 'event_timestamp'), got {desc.temporal.calendar!r}"
        )

    if desc.derivation_stage == "observed":
        if desc.computation_site != "external":
            raise OntologyValidationError(
                "derivation_stage='observed' requires computation_site='external'"
            )
        if desc.lineage.inputs or desc.lineage.formula_version or desc.lineage.params_schema:
            raise OntologyValidationError(
                "derivation_stage='observed' must not declare local inputs, formula_version, or params_schema"
            )
    else:
        # derived / system_metric are never directly tradable instruments.
        if desc.tradable:
            raise OntologyValidationError(
                f"derivation_stage={desc.derivation_stage!r} cannot have tradable=True"
            )
        if desc.computation_site == "local":
            if not desc.lineage.inputs:
                raise OntologyValidationError(
                    f"local {desc.derivation_stage!r} requires non-empty lineage.inputs"
                )
            if not (desc.lineage.formula_version and desc.lineage.formula_version.strip()):
                raise OntologyValidationError(
                    f"local {desc.derivation_stage!r} requires non-empty lineage.formula_version"
                )
            if desc.derivation_stage == "system_metric" and not desc.lineage.params_schema:
                raise OntologyValidationError(
                    "local 'system_metric' requires non-empty lineage.params_schema"
                )
            if input_domains is None:
                raise OntologyValidationError(
                    f"local {desc.derivation_stage!r} requires input_domains for automatic domain propagation"
                )
            in_dom_list = list(input_domains)
            if len(in_dom_list) != len(desc.lineage.inputs):
                raise OntologyValidationError(
                    f"input_domains length ({len(in_dom_list)}) must match lineage.inputs ({len(desc.lineage.inputs)})"
                )
            try:
                expected_domain = infer_epistemic_domain(in_dom_list)
            except ValueError as exc:
                raise OntologyValidationError(str(exc)) from exc
            if desc.epistemic_domain != expected_domain:
                raise OntologyValidationError(
                    f"Declared epistemic_domain={desc.epistemic_domain!r} conflicts with "
                    f"inferred domain {expected_domain!r} from inputs"
                )
        else:
            if not (desc.lineage.methodology_ref and desc.lineage.methodology_ref.strip()):
                raise OntologyValidationError(
                    f"external {desc.derivation_stage!r} requires non-empty lineage.methodology_ref"
                )

    if desc.epistemic_domain == "world" and desc.tradable:
        raise OntologyValidationError(
            "epistemic_domain='world' cannot be tradable=True (tradable instruments belong to 'market')"
        )
    if desc.epistemic_domain in {"world", "mixed"} and not desc.temporal.requires_vintage:
        raise OntologyValidationError(
            f"epistemic_domain={desc.epistemic_domain!r} requires temporal.requires_vintage=True"
        )
    return desc


def build_bridge_provenance(
    series_domains: Mapping[str, str],
    series_ids: Sequence[str],
    *,
    stage: str = "derived",
) -> BridgeProvenance:
    """Create a validated BridgeProvenance nameplate with auto-inferred origin_epistemic_domain."""
    _check_enum(stage, ("derived", "system_metric"), "origin_derivation_stage")
    cleaned = tuple(dict.fromkeys(str(sid).strip() for sid in series_ids if str(sid).strip()))
    if not cleaned:
        raise OntologyValidationError("Bridge provenance requires at least one origin series_id")
    upstream_domains: list[str] = []
    for sid in cleaned:
        if sid not in series_domains:
            raise OntologyValidationError(f"Unknown origin series_id for bridge provenance: {sid!r}")
        upstream_domains.append(series_domains[sid])
    try:
        origin_dom = infer_epistemic_domain(upstream_domains)
    except ValueError as exc:
        raise OntologyValidationError(str(exc)) from exc
    return BridgeProvenance(
        origin_epistemic_domain=origin_dom,
        origin_derivation_stage=stage,
        origin_series_ids=cleaned,
    )
