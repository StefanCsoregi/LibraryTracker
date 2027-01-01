"""Tests for Watchmode pagination, provider mapping and movie-library persistence."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from library_tracker.movie_library import (
    MovieApiError,
    MovieDatabase,
    WatchmodeClient,
)


class _Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, dict(params), timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        pass


def _show(show_id, show_type="movie", title="Example"):
    return {
        "id": show_id,
        "showType": show_type,
        "title": title,
        "releaseYear": 2024,
        "genres": ["Drama"],
        "imageSet": {"verticalPoster": "https://example.test/poster.jpg"},
        "streamingOptions": {},
    }


class TestWatchmodeClient(unittest.TestCase):
    def test_lists_titles_in_250_item_pages_without_per_title_requests(self):
        sources = [
            {"id": 1, "name": "Netflix", "regions": ["RO"]},
            {"id": 2, "name": "Amazon Prime Video", "regions": ["RO"]},
            {"id": 3, "name": "Max", "regions": ["RO"]},
            {"id": 4, "name": "Disney+", "regions": ["RO"]},
            {"id": 5, "name": "Rakuten TV", "regions": ["RO"]},
        ]
        session = _Session([
            _Response(sources),
            _Response({
                "titles": [
                    {
                        "id": 101, "title": "Example Movie", "type": "movie", "year": 2024,
                        "imdb_id": "tt0000101", "tmdb_id": 101,
                        "genre_names": ["Drama"], "poster": "https://example.test/poster.jpg",
                    },
                    {"id": 202, "title": "Example Series", "type": "tv_series", "year": 2022},
                ],
                "page": 1, "total_results": 2, "total_pages": 1,
            }),
        ])
        client = WatchmodeClient("test-key", base_url="https://api.watchmode.com/v1", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, page_size=250, user_agent="LibraryTracker/test", provider_aliases={"netflix": ["netflix"], "prime": ["prime", "amazonprime", "amazonprimevideo", "primevideo"], "hbo": ["hbo", "hbomax", "max"], "disney": ["disney", "disneyplus"], "rakutentv": ["rakutentv"]}, session=session)
        shows = client.fetch_country_shows(
            "ro", ["netflix", "prime", "hbo", "disney", "rakutentv"]
        )

        self.assertEqual(len(shows), 2)
        self.assertEqual(shows[0]["id"], "watchmode:101")
        self.assertEqual(shows[0]["showType"], "movie")
        self.assertEqual(shows[1]["showType"], "series")
        self.assertEqual(shows[0]["tmdbId"], 101)
        self.assertEqual(shows[0]["imdbId"], "tt0000101")
        self.assertEqual(shows[0]["genres"], ["Drama"])
        self.assertEqual(shows[0]["imageSet"]["verticalPoster"], "https://example.test/poster.jpg")
        self.assertEqual(shows[0]["streamingOptions"], {})

        self.assertEqual(session.headers["X-API-Key"], "test-key")
        self.assertEqual(session.calls[0][1], {"regions": "RO"})
        list_params = session.calls[1][1]
        self.assertEqual(list_params["regions"], "RO")
        self.assertEqual(list_params["limit"], 250)
        self.assertEqual(list_params["limit"], 250)
        self.assertEqual(list_params["source_ids"], "1,2,3,4,5")
        self.assertEqual(list_params["types"], "movie,tv_series,tv_miniseries,tv_movie,short_film")
        self.assertEqual(len(session.calls), 2)
        self.assertFalse(any("/details/" in url or "/title/" in url for url, _ in session.calls))

    def test_missing_provider_matches_fail_before_catalogue_is_reconciled(self):
        session = _Session([_Response([{"id": 1, "name": "Netflix", "regions": ["RO"]}])])
        client = WatchmodeClient("test-key", base_url="https://api.watchmode.com/v1", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, page_size=250, user_agent="LibraryTracker/test", provider_aliases={"netflix": ["netflix"], "prime": ["prime", "amazonprime", "amazonprimevideo", "primevideo"], "hbo": ["hbo", "hbomax", "max"], "disney": ["disney", "disneyplus"], "rakutentv": ["rakutentv"]}, session=session)
        with self.assertRaises(MovieApiError):
            client.fetch_country_shows("ro", ["unavailable-provider"])

    def test_incomplete_pagination_is_an_error(self):
        session = _Session([
            _Response([{"id": 1, "name": "Netflix", "regions": ["RO"]}]),
            _Response({"titles": [{"id": 101}], "page": 1}),
        ])
        client = WatchmodeClient("test-key", base_url="https://api.watchmode.com/v1", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, page_size=250, user_agent="LibraryTracker/test", provider_aliases={"netflix": ["netflix"], "prime": ["prime", "amazonprime", "amazonprimevideo", "primevideo"], "hbo": ["hbo", "hbomax", "max"], "disney": ["disney", "disneyplus"], "rakutentv": ["rakutentv"]}, session=session)
        with self.assertRaises(MovieApiError):
            client.fetch_country_shows("ro", ["netflix"])

    def test_empty_catalogue_is_a_valid_complete_snapshot(self):
        session = _Session([
            _Response([{"id": 1, "name": "Netflix", "regions": ["RO"]}]),
            _Response({"titles": [], "page": 1, "total_results": 0, "total_pages": 0}),
        ])
        client = WatchmodeClient("test-key", base_url="https://api.watchmode.com/v1", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, page_size=250, user_agent="LibraryTracker/test", provider_aliases={"netflix": ["netflix"], "prime": ["prime", "amazonprime", "amazonprimevideo", "primevideo"], "hbo": ["hbo", "hbomax", "max"], "disney": ["disney", "disneyplus"], "rakutentv": ["rakutentv"]}, session=session)
        self.assertEqual(client.fetch_country_shows("ro", ["netflix"]), [])


class TestMovieDatabase(unittest.TestCase):
    def test_availability_is_reconciled_per_country_after_complete_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("watchmode:1"), _show("watchmode:2", "series")])
                db.refresh_country("gb", ["prime"], [_show("watchmode:2", "series")])
                db.refresh_country("ro", ["netflix"], [_show("watchmode:1")])
                ro_rows, _ = db.search_shows(country="ro", availability="all")
                gb_rows, _ = db.search_shows(country="gb", availability="all")
                ro = {row["show_id"]: row["is_available"] for row in ro_rows}
                gb = {row["show_id"]: row["is_available"] for row in gb_rows}
                self.assertEqual(ro, {"watchmode:1": 1, "watchmode:2": 0})
                self.assertEqual(gb, {"watchmode:2": 1})
            finally:
                db.close()

    def test_tmdb_enrichment_updates_only_tmdb_fields_and_provider_availability(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("watchmode:tmdb", title="Watchmode title")])
                enriched = _show("watchmode:tmdb", title="TMDB title")
                enriched.update({
                    "tmdbId": 123,
                    "imdbId": "tt0000123",
                    "originalTitle": "Original title",
                    "overview": "TMDB overview",
                    "releaseDate": "2020-01-02",
                    "runtime": 120,
                    "tmdbMetadataCheckedAt": "2026-12-31T10:00:00Z",
                    "tmdbProviderAvailabilityCheckedAt": "2026-12-31T10:01:00Z",
                    "providerAvailabilityFetched": True,
                    "streamingOptions": {"ro": [{"service": {"name": "Netflix"}}]},
                    "imageSet": {"verticalPoster": "https://image.test/poster.jpg"},
                    "genres": [{"id": 18, "name": "Drama"}],
                })
                self.assertEqual(db.update_tmdb_enrichment([enriched]), 1)
                rows, _ = db.search_shows(country="ro")
                row = rows[0]
                self.assertEqual(row["title"], "TMDB title")
                self.assertEqual(row["original_title"], "Original title")
                self.assertEqual(row["tmdb_id"], 123)
                self.assertEqual(row["runtime"], 120)
                self.assertIn("Netflix", row["streaming_options_json"])
                self.assertIn("poster.jpg", row["image_set_json"])
            finally:
                db.close()

    def test_first_complete_watchmode_snapshot_clears_old_library_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("legacy:1", title="Old provider title")])
                db.set_action("legacy:1", "Like", user_id="alice", active=True)

                db.refresh_country(
                    "ro", ["netflix"], [_show("watchmode:101", title="New provider title")],
                    clear_legacy_library_once=True,
                )
                rows, total = db.search_shows(country="ro")
                self.assertEqual(total, 1)
                self.assertEqual(rows[0]["show_id"], "watchmode:101")
                self.assertEqual(rows[0]["title"], "New provider title")

                db.set_action("watchmode:101", "Like", user_id="alice", active=True)
                db.refresh_country(
                    "ro", ["netflix"], [_show("watchmode:101", title="Updated title")],
                    clear_legacy_library_once=True,
                )
                rows, _ = db.search_shows(country="ro", user_id="alice")
                self.assertEqual(rows[0]["title"], "Updated title")
                self.assertIn("Like", {a["action"] for a in __import__("json").loads(rows[0]["actions_json"])})
            finally:
                db.close()

    def test_new_action_types_can_be_registered_with_either_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("watchmode:1")])
                db.register_action_type("Archived", "global")
                db.register_action_type("Private note", "user")
                self.assertTrue(db.set_action("watchmode:1", "Archived", user_id="alice", active=True))
                self.assertTrue(db.set_action("watchmode:1", "Private note", user_id="alice", active=True))
                alice, _ = db.search_shows(country="ro", user_id="alice")
                bob, _ = db.search_shows(country="ro", user_id="bob")
                alice_actions = {item["action"] for item in __import__("json").loads(alice[0]["actions_json"])}
                bob_actions = {item["action"] for item in __import__("json").loads(bob[0]["actions_json"])}
                self.assertEqual(alice_actions, {"Archived", "Private note"})
                self.assertEqual(bob_actions, {"Archived"})
            finally:
                db.close()

    def test_added_at_is_set_once_and_preserved_on_metadata_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("watchmode:1")])
                first_rows, _ = db.search_shows(country="ro")
                first_added_at = first_rows[0]["added_at"]
                self.assertTrue(first_added_at)
                db.refresh_country("ro", ["netflix"], [_show("watchmode:1", title="Updated title")])
                refreshed_rows, _ = db.search_shows(country="ro")
                self.assertEqual(refreshed_rows[0]["added_at"], first_added_at)
                self.assertEqual(refreshed_rows[0]["title"], "Updated title")
            finally:
                db.close()

    def test_tmdb_fields_are_persisted_and_returned(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                show = _show("watchmode:tmdb-101")
                show.update({
                    "tmdbId": 101,
                    "imdbId": "tt0000101",
                    "releaseDate": "2024-05-01",
                    "status": "Released",
                    "originalLanguage": "en",
                    "spokenLanguages": [{"iso_639_1": "en", "name": "English"}],
                    "voteAverage": 7.8,
                    "voteCount": 1200,
                    "episodeRuntime": [],
                    "posters": [{"file_path": "/poster.jpg", "url": "https://image.test/poster.jpg"}],
                    "videos": [{"site": "YouTube", "key": "abc", "type": "Trailer"}],
                    "ageRatings": [{"country": "RO", "releases": [{"certification": "AP-12"}]}],
                    "seasons": [],
                    "tmdbMetadataCheckedAt": "2026-12-31T00:00:00Z",
                    "tmdbProviderLink": "https://www.themoviedb.org/movie/101/watch",
                    "tmdbProviderCategories": {"flatrate": [{"provider_id": 8, "provider_name": "Netflix"}]},
                    "tmdbProviderAvailabilityCheckedAt": "2026-12-31T00:00:00Z",
                    "providerAvailabilityFetched": True,
                    "streamingOptions": {"ro": [{
                        "service": {"id": "8", "name": "Netflix", "logo": "https://image.test/netflix.png"},
                        "type": "sub", "category": "flatrate", "link": "https://www.themoviedb.org/movie/101/watch",
                    }]},
                })
                db.refresh_country("ro", ["netflix"], [show])
                rows, total = db.search_shows(country="ro")
                self.assertEqual(total, 1)
                row = rows[0]
                self.assertEqual(row["tmdb_id"], 101)
                self.assertEqual(row["imdb_id"], "tt0000101")
                self.assertEqual(row["release_date"], "2024-05-01")
                self.assertEqual(row["status"], "Released")
                self.assertEqual(row["vote_average"], 7.8)
                self.assertEqual(row["vote_count"], 1200)
                self.assertEqual(__import__("json").loads(row["posters_json"])[0]["url"],
                                 "https://image.test/poster.jpg")
                self.assertEqual(__import__("json").loads(row["seasons_json"]), [])
                self.assertEqual(row["tmdb_provider_link"], "https://www.themoviedb.org/movie/101/watch")
                self.assertTrue(row["tmdb_provider_availability_checked_at"])
                self.assertEqual(__import__("json").loads(row["streaming_options_json"])["ro"][0]["service"]["name"],
                                 "Netflix")
                state = db.get_tmdb_identifiers(["watchmode:tmdb-101"])
                self.assertEqual(state["watchmode:tmdb-101"]["tmdb_id"], 101)
                self.assertEqual(state["watchmode:tmdb-101"]["imdb_id"], "tt0000101")
            finally:
                db.close()

    def test_cached_tmdb_title_and_artwork_survive_watchmode_list_only_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                enriched = _show("watchmode:cached", title="TMDB localized title")
                enriched.update({
                    "originalTitle": "Original title",
                    "overview": "TMDB plot",
                    "imageSet": {
                        "verticalPoster": "https://image.test/tmdb-poster.jpg",
                        "horizontalPoster": "https://image.test/tmdb-backdrop.jpg",
                    },
                    "genres": [{"id": 18, "name": "Drama"}],
                    "tmdbId": 123,
                    "tmdbMetadataCheckedAt": "2026-12-30T00:00:00Z",
                })
                db.refresh_country("ro", ["netflix"], [enriched])

                list_only = _show("watchmode:cached", title="Watchmode list title")
                list_only["imageSet"] = {"verticalPoster": None, "horizontalPoster": None}
                list_only["genres"] = []
                db.refresh_country("ro", ["netflix"], [list_only])

                rows, _ = db.search_shows(country="ro")
                row = rows[0]
                self.assertEqual(row["title"], "TMDB localized title")
                self.assertEqual(row["overview"], "TMDB plot")
                self.assertEqual(__import__("json").loads(row["image_set_json"])["verticalPoster"],
                                 "https://image.test/tmdb-poster.jpg")
                self.assertEqual(__import__("json").loads(row["genres_json"])[0]["name"], "Drama")
            finally:
                db.close()

    def test_get_filter_options_persists_fallback_and_uses_cache_on_next_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                show = _show("watchmode:cache-fallback", title="Cache fallback")
                show.update({
                    "genres": [{"id": 18, "name": "Drama"}],
                    "streamingOptions": {"ro": [{
                        "service": {"id": "8", "name": "Netflix", "logo": "https://image.test/netflix.png"},
                        "type": "sub",
                    }]},
                    "ageRatings": [{"country": "RO", "releases": [{"certification": "AP-12"}]}],
                })
                db.refresh_country("ro", ["netflix"], [show])

                first = db.get_filter_options("ro", ["netflix"])
                cached_row = db.conn.execute(
                    "SELECT options_json FROM movie_filter_options WHERE country='ro'"
                ).fetchone()
                self.assertIsNotNone(cached_row)
                self.assertEqual(__import__("json").loads(cached_row["options_json"]), first)

                def unexpected_rebuild(*args, **kwargs):
                    raise AssertionError("Filter options should have been served from the persisted cache.")

                db._collect_filter_options = unexpected_rebuild
                second = db.get_filter_options("ro", ["netflix"])
                self.assertEqual(second, first)
            finally:
                db.close()

    def test_movie_filters_support_type_availability_genre_provider_and_age_rating(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                movie = _show("watchmode:movie", title="Drama movie")
                movie.update({
                    "genres": [{"id": 18, "name": "Drama"}],
                    "ageRatings": [{"country": "RO", "releases": [{"certification": "AP-12"}]}],
                    "streamingOptions": {"ro": [{
                        "service": {
                            "id": "8", "name": "Netflix",
                            "logo": "https://image.test/netflix.png",
                        },
                        "type": "sub",
                    }]},
                })
                series = _show("watchmode:series", show_type="series", title="Comedy series")
                series.update({
                    "genres": ["Comedy"],
                    "ageRatings": [{"country": "RO", "rating": "16+"}],
                    "streamingOptions": {"ro": [{
                        "service": {"id": "9", "name": "Prime Video", "logo": "https://image.test/prime.png"},
                        "type": "sub",
                    }]},
                })
                db.refresh_country("ro", ["netflix", "prime"], [movie, series])

                db.refresh_filter_options("ro", ["netflix"], {"netflix": ["netflix"]})
                options = db.get_filter_options("ro")
                self.assertEqual({item["name"] for item in options["genres"]}, {"Drama", "Comedy"})
                self.assertEqual({item["value"] for item in options["providers"]}, {"8"})
                self.assertEqual({item["name"] for item in options["age_ratings"]}, {"12", "16"})
                netflix = next(item for item in options["providers"] if item["value"] == "8")
                self.assertEqual(netflix["logo"], "https://image.test/netflix.png")

                rows, total = db.search_shows(
                    country="ro",
                    show_types=["movie"],
                    availabilities=["available"],
                    genres=["Drama"],
                    providers=["8"],
                    age_ratings=["12"],
                )
                self.assertEqual(total, 1)
                self.assertEqual(rows[0]["show_id"], "watchmode:movie")

                empty, empty_total = db.search_shows(
                    country="ro", show_types=[], availabilities=["available"]
                )
                self.assertEqual((empty, empty_total), ([], 0))
            finally:
                db.close()

    def test_normalized_filter_indexes_track_catalogue_and_tmdb_updates(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                show = _show("watchmode:indexed", title="Indexed movie")
                show.update({
                    "genres": [{"id": 18, "name": "Drama"}],
                    "streamingOptions": {"ro": [{
                        "service": {"id": "8", "name": "Netflix"},
                        "type": "sub",
                    }]},
                    "ageRatings": [{"country": "RO", "releases": [{"certification": "AP-12"}]}],
                })
                db.refresh_country("ro", ["netflix"], [show])

                self.assertEqual(
                    db.conn.execute("SELECT genre_key FROM show_genres WHERE show_id=?",
                                    ("watchmode:indexed",)).fetchone()["genre_key"],
                    "drama",
                )
                self.assertEqual(
                    db.conn.execute("SELECT provider_value FROM show_providers WHERE show_id=? AND country='ro'",
                                    ("watchmode:indexed",)).fetchone()["provider_value"],
                    "8",
                )
                self.assertEqual(
                    db.conn.execute("SELECT rating FROM show_age_ratings WHERE show_id=? AND country='ro'",
                                    ("watchmode:indexed",)).fetchone()["rating"],
                    "12",
                )

                rows, total = db.search_shows(
                    country="ro", genres=["DRAMA"], providers=["8"], age_ratings=["12"]
                )
                self.assertEqual(total, 1)
                self.assertEqual(rows[0]["show_id"], "watchmode:indexed")

                enriched = _show("watchmode:indexed", title="Indexed movie")
                enriched.update({
                    "tmdbMetadataCheckedAt": "2027-01-01T00:00:00Z",
                    "providerAvailabilityFetched": True,
                    "streamingOptions": {"ro": [{
                        "service": {"id": "9", "name": "Prime Video"},
                        "type": "sub",
                    }]},
                    "genres": ["Comedy"],
                    "ageRatings": [{"country": "RO", "rating": "UNRATED"}],
                })
                self.assertEqual(db.update_tmdb_enrichment([enriched]), 1)

                self.assertEqual(db.search_shows(country="ro", genres=["Drama"])[1], 0)
                self.assertEqual(db.search_shows(country="ro", genres=["Comedy"])[1], 1)
                self.assertEqual(db.search_shows(country="ro", providers=["8"])[1], 0)
                self.assertEqual(db.search_shows(country="ro", providers=["9"])[1], 1)
                self.assertEqual(db.search_shows(country="ro", age_ratings=["Unrated"])[1], 1)
                self.assertEqual(db.search_shows(country="ro", age_ratings=["12"])[1], 0)

                indexes = {
                    row["name"] for row in db.conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='index'"
                    ).fetchall()
                }
                self.assertIn("idx_show_genres_lookup", indexes)
                self.assertIn("idx_show_providers_lookup", indexes)
                self.assertIn("idx_show_age_ratings_lookup", indexes)
            finally:
                db.close()

    def test_unrated_filter_includes_missing_and_explicit_unrated_certifications(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                missing = _show("watchmode:missing-rating", title="Missing rating")
                explicit = _show("watchmode:explicit-unrated", title="Explicit unrated")
                explicit["ageRatings"] = [{"country": "RO", "rating": "UNRATED"}]
                rated = _show("watchmode:rated", title="Rated title")
                rated["ageRatings"] = [{"country": "RO", "rating": "12"}]
                db.refresh_country("ro", ["netflix"], [missing, explicit, rated])

                unrated_rows, unrated_total = db.search_shows(
                    country="ro", age_ratings=["Unrated"]
                )
                self.assertEqual(unrated_total, 2)
                self.assertEqual(
                    {row["show_id"] for row in unrated_rows},
                    {"watchmode:missing-rating", "watchmode:explicit-unrated"},
                )

                all_rows, all_total = db.search_shows(
                    country="ro", age_ratings=["12", "Unrated"]
                )
                self.assertEqual(all_total, 3)
                self.assertEqual(len(all_rows), 3)
            finally:
                db.close()

    def test_age_rating_variants_normalize_to_the_same_numeric_value(self):
        variants = ["+12", "12", "12+", "AP-12", "AP - 12", "A.P. - 12", "A.P.-12", "PG-12", "N-12", "NC-12"]
        self.assertEqual({MovieDatabase._normalize_age_rating(value) for value in variants}, {"12"})
        self.assertEqual(
            {MovieDatabase._normalize_age_rating(value) for value in ["UNRATED", "Unrated"]},
            {"Unrated"},
        )
        self.assertEqual(
            {MovieDatabase._normalize_age_rating(value) for value in ["AG", "A.G."]},
            {"AG"},
        )
        self.assertEqual(
            {MovieDatabase._normalize_age_rating(value) for value in ["AP", "A.P."]},
            {"AP"},
        )

    def test_movie_action_list_has_only_requested_actions_in_display_order(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                self.assertEqual(
                    [item["action"] for item in db.list_action_types()],
                    ["Like", "Private like", "Dislike", "Neutral", "Save for later", "Seen"],
                )
            finally:
                db.close()

    def test_global_seen_and_personal_like_are_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("watchmode:1")])
                self.assertTrue(db.set_action("watchmode:1", "Seen", user_id="alice", active=True))
                self.assertTrue(db.set_action("watchmode:1", "Like", user_id="alice", active=True))
                self.assertTrue(db.set_action("watchmode:1", "Private like", user_id="alice", active=True))
                alice, _ = db.search_shows(country="ro", user_id="alice")
                bob, _ = db.search_shows(country="ro", user_id="bob")
                alice_actions = {item["action"] for item in __import__("json").loads(alice[0]["actions_json"])}
                bob_actions = {item["action"] for item in __import__("json").loads(bob[0]["actions_json"])}
                self.assertEqual(alice_actions, {"Seen", "Like", "Private like"})
                self.assertEqual(bob_actions, {"Seen"})
                alice_private_liked, alice_private_total = db.search_shows(country="ro", user_id="alice", action="Private like")
                self.assertEqual((len(alice_private_liked), alice_private_total), (1, 1))
                alice_liked, alice_total = db.search_shows(country="ro", user_id="alice", action="Like")
                bob_liked, bob_total = db.search_shows(country="ro", user_id="bob", action="Like")
                self.assertEqual((len(alice_liked), alice_total), (1, 1))
                self.assertEqual((len(bob_liked), bob_total), (0, 0))
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
