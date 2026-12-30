"""SQLite storage layer for games, pricing, refresh history, errors, captchas, and metadata."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
import hmac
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
    game_categories_json TEXT NOT NULL DEFAULT '[]',
    publisher TEXT,
    developer TEXT,
    release_date TEXT,
    pretty_release_date TEXT,
    excerpt TEXT,
    product_catalog_description TEXT,
    image_url TEXT,
    age_rating TEXT,
    age_rating_value TEXT,
    players_from INTEGER,
    players_to INTEGER,
    coop_play INTEGER,
    players_from_system INTEGER,
    players_to_system INTEGER,
    players_from_local INTEGER,
    players_to_local INTEGER,
    players_from_online INTEGER,
    players_to_online INTEGER,
    digital_version INTEGER,
    physical_version INTEGER,
    demo_available INTEGER,
    eshop_removed INTEGER,
    is_available INTEGER NOT NULL DEFAULT 1,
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
    lowest_price REAL,
    price_updated_at TEXT,
    price_checked_at TEXT,

    -- Library tracking
    added_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,

    -- Globally shared ownership state
    bought INTEGER NOT NULL DEFAULT 0,
    bought_updated_at TEXT,
    -- Legacy fields retained only for migration compatibility
    user_action TEXT CHECK (user_action IN ('Liked', 'Disliked', 'Neutral', 'Bought')),
    user_action_updated_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_games_nsuid ON games(nsuid);
CREATE INDEX IF NOT EXISTS idx_games_title ON games(title);
CREATE INDEX IF NOT EXISTS idx_games_publisher ON games(publisher);
CREATE INDEX IF NOT EXISTS idx_games_release_date ON games(release_date);
CREATE INDEX IF NOT EXISTS idx_games_bought ON games(bought);
CREATE TABLE IF NOT EXISTS user_game_actions (
    user_id TEXT NOT NULL,
    fs_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK (action IN ('Liked', 'Disliked', 'Neutral')),
    updated_at TEXT NOT NULL,
    PRIMARY KEY (user_id, fs_id),
    FOREIGN KEY (fs_id) REFERENCES games(fs_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_user_game_actions_fs_id ON user_game_actions(fs_id);
CREATE INDEX IF NOT EXISTS idx_user_game_actions_user_action ON user_game_actions(user_id, action);
CREATE INDEX IF NOT EXISTS idx_games_active_discount ON games(has_active_discount);
CREATE INDEX IF NOT EXISTS idx_games_current_price ON games(current_price);
CREATE INDEX IF NOT EXISTS idx_games_discount_percent ON games(discount_percent);
CREATE INDEX IF NOT EXISTS idx_games_demo_available ON games(demo_available);
CREATE INDEX IF NOT EXISTS idx_games_is_available ON games(is_available);
CREATE INDEX IF NOT EXISTS idx_games_coop_play ON games(coop_play);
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
    error_message TEXT,
    movies_refreshed INTEGER NOT NULL DEFAULT 0,
    games_refreshed INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS refresh_errors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id INTEGER,
    created_at TEXT NOT NULL,
    stage TEXT NOT NULL,
    message TEXT NOT NULL,
    details TEXT,
    is_read INTEGER NOT NULL DEFAULT 0,
    read_at TEXT,
    FOREIGN KEY (run_id) REFERENCES refresh_runs(id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_refresh_errors_is_read ON refresh_errors(is_read, id DESC);

CREATE TABLE IF NOT EXISTS captchas (
    id TEXT PRIMARY KEY,
    code TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_metadata (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT NOT NULL
);
"""

# New columns added after v1.0 for safe in-place migration of existing databases.
_MIGRATION_COLUMNS: dict[str, str] = {
    "game_categories_json": "TEXT NOT NULL DEFAULT '[]'",
    "product_catalog_description": "TEXT",
    "age_rating_value": "TEXT",
    "coop_play": "INTEGER",
    "players_from_system": "INTEGER",
    "players_to_system": "INTEGER",
    "players_from_local": "INTEGER",
    "players_to_local": "INTEGER",
    "players_from_online": "INTEGER",
    "players_to_online": "INTEGER",
    "is_available": "INTEGER NOT NULL DEFAULT 1",
    "lowest_price": "REAL",
    "bought": "INTEGER NOT NULL DEFAULT 0",
    "bought_updated_at": "TEXT",
}
_BACKUP_RETENTION_COUNT = 20


