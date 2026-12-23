"""Pluggable SeriesAdapter protocol and shared vintage helpers (L0)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Protocol

from ..models import FetchResult


def compute_estimated_vintage(obs_date: str, release_lag_days: int, as_of_date: str) -> str:
    """Estimate first public availability date when provider lacks exact vintage history."""
    try:
        d = date.fromisoformat(obs_date[:10])
        est = d + timedelta(days=max(0, int(release_lag_days)))
        cap = date.fromisoformat(as_of_date[:10])
        return min(est, cap).isoformat()
    except ValueError:
        return as_of_date[:10]


class SeriesAdapter(Protocol):
    """Minimal contract every macro/market data-source adapter implements."""

    provider_id: str
    requires_api_key: bool

    def is_available(self) -> bool:
        """Return False when required credentials are absent so sync degrades gracefully."""
        ...

    def fetch(
        self,
        vendor_ref: dict[str, Any],
        *,
        start_date: str | None,
        as_of_date: str,
        is_revised: bool,
        release_lag_days: int,
    ) -> FetchResult:
        """Fetch raw observations for one vendor reference without applying series scale."""
        ...
