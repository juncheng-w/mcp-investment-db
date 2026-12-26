"""Strict forward-claim validation & claims_ops builder (zero direct DB writes, L2)."""

from __future__ import annotations

from typing import Any

from modules.core_store import AppConfig
from modules.logic_vcs.claims_validation import validate_claims_ops
from modules.logic_vcs.vocab import LogicVcsError
from modules.logic_vcs.clock import ClockProtocol, ensure_clock

from .models import FORBIDDEN_ADVICE_RE, FORWARD_CLAIM_TYPES, ForwardLedgerError
from .snapshot import format_snapshot_milestone


def _check_no_investment_advice(field_name: str, text: str) -> None:
    match = FORBIDDEN_ADVICE_RE.search(str(text or ""))
    if match:
        raise ForwardLedgerError(
            f"Field {field_name!r} contains forbidden investment-advice language: {match.group(0)!r}"
        )


def validate_forward_claim_draft(
    *,
    short_label: str,
    claim_text: str,
    claim_type: str,
    prob_estimate: float | None,
    observable_metric: str | None,
    falsification_rule: str | None,
    horizon_end_date: str | None = None,
    review_date: str | None = None,
) -> dict[str, Any]:
    """Validate claim draft inputs BEFORE freezing any immutable snapshot on disk."""
    ctype = str(claim_type or "").strip()
    if ctype not in FORWARD_CLAIM_TYPES:
        raise ForwardLedgerError(
            f"Invalid claim_type={ctype!r} for forward ledger; expected {FORWARD_CLAIM_TYPES}"
        )

    obs = str(observable_metric or "").strip()
    if not obs:
        raise ForwardLedgerError("observable_metric is required for every forward-ledger claim")
    fals = str(falsification_rule or "").strip()
    if not fals:
        raise ForwardLedgerError("falsification_rule is required for every forward-ledger claim")

    if prob_estimate is None:
        raise ForwardLedgerError(
            "prob_estimate is required and must be supplied explicitly by the Owner in [0.01, 0.99] "
            "(system will never inject a default probability)"
        )
    if isinstance(prob_estimate, bool):
        raise ForwardLedgerError("prob_estimate must be a numeric float in [0.01, 0.99], not bool")

    h_end = str(horizon_end_date).strip()[:10] if horizon_end_date else None
    r_date = str(review_date).strip()[:10] if review_date else None
    if ctype == "kill_condition":
        if not h_end and not r_date:
            raise ForwardLedgerError("kill_condition forward claim requires review_date (or horizon_end_date)")
    else:
        if not h_end:
            raise ForwardLedgerError(
                f"claim_type={ctype!r} requires explicit horizon_end_date (YYYY-MM-DD)"
            )

    clean_label = str(short_label or "").strip()
    clean_text = str(claim_text or "").strip()
    if not clean_label or not clean_text:
        raise ForwardLedgerError("short_label and claim_text are required")

    for fname, val in (
        ("short_label", clean_label),
        ("claim_text", clean_text),
        ("observable_metric", obs),
        ("falsification_rule", fals),
    ):
        _check_no_investment_advice(fname, val)

    return {
        "short_label": clean_label,
        "claim_text": clean_text,
        "claim_type": ctype,
        "prob_estimate": prob_estimate,
        "observable_metric": obs,
        "falsification_rule": fals,
        "horizon_end_date": h_end,
        "review_date": r_date,
    }


def validate_and_build_claim_op(
    config: AppConfig,
    *,
    snapshot_meta: dict[str, Any],
    short_label: str,
    claim_text: str,
    claim_type: str,
    prob_estimate: float | None,
    observable_metric: str | None,
    falsification_rule: str | None,
    horizon_end_date: str | None = None,
    review_date: str | None = None,
    uncertainty_band: str | None = None,
    extra_milestones: list[dict[str, str]] | None = None,
    clock: ClockProtocol | None = None,
) -> dict[str, Any]:
    """Validate strict falsifiability rules and return a logic_vcs-compatible claims_ops create item."""
    clk = ensure_clock(clock)
    draft = validate_forward_claim_draft(
        short_label=short_label,
        claim_text=claim_text,
        claim_type=claim_type,
        prob_estimate=prob_estimate,
        observable_metric=observable_metric,
        falsification_rule=falsification_rule,
        horizon_end_date=horizon_end_date,
        review_date=review_date,
    )

    snap_id = str(snapshot_meta.get("snapshot_id") or "").strip()
    snap_sha = str(snapshot_meta.get("payload_sha256") or "").strip()
    snap_as_of = str(snapshot_meta.get("as_of_date") or clk.as_of_date())[:10]
    if not snap_id or len(snap_sha) < 8:
        raise ForwardLedgerError("snapshot_meta must include valid snapshot_id and payload_sha256")

    ms_anchor = format_snapshot_milestone(snap_as_of, snap_id, snap_sha)
    milestones = [ms_anchor, *(extra_milestones or [])]

    raw_op: dict[str, Any] = {
        "op": "create",
        "short_label": draft["short_label"],
        "claim_text": draft["claim_text"],
        "claim_type": draft["claim_type"],
        "horizon_start_date": snap_as_of,
        "horizon_end_date": draft["horizon_end_date"],
        "review_date": draft["review_date"],
        "milestones": milestones,
        "prob_estimate": draft["prob_estimate"],
        "uncertainty_band": uncertainty_band,
        "observable_metric": draft["observable_metric"],
        "falsification_rule": draft["falsification_rule"],
    }
    # Cross-check against logic_vcs SSOT validator before returning to callers.
    try:
        validate_claims_ops(config, [raw_op])
    except LogicVcsError as exc:
        raise ForwardLedgerError(str(exc)) from exc
    return raw_op
