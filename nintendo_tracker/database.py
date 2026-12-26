"""SQLite storage layer for games, pricing, refresh history, and metadata."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import sqlite3
from typing import Any, Iterable

from .models import (
    GameRecord,
    PriceInfo,
    RefreshStats,
    UserAction,
    format_utc_iso,
    utc_now,
)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS games (
    fs_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    nsuid TEXT,
    nsuids_json TEXT NOT NULL DEFAULT '[]',
    url TEXT,
    game_type TEXT,
    systems_json TEXT NOT NULL DEFAULT '[]',
    system_types_json TEXT NOT NULL DEFAULT '[]',
    categories_json TEXT NOT NULL DEFAULT '[]',
    publisher TEXT,
    developer TEXT,
    release_date TEXT,
    pretty_release_date TEXT,
    excerpt TEXT,
    image_url TEXT,
    age_rating TEXT,
    players_from INTEGER,
    players_to INTEGER,
    digital_version INTEGER,
    physical_version INTEGER,
    demo_available INTEGER,
    eshop_removed INTEGER,
    source_change_date TEXT,

    -- Pricing (fetched from https://api.ec.nintendo.com/v1/price)
    price_country TEXT,
    price_currency TEXT,
    sales_status TEXT,
    regular_price REAL,
    regular_price_formatted TEXT,
    discount_price REAL,
    discount_price_formatted TEXT,
    discount_amount REAL,
    discount_percent REAL,
    discount_start_at TEXT,
    discount_end_at TEXT,
    has_active_discount INTEGER NOT NULL DEFAULT 0,
    current_price REAL,
    price_updated_at TEXT,
    price_checked_at TEXT,

    -- Library tracking
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    -- User action (preserved across all store refreshes)
    user_action TEXT CHECK (user_action IN ('Liked', 'Disliked', 'Neutral', 'Bought')),
    user_action_updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_games_nsuid ON games(nsuid);
CREATE INDEX IF NOT EXISTS idx_games_title ON games(title);
CREATE INDEX IF NOT EXISTS idx_games_user_action ON games(user_action);
CREATE INDEX IF NOT EXISTS idx_games_active_discount ON games(has_active_discount);
CREATE INDEX IF NOT EXISTS idx_games_current_price ON games(current_price);
CREATE INDEX IF NOT EXISTS idx_games_added_at ON games(added_at);

CREATE TABLE IF NOT EXISTS refresh_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL CHECK (status IN ('running', 'success', 'partial', 'failed')),
    trigger_type TEXT NOT NULL,
    total_found INTEGER NOT NULL DEFAULT 0,
    games_fetched INTEGER NOT NULL DEFAULT 0,
    games_added INTEGER NOT NULL DEFAULT 0,
    games_updated INTEGER NOT NULL DEFAULT 0,
    prices_requested INTEGER NOT NULL DEFAULT 0,
    prices_updated INTEGER NOT NULL DEFAULT 0,
    prices_not_found INTEGER NOT NULL DEFAULT 0,
    prices_errors INTEGER NOT NULL DEFAULT 0,
    duration_seconds REAL,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS app_metadata (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL
);
"""


def _decimal_to_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _bool_to_int(value: bool | None) -> int | None:
    if value is None:
        return None
    return 1 if value else 0


