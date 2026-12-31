"""Integration tests for run_refresh orchestration."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from library_tracker.client import StoreApiError
from library_tracker.config import DatabaseConfig, load_config
from library_tracker.database import GameDatabase
from library_tracker.models import GameRecord, PriceInfo, UserAction
from library_tracker.service import _enrich_country_shows_with_tmdb, run_refresh


class _FakeClient:
    def __init__(self, pages, prices_by_batch):
        self.pages = pages
        self.prices_by_batch = prices_by_batch

    def iter_game_pages(self, max_games=None):
        yield from self.pages

    def fetch_prices_batch(self, nsuids, now=None):
        result = self.prices_by_batch(nsuids)
        if isinstance(result, Exception):
            raise result
        return result

    def close(self):
        pass


class _FakeMovieDatabase:
    def __init__(self):
        self.persisted_batches = []

    def get_tmdb_identifiers(self, show_ids):
        return {
            "watchmode:existing": {
                "tmdb_id": 202,
                "imdb_id": "tt0000202",
                "tmdb_metadata_checked_at": "2026-12-01T00:00:00Z",
            }
        }

    def update_tmdb_enrichment(self, shows):
        self.persisted_batches.append([show["id"] for show in shows])
        return len(shows)


class _FakeTmdbClient:
    request_delay = 0

    def __init__(self):
        self.calls = []

    def enrich_show(self, show, *, country, include_metadata, include_providers):
        self.calls.append({
            "show_id": show["id"],
            "country": country,
            "include_metadata": include_metadata,
            "include_providers": include_providers,
            "tmdb_id": show.get("tmdbId"),
        })
        return {"tmdbProviderAvailabilityCheckedAt": "2026-12-31T00:00:00Z"}


class TestRefreshService(unittest.TestCase):
    def test_tmdb_fetches_metadata_only_for_new_titles_and_providers_for_all(self) -> None:
        tmdb = _FakeTmdbClient()
        shows = [
            {"id": "watchmode:new", "title": "New title", "showType": "movie"},
            {"id": "watchmode:existing", "title": "Existing title", "showType": "series"},
        ]

        movie_db = _FakeMovieDatabase()
        errors = _enrich_country_shows_with_tmdb(
            tmdb, movie_db, "ro", shows
        )

        self.assertEqual(errors, [])
        self.assertEqual(
            [call["include_metadata"] for call in tmdb.calls],
            [True, False],
        )
        self.assertEqual(
            [call["include_providers"] for call in tmdb.calls],
            [True, True],
        )
        self.assertEqual(tmdb.calls[1]["tmdb_id"], 202)
        self.assertIn("tmdbProviderAvailabilityCheckedAt", shows[1])
        self.assertEqual(
            movie_db.persisted_batches,
            [["watchmode:new"], ["watchmode:existing"]],
        )

    def test_tmdb_can_skip_detailed_metadata_while_refreshing_providers(self) -> None:
        tmdb = _FakeTmdbClient()
        shows = [
            {"id": "watchmode:new", "title": "New title", "showType": "movie"},
            {"id": "watchmode:existing", "title": "Existing title", "showType": "series"},
        ]

        movie_db = _FakeMovieDatabase()
        errors = _enrich_country_shows_with_tmdb(
            tmdb, movie_db, "ro", shows, include_details=False
        )

        self.assertEqual(errors, [])
        self.assertEqual([call["include_metadata"] for call in tmdb.calls], [False, False])
        self.assertEqual([call["include_providers"] for call in tmdb.calls], [True, True])
        self.assertEqual(
            movie_db.persisted_batches,
            [["watchmode:new"], ["watchmode:existing"]],
        )

    def test_tmdb_stops_new_metadata_requests_after_ten_consecutive_errors(self) -> None:
        class _ErrorDatabase:
            def __init__(self):
                self.values = {"tmdb_consecutive_errors": "0"}

            def get_metadata(self, key):
                return self.values.get(key)

            def set_metadata(self, key, value):
                self.values[key] = value

        class _FailingTmdbClient:
            request_delay = 0

            def __init__(self):
                self.calls = []

            def enrich_show(self, show, *, country, include_metadata, include_providers):
                self.calls.append(include_metadata)
                return {"tmdbEnrichmentErrors": ["metadata request failed"]} if include_metadata else {}

        tmdb = _FailingTmdbClient()
        state = _ErrorDatabase()
        shows = [
            {"id": f"watchmode:{index}", "title": f"Title {index}", "showType": "movie"}
            for index in range(12)
        ]

        errors = _enrich_country_shows_with_tmdb(
            tmdb, _FakeMovieDatabase(), "ro", shows, database=state
        )

        self.assertEqual(tmdb.calls, [True] * 10 + [False] * 2)
        self.assertEqual(state.values["tmdb_consecutive_errors"], "0")
        self.assertTrue(any("stopped after 10 consecutive errors" in item for item in errors))

    def test_refresh_stops_at_next_page_checkpoint_when_cancel_requested(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = replace(load_config(), database=DatabaseConfig(path=db_path), movie_api=replace(load_config().movie_api, enabled=False), tmdb=replace(load_config().tmdb, enabled=False))
            with GameDatabase(db_path) as db:
                class _CancelAfterPageClient(_FakeClient):
                    def iter_game_pages(self, max_games=None):
                        db.set_metadata("refresh_cancel_requested", "1")
                        yield (1, 0, [GameRecord(fs_id="1", title="Fetched before stop")])

                client = _CancelAfterPageClient(
                    pages=[],
                    prices_by_batch=lambda _nsuids: [],
                )
                stats = run_refresh(cfg, client=client, db=db)
                self.assertEqual(stats.status, "cancelled")
                self.assertEqual(db.get_metadata("refresh_cancel_requested"), "0")
                self.assertEqual(db.count_games(), 0)
                errors = db.get_refresh_errors(unread_only=False, limit=10)
                self.assertTrue(any(item["stage"] == "refresh-cancelled" for item in errors))

    def test_refresh_creates_backup_before_recording_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = replace(load_config(), database=DatabaseConfig(path=db_path), movie_api=replace(load_config().movie_api, enabled=False), tmdb=replace(load_config().tmdb, enabled=False))
            with GameDatabase(db_path) as db:
                db.upsert_games([GameRecord(fs_id="1", title="Existing game")])

            client = _FakeClient(
                pages=[(1, 0, [GameRecord(fs_id="1", title="Updated game")])],
                prices_by_batch=lambda _ids: [],
            )
            run_refresh(cfg, client=client, skip_prices=True)

            backups = list((db_path.parent / "backups" / db_path.stem).glob("*.db"))
            self.assertEqual(len(backups), 1)
            with GameDatabase(backups[0]) as backup_db:
                self.assertEqual(backup_db.get_game("1")["title"], "Existing game")
                self.assertEqual(backup_db.get_refresh_history(limit=5), [])

    def test_full_refresh_marks_missing_and_explicitly_removed_games_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = replace(load_config(), database=DatabaseConfig(path=db_path), movie_api=replace(load_config().movie_api, enabled=False), tmdb=replace(load_config().tmdb, enabled=False))
            with GameDatabase(db_path) as db:
                db.upsert_games(
                    [
                        GameRecord(fs_id="1", title="Still available"),
                        GameRecord(fs_id="2", title="No longer in catalog"),
                        GameRecord(fs_id="3", title="Absent from catalog"),
                    ]
                )

            client = _FakeClient(
                pages=[
                    (
                        2,
                        0,
                        [
                            GameRecord(fs_id="1", title="Still available"),
                            GameRecord(
                                fs_id="2",
                                title="Explicitly removed",
                                eshop_removed=True,
                            ),
                        ],
                    )
                ],
                prices_by_batch=lambda _ids: [],
            )
            stats = run_refresh(cfg, client=client, skip_prices=True)
            self.assertEqual(stats.status, "success")

            with GameDatabase(db_path) as db:
                self.assertEqual(db.get_game("1")["is_available"], 1)
                self.assertEqual(db.get_game("2")["is_available"], 0)
                self.assertEqual(db.get_game("3")["is_available"], 0)
                self.assertIsNotNone(db.get_last_games_refresh_at())

    def test_partial_catalog_refresh_does_not_change_availability(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = replace(load_config(), database=DatabaseConfig(path=db_path), movie_api=replace(load_config().movie_api, enabled=False), tmdb=replace(load_config().tmdb, enabled=False))
            with GameDatabase(db_path) as db:
                db.upsert_games(
                    [
                        GameRecord(fs_id="1", title="Fetched"),
                        GameRecord(fs_id="2", title="Not fetched"),
                    ]
                )

            client = _FakeClient(
                pages=[(2, 0, [GameRecord(fs_id="1", title="Fetched")])],
                prices_by_batch=lambda _ids: [],
            )
            run_refresh(cfg, client=client, max_games=1, skip_prices=True)

            with GameDatabase(db_path) as db:
                self.assertEqual(db.get_game("1")["is_available"], 1)
                self.assertEqual(db.get_game("2")["is_available"], 1)

            run_refresh(cfg, client=client, skip_prices=True)
            with GameDatabase(db_path) as db:
                self.assertEqual(db.get_game("2")["is_available"], 1)

    def test_two_consecutive_refreshes_preserve_added_at_and_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = replace(load_config(), api=replace(load_config().api, price_batch_size=50, request_delay_seconds=0), database=DatabaseConfig(path=db_path), movie_api=replace(load_config().movie_api, enabled=False), tmdb=replace(load_config().tmdb, enabled=False))

            client1 = _FakeClient(
                pages=[
                    (
                        2,
                        0,
                        [
                            GameRecord(fs_id="1", title="Game A", nsuid="70010000000001"),
                            GameRecord(fs_id="2", title="Game B", nsuid=None),
                        ],
                    )
                ],
                prices_by_batch=lambda ids: [
                    PriceInfo(
                        nsuid="70010000000001",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("39.99"),
                        discount_price=Decimal("19.99"),
                        discount_amount=Decimal("20.00"),
                        discount_percent=50.01,
                        discount_end_at="2027-01-10T00:00:00Z",
                        has_active_discount=True,
                        current_price=Decimal("19.99"),
                    )
                ],
            )
            stats1 = run_refresh(cfg, trigger_type="manual", client=client1)
            self.assertEqual(stats1.status, "success")
            self.assertEqual((stats1.games_added, stats1.games_updated), (2, 0))
            self.assertEqual(stats1.prices_updated, 1)

            with GameDatabase(db_path) as db:
                added_at_run1 = db.get_game("1")["added_at"]
                db.set_user_action("1", UserAction.BOUGHT)

            # Second run updates Game A (no longer discounted) and adds Game C
            client2 = _FakeClient(
                pages=[
                    (
                        3,
                        0,
                        [
                            GameRecord(fs_id="1", title="Game A Remastered", nsuid="70010000000001"),
                            GameRecord(fs_id="2", title="Game B", nsuid=None),
                            GameRecord(fs_id="3", title="Game C", nsuid="70010000000003"),
                        ],
                    )
                ],
                prices_by_batch=lambda ids: [
                    PriceInfo(
                        nsuid="70010000000001",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("39.99"),
                        has_active_discount=False,
                        current_price=Decimal("39.99"),
                    ),
                    PriceInfo(
                        nsuid="70010000000003",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("9.99"),
                        has_active_discount=False,
                        current_price=Decimal("9.99"),
                    ),
                ],
            )
            stats2 = run_refresh(cfg, trigger_type="scheduled:Refresh 1", client=client2)
            self.assertEqual(stats2.status, "success")
            self.assertEqual((stats2.games_added, stats2.games_updated), (1, 2))
            self.assertEqual(stats2.prices_updated, 2)

            with GameDatabase(db_path) as db:
                g1 = db.get_game("1")
                self.assertEqual(g1["title"], "Game A Remastered")
                self.assertEqual(g1["added_at"], added_at_run1)
                self.assertIsNone(g1["user_action"])
                self.assertEqual(g1["bought"], 1)
                self.assertEqual(g1["has_active_discount"], 0)
                self.assertEqual(g1["current_price"], 39.99)
                self.assertIsNotNone(db.get_last_refresh_at())

    def test_partial_status_on_price_batch_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = replace(load_config(), api=replace(load_config().api, price_batch_size=1, request_delay_seconds=0), database=DatabaseConfig(path=db_path), movie_api=replace(load_config().movie_api, enabled=False), tmdb=replace(load_config().tmdb, enabled=False))

            def flaky_prices(ids):
                if ids == ["70010000000001"]:
                    return StoreApiError("Timeout")
                return [
                    PriceInfo(
                        nsuid="70010000000002",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("12.99"),
                        current_price=Decimal("12.99"),
                    )
                ]

            client = _FakeClient(
                pages=[
                    (
                        2,
                        0,
                        [
                            GameRecord(fs_id="1", title="Game 1", nsuid="70010000000001"),
                            GameRecord(fs_id="2", title="Game 2", nsuid="70010000000002"),
                        ],
                    )
                ],
                prices_by_batch=flaky_prices,
            )
            stats = run_refresh(cfg, client=client)
            self.assertEqual(stats.status, "partial")
            self.assertEqual(stats.prices_errors, 1)
            self.assertEqual(stats.prices_updated, 1)


if __name__ == "__main__":
    unittest.main()
