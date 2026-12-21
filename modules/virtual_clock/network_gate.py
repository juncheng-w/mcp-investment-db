"""L0 hard network gate blocking live outbound requests under virtual clock modes."""

from __future__ import annotations

from typing import Protocol


class VirtualClockNetworkBlockedError(RuntimeError):
    """Raised when code attempts a live network call while running on a virtual clock."""


class VirtualClockWriteViolationError(RuntimeError):
    """Raised when virtual-clock code attempts to write inside the production data directory."""


class _ClockModeLike(Protocol):
    @property
    def is_virtual(self) -> bool: ...

    @property
    def mode(self) -> str: ...

    def as_of_date(self) -> str: ...


def assert_live_network_allowed(clock: _ClockModeLike | None, action: str) -> None:
    """Explicitly block live SEC / Yahoo / RSS network calls in VIRTUAL_PAST or VIRTUAL_FUTURE."""
    if clock is None or not clock.is_virtual:
        return
    raise VirtualClockNetworkBlockedError(
        f"Live network action {action!r} is forbidden in virtual clock mode "
        f"(mode={clock.mode}, as_of={clock.as_of_date()}). "
        "Use read-only local vault snapshots or inject synthetic_sim events into the sandbox."
    )
