"""Tests for SQLite GameDatabase layer."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
import sqlite3
import tempfile
import unittest

from library_tracker.database import GameDatabase
from library_tracker.models import GameRecord, PriceInfo, UserAction


class TestDatabase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "test.db"
        self.db = GameDatabase(self.db_path)

    def tearDown(self) -> None:
        self.db.close()
        self._tmp.cleanup()

    def test_obsolete_watchmode_settings_are_removed_on_startup(self) -> None:
        self.db.set_metadata("watchmode_details_enabled", "0")
        self.db.set_metadata("watchmode_sources_enabled", "0")
        self.db.close()

        self.db = GameDatabase(self.db_path)

        self.assertIsNone(self.db.get_metadata("watchmode_details_enabled"))
        self.assertIsNone(self.db.get_metadata("watchmode_sources_enabled"))

    def test_upsert_preserves_added_at_and_user_action(self) -> None:
        t1 = datetime(2026, 12, 20, 4, 0, 0, tzinfo=timezone.utc)
        t2 = datetime(2026, 12, 21, 16, 0, 0, tzinfo=timezone.utc)

        added, updated = self.db.upsert_games(
            [GameRecord(fs_id="100", title="Original Title", nsuid="70010000000100")],
            now=t1,
        )
        self.assertEqual((added, updated), (1, 0))

        self.db.set_user_action("100", UserAction.LIKED, user_id="alice", now=t1)

        added2, updated2 = self.db.upsert_games(
            [
                GameRecord(fs_id="100", title="Updated Title", nsuid="70010000000100"),
                GameRecord(fs_id="200", title="Brand New Game", nsuid="70010000000200"),
            ],
            now=t2,
        )
        self.assertEqual((added2, updated2), (1, 1))

        game100 = self.db.get_game("100", user_id="alice")
        assert game100 is not None
        self.assertEqual(game100["title"], "Updated Title")
        self.assertEqual(game100["added_at"], "2026-12-20T04:00:00Z")
        self.assertEqual(game100["updated_at"], "2026-12-21T16:00:00Z")
        self.assertEqual(game100["user_action"], "Liked")
        self.assertEqual(game100["user_action_updated_at"], "2026-12-20T04:00:00Z")
        self.assertIsNone(self.db.get_game("100", user_id="bob")["user_action"])

        game200 = self.db.get_game("200")
        assert game200 is not None
        self.assertEqual(game200["added_at"], "2026-12-21T16:00:00Z")
        self.assertIsNone(game200["user_action"])

    def test_availability_reconciliation_and_filtering(self) -> None:
        self.db.upsert_games(
            [
                GameRecord(fs_id="1", title="Available"),
                GameRecord(fs_id="2", title="Removed from catalog"),
            ]
        )
        changed = self.db.reconcile_catalog_availability(
            ["1"],
            now=datetime(2026, 12, 26, 4, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(changed, 1)

        available = self.db.get_game("1")
        unavailable = self.db.get_game("2")
        assert available is not None and unavailable is not None
        self.assertEqual(available["is_available"], 1)
        self.assertEqual(unavailable["is_available"], 0)
        self.assertEqual(
            unavailable["updated_at"], "2026-12-26T04:00:00Z"
        )

        rows, total = self.db.search_games(availability=["Available"])
        self.assertEqual((total, [row["fs_id"] for row in rows]), (1, ["1"]))
        rows, total = self.db.search_games(availability=["Unavailable"])
        self.assertEqual((total, [row["fs_id"] for row in rows]), (1, ["2"]))
        rows, total = self.db.search_games(availability=[])
        self.assertEqual((rows, total), ([], 0))

        self.db.upsert_games(
            [GameRecord(fs_id="2", title="Explicitly removed", eshop_removed=True)]
        )
        unavailable = self.db.get_game("2")
        assert unavailable is not None
        self.assertEqual(unavailable["is_available"], 0)

    def test_added_after_filter_excludes_selected_date(self) -> None:
        self.db.upsert_games(
            [GameRecord(fs_id="1", title="On selected date")],
            now=datetime(2026, 12, 20, 9, 0, 0, tzinfo=timezone.utc),
        )
        self.db.upsert_games(
            [GameRecord(fs_id="2", title="After selected date")],
            now=datetime(2026, 12, 21, 0, 0, 0, tzinfo=timezone.utc),
        )
        self.db.upsert_games(
            [GameRecord(fs_id="3", title="Before selected date")],
            now=datetime(2026, 12, 19, 23, 59, 0, tzinfo=timezone.utc),
        )

        rows, total = self.db.search_games(added_after="2026-12-20")
        self.assertEqual((total, [row["fs_id"] for row in rows]), (1, ["2"]))
        with self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
            self.db.search_games(added_after="2026-12-20T00:00:00Z")

    def test_existing_database_migrates_availability_as_available(self) -> None:
        legacy_path = Path(self._tmp.name) / "legacy.db"
        conn = sqlite3.connect(str(legacy_path))
        conn.execute(
            """
            CREATE TABLE games (
                fs_id TEXT PRIMARY KEY,
                title TEXT NOT NULL,
                nsuid TEXT,
                publisher TEXT,
                release_date TEXT,
                demo_available INTEGER,
                coop_play INTEGER,
                has_active_discount INTEGER NOT NULL DEFAULT 0,
                current_price REAL,
                discount_percent REAL,
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                user_action TEXT
            )
            """
        )
        conn.execute(
            """
            INSERT INTO games (
                fs_id, title, current_price, added_at, updated_at, user_action
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy",
                "Existing game",
                24.99,
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                "Bought",
            ),
        )
        conn.commit()
        conn.close()

        with GameDatabase(legacy_path) as migrated:
            game = migrated.get_game("legacy")
            assert game is not None
            self.assertEqual(game["is_available"], 1)
            self.assertEqual(game["lowest_price"], 24.99)
            self.assertEqual(game["bought"], 1)
            migrated.set_user_action("legacy", None, clear_action="Bought")

        # A later startup must not re-import the cleared legacy Bought marker.
        with GameDatabase(legacy_path) as reopened:
            self.assertEqual(reopened.get_game("legacy")["bought"], 0)

    def test_backup_copies_database_and_retains_twenty(self) -> None:
        self.db.upsert_games([GameRecord(fs_id="1", title="Backup fixture")])
        first_backup = self.db.create_backup()
        with sqlite3.connect(first_backup) as backup_conn:
            row = backup_conn.execute(
                "SELECT title FROM games WHERE fs_id = '1'"
            ).fetchone()
        self.assertEqual(row, ("Backup fixture",))

        for _ in range(20):
            self.db.create_backup()

        backups = sorted(first_backup.parent.glob("test-*.db"))
        self.assertEqual(len(backups), 20)
        self.assertFalse(first_backup.exists())

    def test_user_actions_are_isolated_and_bought_is_global(self) -> None:
        self.db.upsert_games([GameRecord(fs_id="1", title="Shared game")])
        self.db.set_user_action("1", UserAction.LIKED, user_id="alice")
        self.db.set_user_action("1", UserAction.BOUGHT, user_id="alice")

        alice = self.db.get_game("1", user_id="alice")
        bob = self.db.get_game("1", user_id="bob")
        assert alice is not None and bob is not None
        self.assertEqual(alice["user_action"], "Liked")
        self.assertTrue(alice["bought"])
        self.assertIsNone(bob["user_action"])
        self.assertTrue(bob["bought"])

        self.db.set_user_action("1", None, user_id="alice", clear_action="Liked")
        self.assertIsNone(self.db.get_game("1", user_id="alice")["user_action"])
        self.assertTrue(self.db.get_game("1", user_id="bob")["bought"])

        self.db.set_user_action("1", None, user_id="bob", clear_action="Bought")
        self.assertFalse(self.db.get_game("1", user_id="alice")["bought"])

    def test_user_action_check_constraint(self) -> None:
        self.db.upsert_games([GameRecord(fs_id="1", title="Test Game")])
        for valid in ("Liked", "Disliked", "Neutral"):
            row = self.db.set_user_action("1", UserAction.parse(valid.lower()), user_id="alice")
            assert row is not None
            self.assertEqual(row["user_action"], valid)

        conn = sqlite3.connect(str(self.db_path))
        try:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute(
                    "INSERT INTO user_game_actions (user_id, fs_id, action, updated_at) VALUES (?, ?, ?, ?)",
                    ("alice", "1", "Bought", "2026-12-29T00:00:00Z"),
                )
                conn.commit()
        finally:
            conn.close()

    def test_update_prices_and_expire_stale_discounts(self) -> None:
        self.db.upsert_games(
            [
                GameRecord(fs_id="1", title="Discounted Game", nsuid="70010000000001"),
                GameRecord(fs_id="2", title="Unavailable Game", nsuid="70010000000002"),
            ]
        )

        price = PriceInfo(
            nsuid="70010000000001",
            country="DE",
            sales_status="onsale",
            currency="EUR",
            regular_price=Decimal("29.99"),
            discount_price=Decimal("14.99"),
            discount_amount=Decimal("15.00"),
            discount_percent=50.02,
            discount_start_at="2026-12-01T00:00:00Z",
            discount_end_at="2026-12-25T23:59:59Z",
            has_active_discount=True,
            current_price=Decimal("14.99"),
        )
        updated_rows, not_found = self.db.update_prices(
            [price],
            queried_nsuids=["70010000000001", "70010000000002"],
            country="DE",
            now=datetime(2026, 12, 20, 0, 0, 0, tzinfo=timezone.utc),
        )
        self.assertEqual(updated_rows, 1)
        self.assertEqual(not_found, 1)

        g2 = self.db.get_game("2")
        assert g2 is not None
        self.assertEqual(g2["sales_status"], "not_found")

        expired = self.db.expire_stale_discounts(
            now=datetime(2026, 12, 26, 0, 0, 0, tzinfo=timezone.utc)
        )
        self.assertEqual(expired, 1)

        g1 = self.db.get_game("1")
        assert g1 is not None
        self.assertEqual(g1["has_active_discount"], 0)
        self.assertIsNone(g1["discount_price"])
        self.assertEqual(g1["current_price"], 29.99)
        self.assertEqual(g1["lowest_price"], 14.99)

    def test_lowest_recorded_price_tracks_minimum_across_updates(self) -> None:
        self.db.upsert_games(
            [GameRecord(fs_id="1", title="Price history", nsuid="70010000000001")]
        )
        for value in ("19.99", "7.49", "12.99"):
            self.db.update_prices(
                [
                    PriceInfo(
                        nsuid="70010000000001",
                        country="DE",
                        currency="EUR",
                        regular_price=Decimal(value),
                        current_price=Decimal(value),
                    )
                ]
            )

        game = self.db.get_game("1")
        assert game is not None
        self.assertEqual(game["current_price"], 12.99)
        self.assertEqual(game["lowest_price"], 7.49)

    def test_refresh_run_updates_last_refresh_metadata(self) -> None:
        stats = self.db.start_refresh_run(
            trigger_type="scheduled:Refresh 1",
            started_at=datetime(2026, 12, 26, 4, 0, 0, tzinfo=timezone.utc),
        )
        stats.status = "success"
        stats.games_fetched = 10
        stats.games_added = 10
        stats.duration_seconds = 1.5
        self.db.finish_refresh_run(
            stats, finished_at=datetime(2026, 12, 26, 4, 0, 2, tzinfo=timezone.utc)
        )
        self.assertEqual(self.db.get_last_refresh_at(), "2026-12-26T04:00:02Z")
        history = self.db.get_refresh_history(limit=5)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["status"], "success")
        self.assertEqual(history[0]["games_added"], 10)


if __name__ == "__main__":
    unittest.main()
