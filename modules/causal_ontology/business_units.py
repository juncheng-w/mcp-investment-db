"""Bitemporal PoT company business-unit mapping layer (RFC-009, L0).

Bridges named companies (listed Tickers AND `unlisted:<Name>` entities) onto anonymous
PhysicalNodes in a CausalGraph with strict `disclosed_at <= as_of` and
`effective_from <= as_of` Point-in-Time visibility.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .graph import CausalGraph
from .models import (
    OntologyValidationError,
    ProvenanceSpec,
    parse_provenance_dict,
    validate_provenance_spec,
)
from .vocab import EXPOSURE_ROLES, PACK_SCHEMA_VERSION

_LISTED_ID_RE = re.compile(r"^[A-Z0-9][A-Z0-9.\-]{0,11}$")
_UNLISTED_ID_RE = re.compile(r"^unlisted:[A-Za-z0-9_.\-]{2,64}$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _validate_iso(raw: str, field_name: str) -> str:
    val = str(raw or "").strip()
    if not _ISO_DATE_RE.fullmatch(val):
        raise OntologyValidationError(f"Invalid {field_name}={raw!r}; expected strict YYYY-MM-DD")
    try:
        date.fromisoformat(val)
    except ValueError as exc:
        raise OntologyValidationError(f"Invalid {field_name}={raw!r}; expected valid YYYY-MM-DD") from exc
    return val


def _validate_company_id(raw: str) -> str:
    cid = str(raw or "").strip()
    if _LISTED_ID_RE.fullmatch(cid) or _UNLISTED_ID_RE.fullmatch(cid):
        return cid
    raise OntologyValidationError(
        f"Invalid company_id={raw!r}; expected uppercase Ticker or 'unlisted:<Name>'"
    )


@dataclass(frozen=True)
class BusinessUnitMapping:
    """Single time-bounded mapping from a company business unit to PhysicalNode(s)."""

    mapping_id: str
    company_id: str
    unit_id: str
    unit_label: str
    effective_from: str
    disclosed_at: str
    mounted_node_ids: tuple[str, ...]
    exposure_role: str
    provenance: ProvenanceSpec
    effective_to: str | None = None
    hard_segment_ref: dict[str, Any] | None = None
    soft_fact_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["mounted_node_ids"] = list(self.mounted_node_ids)
        d["soft_fact_ids"] = list(self.soft_fact_ids)
        d["provenance"] = self.provenance.to_dict()
        return d


def validate_business_unit_mapping(
    unit: BusinessUnitMapping,
    *,
    graph: CausalGraph | None = None,
) -> BusinessUnitMapping:
    """Validate structural, temporal, and graph-mount invariants of a BusinessUnitMapping."""
    if not str(unit.mapping_id or "").strip():
        raise OntologyValidationError("BusinessUnitMapping.mapping_id must be non-empty")
    _validate_company_id(unit.company_id)
    if not str(unit.unit_id or "").strip() or not str(unit.unit_label or "").strip():
        raise OntologyValidationError(f"Mapping {unit.mapping_id!r} missing unit_id or unit_label")

    eff_from = _validate_iso(unit.effective_from, "effective_from")
    disclosed = _validate_iso(unit.disclosed_at, "disclosed_at")
    if unit.effective_to is not None:
        eff_to = _validate_iso(unit.effective_to, "effective_to")
        if eff_to < eff_from:
            raise OntologyValidationError(
                f"Mapping {unit.mapping_id!r} effective_to {eff_to} < effective_from {eff_from}"
            )
    validate_provenance_spec(
        f"Mapping {unit.mapping_id!r}", unit.provenance, max_evidence_date=disclosed
    )

    if unit.exposure_role not in EXPOSURE_ROLES:
        raise OntologyValidationError(
            f"Mapping {unit.mapping_id!r} invalid exposure_role={unit.exposure_role!r}; "
            f"expected {EXPOSURE_ROLES}"
        )
    if not unit.mounted_node_ids:
        raise OntologyValidationError(
            f"Mapping {unit.mapping_id!r} must mount at least one PhysicalNode"
        )
    if graph is not None:
        for nid in unit.mounted_node_ids:
            if nid not in graph.nodes:
                raise OntologyValidationError(
                    f"Mapping {unit.mapping_id!r} mounts unknown PhysicalNode {nid!r}"
                )

    if unit.hard_segment_ref is not None:
        if not isinstance(unit.hard_segment_ref, dict):
            raise OntologyValidationError(f"Mapping {unit.mapping_id!r} hard_segment_ref must be an object")
        share = unit.hard_segment_ref.get("revenue_share")
        if share is not None:
            if isinstance(share, bool):
                raise OntologyValidationError(f"Mapping {unit.mapping_id!r} revenue_share cannot be bool")
            try:
                share_f = float(share)
            except (TypeError, ValueError) as exc:
                raise OntologyValidationError(
                    f"Mapping {unit.mapping_id!r} invalid revenue_share={share!r}"
                ) from exc
            if not (0.0 <= share_f <= 1.0):
                raise OntologyValidationError(
                    f"Mapping {unit.mapping_id!r} revenue_share={share_f} must be in [0, 1]"
                )
    return unit


def load_business_units(
    path: Path,
    *,
    graph: CausalGraph | None = None,
) -> tuple[BusinessUnitMapping, ...]:
    """Load and validate a list of BusinessUnitMappings from a JSON file."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise OntologyValidationError("Business units JSON root must be an object with schema_version='2.0.0'")
    schema_version = str(raw.get("schema_version") or "").strip()
    if schema_version != PACK_SCHEMA_VERSION:
        raise OntologyValidationError(
            f"Business units schema_version must be {PACK_SCHEMA_VERSION!r}, got {schema_version!r} "
            "(pre-2.0.0 packs without mandatory provenance are rejected)"
        )
    entries = raw.get("mappings")
    if not isinstance(entries, list):
        raise OntologyValidationError("Business units JSON must contain a 'mappings' array")

    seen_ids: set[str] = set()
    out: list[BusinessUnitMapping] = []
    for item in entries:
        mid = str(item.get("mapping_id") or "").strip()
        if mid in seen_ids:
            raise OntologyValidationError(f"Duplicate mapping_id: {mid!r}")
        seen_ids.add(mid)
        eff_to = str(item["effective_to"]).strip()[:10] if item.get("effective_to") else None
        prov = parse_provenance_dict(f"Mapping {mid!r}", item.get("provenance"))
        unit = BusinessUnitMapping(
            mapping_id=mid,
            company_id=str(item.get("company_id") or "").strip(),
            unit_id=str(item.get("unit_id") or "").strip(),
            unit_label=str(item.get("unit_label") or "").strip(),
            effective_from=str(item.get("effective_from") or "").strip(),
            effective_to=eff_to,
            disclosed_at=str(item.get("disclosed_at") or "").strip(),
            mounted_node_ids=tuple(
                str(x).strip() for x in (item.get("mounted_node_ids") or []) if str(x).strip()
            ),
            exposure_role=str(item.get("exposure_role") or "").strip(),
            provenance=prov,
            hard_segment_ref=item.get("hard_segment_ref"),
            soft_fact_ids=tuple(str(x).strip() for x in (item.get("soft_fact_ids") or []) if str(x).strip()),
        )
        out.append(validate_business_unit_mapping(unit, graph=graph))
    return tuple(out)