class GameDatabase:
    """Thread-safe-per-connection SQLite repository for Nintendo store games."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode = WAL;")
        self._conn.execute("PRAGMA busy_timeout = 30000;")
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self.init_schema()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> GameDatabase:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(SCHEMA_SQL)

    def upsert_games(
        self, games: Iterable[GameRecord], now: datetime | None = None
    ) -> tuple[int, int]:
        """Insert new games or update existing games without touching added_at or user_action.

        Returns (added_count, updated_count).
        """
        game_list = list(games)
        if not game_list:
            return 0, 0

        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None

        # Deduplicate within the batch keeping the last occurrence
        deduped: dict[str, GameRecord] = {game.fs_id: game for game in game_list}
        fs_ids = list(deduped.keys())

        existing_ids: set[str] = set()
        chunk_size = 500
        for i in range(0, len(fs_ids), chunk_size):
            chunk = fs_ids[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            rows = self._conn.execute(
                f"SELECT fs_id FROM games WHERE fs_id IN ({placeholders})", chunk
            ).fetchall()
            existing_ids.update(row["fs_id"] for row in rows)

        added = sum(1 for fs_id in fs_ids if fs_id not in existing_ids)
        updated = len(fs_ids) - added

        params = [
            (
                game.fs_id,
                game.title,
                game.nsuid,
                json.dumps(game.nsuids, ensure_ascii=False),
                game.url,
                game.game_type,
                json.dumps(game.systems, ensure_ascii=False),
                json.dumps(game.system_types, ensure_ascii=False),
                json.dumps(game.categories, ensure_ascii=False),
                game.publisher,
                game.developer,
                game.release_date,
                game.pretty_release_date,
                game.excerpt,
                game.image_url,
                game.age_rating,
                game.players_from,
                game.players_to,
                _bool_to_int(game.digital_version),
                _bool_to_int(game.physical_version),
                _bool_to_int(game.demo_available),
                _bool_to_int(game.eshop_removed),
                game.source_change_date,
                now_iso,
                now_iso,
            )
            for game in deduped.values()
        ]

        with self._conn:
            self._conn.executemany(
                """
                INSERT INTO games (
                    fs_id, title, nsuid, nsuids_json, url, game_type,
                    systems_json, system_types_json, categories_json,
                    publisher, developer, release_date, pretty_release_date,
                    excerpt, image_url, age_rating, players_from, players_to,
                    digital_version, physical_version, demo_available,
                    eshop_removed, source_change_date,
                    added_at, updated_at
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?,
                    ?, ?
                )
                ON CONFLICT(fs_id) DO UPDATE SET
                    title = excluded.title,
                    nsuid = excluded.nsuid,
                    nsuids_json = excluded.nsuids_json,
                    url = excluded.url,
                    game_type = excluded.game_type,
                    systems_json = excluded.systems_json,
                    system_types_json = excluded.system_types_json,
                    categories_json = excluded.categories_json,
                    publisher = excluded.publisher,
                    developer = excluded.developer,
                    release_date = excluded.release_date,
                    pretty_release_date = excluded.pretty_release_date,
                    excerpt = excluded.excerpt,
                    image_url = excluded.image_url,
                    age_rating = excluded.age_rating,
                    players_from = excluded.players_from,
                    players_to = excluded.players_to,
                    digital_version = excluded.digital_version,
                    physical_version = excluded.physical_version,
                    demo_available = excluded.demo_available,
                    eshop_removed = excluded.eshop_removed,
                    source_change_date = excluded.source_change_date,
                    updated_at = excluded.updated_at
                """,
                params,
            )

        return added, updated

    def update_prices(
        self,
        prices: Iterable[PriceInfo],
        queried_nsuids: Iterable[str] | None = None,
        country: str = "DE",
        now: datetime | None = None,
    ) -> tuple[int, int]:
        """Update pricing info for games matching NSUIDs.

        Returns (updated_game_rows, not_found_nsuid_count).
        """
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None

        price_map = {price.nsuid: price for price in prices}
        updated_rows = 0
        not_found_count = 0

        with self._conn:
            for price in price_map.values():
                checked_at = price.checked_at or now_iso
                cursor = self._conn.execute(
                    """
                    UPDATE games SET
                        price_country = ?,
                        price_currency = ?,
                        sales_status = ?,
                        regular_price = ?,
                        regular_price_formatted = ?,
                        discount_price = ?,
                        discount_price_formatted = ?,
                        discount_amount = ?,
                        discount_percent = ?,
                        discount_start_at = ?,
                        discount_end_at = ?,
                        has_active_discount = ?,
                        current_price = ?,
                        price_updated_at = ?,
                        price_checked_at = ?,
                        updated_at = ?
                    WHERE nsuid = ?
                    """,
                    (
                        price.country,
                        price.currency,
                        price.sales_status,
                        _decimal_to_float(price.regular_price),
                        price.regular_price_formatted,
                        _decimal_to_float(price.discount_price),
                        price.discount_price_formatted,
                        _decimal_to_float(price.discount_amount),
                        price.discount_percent,
                        price.discount_start_at,
                        price.discount_end_at,
                        1 if price.has_active_discount else 0,
                        _decimal_to_float(price.current_price),
                        checked_at,
                        checked_at,
                        now_iso,
                        price.nsuid,
                    ),
                )
                updated_rows += cursor.rowcount

            if queried_nsuids is not None:
                missing_nsuids = [
                    nsuid for nsuid in dict.fromkeys(queried_nsuids) if nsuid not in price_map
                ]
                not_found_count = len(missing_nsuids)
                for nsuid in missing_nsuids:
                    self._conn.execute(
                        """
                        UPDATE games SET
                            price_country = COALESCE(price_country, ?),
                            sales_status = 'not_found',
                            has_active_discount = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN 0
                                ELSE has_active_discount
                            END,
                            discount_price = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN NULL
                                ELSE discount_price
                            END,
                            discount_price_formatted = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN NULL
                                ELSE discount_price_formatted
                            END,
                            discount_amount = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN NULL
                                ELSE discount_amount
                            END,
                            discount_percent = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN NULL
                                ELSE discount_percent
                            END,
                            discount_start_at = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN NULL
                                ELSE discount_start_at
                            END,
                            discount_end_at = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN NULL
                                ELSE discount_end_at
                            END,
                            current_price = CASE
                                WHEN discount_end_at IS NOT NULL AND discount_end_at <= ? THEN regular_price
                                ELSE current_price
                            END,
                            price_checked_at = ?
                        WHERE nsuid = ?
                        """,
                        (
                            country,
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            now_iso,
                            nsuid,
                        ),
                    )

        return updated_rows, not_found_count

    def expire_stale_discounts(self, now: datetime | None = None) -> int:
        """Clear active discount flags for discounts whose end_datetime has passed."""
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE games SET
                    has_active_discount = 0,
                    discount_price = NULL,
                    discount_price_formatted = NULL,
                    discount_amount = NULL,
                    discount_percent = NULL,
                    discount_start_at = NULL,
                    discount_end_at = NULL,
                    current_price = regular_price,
                    updated_at = ?
                WHERE has_active_discount = 1
                  AND discount_end_at IS NOT NULL
                  AND discount_end_at <= ?
                """,
                (now_iso, now_iso),
            )
        return cursor.rowcount

    def start_refresh_run(
        self, trigger_type: str = "manual", started_at: datetime | None = None
    ) -> RefreshStats:
        """Create a refresh_runs entry and return a RefreshStats object."""
        started_iso = format_utc_iso(started_at or utc_now())
        assert started_iso is not None
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO refresh_runs (started_at, status, trigger_type)
                VALUES (?, 'running', ?)
                """,
                (started_iso, trigger_type),
            )
            run_id = int(cursor.lastrowid)
        return RefreshStats(
            run_id=run_id,
            trigger_type=trigger_type,
            status="running",
            started_at=started_iso,
        )

    def finish_refresh_run(
        self, stats: RefreshStats, finished_at: datetime | None = None
    ) -> None:
        """Persist final metrics for a refresh run and update last_refresh metadata."""
        finished_iso = format_utc_iso(finished_at or utc_now())
        assert finished_iso is not None
        stats.finished_at = finished_iso

        with self._conn:
            self._conn.execute(
                """
                UPDATE refresh_runs SET
                    finished_at = ?,
                    status = ?,
                    total_found = ?,
                    games_fetched = ?,
                    games_added = ?,
                    games_updated = ?,
                    prices_requested = ?,
                    prices_updated = ?,
                    prices_not_found = ?,
                    prices_errors = ?,
                    duration_seconds = ?,
                    error_message = ?
                WHERE id = ?
                """,
                (
                    stats.finished_at,
                    stats.status,
                    stats.total_found,
                    stats.games_fetched,
                    stats.games_added,
                    stats.games_updated,
                    stats.prices_requested,
                    stats.prices_updated,
                    stats.prices_not_found,
                    stats.prices_errors,
                    stats.duration_seconds,
                    stats.error_message,
                    stats.run_id,
                ),
            )
            self._set_metadata_conn("last_refresh_at", finished_iso, finished_iso)
            self._set_metadata_conn("last_refresh_status", stats.status, finished_iso)
            self._set_metadata_conn("last_refresh_trigger", stats.trigger_type, finished_iso)
            self._set_metadata_conn("last_refresh_run_id", str(stats.run_id), finished_iso)
            self._set_metadata_conn(
                "last_refresh_summary",
                json.dumps(stats.to_summary_dict(), ensure_ascii=False),
                finished_iso,
            )

    def _set_metadata_conn(self, key: str, value: str | None, updated_at: str) -> None:
        self._conn.execute(
            """
            INSERT INTO app_metadata (key, value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = excluded.updated_at
            """,
            (key, value, updated_at),
        )

    def set_metadata(self, key: str, value: str | None) -> None:
        now_iso = format_utc_iso(utc_now())
        assert now_iso is not None
        with self._conn:
            self._set_metadata_conn(key, value, now_iso)

    def get_metadata(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM app_metadata WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def get_last_refresh_at(self) -> str | None:
        """Return the UTC ISO-8601 timestamp of the most recently completed refresh."""
        return self.get_metadata("last_refresh_at")

    def get_refresh_history(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT * FROM refresh_runs
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_game(self, identifier: str) -> dict[str, Any] | None:
        """Look up a game by fs_id or nsuid."""
        row = self._conn.execute(
            "SELECT * FROM games WHERE fs_id = ? OR nsuid = ? LIMIT 1",
            (identifier, identifier),
        ).fetchone()
        return dict(row) if row else None

    def set_user_action(
        self, identifier: str, action: UserAction | None, now: datetime | None = None
    ) -> dict[str, Any] | None:
        """Set or clear user_action for a game identified by fs_id or nsuid.

        Returns the updated game row, or None if no matching game exists.
        """
        game = self.get_game(identifier)
        if game is None:
            return None

        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None
        action_value = action.value if action is not None else None
        action_updated_at = now_iso if action is not None else None

        with self._conn:
            self._conn.execute(
                """
                UPDATE games SET
                    user_action = ?,
                    user_action_updated_at = ?
                WHERE fs_id = ?
                """,
                (action_value, action_updated_at, game["fs_id"]),
            )
        return self.get_game(game["fs_id"])

    def query_games(
        self,
        *,
        search: str | None = None,
        action: UserAction | None = None,
        on_sale_only: bool = False,
        has_price_only: bool = False,
        limit: int = 25,
        order_by: str = "title",
    ) -> list[dict[str, Any]]:
        """Query stored games with optional filters."""
        clauses: list[str] = []
        params: list[Any] = []

        if search:
            clauses.append("title LIKE ?")
            params.append(f"%{search}%")
        if action is not None:
            clauses.append("user_action = ?")
            params.append(action.value)
        if on_sale_only:
            clauses.append("has_active_discount = 1")
        if has_price_only:
            clauses.append("current_price IS NOT NULL")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_map = {
            "title": "title COLLATE NOCASE ASC",
            "added": "added_at DESC",
            "price": "current_price ASC",
            "discount": "discount_percent DESC, title COLLATE NOCASE ASC",
        }
        order_sql = order_map.get(order_by, order_map["title"])
        params.append(max(1, limit))

        rows = self._conn.execute(
            f"SELECT * FROM games {where_sql} ORDER BY {order_sql} LIMIT ?",
            params,
        ).fetchall()
        return [dict(row) for row in rows]

    def get_stats(self) -> dict[str, Any]:
        """Return aggregate statistics about the stored game library."""
        total = self._conn.execute("SELECT COUNT(*) FROM games").fetchone()[0]
        with_nsuid = self._conn.execute(
            "SELECT COUNT(*) FROM games WHERE nsuid IS NOT NULL AND nsuid != ''"
        ).fetchone()[0]
        with_price = self._conn.execute(
            "SELECT COUNT(*) FROM games WHERE current_price IS NOT NULL"
        ).fetchone()[0]
        on_sale = self._conn.execute(
            "SELECT COUNT(*) FROM games WHERE has_active_discount = 1"
        ).fetchone()[0]
        action_rows = self._conn.execute(
            """
            SELECT COALESCE(user_action, 'Unset') AS action, COUNT(*) AS cnt
            FROM games
            GROUP BY COALESCE(user_action, 'Unset')
            """
        ).fetchall()
        actions = {row["action"]: row["cnt"] for row in action_rows}

        return {
            "total_games": total,
            "games_with_nsuid": with_nsuid,
            "games_with_price": with_price,
            "games_on_sale": on_sale,
            "actions": actions,
            "last_refresh_at": self.get_metadata("last_refresh_at"),
            "last_refresh_status": self.get_metadata("last_refresh_status"),
            "last_refresh_trigger": self.get_metadata("last_refresh_trigger"),
        }

    def count_games(self) -> int:
        return int(self._conn.execute("SELECT COUNT(*) FROM games").fetchone()[0])

    def get_all_nsuids(self) -> list[str]:
        rows = self._conn.execute(
            "SELECT DISTINCT nsuid FROM games WHERE nsuid IS NOT NULL AND nsuid != '' ORDER BY nsuid"
        ).fetchall()
        return [row["nsuid"] for row in rows]
