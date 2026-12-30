"""Tests for Movie of the Night pagination, availability and action scopes."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from library_tracker.movie_library import (
    MovieApiError,
    MovieDatabase,
    MovieOfTheNightClient,
)


class _Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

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
        "genres": [{"id": "drama", "name": "Drama"}],
        "imageSet": {},
        "streamingOptions": {},
    }


class TestMovieOfTheNightClient(unittest.TestCase):
    def test_paginates_movies_and_series_without_show_type_filter(self):
        session = _Session([
            _Response({"shows": [_show("tmdb:1", "movie")], "hasMore": True, "nextCursor": "cursor:1"}),
            _Response({"shows": [_show("tmdb:2", "series")], "hasMore": False}),
        ])
        client = MovieOfTheNightClient("test-key", session=session, request_delay=0)
        shows = client.fetch_country_shows("ro", ["netflix", "prime"])
        self.assertEqual([x["showType"] for x in shows], ["movie", "series"])
        self.assertNotIn("show_type", session.calls[0][1])
        self.assertEqual(session.calls[0][1]["country"], "ro")
        self.assertEqual(session.calls[0][1]["catalogs"], "netflix,prime")
        self.assertEqual(session.calls[1][1]["cursor"], "cursor:1")

    def test_incomplete_pagination_is_an_error(self):
        session = _Session([_Response({"shows": [_show("tmdb:1")]})])
        client = MovieOfTheNightClient("test-key", session=session, request_delay=0)
        with self.assertRaises(MovieApiError):
            client.fetch_country_shows("ro", ["netflix"])


class TestMovieDatabase(unittest.TestCase):
    def test_availability_is_reconciled_per_country_after_complete_snapshot(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("tmdb:1"), _show("tmdb:2", "series")])
                db.refresh_country("gb", ["prime"], [_show("tmdb:2", "series")])
                db.refresh_country("ro", ["netflix"], [_show("tmdb:1")])
                ro_rows, _ = db.search_shows(country="ro", availability="all")
                gb_rows, _ = db.search_shows(country="gb", availability="all")
                ro = {row["show_id"]: row["is_available"] for row in ro_rows}
                gb = {row["show_id"]: row["is_available"] for row in gb_rows}
                self.assertEqual(ro, {"tmdb:1": 1, "tmdb:2": 0})
                self.assertEqual(gb, {"tmdb:2": 1})
            finally:
                db.close()

    def test_new_action_types_can_be_registered_with_either_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("tmdb:1")])
                db.register_action_type("Archived", "global")
                db.register_action_type("Private note", "user")
                self.assertTrue(db.set_action("tmdb:1", "Archived", user_id="alice", active=True))
                self.assertTrue(db.set_action("tmdb:1", "Private note", user_id="alice", active=True))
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
                db.refresh_country("ro", ["netflix"], [_show("tmdb:1")])
                first_rows, _ = db.search_shows(country="ro")
                first_added_at = first_rows[0]["added_at"]
                self.assertTrue(first_added_at)
                db.refresh_country("ro", ["netflix"], [_show("tmdb:1", title="Updated title")])
                refreshed_rows, _ = db.search_shows(country="ro")
                self.assertEqual(refreshed_rows[0]["added_at"], first_added_at)
                self.assertEqual(refreshed_rows[0]["title"], "Updated title")
            finally:
                db.close()

    def test_global_seen_and_personal_like_are_separate(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = MovieDatabase(Path(tmp) / "library.db")
            try:
                db.refresh_country("ro", ["netflix"], [_show("tmdb:1")])
                self.assertTrue(db.set_action("tmdb:1", "Seen", user_id="alice", active=True))
                self.assertTrue(db.set_action("tmdb:1", "Like", user_id="alice", active=True))
                alice, _ = db.search_shows(country="ro", user_id="alice")
                bob, _ = db.search_shows(country="ro", user_id="bob")
                alice_actions = {item["action"] for item in __import__("json").loads(alice[0]["actions_json"])}
                bob_actions = {item["action"] for item in __import__("json").loads(bob[0]["actions_json"])}
                self.assertEqual(alice_actions, {"Seen", "Like"})
                self.assertEqual(bob_actions, {"Seen"})
                alice_liked, alice_total = db.search_shows(country="ro", user_id="alice", action="Like")
                bob_liked, bob_total = db.search_shows(country="ro", user_id="bob", action="Like")
                self.assertEqual((len(alice_liked), alice_total), (1, 1))
                self.assertEqual((len(bob_liked), bob_total), (0, 0))
            finally:
                db.close()


if __name__ == "__main__":
    unittest.main()