def _is_visible_pit(unit: BusinessUnitMapping, cutoff: str) -> bool:
    if unit.disclosed_at[:10] > cutoff:
        return False
    if unit.effective_from[:10] > cutoff:
        return False
    if unit.effective_to is not None and unit.effective_to[:10] < cutoff:
        return False
    return True


def query_company_units_pit(
    units: Sequence[BusinessUnitMapping],
    company_id: str,
    as_of: str,
) -> list[BusinessUnitMapping]:
    """Return business-unit mappings disclosed & active for company_id strictly at as_of."""
    cid = _validate_company_id(company_id)
    cutoff = _validate_iso(as_of, "as_of")
    return [u for u in units if u.company_id == cid and _is_visible_pit(u, cutoff)]


def find_exposed_companies_pit(
    units: Sequence[BusinessUnitMapping],
    node_ids: Iterable[str],
    as_of: str,
    *,
    roles: Iterable[str] | None = None,
) -> list[BusinessUnitMapping]:
    """Reverse-lookup company business units mounted on target PhysicalNode(s) at as_of."""
    targets = {str(n).strip() for n in node_ids if str(n).strip()}
    if not targets:
        return []
    cutoff = _validate_iso(as_of, "as_of")
    role_filter = set(roles) if roles is not None else None
    hits: list[BusinessUnitMapping] = []
    for u in units:
        if not _is_visible_pit(u, cutoff):
            continue
        if role_filter is not None and u.exposure_role not in role_filter:
            continue
        if targets.intersection(u.mounted_node_ids):
            hits.append(u)
    return hits
