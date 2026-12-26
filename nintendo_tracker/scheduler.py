"""Daily recurring scheduler driven by config.yaml refresh times."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import signal
import threading
from typing import Callable

from .config import AppConfig, RefreshTimeEntry, ScheduleConfig
from .database import GameDatabase
from .service import RefreshAlreadyRunningError, run_refresh

logger = logging.getLogger(__name__)


def compute_next_run(
    schedule: ScheduleConfig, now: datetime | None = None
) -> tuple[RefreshTimeEntry, datetime]:
    """Compute the next scheduled (RefreshTimeEntry, timezone-aware datetime) strictly after `now`."""
    tz = schedule.zoneinfo
    current = (now or datetime.now(timezone.utc)).astimezone(tz)

    candidates: list[tuple[datetime, RefreshTimeEntry]] = []
    for day_offset in (0, 1, 2):
        target_date = current.date() + timedelta(days=day_offset)
        for entry in schedule.refresh_times:
            candidate = datetime(
                target_date.year,
                target_date.month,
                target_date.day,
                entry.hour,
                entry.minute,
                0,
                tzinfo=tz,
            )
            if candidate > current:
                candidates.append((candidate, entry))

    candidates.sort(key=lambda item: item[0])
    next_dt, next_entry = candidates[0]
    return next_entry, next_dt


def list_upcoming_runs(
    schedule: ScheduleConfig, count: int = 4, now: datetime | None = None
) -> list[tuple[RefreshTimeEntry, datetime]]:
    """Return the next `count` scheduled refresh runs."""
    results: list[tuple[RefreshTimeEntry, datetime]] = []
    cursor = now or datetime.now(timezone.utc)
    for _ in range(max(0, count)):
        entry, next_dt = compute_next_run(schedule, now=cursor)
        results.append((entry, next_dt))
        cursor = next_dt
    return results


class DailyScheduler:
    """Runs Nintendo store refreshes at configured daily times until stopped."""

    def __init__(
        self,
        config: AppConfig,
        refresh_fn: Callable[[str], object] | None = None,
    ) -> None:
        self.config = config
        self._stop_event = threading.Event()
        self._refresh_fn = refresh_fn or (
            lambda trigger: run_refresh(self.config, trigger_type=trigger)
        )

    def stop(self) -> None:
        self._stop_event.set()

    def install_signal_handlers(self) -> None:
        def _handle(signum: int, _frame: object) -> None:
            logger.info("Received signal %s; shutting down scheduler cleanly...", signum)
            self.stop()

        signal.signal(signal.SIGTERM, _handle)
        signal.signal(signal.SIGINT, _handle)

    def _safe_execute(self, trigger_type: str) -> None:
        try:
            self._refresh_fn(trigger_type)
        except RefreshAlreadyRunningError as exc:
            logger.warning("Skipping %s refresh: %s", trigger_type, exc)
        except Exception as exc:
            logger.exception("Scheduled %s refresh failed: %s", trigger_type, exc)

    def run_forever(self) -> None:
        """Block and run refreshes according to config.schedule."""
        self.install_signal_handlers()

        times_summary = ", ".join(
            f"{entry.name}: {entry.formatted}" for entry in self.config.schedule.refresh_times
        )
        logger.info(
            "Scheduler started (timezone=%s, times=[%s])",
            self.config.schedule.timezone,
            times_summary,
        )

        if self.config.schedule.run_on_startup_if_empty:
            with GameDatabase(self.config.database.path) as db:
                is_empty = db.count_games() == 0
            if is_empty and not self._stop_event.is_set():
                logger.info("Database is empty; running initial startup refresh now.")
                self._safe_execute("startup")

        while not self._stop_event.is_set():
            entry, next_dt = compute_next_run(self.config.schedule)
            logger.info(
                "Next refresh: %s scheduled for %s (%s)",
                entry.name,
                next_dt.isoformat(),
                self.config.schedule.timezone,
            )

            while not self._stop_event.is_set():
                remaining = (next_dt - datetime.now(next_dt.tzinfo)).total_seconds()
                if remaining <= 0:
                    break
                # Sleep in short chunks so shutdown signals stay responsive and wall-clock changes are respected.
                self._stop_event.wait(timeout=min(remaining, 30.0))

            if self._stop_event.is_set():
                break

            logger.info("Triggering scheduled refresh: %s (%s)", entry.name, entry.formatted)
            self._safe_execute(f"scheduled:{entry.name}")

        logger.info("Scheduler stopped.")
