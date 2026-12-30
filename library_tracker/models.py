"""Data models and enums for LibraryTracker."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any


class UserAction(str, Enum):
    """Allowed user action states for a tracked game."""

    LIKED = "Liked"
    DISLIKED = "Disliked"
    NEUTRAL = "Neutral"
    BOUGHT = "Bought"

    @classmethod
    def parse(cls, value: str) -> UserAction:
        """Parse a user action string case-insensitively."""
        normalized = value.strip().lower()
        for member in cls:
            if member.value.lower() == normalized:
                return member
        valid = ", ".join(m.value for m in cls)
        raise ValueError(f"Invalid user action {value!r}. Expected one of: {valid}")


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def format_utc_iso(dt: datetime | None) -> str | None:
    """Format a datetime as UTC ISO-8601 string with trailing Z."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_datetime(value: str | None) -> datetime | None:
    """Parse an ISO-8601 datetime string into a timezone-aware UTC datetime."""
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@dataclass
class GameRecord:
    """Normalized metadata extracted from the configured store search API."""

    fs_id: str
    title: str
    nsuid: str | None = None
    nsuids: list[str] = field(default_factory=list)
    url: str | None = None
    game_type: str | None = None
    systems: list[str] = field(default_factory=list)
    system_types: list[str] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    game_categories: list[str] = field(default_factory=list)
    publisher: str | None = None
    developer: str | None = None
    release_date: str | None = None
    pretty_release_date: str | None = None
    excerpt: str | None = None
    product_catalog_description: str | None = None
    image_url: str | None = None
    age_rating: str | None = None
    age_rating_value: str | None = None
    players_from: int | None = None
    players_to: int | None = None
    coop_play: bool | None = None
    players_from_system: int | None = None
    players_to_system: int | None = None
    players_from_local: int | None = None
    players_to_local: int | None = None
    players_from_online: int | None = None
    players_to_online: int | None = None
    digital_version: bool | None = None
    physical_version: bool | None = None
    demo_available: bool | None = None
    eshop_removed: bool | None = None
    source_change_date: str | None = None


@dataclass
class PriceInfo:
    """Normalized EUR pricing and active discount information for a single NSUID."""

    nsuid: str
    country: str
    sales_status: str | None = None
    currency: str | None = None
    regular_price: Decimal | None = None
    regular_price_formatted: str | None = None
    discount_price: Decimal | None = None
    discount_price_formatted: str | None = None
    discount_amount: Decimal | None = None
    discount_percent: float | None = None
    discount_start_at: str | None = None
    discount_end_at: str | None = None
    has_active_discount: bool = False
    current_price: Decimal | None = None
    checked_at: str | None = None


@dataclass
class RefreshStats:
    """Summary metrics recorded for a single refresh run."""

    run_id: int | None = None
    trigger_type: str = "manual"
    status: str = "running"
    started_at: str | None = None
    finished_at: str | None = None
    duration_seconds: float | None = None
    total_found: int = 0
    games_fetched: int = 0
    games_added: int = 0
    games_updated: int = 0
    prices_requested: int = 0
    prices_updated: int = 0
    prices_not_found: int = 0
    prices_errors: int = 0
    error_message: str | None = None
    movies_refreshed: bool = False
    games_refreshed: bool = False

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "trigger_type": self.trigger_type,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_seconds": self.duration_seconds,
            "total_found": self.total_found,
            "games_fetched": self.games_fetched,
            "games_added": self.games_added,
            "games_updated": self.games_updated,
            "prices_requested": self.prices_requested,
            "prices_updated": self.prices_updated,
            "prices_not_found": self.prices_not_found,
            "prices_errors": self.prices_errors,
            "error_message": self.error_message,
            "movies_refreshed": self.movies_refreshed,
            "games_refreshed": self.games_refreshed,
        }
