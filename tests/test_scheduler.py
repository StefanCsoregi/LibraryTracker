"""Tests for DailyScheduler next-run calculations."""

from __future__ import annotations

from datetime import datetime, timezone
import unittest
from zoneinfo import ZoneInfo

from library_tracker.config import RefreshTimeEntry, ScheduleConfig
from library_tracker.scheduler import compute_next_run, list_upcoming_runs


class TestScheduler(unittest.TestCase):
    def setUp(self) -> None:
        self.schedule = ScheduleConfig(
            timezone="UTC",
            run_on_startup_if_empty=True,
            refresh_times=[
                RefreshTimeEntry(name="Refresh 1", hour=4, minute=0),
                RefreshTimeEntry(name="Refresh 2", hour=16, minute=0),
            ],
        )

    def test_before_first_refresh(self) -> None:
        now = datetime(2026, 12, 26, 2, 30, 0, tzinfo=timezone.utc)
        entry, next_dt = compute_next_run(self.schedule, now=now)
        self.assertEqual(entry.name, "Refresh 1")
        self.assertEqual(next_dt, datetime(2026, 12, 26, 4, 0, 0, tzinfo=timezone.utc))

    def test_between_refreshes(self) -> None:
        now = datetime(2026, 12, 26, 9, 0, 0, tzinfo=timezone.utc)
        entry, next_dt = compute_next_run(self.schedule, now=now)
        self.assertEqual(entry.name, "Refresh 2")
        self.assertEqual(next_dt, datetime(2026, 12, 26, 16, 0, 0, tzinfo=timezone.utc))

    def test_after_last_refresh_rolls_to_next_day(self) -> None:
        now = datetime(2026, 12, 26, 16, 0, 0, tzinfo=timezone.utc)
        entry, next_dt = compute_next_run(self.schedule, now=now)
        self.assertEqual(entry.name, "Refresh 1")
        self.assertEqual(next_dt, datetime(2026, 12, 27, 4, 0, 0, tzinfo=timezone.utc))

    def test_non_utc_timezone(self) -> None:
        schedule = ScheduleConfig(
            timezone="Europe/Bucharest",
            run_on_startup_if_empty=True,
            refresh_times=[
                RefreshTimeEntry(name="Refresh 1", hour=4, minute=0),
                RefreshTimeEntry(name="Refresh 2", hour=16, minute=0),
            ],
        )
        # 13:30 UTC == 15:30 EET (UTC+2 in December)
        now = datetime(2026, 12, 26, 13, 30, 0, tzinfo=timezone.utc)
        entry, next_dt = compute_next_run(schedule, now=now)
        self.assertEqual(entry.name, "Refresh 2")
        self.assertEqual(
            next_dt,
            datetime(2026, 12, 26, 16, 0, 0, tzinfo=ZoneInfo("Europe/Bucharest")),
        )

        upcoming = list_upcoming_runs(schedule, count=3, now=now)
        self.assertEqual([e.name for e, _ in upcoming], ["Refresh 2", "Refresh 1", "Refresh 2"])


if __name__ == "__main__":
    unittest.main()
