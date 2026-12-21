"""L0 ResearchClock and ClockProtocol (zero LLM, zero 04_owner_notes/ access).

IMPORTANT: This is the ONLY file in modules/virtual_clock/ permitted to call datetime.now().
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from pathlib import Path
from typing import Protocol, runtime_checkable

from .network_gate import (
    VirtualClockNetworkBlockedError,
    VirtualClockWriteViolationError,
)

CLOCK_MODES: tuple[str, ...] = ("live", "virtual_past", "virtual_future")


@runtime_checkable
class ClockProtocol(Protocol):
    """Unified clock contract shared by virtual_clock, logic_vcs, briefing_engine, and delta_monitor."""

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
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_iso(dt: datetime) -> str:
    return normalize_utc_dt(dt).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_as_of_utc(raw: datetime | date | str) -> datetime:
    """Parse a date, datetime, YYYY-MM-DD, or ISO-8601 UTC string into timezone-aware UTC datetime."""
    if isinstance(raw, datetime):
        return normalize_utc_dt(raw)
    if isinstance(raw, date):
        return datetime(raw.year, raw.month, raw.day, 23, 59, 59, tzinfo=timezone.utc)
    cleaned = str(raw).strip()
    if len(cleaned) == 10 and cleaned[4] == "-" and cleaned[7] == "-":
        d = date.fromisoformat(cleaned)
        return datetime(d.year, d.month, d.day, 23, 59, 59, tzinfo=timezone.utc)
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    return normalize_utc_dt(datetime.fromisoformat(cleaned))


def classify_clock_mode(virtual_now_utc: datetime | None, real_now_utc: datetime) -> str:
    """Determine clock mode: live / virtual_past / virtual_future."""
    if virtual_now_utc is None:
        return "live"
    v_sec = int(normalize_utc_dt(virtual_now_utc).timestamp())
    r_sec = int(normalize_utc_dt(real_now_utc).timestamp())
    if v_sec < r_sec:
        return "virtual_past"
    if v_sec > r_sec:
        return "virtual_future"
    return "virtual_past"


class ResearchClock:
    """Explicitly injected research clock separating business time from physical wall time.

    - In LIVE mode (default): `now_utc()` returns real UTC time, `is_virtual=False`, `sandbox_id=None`.
    - In VIRTUAL mode (`virtual_now_utc` supplied): requires non-empty `sandbox_id`, blocks live
      outbound network calls, and blocks writes targeting `prod_data_dir`.
    - `wall_now_utc()` ALWAYS returns real physical UTC time (for audit `recorded_at`).
    """

    def __init__(
        self,
        virtual_now_utc: datetime | date | str | None = None,
        *,
        sandbox_id: str | None = None,
        real_now_override: datetime | None = None,
    ) -> None:
        self._real_override = (
            normalize_utc_dt(real_now_override) if real_now_override is not None else None
        )
        if virtual_now_utc is None:
            self._virtual_now: datetime | None = None
            self._mode = "live"
            self._sandbox_id: str | None = None
        else:
            clean_sid = (sandbox_id or "").strip()
            if not clean_sid:
                raise ValueError(
                    "Virtual ResearchClock requires a non-empty sandbox_id for physical write isolation"
                )
            self._virtual_now = parse_as_of_utc(virtual_now_utc)
            self._mode = classify_clock_mode(self._virtual_now, self.wall_now_utc())
            self._sandbox_id = clean_sid

    @classmethod
    def live(cls) -> "ResearchClock":
        return cls()

    @classmethod
    def virtual(
        cls,
        as_of: datetime | date | str,
        *,
        sandbox_id: str,
        real_now_override: datetime | None = None,
    ) -> "ResearchClock":
        return cls(
            virtual_now_utc=as_of,
            sandbox_id=sandbox_id,
            real_now_override=real_now_override,
        )

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def is_virtual(self) -> bool:
        return self._mode != "live"

    @property
    def sandbox_id(self) -> str | None:
        return self._sandbox_id

    def now_utc(self) -> datetime:
        if self._virtual_now is not None:
            return self._virtual_now
        return self.wall_now_utc()

    def today(self) -> date:
        return self.now_utc().date()

    def as_of_date(self) -> str:
        return self.today().isoformat()

    def wall_now_utc(self) -> datetime:
        if self._real_override is not None:
            return self._real_override
        return datetime.now(timezone.utc)

    def assert_live_network_allowed(self, action: str) -> None:
        if self.is_virtual:
            raise VirtualClockNetworkBlockedError(
                f"Live network action {action!r} blocked in mode={self._mode} "
                f"(sandbox_id={self._sandbox_id}, as_of={self.as_of_date()})"
            )

    def assert_write_target_allowed(
        self, target_path: Path, prod_data_dir: Path | None = None
    ) -> None:
        if not self.is_virtual or prod_data_dir is None:
            return
        resolved_target = Path(target_path).resolve()
        resolved_prod = Path(prod_data_dir).resolve()
        try:
            resolved_target.relative_to(resolved_prod)
        except ValueError:
            return
        raise VirtualClockWriteViolationError(
            f"Virtual clock (mode={self._mode}, sandbox_id={self._sandbox_id}) blocked write "
            f"inside production data dir: {resolved_target}"
        )


def ensure_research_clock(clock: ClockProtocol | None = None) -> ClockProtocol:
    return clock if clock is not None else ResearchClock.live()
