"""Unit tests for L0 unified time & granularity contract (RFC-011 Slice 1)."""

from __future__ import annotations

import unittest

from modules.causal_ontology import (
    CALENDAR_TYPES,
    TIME_GRANULARITIES,
    TemporalRecord,
    TimeContractError,
    align_as_of_locf,
    align_series_to_grid,
    compute_next_schedule_utc,
    format_utc_timestamp,
    normalize_iso_date,
    parse_utc_timestamp,
)


class TimeContractTest(unittest.TestCase):
    def test_enums_and_utc_normalization(self) -> None:
        self.assertIn("ops_schedule", CALENDAR_TYPES)
        self.assertEqual(
            TIME_GRANULARITIES,
            ("event", "daily", "weekly", "monthly", "quarterly", "annual"),
        )
        self.assertEqual(normalize_iso_date("2026-12-25T23:05:00+08:00"), "2026-12-25")
        # Negative offset crossing UTC midnight MUST convert to UTC date (anti-lookahead!)
        self.assertEqual(normalize_iso_date("2026-12-25T23:05:00-05:00"), "2026-12-26")
        self.assertEqual(
            format_utc_timestamp("2026-12-25T23:05:00+08:00"),
            "2026-12-25T15:05:00Z",
        )
        self.assertEqual(
            format_utc_timestamp(parse_utc_timestamp("2026-12-25")),
            "2026-12-25T00:00:00Z",
        )
        with self.assertRaises(TimeContractError):
            normalize_iso_date("2026-02-30")
        with self.assertRaises(TimeContractError):
            normalize_iso_date("2026-12-25garbage")
        with self.assertRaises(TimeContractError):
            parse_utc_timestamp("not-a-timestamp")

    def test_align_as_of_locf_pit_revisions_and_ttl(self) -> None:
        records = [
            TemporalRecord("2023-03-31", "2023-05-01", "quarterly", 100.0, "10-Q_orig"),
            TemporalRecord("2023-03-31", "2023-08-01", "quarterly", 102.5, "10-Q_rev"),
            TemporalRecord("2023-06-30", "2023-08-05", "quarterly", 120.0, "10-Q_q2"),
        ]
        # Before first filing -> None + stale (never fills 0!)
        p0 = align_as_of_locf(records, "2023-04-15", max_age_days=140)
        self.assertIsNone(p0.value)
        self.assertTrue(p0.is_stale)

        # After Q1 orig filing but before Q1 revision -> sees 100.0, NOT 102.5 or 120.0
        p1 = align_as_of_locf(records, "2023-06-15", max_age_days=140)
        self.assertEqual(p1.value, 100.0)
        self.assertEqual(p1.source_known_at, "2023-05-01")
        self.assertFalse(p1.is_stale)

        # After Q1 revision but before Q2 filing -> sees revised 102.5
        p2 = align_as_of_locf(records, "2023-08-02", max_age_days=140)
        self.assertEqual(p2.value, 102.5)
        self.assertEqual(p2.source_ref, "10-Q_rev")

        # Strict TTL staleness flag without altering value
        p_stale = align_as_of_locf(records, "2023-08-02", max_age_days=60)
        self.assertEqual(p_stale.value, 102.5)
        self.assertTrue(p_stale.is_stale)
        self.assertGreater(p_stale.age_days or 0, 60)

        # Grid alignment across 3 dates
        grid = align_series_to_grid(records, ["2023-04-15", "2023-06-15", "2023-09-01"], max_age_days=140)
        self.assertEqual([g.value for g in grid], [None, 100.0, 120.0])

        with self.assertRaises(TimeContractError):
            align_as_of_locf(records, "2023-06-15", max_age_days=True)

    def test_compute_next_schedule_utc_tz_leap_and_month_end(self) -> None:
        # Daily 06:30 Asia/Shanghai (UTC+8 = 22:30 UTC previous day)
        nxt, slot = compute_next_schedule_utc(
            "daily_at", {"hour": 6, "minute": 30}, "2026-12-25T15:00:00Z", tz_name="Asia/Shanghai"
        )
        self.assertEqual(nxt, "2026-12-25T22:30:00Z")
        self.assertEqual(slot, "2026-12-26")

        # Weekly Monday (weekday=0) 07:00 CST after Fri 2026-12-25 23:00 CST -> Mon 2026-12-28 07:00 CST
        nxt_w, slot_w = compute_next_schedule_utc(
            "weekly_on", {"weekday": 0, "hour": 7, "minute": 0}, "2026-12-25T15:00:00Z", tz_name="Asia/Shanghai"
        )
        self.assertEqual(nxt_w, "2026-12-27T23:00:00Z")
        self.assertEqual(slot_w, "2026-W53")

        # Monthly day=31 across non-leap Feb 2026 (clamps to Feb 28) & leap Feb 2028 (clamps to Feb 29)
        nxt_m1, slot_m1 = compute_next_schedule_utc(
            "monthly_on", {"day": 31, "hour": 8, "minute": 0}, "2026-02-01T00:00:00Z", tz_name="Asia/Shanghai"
        )
        self.assertEqual(nxt_m1, "2026-02-28T00:00:00Z")
        self.assertEqual(slot_m1, "2026-02")

        nxt_m2, slot_m2 = compute_next_schedule_utc(
            "monthly_on", {"day": 31, "hour": 8, "minute": 0}, "2028-02-01T00:00:00Z", tz_name="Asia/Shanghai"
        )
        self.assertEqual(nxt_m2, "2028-02-29T00:00:00Z")
        self.assertEqual(slot_m2, "2028-02")

        # DST transition in America/New_York (2026-03-08 springs forward EDT=UTC-4)
        nxt_dst, _ = compute_next_schedule_utc(
            "daily_at", {"hour": 9, "minute": 30}, "2026-03-08T05:00:00Z", tz_name="America/New_York"
        )
        self.assertEqual(nxt_dst, "2026-03-08T13:30:00Z")

        with self.assertRaises(TimeContractError):
            compute_next_schedule_utc("monthly_on", {"day": 32, "hour": 8}, "2026-02-01T00:00:00Z")
        with self.assertRaises(TimeContractError):
            compute_next_schedule_utc("daily_at", {"hour": True}, "2026-02-01T00:00:00Z")
        with self.assertRaises(TimeContractError):
            compute_next_schedule_utc("daily_at", {"hour": 8}, "2026-02-01T00:00:00Z", tz_name="Mars/Phobos")


if __name__ == "__main__":
    unittest.main()
