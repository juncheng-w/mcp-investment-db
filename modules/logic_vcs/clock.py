"""ClockProtocol seam re-exported from L0 modules.virtual_clock (RFC-001 & RFC-002).

IMPORTANT: No bare datetime.now()/date.today() calls are allowed inside modules/logic_vcs/.
All live wall-clock access delegates to modules.virtual_clock.clock.
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from modules.virtual_clock.clock import (
    ClockProtocol,
    ResearchClock,
    ensure_research_clock,
    format_utc_iso,
    normalize_utc_dt,
    parse_as_of_utc,
)
from modules.virtual_clock.network_gate import (
    VirtualClockNetworkBlockedError,
    VirtualClockWriteViolationError,
)


def parse_iso_utc(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into timezone-aware UTC datetime."""
    return parse_as_of_utc(raw)


class LiveClock(ResearchClock):
    """Default real-time UTC clock (mode='live', zero virtual overrides)."""

    def __init__(self) -> None:
        super().__init__()


class FixedClock:
    """Deterministic fixed-timestamp clock for genesis backfill and unit tests.

    Preserves real wall clock in wall_now_utc() for audit recorded_at fields, while
    allowing deterministic committed_at/effective_date values.
    """

    def __init__(
        self,
        now_utc_value: datetime | str,
        *,
        mode: str = "live",
        is_virtual: bool = False,
        sandbox_id: str | None = None,
        wall_now_override: datetime | str | None = None,
    ) -> None:
        self._now = (
            parse_iso_utc(now_utc_value)
            if isinstance(now_utc_value, str)
            else normalize_utc_dt(now_utc_value)
        )
        self._mode = mode
        self._is_virtual = is_virtual
        self._sandbox_id = sandbox_id
        self._wall_override = (
            (
                parse_iso_utc(wall_now_override)
                if isinstance(wall_now_override, str)
                else normalize_utc_dt(wall_now_override)
            )
            if wall_now_override is not None
            else None
        )

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_virtual(self) -> bool:
        return self._is_virtual

    @property
    def sandbox_id(self) -> str | None:
        return self._sandbox_id

    def now_utc(self) -> datetime:
        return self._now

    def today(self) -> date:
        return self._now.date()

    def as_of_date(self) -> str:
        return self.today().isoformat()

    def wall_now_utc(self) -> datetime:
        if self._wall_override is not None:
            return self._wall_override
        return ResearchClock.live().wall_now_utc()

    def assert_live_network_allowed(self, action: str) -> None:
        if self._is_virtual:
            raise VirtualClockNetworkBlockedError(
                f"Live network action blocked under virtual clock: {action}"
            )

    def assert_write_target_allowed(
        self, target_path: Path, prod_data_dir: Path | None = None
    ) -> None:
        if not self._is_virtual or prod_data_dir is None:
            return
        resolved_target = target_path.resolve()
        resolved_prod = prod_data_dir.resolve()
        try:
            resolved_target.relative_to(resolved_prod)
        except ValueError:
            return
        raise VirtualClockWriteViolationError(
            f"Virtual clock blocked write inside production data dir: {resolved_target}"
        )


def ensure_clock(clock: ClockProtocol | None = None) -> ClockProtocol:
    """Return the provided clock or instantiate a default LiveClock (ResearchClock.live())."""
    return ensure_research_clock(clock)


__all__ = [
    "ClockProtocol",
    "FixedClock",
    "LiveClock",
    "ResearchClock",
    "ensure_clock",
    "format_utc_iso",
    "normalize_utc_dt",
    "parse_iso_utc",
]
