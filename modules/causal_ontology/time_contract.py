"""L0 Unified Time & Granularity Contract (RFC-011).

Pure deterministic, zero-wall-clock, zero-LLM, zero-04_owner_notes infrastructure defining:
  1. Three orthogonal time axes:
       - `valid_time`: business observation / period_end / bar date
       - `known_at`:   Point-in-Time public availability (sole anti-lookahead filter)
       - `system_time`: physical operational wall-clock UTC ISO-8601 (never mixed with as_of)
  2. Canonical granularity & alignment enums (`TIME_GRANULARITIES`, `ALIGNMENT_POLICIES`).
  3. Strict PoT LOCF alignment operator (`align_as_of_locf`) with explicit staleness TTL
     (never interpolates backward, never peeks past `known_at <= as_of`, never fills 0).
  4. Deterministic timezone-aware schedule recurrence calculator (`compute_next_schedule_utc`).
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# Canonical time axes (orthogonal semantic roles)
TIME_AXES: tuple[str, ...] = ("valid_time", "known_at", "system_time")

# Canonical native storage granularities (never force low-frequency data into fake daily rows)
TIME_GRANULARITIES: tuple[str, ...] = (
    "event",
    "daily",
    "weekly",
    "monthly",
    "quarterly",
    "annual",
)

# Canonical multi-granularity projection / alignment policies
ALIGNMENT_POLICIES: tuple[str, ...] = ("exact", "locf_pit", "window_agg")

# Canonical scheduler recurrence kinds
SCHEDULE_RECURRENCES: tuple[str, ...] = ("once", "daily_at", "weekly_on", "monthly_on")

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class TimeContractError(ValueError):
    """Raised when a timestamp, granularity, timezone, or recurrence spec is invalid."""


def normalize_iso_date(raw: str | date | datetime, *, field_name: str = "date") -> str:
    """Validate and normalize a date or ISO-8601 timestamp to UTC calendar date `YYYY-MM-DD`.

    Timestamps with timezone offsets (e.g. `2026-12-25T23:05:00-05:00`) are converted to UTC
    first so PoT cutoffs never leak future events, and trailing garbage is rejected.
    """
    if isinstance(raw, datetime):
        dt = raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw.astimezone(timezone.utc)
        return dt.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    text = str(raw or "").strip()
    if _ISO_DATE_RE.fullmatch(text):
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError as exc:
            raise TimeContractError(f"Invalid calendar {field_name}: {raw!r}") from exc
    return parse_utc_timestamp(text, field_name=field_name).date().isoformat()


def parse_utc_timestamp(raw: str | datetime, *, field_name: str = "timestamp") -> datetime:
    """Parse an ISO-8601 timestamp or date into a timezone-aware UTC datetime."""
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            return raw.replace(tzinfo=timezone.utc)
        return raw.astimezone(timezone.utc)
    text = str(raw or "").strip()
    if not text:
        raise TimeContractError(f"Empty {field_name}")
    if _ISO_DATE_RE.fullmatch(text):
        d = date.fromisoformat(text)
        return datetime(d.year, d.month, d.day, 0, 0, 0, tzinfo=timezone.utc)
    if text.endswith("Z") or text.endswith("z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TimeContractError(f"Invalid ISO-8601 {field_name}: {raw!r}") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime | str) -> str:
    """Format a datetime or ISO string strictly as `YYYY-MM-DDTHH:MM:SSZ`."""
    parsed = parse_utc_timestamp(dt)
    return parsed.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def validate_granularity(granularity: str) -> str:
    g = str(granularity or "").strip().lower()
    if g not in TIME_GRANULARITIES:
        raise TimeContractError(
            f"Invalid granularity {granularity!r}; expected one of {TIME_GRANULARITIES}"
        )
    return g


def validate_timezone(tz_name: str) -> ZoneInfo:
    name = str(tz_name or "").strip()
    if not name:
        raise TimeContractError("timezone must be non-empty")
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise TimeContractError(f"Unknown IANA timezone: {tz_name!r}") from exc


@dataclass(frozen=True)
class TemporalRecord:
    """A native-granularity observation carrying explicit valid_time & known_at PoT dates."""

    valid_date: str
    known_at: str
    granularity: str
    value: Any
    source_ref: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "valid_date", normalize_iso_date(self.valid_date, field_name="valid_date"))
        object.__setattr__(self, "known_at", normalize_iso_date(self.known_at, field_name="known_at"))
        object.__setattr__(self, "granularity", validate_granularity(self.granularity))


@dataclass(frozen=True)
class AlignedPoint:
    """Result of projecting native-granularity records onto a target `as_of` PoT date."""

    as_of: str
    value: Any
    source_valid_date: str | None
    source_known_at: str | None
    age_days: int | None
    is_stale: bool
    granularity: str | None
    alignment_policy: str = "locf_pit"
    source_ref: str = ""


def align_as_of_locf(
    records: Iterable[TemporalRecord],
    as_of: str | date | datetime,
    *,
    max_age_days: int | None = None,
    require_exact_valid_date: bool = False,
) -> AlignedPoint:
    """Strict PoT Last-Observation-Carried-Forward alignment at `as_of`.

    Invariants:
      - Filters strictly `rec.known_at <= as_of` AND `rec.valid_date <= as_of`.
      - Among visible records, picks the latest `valid_date` (tie-broken by latest `known_at`,
        matching revised macro vintages or restated SEC filings already disclosed <= as_of).
      - Never interpolates backward, never peeks into the future, never fills 0 for missing data.
      - Flags `is_stale=True` when `max_age_days is not None and age_days > max_age_days`.
    """
    cutoff_str = normalize_iso_date(as_of, field_name="as_of")
    cutoff_d = date.fromisoformat(cutoff_str)
    if max_age_days is not None and (isinstance(max_age_days, bool) or int(max_age_days) < 0):
        raise TimeContractError(f"max_age_days must be a non-negative integer, got {max_age_days!r}")

    eligible: list[TemporalRecord] = []
    for rec in records:
        if rec.known_at > cutoff_str or rec.valid_date > cutoff_str:
            continue
        if require_exact_valid_date and rec.valid_date != cutoff_str:
            continue
        eligible.append(rec)

    policy = "exact" if require_exact_valid_date else "locf_pit"
    if not eligible:
        return AlignedPoint(
            as_of=cutoff_str,
            value=None,
            source_valid_date=None,
            source_known_at=None,
            age_days=None,
            is_stale=True,
            granularity=None,
            alignment_policy=policy,
            source_ref="",
        )

    best = max(eligible, key=lambda r: (r.valid_date, r.known_at))
    age_days = (cutoff_d - date.fromisoformat(best.valid_date)).days
    stale = bool(max_age_days is not None and age_days > int(max_age_days))
    return AlignedPoint(
        as_of=cutoff_str,
        value=best.value,
        source_valid_date=best.valid_date,
        source_known_at=best.known_at,
        age_days=age_days,
        is_stale=stale,
        granularity=best.granularity,
        alignment_policy=policy,
        source_ref=best.source_ref,
    )


def align_series_to_grid(
    records: Sequence[TemporalRecord],
    target_dates: Sequence[str | date | datetime],
    *,
    max_age_days: int | None = None,
) -> list[AlignedPoint]:
    """Project a native-granularity series onto an ordered grid of `as_of` dates (for V3.4 charts)."""
    return [align_as_of_locf(records, d, max_age_days=max_age_days) for d in target_dates]


def _parse_hour_minute(spec: dict[str, Any]) -> tuple[int, int]:
    hour = spec.get("hour")
    minute = spec.get("minute", 0)
    if isinstance(hour, bool) or isinstance(minute, bool):
        raise TimeContractError("hour/minute cannot be booleans")
    try:
        h, m = int(hour), int(minute)
    except (TypeError, ValueError) as exc:
        raise TimeContractError(f"Invalid hour/minute in schedule spec: {spec!r}") from exc
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise TimeContractError(f"Out-of-range hour/minute: {h}:{m}")
    return h, m


def _local_dt(d: date, hour: int, minute: int, tz: ZoneInfo) -> datetime:
    return datetime.combine(d, time(hour=hour, minute=minute, second=0), tzinfo=tz)


def compute_next_schedule_utc(
    recurrence: str,
    spec: dict[str, Any],
    after_utc: str | datetime,
    *,
    tz_name: str = "Asia/Shanghai",
    inclusive: bool = False,
) -> tuple[str, str]:
    """Deterministically compute `(next_run_utc_iso, slot_key)` strictly after (or >=) `after_utc`.

    Supported recurrences:
      - `daily_at`:   `{"hour": 6, "minute": 30}` -> slot_key `"YYYY-MM-DD"`
      - `weekly_on`:  `{"weekday": 0, "hour": 7, "minute": 0}` (0=Mon..6=Sun) -> slot_key `"YYYY-Www"`
      - `monthly_on`: `{"day": 2, "hour": 7, "minute": 30}` (1..31; clamped to month-end!) -> slot_key `"YYYY-MM"`
    """
    rec = str(recurrence or "").strip().lower()
    if rec not in ("daily_at", "weekly_on", "monthly_on"):
        raise TimeContractError(f"Unsupported recurring schedule: {recurrence!r}")
    if not isinstance(spec, dict):
        raise TimeContractError("schedule spec must be a dict")
    tz = validate_timezone(tz_name)
    ref_utc = parse_utc_timestamp(after_utc, field_name="after_utc")
    ref_local = ref_utc.astimezone(tz)
    hour, minute = _parse_hour_minute(spec)

    def _matches_ref(cand_local: datetime) -> bool:
        cand_utc = cand_local.astimezone(timezone.utc)
        return cand_utc >= ref_utc if inclusive else cand_utc > ref_utc

    if rec == "daily_at":
        d = ref_local.date()
        cand = _local_dt(d, hour, minute, tz)
        if not _matches_ref(cand):
            d = d + timedelta(days=1)
            cand = _local_dt(d, hour, minute, tz)
        return format_utc_timestamp(cand), d.isoformat()

    if rec == "weekly_on":
        raw_wd = spec.get("weekday")
        if isinstance(raw_wd, bool):
            raise TimeContractError("weekday cannot be boolean")
        try:
            wd = int(raw_wd)
        except (TypeError, ValueError) as exc:
            raise TimeContractError(f"Invalid weekday: {raw_wd!r}") from exc
        if not (0 <= wd <= 6):
            raise TimeContractError(f"weekday must be 0..6 (Mon..Sun), got {wd}")
        delta_days = (wd - ref_local.weekday()) % 7
        d = ref_local.date() + timedelta(days=delta_days)
        cand = _local_dt(d, hour, minute, tz)
        if not _matches_ref(cand):
            d = d + timedelta(days=7)
            cand = _local_dt(d, hour, minute, tz)
        iso_year, iso_week, _ = d.isocalendar()
        return format_utc_timestamp(cand), f"{iso_year:04d}-W{iso_week:02d}"

    # monthly_on (1..31, deterministically clamped to last day of short months / Feb)
    raw_day = spec.get("day")
    if isinstance(raw_day, bool):
        raise TimeContractError("day cannot be boolean")
    try:
        target_day = int(raw_day)
    except (TypeError, ValueError) as exc:
        raise TimeContractError(f"Invalid day of month: {raw_day!r}") from exc
    if not (1 <= target_day <= 31):
        raise TimeContractError(f"day must be 1..31, got {target_day}")

    y, m = ref_local.year, ref_local.month
    last_dom = calendar.monthrange(y, m)[1]
    d = date(y, m, min(target_day, last_dom))
    cand = _local_dt(d, hour, minute, tz)
    if not _matches_ref(cand):
        m += 1
        if m > 12:
            y, m = y + 1, 1
        last_dom = calendar.monthrange(y, m)[1]
        d = date(y, m, min(target_day, last_dom))
        cand = _local_dt(d, hour, minute, tz)
    return format_utc_timestamp(cand), f"{y:04d}-{m:02d}"
