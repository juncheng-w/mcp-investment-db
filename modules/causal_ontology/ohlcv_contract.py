"""Uniform OHLCV bar contract seam for future broad-index -> ETF -> equity chart engines (L0).

Strictly defines schema & invariants only; zero network fetching or locked-module edits.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import date
from typing import Any

from .models import EpistemicDescriptor, OntologyValidationError, TemporalPolicy
from .vocab import ADJUSTMENT_POLICIES, OHLCV_INSTRUMENT_KINDS


def _is_finite_nonneg(val: float) -> bool:
    return not isinstance(val, bool) and math.isfinite(float(val)) and float(val) >= 0.0


def build_ohlcv_descriptor(
    instrument_kind: str,
    *,
    adjustment_policy: str = "split_div_adjusted",
) -> EpistemicDescriptor:
    """Return canonical EpistemicDescriptor for any OHLCV bar stream (index/etf/equity/futures)."""
    if instrument_kind not in OHLCV_INSTRUMENT_KINDS:
        raise OntologyValidationError(
            f"Invalid OHLCV instrument_kind={instrument_kind!r}; expected {OHLCV_INSTRUMENT_KINDS}"
        )
    if adjustment_policy not in ADJUSTMENT_POLICIES:
        raise OntologyValidationError(
            f"Invalid adjustment_policy={adjustment_policy!r}; expected {ADJUSTMENT_POLICIES}"
        )
    return EpistemicDescriptor(
        epistemic_domain="market",
        derivation_stage="observed",
        data_shape="ohlcv_bar",
        computation_site="external",
        tradable=True,
        instrument_kind=instrument_kind,
        temporal=TemporalPolicy(
            requires_vintage=False,
            calendar="market_trading",
            adjustment_policy=adjustment_policy,
        ),
    )


@dataclass(frozen=True)
class OhlcvBar:
    """Single validated daily/weekly OHLCV bar shared across indices, ETFs, equities & futures."""

    instrument_id: str
    instrument_kind: str
    bar_date: str
    open: float
    high: float
    low: float
    close: float
    volume: float
    adjustment_policy: str = "split_div_adjusted"

    def __post_init__(self) -> None:
        if not str(self.instrument_id or "").strip():
            raise OntologyValidationError("OhlcvBar.instrument_id must be non-empty")
        if self.instrument_kind not in OHLCV_INSTRUMENT_KINDS:
            raise OntologyValidationError(
                f"Invalid OhlcvBar.instrument_kind={self.instrument_kind!r}; expected {OHLCV_INSTRUMENT_KINDS}"
            )
        if self.adjustment_policy not in ADJUSTMENT_POLICIES:
            raise OntologyValidationError(
                f"Invalid OhlcvBar.adjustment_policy={self.adjustment_policy!r}"
            )
        try:
            date.fromisoformat(str(self.bar_date)[:10])
        except ValueError as exc:
            raise OntologyValidationError(f"Invalid OhlcvBar.bar_date={self.bar_date!r}") from exc

        for name, v in (
            ("open", self.open),
            ("high", self.high),
            ("low", self.low),
            ("close", self.close),
        ):
            if not _is_finite_nonneg(v) or float(v) <= 0.0:
                raise OntologyValidationError(f"OhlcvBar.{name} must be finite > 0, got {v!r}")
        if not _is_finite_nonneg(self.volume):
            raise OntologyValidationError(f"OhlcvBar.volume must be finite >= 0, got {self.volume!r}")
        if float(self.high) < max(float(self.open), float(self.close)):
            raise OntologyValidationError("OhlcvBar.high must be >= max(open, close)")
        if float(self.low) > min(float(self.open), float(self.close)):
            raise OntologyValidationError("OhlcvBar.low must be <= min(open, close)")

    def descriptor(self) -> EpistemicDescriptor:
        return build_ohlcv_descriptor(self.instrument_kind, adjustment_policy=self.adjustment_policy)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "epistemic_domain": "market", "data_shape": "ohlcv_bar", "tradable": True}


OHLCV_DEFAULT_DESCRIPTOR: EpistemicDescriptor = build_ohlcv_descriptor("index")