def _decimal_to_float(value: Decimal | None) -> float | None:
    if value is None:
        return None
    return float(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _bool_to_int(value: bool | None) -> int | None:
    if value is None:
        return None
    return 1 if value else 0


class GameDatabase:
    """SQLite repository for catalog games, pricing, errors, and web helpers."""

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
            # First run CREATE TABLE / INDEX statements; on an older DB missing
            # newly added columns, create indexes after migration below.
            existing_tables = {
                row[0]
                for row in self._conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            added_lowest_price = False
            if "games" in existing_tables:
                existing_cols = {
                    row["name"]
                    for row in self._conn.execute("PRAGMA table_info(games)").fetchall()
                }
                for col_name, col_def in _MIGRATION_COLUMNS.items():
                    if col_name not in existing_cols:
                        self._conn.execute(
                            f"ALTER TABLE games ADD COLUMN {col_name} {col_def}"
                        )
                        if col_name == "lowest_price":
                            added_lowest_price = True
            self._conn.executescript(SCHEMA_SQL)
            refresh_columns = {
                row["name"] for row in self._conn.execute("PRAGMA table_info(refresh_runs)").fetchall()
            }
            for column in ("movies_refreshed", "games_refreshed"):
                if column not in refresh_columns:
                    self._conn.execute(
                        f"ALTER TABLE refresh_runs ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0"
                    )
            if added_lowest_price:
                self._conn.execute(
                    """
                    UPDATE games
                    SET lowest_price = current_price
                    WHERE lowest_price IS NULL AND current_price IS NOT NULL
                    """
                )
            # Bought is the only legacy action whose ownership is global.
            self._conn.execute(
                """UPDATE games SET bought = 1
                   WHERE user_action = 'Bought' AND bought = 0"""
            )
            # Clear the legacy marker so a later startup cannot undo a user's
            # decision to clear Bought after the migration has completed.
            self._conn.execute(
                "UPDATE games SET user_action = NULL WHERE user_action = 'Bought'"
            )

    def create_backup(self) -> Path:
        """Create a consistent SQLite backup and retain the newest twenty copies."""
        backup_dir = self.db_path.parent / "backups" / self.db_path.stem
        backup_dir.mkdir(parents=True, exist_ok=True)

        timestamp = utc_now().strftime("%Y%m%dT%H%M%S.%fZ")
        suffix = self.db_path.suffix or ".db"
        backup_path = backup_dir / f"{self.db_path.stem}-{timestamp}{suffix}"
        duplicate = 1
        while backup_path.exists():
            backup_path = backup_dir / (
                f"{self.db_path.stem}-{timestamp}-{duplicate:03d}{suffix}"
            )
            duplicate += 1

        destination = sqlite3.connect(str(backup_path))
        try:
            try:
                self._conn.backup(destination)
            finally:
                destination.close()
        except Exception:
            backup_path.unlink(missing_ok=True)
            raise
        backup_path.chmod(0o600)

        backups = sorted(
            (
                path
                for path in backup_dir.iterdir()
                if path.is_file()
                and path.name.startswith(f"{self.db_path.stem}-")
                and path.suffix == suffix
            ),
            key=lambda path: path.name,
        )
        for expired_backup in backups[:-_BACKUP_RETENTION_COUNT]:
            expired_backup.unlink()

        return backup_path

    def upsert_games(
        self, games: Iterable[GameRecord], now: datetime | None = None
    ) -> tuple[int, int]:
        """Insert/update catalog data without touching added_at, Bought, or personal actions.

        Returns (added_count, updated_count).
        """
        game_list = list(games)
        if not game_list:
            return 0, 0

        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None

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
                json.dumps(game.game_categories, ensure_ascii=False),
                game.publisher,
                game.developer,
                game.release_date,
                game.pretty_release_date,
                game.excerpt,
                game.product_catalog_description,
                game.image_url,
                game.age_rating,
                game.age_rating_value,
                game.players_from,
                game.players_to,
                _bool_to_int(game.coop_play),
                game.players_from_system,
                game.players_to_system,
                game.players_from_local,
                game.players_to_local,
                game.players_from_online,
                game.players_to_online,
                _bool_to_int(game.digital_version),
                _bool_to_int(game.physical_version),
                _bool_to_int(game.demo_available),
                _bool_to_int(game.eshop_removed),
                0 if game.eshop_removed else 1,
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
                    game_categories_json, publisher, developer, release_date,
                    pretty_release_date, excerpt, product_catalog_description,
                    image_url, age_rating, age_rating_value,
                    players_from, players_to, coop_play,
                    players_from_system, players_to_system,
                    players_from_local, players_to_local,
                    players_from_online, players_to_online,
                    digital_version, physical_version, demo_available,
                    eshop_removed, is_available, source_change_date,
                    added_at, updated_at
                )
                VALUES (
                    ?, ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
                    ?, ?,
                    ?, ?,
                    ?, ?,
                    ?, ?, ?,
                    ?, ?, ?,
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
                    game_categories_json = excluded.game_categories_json,
                    publisher = excluded.publisher,
                    developer = excluded.developer,
                    release_date = excluded.release_date,
                    pretty_release_date = excluded.pretty_release_date,
                    excerpt = excluded.excerpt,
                    product_catalog_description = excluded.product_catalog_description,
                    image_url = excluded.image_url,
                    age_rating = excluded.age_rating,
                    age_rating_value = excluded.age_rating_value,
                    players_from = excluded.players_from,
                    players_to = excluded.players_to,
                    coop_play = excluded.coop_play,
                    players_from_system = excluded.players_from_system,
                    players_to_system = excluded.players_to_system,
                    players_from_local = excluded.players_from_local,
                    players_to_local = excluded.players_to_local,
                    players_from_online = excluded.players_from_online,
                    players_to_online = excluded.players_to_online,
                    digital_version = excluded.digital_version,
                    physical_version = excluded.physical_version,
                    demo_available = excluded.demo_available,
                    eshop_removed = excluded.eshop_removed,
                    is_available = excluded.is_available,
                    source_change_date = excluded.source_change_date,
                    updated_at = excluded.updated_at
                """,
                params,
            )

        return added, updated

    def reconcile_catalog_availability(
        self,
        available_fs_ids: Iterable[str],
        now: datetime | None = None,
    ) -> int:
        """Mark catalog records absent from a complete refresh unavailable.

        Returns the number of records that changed from available to unavailable.
        """
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None
        available_ids = list(dict.fromkeys(available_fs_ids))

        with self._conn:
            self._conn.execute(
                """
                CREATE TEMP TABLE IF NOT EXISTS refresh_available_fs_ids (
                    fs_id TEXT PRIMARY KEY
                )
                """
            )
            self._conn.execute("DELETE FROM refresh_available_fs_ids")
            self._conn.executemany(
                "INSERT OR IGNORE INTO refresh_available_fs_ids (fs_id) VALUES (?)",
                ((fs_id,) for fs_id in available_ids),
            )
            changed = self._conn.execute(
                """
                UPDATE games
                SET is_available = 0, updated_at = ?
                WHERE is_available = 1
                  AND NOT EXISTS (
                      SELECT 1 FROM refresh_available_fs_ids
                      WHERE refresh_available_fs_ids.fs_id = games.fs_id
                  )
                """,
                (now_iso,),
            ).rowcount
            self._conn.execute(
                """
                UPDATE games
                SET is_available = 1, updated_at = ?
                WHERE is_available = 0
                  AND EXISTS (
                      SELECT 1 FROM refresh_available_fs_ids
                      WHERE refresh_available_fs_ids.fs_id = games.fs_id
                  )
                """,
                (now_iso,),
            )
        return changed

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
                        lowest_price = CASE
                            WHEN ? IS NULL THEN lowest_price
                            WHEN lowest_price IS NULL OR ? < lowest_price THEN ?
                            ELSE lowest_price
                        END,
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
                        _decimal_to_float(price.current_price),
                        _decimal_to_float(price.current_price),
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
                    error_message = ?,
                    movies_refreshed = ?,
                    games_refreshed = ?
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
                    int(stats.movies_refreshed),
                    int(stats.games_refreshed),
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

    def record_refresh_error(
        self,
        *,
        run_id: int | None,
        stage: str,
        message: str,
        details: str | None = None,
        created_at: datetime | None = None,
    ) -> int:
        """Store a refresh error record that can be reviewed and marked as read in the web UI."""
        created_iso = format_utc_iso(created_at or utc_now())
        assert created_iso is not None
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO refresh_errors (run_id, created_at, stage, message, details, is_read)
                VALUES (?, ?, ?, ?, ?, 0)
                """,
                (run_id, created_iso, stage, message, details),
            )
            return int(cursor.lastrowid)

    def get_refresh_errors(
        self, *, unread_only: bool = False, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Return stored refresh errors ordered newest first."""
        where_sql = "WHERE is_read = 0" if unread_only else ""
        rows = self._conn.execute(
            f"""
            SELECT e.*, r.trigger_type, r.status AS run_status
            FROM refresh_errors e
            LEFT JOIN refresh_runs r ON r.id = e.run_id
            {where_sql}
            ORDER BY e.is_read ASC, e.id DESC
            LIMIT ?
            """,
            (max(1, limit),),
        ).fetchall()
        return [dict(row) for row in rows]

    def count_unread_errors(self) -> int:
        return int(
            self._conn.execute(
                "SELECT COUNT(*) FROM refresh_errors WHERE is_read = 0"
            ).fetchone()[0]
        )

    def mark_error_read(self, error_id: int, now: datetime | None = None) -> bool:
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE refresh_errors
                SET is_read = 1, read_at = COALESCE(read_at, ?)
                WHERE id = ?
                """,
                (now_iso, error_id),
            )
        return cursor.rowcount > 0

    def mark_all_errors_read(self, now: datetime | None = None) -> int:
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None
        with self._conn:
            cursor = self._conn.execute(
                """
                UPDATE refresh_errors
                SET is_read = 1, read_at = ?
                WHERE is_read = 0
                """,
                (now_iso,),
            )
        return cursor.rowcount

    # --- Captcha persistence (shared across gunicorn workers) ---

    def create_captcha(
        self, captcha_id: str, code: str, expires_at: datetime, now: datetime | None = None
    ) -> None:
        now_iso = format_utc_iso(now or utc_now())
        expires_iso = format_utc_iso(expires_at)
        assert now_iso is not None and expires_iso is not None
        with self._conn:
            # Opportunistically purge expired captchas
            self._conn.execute("DELETE FROM captchas WHERE expires_at <= ?", (now_iso,))
            self._conn.execute(
                """
                INSERT OR REPLACE INTO captchas (id, code, expires_at, created_at)
                VALUES (?, ?, ?, ?)
                """,
                (captcha_id, code, expires_iso, now_iso),
            )

    def verify_and_consume_captcha(
        self, captcha_id: str | None, submitted_code: str | None, now: datetime | None = None
    ) -> bool:
        """Verify captcha case-insensitively and delete it immediately (single use)."""
        if not captcha_id or not submitted_code:
            return False
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None
        with self._conn:
            row = self._conn.execute(
                "SELECT code, expires_at FROM captchas WHERE id = ?", (captcha_id,)
            ).fetchone()
            self._conn.execute("DELETE FROM captchas WHERE id = ?", (captcha_id,))
        if row is None or row["expires_at"] <= now_iso:
            return False
        return hmac.compare_digest(
            str(row["code"]).strip().upper(),
            str(submitted_code).strip().upper(),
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

    def get_refresh_settings(self) -> dict[str, bool]:
        """Return persisted list refresh switches; absent settings default to enabled."""
        return {
            "movies": self.get_metadata("refresh_movies_enabled") != "0",
            "games": self.get_metadata("refresh_games_enabled") != "0",
        }

    def set_refresh_settings(self, *, movies: bool, games: bool) -> None:
        now_iso = format_utc_iso(utc_now())
        assert now_iso is not None
        with self._conn:
            self._set_metadata_conn("refresh_movies_enabled", "1" if movies else "0", now_iso)
            self._set_metadata_conn("refresh_games_enabled", "1" if games else "0", now_iso)

    def get_watchmode_details_enabled(self) -> bool:
        """Return whether title-detail enrichment is enabled (enabled by default)."""
        return self.get_metadata("watchmode_details_enabled") != "0"

    def set_watchmode_details_enabled(self, enabled: bool) -> None:
        self.set_metadata("watchmode_details_enabled", "1" if enabled else "0")

    def get_watchmode_sources_enabled(self) -> bool:
        """Return whether per-title streaming sources are fetched (enabled by default)."""
        return self.get_metadata("watchmode_sources_enabled") != "0"

    def set_watchmode_sources_enabled(self, enabled: bool) -> None:
        self.set_metadata("watchmode_sources_enabled", "1" if enabled else "0")

    def get_last_movies_refresh_at(self) -> str | None:
        return self.get_metadata("last_movies_refresh_at")

    def get_last_games_refresh_at(self) -> str | None:
        return self.get_metadata("last_games_refresh_at")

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

    def is_refresh_in_progress(self) -> bool:
        """Return whether a refresh run is recorded as currently running."""
        row = self._conn.execute(
            "SELECT 1 FROM refresh_runs WHERE status = 'running' LIMIT 1"
        ).fetchone()
        return row is not None

    def get_game(
        self, identifier: str, user_id: str | None = None
    ) -> dict[str, Any] | None:
        """Look up a game, optionally including one user's personal action."""
        row = self._conn.execute(
            """
            SELECT games.*,
                   uga.action AS personal_user_action,
                   uga.updated_at AS personal_user_action_updated_at
            FROM games
            LEFT JOIN user_game_actions AS uga
              ON uga.fs_id = games.fs_id AND uga.user_id = ?
            WHERE games.fs_id = ? OR games.nsuid = ?
            LIMIT 1
            """,
            (user_id or "", identifier, identifier),
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["user_action"] = result.pop("personal_user_action")
        result["user_action_updated_at"] = result.pop("personal_user_action_updated_at")
        return result

    def set_user_action(
        self,
        identifier: str,
        action: UserAction | None,
        user_id: str = "default",
        clear_action: str | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        """Set a personal Like/Dislike/Neutral or the globally shared Bought state."""
        game = self.get_game(identifier)
        if game is None:
            return None
        now_iso = format_utc_iso(now or utc_now())
        assert now_iso is not None

        with self._conn:
            if action == UserAction.BOUGHT:
                self._conn.execute(
                    "UPDATE games SET bought = 1, bought_updated_at = ? WHERE fs_id = ?",
                    (now_iso, game["fs_id"]),
                )
            elif action is None and clear_action == UserAction.BOUGHT.value:
                self._conn.execute(
                    "UPDATE games SET bought = 0, bought_updated_at = ? WHERE fs_id = ?",
                    (now_iso, game["fs_id"]),
                )
            elif action is None:
                self._conn.execute(
                    "DELETE FROM user_game_actions WHERE user_id = ? AND fs_id = ?",
                    (user_id, game["fs_id"]),
                )
            else:
                self._conn.execute(
                    """
                    INSERT INTO user_game_actions (user_id, fs_id, action, updated_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(user_id, fs_id) DO UPDATE SET
                        action = excluded.action,
                        updated_at = excluded.updated_at
                    """,
                    (user_id, game["fs_id"], action.value, now_iso),
                )
        return self.get_game(game["fs_id"], user_id=user_id)

    def get_filter_options(self) -> dict[str, list[str]]:
        """Return distinct sorted values for systems, genres, and game types."""
        system_rows = self._conn.execute(
            """
            SELECT DISTINCT j.value AS val
            FROM games, json_each(games.systems_json) AS j
            WHERE j.value IS NOT NULL AND TRIM(j.value) != ''
            """
        ).fetchall()
        systems = sorted(
            {str(row["val"]).strip() for row in system_rows},
            key=lambda s: (
                0 if s == "Nintendo Switch 2" else 1 if s == "Nintendo Switch" else 2,
                s.lower(),
            ),
        )

        # Prefer game_categories_json; fall back to splitting categories_json for older rows.
        genre_rows = self._conn.execute(
            """
            SELECT DISTINCT LOWER(TRIM(j.value)) AS val
            FROM games, json_each(
                CASE
                    WHEN games.game_categories_json IS NOT NULL
                         AND games.game_categories_json != '[]'
                    THEN games.game_categories_json
                    ELSE games.categories_json
                END
            ) AS j
            WHERE j.value IS NOT NULL AND TRIM(j.value) != ''
            """
        ).fetchall()
        genres_set: set[str] = set()
        for row in genre_rows:
            for part in str(row["val"]).split(","):
                cleaned = part.strip()
                if cleaned:
                    genres_set.add(cleaned)
        genres = sorted(genres_set)

        game_type_rows = self._conn.execute(
            """
            SELECT DISTINCT TRIM(game_type) AS val
            FROM games
            WHERE game_type IS NOT NULL AND TRIM(game_type) != ''
            """
        ).fetchall()
        game_types = sorted(
            {str(row["val"]).strip() for row in game_type_rows},
            key=str.casefold,
        )

        return {"systems": systems, "genres": genres, "game_types": game_types}

    def search_games(
        self,
        *,
        search: str | None = None,
        systems: list[str] | None = None,
        genres: list[str] | None = None,
        game_types: list[str] | None = None,
        availability: list[str] | None = None,
        added_after: str | None = None,
        discounted_only: bool = False,
        coop_only: bool = False,
        local_multiplayer_only: bool = False,
        demo_only: bool = False,
        actions: list[str] | None = None,
        user_id: str | None = None,
        sort: str = "discount_desc",
        page: int = 1,
        page_size: int = 25,
    ) -> tuple[list[dict[str, Any]], int]:
        """Filter, sort, and paginate games for the web UI.

        Returns (rows, total_matching_count).
        """
        clauses: list[str] = []
        params: list[Any] = []

        if search and search.strip():
            pattern = f"%{search.strip().lower()}%"
            clauses.append(
                "(LOWER(games.title) LIKE ? OR LOWER(COALESCE(games.publisher, '')) LIKE ?)"
            )
            params.extend([pattern, pattern])

        if systems is not None:
            clean_systems = [s.strip() for s in systems if s.strip()]
            if not clean_systems:
                return [], 0
            placeholders = ",".join("?" for _ in clean_systems)
            clauses.append(
                f"EXISTS (SELECT 1 FROM json_each(games.systems_json) AS s WHERE s.value IN ({placeholders}))"
            )
            params.extend(clean_systems)

        if genres:
            clean_genres = [g.strip().lower() for g in genres if g.strip()]
            if clean_genres:
                placeholders = ",".join("?" for _ in clean_genres)
                clauses.append(
                    f"""EXISTS (
                        SELECT 1 FROM json_each(
                            CASE
                                WHEN games.game_categories_json IS NOT NULL
                                     AND games.game_categories_json != '[]'
                                THEN games.game_categories_json
                                ELSE games.categories_json
                            END
                        ) AS g
                        WHERE LOWER(TRIM(g.value)) IN ({placeholders})
                    )"""
                )
                params.extend(clean_genres)

        if game_types is not None:
            clean_game_types = [value.strip().lower() for value in game_types if value.strip()]
            if not clean_game_types:
                return [], 0
            placeholders = ",".join("?" for _ in clean_game_types)
            clauses.append(
                f"LOWER(TRIM(COALESCE(games.game_type, ''))) IN ({placeholders})"
            )
            params.extend(clean_game_types)

        if availability is not None:
            selected = {value.strip().lower() for value in availability}
            valid = {"available", "unavailable"}
            invalid = selected - valid
            if invalid:
                raise ValueError(
                    "Availability must be 'Available' and/or 'Unavailable'."
                )
            if not selected:
                return [], 0
            if len(selected) == 1:
                clauses.append("games.is_available = ?")
                params.append(1 if "available" in selected else 0)

        if added_after:
            try:
                parsed_added_after = date.fromisoformat(added_after)
            except ValueError as exc:
                raise ValueError("Added-after date must use YYYY-MM-DD format.") from exc
            if parsed_added_after.isoformat() != added_after:
                raise ValueError("Added-after date must use YYYY-MM-DD format.")
            clauses.append("date(games.added_at) > date(?)")
            params.append(added_after)

        if discounted_only:
            clauses.append("games.has_active_discount = 1")

        if coop_only:
            clauses.append("games.coop_play = 1")

        if local_multiplayer_only:
            clauses.append(
                "(games.players_from_local IS NOT NULL AND games.players_to_local IS NOT NULL)"
            )

        if demo_only:
            clauses.append("games.demo_available = 1")

        if actions is not None:
            include_none = False
            include_bought = False
            personal_actions: list[str] = []
            for raw_action in actions:
                token = raw_action.strip().lower()
                if token in {"none", "unset", "no_action", "no action", ""}:
                    include_none = True
                elif token == "bought":
                    include_bought = True
                else:
                    parsed = UserAction.parse(raw_action)
                    if parsed == UserAction.BOUGHT:
                        include_bought = True
                    else:
                        personal_actions.append(parsed.value)

            action_parts: list[str] = []
            if personal_actions:
                placeholders = ",".join("?" for _ in personal_actions)
                action_parts.append(f"uga.action IN ({placeholders})")
                params.extend(personal_actions)
            if include_none:
                action_parts.append("(uga.action IS NULL AND games.bought = 0)")
            if include_bought:
                action_parts.append("games.bought = 1")
            if not action_parts:
                return [], 0
            clauses.append(f"({' OR '.join(action_parts)})")

        join_sql = "LEFT JOIN user_game_actions AS uga ON uga.fs_id = games.fs_id AND uga.user_id = ?"

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        order_map = {
            "discount_desc": "games.has_active_discount DESC, COALESCE(games.discount_percent, -1) DESC, games.title COLLATE NOCASE ASC",
            "price_asc": "(games.current_price IS NULL) ASC, games.current_price ASC, games.title COLLATE NOCASE ASC",
            "price_desc": "(games.current_price IS NULL) ASC, games.current_price DESC, games.title COLLATE NOCASE ASC",
            "date_desc": "(games.release_date IS NULL OR games.release_date = '') ASC, games.release_date DESC, games.title COLLATE NOCASE ASC",
            "date_asc": "(games.release_date IS NULL OR games.release_date = '') ASC, games.release_date ASC, games.title COLLATE NOCASE ASC",
            "added_desc": "games.added_at DESC, games.title COLLATE NOCASE ASC",
            "added_asc": "games.added_at ASC, games.title COLLATE NOCASE ASC",
        }
        order_sql = order_map.get(sort, order_map["discount_desc"])

        safe_page_size = max(1, min(200, int(page_size)))
        safe_page = max(1, int(page))
        offset = (safe_page - 1) * safe_page_size

        query_params = [user_id or "", *params]
        total = int(
            self._conn.execute(
                f"SELECT COUNT(*) FROM games {join_sql} {where_sql}", query_params
            ).fetchone()[0]
        )

        rows = self._conn.execute(
            f"""SELECT games.*, uga.action AS personal_user_action,
                       uga.updated_at AS personal_user_action_updated_at
                FROM games {join_sql} {where_sql}
                ORDER BY {order_sql} LIMIT ? OFFSET ?""",
            [*query_params, safe_page_size, offset],
        ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["user_action"] = item.pop("personal_user_action")
            item["user_action_updated_at"] = item.pop("personal_user_action_updated_at")
            results.append(item)
        return results, total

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
        """Query stored games with optional filters (CLI helper)."""
        clauses: list[str] = []
        params: list[Any] = []

        if search:
            clauses.append("title LIKE ?")
            params.append(f"%{search}%")
        if action == UserAction.BOUGHT:
            clauses.append("games.bought = 1")
        elif action is not None:
            clauses.append("uga.action = ?")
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
        params = ["default", *params, max(1, limit)]

        rows = self._conn.execute(
            f"SELECT games.*, uga.action AS personal_user_action, games.bought AS bought "
            f"FROM games LEFT JOIN user_game_actions AS uga "
            f"ON uga.fs_id = games.fs_id AND uga.user_id = ? "
            f"{where_sql} ORDER BY {order_sql} LIMIT ?",
            params,
        ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["user_action"] = item.pop("personal_user_action")
            results.append(item)
        return results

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
        bought_count = self._conn.execute(
            "SELECT COUNT(*) FROM games WHERE bought = 1"
        ).fetchone()[0]
        actions = {"Bought": int(bought_count), "Not bought": int(total - bought_count)}

        return {
            "total_games": total,
            "games_with_nsuid": with_nsuid,
            "games_with_price": with_price,
            "games_on_sale": on_sale,
            "unread_errors": self.count_unread_errors(),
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
