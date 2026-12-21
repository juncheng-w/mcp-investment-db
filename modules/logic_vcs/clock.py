"""ClockProtocol seam and default LiveClock/FixedClock for RFC-001 & RFC-002.

IMPORTANT: This is the ONLY file in modules/logic_vcs/ permitted to call datetime.now().
All other files must accept/use an injected ClockProtocol instance.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class ClockProtocol(Protocol):
    """Minimal clock interface shared between RFC-001 (logic_vcs) and RFC-002 (virtual_clock)."""

    @property
    def mode(self) -> str: ...

    @property
    def is_virtual(self) -> bool: ...

    @property
    def sandbox_id(self) -> str | None: ...

    def now_utc(self) -> datetime: ...

    def today(self) -> date: ...

    def as_of_date(self) -> str: ...

    def wall_now_utc(self) -> datetime: ...

    def assert_live_network_allowed(self, action: str) -> None: ...

    def assert_write_target_allowed(
        self, target_path: Path, prod_data_dir: Path | None = None
    ) -> None: ...


def normalize_utc_dt(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_iso(dt: datetime) -> str:
    """Format a datetime as canonical UTC ISO-8601 string (YYYY-MM-DDTHH:MM:SSZ)."""
    return normalize_utc_dt(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso_utc(raw: str) -> datetime:
    """Parse an ISO-8601 timestamp string into timezone-aware UTC datetime."""
    cleaned = raw.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    return normalize_utc_dt(dt)


class LiveClock:
    """Default real-time UTC clock (mode='live', zero virtual overrides)."""

    @property
    def mode(self) -> str:
        return "live"

    @property
    def is_virtual(self) -> bool:
        return False

    @property
    def sandbox_id(self) -> str | None:
        return None

    def now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def today(self) -> date:
        return self.now_utc().date()

    def as_of_date(self) -> str:
        return self.today().isoformat()

    def wall_now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def assert_live_network_allowed(self, action: str) -> None:
        _ = action

    def assert_write_target_allowed(
        self, target_path: Path, prod_data_dir: Path | None = None
    ) -> None:
        _ = (target_path, prod_data_dir)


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
        return datetime.now(timezone.utc)

    def assert_live_network_allowed(self, action: str) -> None:
        if self._is_virtual:
            raise RuntimeError(f"Live network action blocked under virtual clock: {action}")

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
        raise RuntimeError(
            f"Virtual clock blocked write inside production data dir: {resolved_target}"
        )


def ensure_clock(clock: ClockProtocol | None = None) -> ClockProtocol:
    """Return the provided clock or instantiate a default LiveClock."""
    return clock if clock is not None else LiveClock()
