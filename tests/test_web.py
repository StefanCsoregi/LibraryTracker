"""Tests for Flask web application, auth+captcha, filtering, sorting, actions, and errors."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from library_tracker.client import parse_game_doc
from library_tracker.config import (
    DatabaseConfig,
    WebAuthConfig,
    WebUserConfig,
    load_config,
)
from library_tracker.database import GameDatabase
from library_tracker.models import GameRecord, PriceInfo, UserAction
from library_tracker.movie_library import MovieDatabase
from library_tracker.web import create_app

REPO_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


class TestWebApp(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self._tmp.name) / "web_test.db"
        base_config = load_config(REPO_CONFIG)
        self.config = replace(
            base_config,
            database=DatabaseConfig(path=self.db_path),
            web=replace(
                base_config.web,
                secret_key="test-secret-key",
                auth=WebAuthConfig(
                    users_secret_ocid=None,
                    users=(
                        WebUserConfig(
                            username="owner",
                            password="owner-test-password",
                            is_admin=True,
                        ),
                        WebUserConfig(
                            username="reader",
                            password="reader-test-password",
                            areas=("library",),
                        ),
                        WebUserConfig(
                            username="auditor",
                            password="auditor-test-password",
                            areas=("errors",),
                        ),
                    )
                ),
            ),
        )
        self._seed_db()
        self.app = create_app(config=self.config)
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _seed_db(self) -> None:
        with GameDatabase(self.db_path) as db:
            db.upsert_games(
                [
                    GameRecord(
                        fs_id="1",
                        title="Terranigma Switch 2",
                        nsuid="70010000000001",
                        game_type="GAME",
                        url="/en-gb/Games/Terranigma-1.html",
                        systems=["Nintendo Switch 2"],
                        game_categories=["action", "rpg"],
                        publisher="Square Enix",
                        release_date="2027-01-14T00:00:00Z",
                        pretty_release_date="14/01/2027",
                        product_catalog_description="Classic JRPG reborn.",
                        age_rating_value="12",
                        coop_play=True,
                        players_from_system=1,
                        players_to_system=2,
                        players_from_local=2,
                        players_to_local=4,
                        players_from_online=2,
                        players_to_online=8,
                        demo_available=True,
                    ),
                    GameRecord(
                        fs_id="2",
                        title="Hollow Indie",
                        nsuid="70010000000002",
                        game_type="DLC",
                        url="/en-gb/Games/Hollow-Indie-2.html",
                        systems=["Nintendo Switch"],
                        game_categories=["action", "platformer"],
                        publisher="Team Indie",
                        release_date="2020-05-01T00:00:00Z",
                        pretty_release_date="01/05/2020",
                        product_catalog_description="Explore underground caverns.",
                        age_rating_value="7",
                        coop_play=False,
                        players_from_system=1,
                        players_to_system=1,
                        demo_available=False,
                    ),
                    GameRecord(
                        fs_id="3",
                        title="Old 3DS Classic",
                        nsuid="50010000000003",
                        url="/en-gb/Games/3DS-Classic-3.html",
                        systems=["Nintendo 3DS"],
                        game_categories=["puzzle"],
                        publisher="Nintendo",
                        release_date="2015-03-10T00:00:00Z",
                        pretty_release_date="10/03/2015",
                        product_catalog_description="Pocket puzzle game.",
                        age_rating_value="3",
                        demo_available=False,
                    ),
                    GameRecord(
                        fs_id="4",
                        title="Bought Adventure",
                        nsuid="70010000000004",
                        url="/en-gb/Games/Bought-4.html",
                        systems=["Nintendo Switch"],
                        game_categories=["adventure"],
                        publisher="Nintendo",
                        release_date="2024-06-15T00:00:00Z",
                        pretty_release_date="15/06/2024",
                        product_catalog_description="Already in my collection.",
                        age_rating_value="12",
                    ),
                    GameRecord(
                        fs_id="5",
                        title="Disliked Racer",
                        nsuid="70010000000005",
                        url="/en-gb/Games/Disliked-5.html",
                        systems=["Nintendo Switch"],
                        game_categories=["racing"],
                        publisher="Speed Co",
                        release_date="2022-09-01T00:00:00Z",
                        pretty_release_date="01/09/2022",
                        product_catalog_description="Not my favorite racer.",
                        age_rating_value="3",
                    ),
                ]
            )
            db.update_prices(
                [
                    PriceInfo(
                        nsuid="70010000000001",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("59.99"),
                        discount_price=Decimal("29.99"),
                        discount_amount=Decimal("30.00"),
                        discount_percent=50.01,
                        discount_end_at="2027-02-01T22:59:59Z",
                        has_active_discount=True,
                        current_price=Decimal("29.99"),
                    ),
                    PriceInfo(
                        nsuid="70010000000002",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("19.99"),
                        discount_price=Decimal("4.99"),
                        discount_amount=Decimal("15.00"),
                        discount_percent=75.04,
                        discount_end_at="2027-01-15T22:59:59Z",
                        has_active_discount=True,
                        current_price=Decimal("4.99"),
                    ),
                    PriceInfo(
                        nsuid="70010000000004",
                        country="DE",
                        sales_status="onsale",
                        currency="EUR",
                        regular_price=Decimal("49.99"),
                        has_active_discount=False,
                        current_price=Decimal("49.99"),
                    ),
                ],
                now=datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc),
            )
            db.reconcile_catalog_availability(["1", "2", "4", "5"])
            db.set_user_action("1", UserAction.LIKED, user_id="owner")
            db.set_user_action("4", UserAction.BOUGHT)
            db.set_user_action("5", UserAction.DISLIKED, user_id="owner")

            run = db.start_refresh_run(trigger_type="scheduled:Refresh 1")
            run.status = "partial"
            run.prices_errors = 2
            db.record_refresh_error(
                run_id=run.run_id,
                stage="pricing",
                message="Price batch 1 failed: HTTP 503",
                details="NSUIDs: 70010000000001",
            )
            db.record_refresh_error(
                run_id=run.run_id,
                stage="pricing",
                message="Price batch 2 failed: Timeout",
                details="NSUIDs: 70010000000002",
            )
            db.finish_refresh_run(run)

    def _get_csrf_and_captcha(self) -> tuple[str, str]:
        self.client.get("/login")
        captcha_resp = self.client.get("/captcha.svg")
        self.assertEqual(captcha_resp.status_code, 200)
        self.assertEqual(captcha_resp.mimetype, "image/svg+xml")

        with self.client.session_transaction() as sess:
            csrf = sess["csrf_token"]
            captcha_id = sess["captcha_id"]

        with GameDatabase(self.db_path) as db:
            row = db._conn.execute(
                "SELECT code FROM captchas WHERE id = ?", (captcha_id,)
            ).fetchone()
            assert row is not None
            code = row["code"]
        return csrf, code

    def _login(self, username: str = "owner", password: str = "owner-test-password") -> str:
        csrf, code = self._get_csrf_and_captcha()
        resp = self.client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "username": username,
                "password": password,
                "captcha": code,
            },
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        with self.client.session_transaction() as sess:
            return sess["csrf_token"]

    def test_repo_config_has_page_size_and_no_login_credentials(self) -> None:
        with patch.dict(os.environ, {"LIBRARY_TRACKER_WEB_USERS_SECRET_OCID": ""}):
            cfg = load_config(REPO_CONFIG)
        self.assertEqual(cfg.web.page_size, 25)
        self.assertEqual(cfg.web.auth.users, ())

    def test_web_app_requires_users_or_vault_secret(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "LIBRARY_TRACKER_WEB_USERS_SECRET_OCID"):
            base_config = load_config(REPO_CONFIG)
            no_auth_config = replace(
                base_config,
                web=replace(base_config.web, auth=WebAuthConfig(users_secret_ocid=None)),
            )
            create_app(config=no_auth_config)

    def test_unauthenticated_redirects_and_api_returns_401(self) -> None:
        self.assertEqual(self.client.get("/").status_code, 302)
        self.assertEqual(self.client.get("/errors").status_code, 302)
        self.assertEqual(self.client.get("/api/games").status_code, 401)
        self.assertEqual(self.client.get("/health").status_code, 200)

    def test_not_found_page_shows_sign_in_for_guests(self) -> None:
        response = self.client.get("/missing-page")
        self.assertEqual(response.status_code, 404)
        self.assertIn(b"Page Not Found", response.data)
        self.assertIn(b"Sign In", response.data)
        self.assertNotIn(b"Sign Out", response.data)

    def test_login_rejects_bad_captcha_and_reused_captcha(self) -> None:
        csrf, code = self._get_csrf_and_captcha()
        # Wrong captcha fails
        r1 = self.client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "username": "owner",
                "password": "owner-test-password",
                "captcha": "WRONG",
            },
        )
        self.assertEqual(r1.status_code, 200)
        self.assertIn(b"Invalid or expired captcha", r1.data)

        # Previous captcha was consumed and cannot be reused
        r2 = self.client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "username": "owner",
                "password": "owner-test-password",
                "captcha": code,
            },
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIn(b"Invalid or expired captcha", r2.data)

    def test_login_rejects_wrong_password(self) -> None:
        csrf, code = self._get_csrf_and_captcha()
        resp = self.client.post(
            "/login",
            data={
                "csrf_token": csrf,
                "username": "owner",
                "password": "wrong-password",
                "captcha": code,
            },
        )
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"Invalid username or password", resp.data)

    def test_multiple_users_receive_only_their_granted_area(self) -> None:
        self._login("reader", "reader-test-password")
        self.assertEqual(self.client.get("/").status_code, 200)
        denied_page = self.client.get("/errors")
        self.assertEqual(denied_page.status_code, 404)
        self.assertIn(b"Sign Out", denied_page.data)
        self.assertNotIn(b"Sign In", denied_page.data)
        self.assertEqual(self.client.get("/api/errors").status_code, 403)
        missing_page = self.client.get("/missing-page")
        self.assertEqual(missing_page.status_code, 404)
        self.assertIn(b"Sign Out", missing_page.data)

        self.client.post("/logout", data={"csrf_token": self._csrf_from_session()})
        self._login("auditor", "auditor-test-password")
        self.assertEqual(self.client.get("/errors").status_code, 200)
        self.assertEqual(self.client.get("/").status_code, 404)

    def test_refresh_icon_is_admin_only(self) -> None:
        csrf = self._login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'id="refresh-data-btn"', response.data)

        self.client.post("/logout", data={"csrf_token": csrf})
        self._login("reader", "reader-test-password")
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(b'id="refresh-data-btn"', response.data)

    def test_movies_page_uses_games_style_filters_and_requested_defaults(self) -> None:
        self._login()
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        page = response.data.decode()
        self.assertIn('id="filters-panel"', page)
        self.assertIn('id="open-filters-btn"', page)
        self.assertNotIn('id="show-country"', page)
        self.assertRegex(page, r'name="types" value="movie" checked')
        self.assertRegex(page, r'name="types" value="series"(?! checked)')
        self.assertRegex(page, r'name="availability" value="available" checked')
        self.assertRegex(page, r'name="availability" value="unavailable"(?! checked)')
        self.assertRegex(page, r'name="actions" value="No action" checked')
        for action in ["Like", "Private like", "Dislike", "Neutral", "Save for later", "Seen"]:
            self.assertIn('value="' + action + '"', page)
        self.assertNotIn('value="Bought"', page)
        self.assertIn('data-filter-select="genres"', page)
        self.assertIn('data-filter-clear="genres"', page)
        self.assertIn('data-filter-select="age_ratings"', page)
        self.assertIn('data-filter-clear="age_ratings"', page)

    def test_movies_api_supports_multi_select_filters_and_returns_filter_options(self) -> None:
        self._login()
        with MovieDatabase(self.db_path) as movie_db:
            movie = {
                "id": "watchmode:movie-1",
                "showType": "movie",
                "title": "Drama Feature",
                "releaseYear": 2024,
                "genres": [{"id": 18, "name": "Drama"}],
                "ageRatings": [{"country": "RO", "releases": [{"certification": "AP-12"}]}],
                "streamingOptions": {"ro": [{
                    "service": {
                        "id": "8", "name": "Netflix",
                        "logo": "https://image.test/netflix.png",
                    },
                    "type": "sub",
                }]},
                "imageSet": {"verticalPoster": "https://image.test/poster.jpg"},
            }
            movie_db.refresh_country("ro", ["netflix"], [movie])

        response = self.client.get(
            "/api/shows?types=movie&availability=available&actions=No+action"
            "&genres=Drama&providers=8&age_ratings=AP-12"
        )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual([item["show_id"] for item in payload["shows"]], ["watchmode:movie-1"])
        show = payload["shows"][0]
        self.assertEqual(show["age_ratings"][0]["releases"][0]["certification"], "AP-12")
        self.assertEqual(show["genres"][0]["name"], "Drama")
        self.assertEqual(show["image_set"]["verticalPoster"], "https://image.test/poster.jpg")
        self.assertEqual(show["streaming_options"]["ro"][0]["service"]["name"], "Netflix")
        self.assertIn("overview", show)
        self.assertIn("runtime", show)
        for unused_field in ("spoken_languages", "episode_runtime", "posters", "videos", "seasons", "tmdb_provider_categories"):
            self.assertNotIn(unused_field, show)
        self.assertEqual(payload["filter_options"]["providers"][0]["logo"], "https://image.test/netflix.png")
        self.assertEqual([item["action"] for item in payload["action_types"]],
                         ["Like", "Private like", "Dislike", "Neutral", "Save for later", "Seen"])

    def test_header_shows_list_specific_refresh_dates_only_on_list_pages(self) -> None:
        self._login()
        with GameDatabase(self.db_path) as db:
            db.set_metadata("last_movies_refresh_at", "2026-12-30T10:15:00Z")
            db.set_metadata("last_games_refresh_at", "2026-12-29T08:05:00Z")

        movies_page = self.client.get("/")
        self.assertIn(b"Movies refreshed:", movies_page.data)
        self.assertIn(b'data-iso="2026-12-30T10:15:00Z"', movies_page.data)
        self.assertNotIn(b"Games refreshed:", movies_page.data)

        games_page = self.client.get("/library")
        self.assertIn(b"Games refreshed:", games_page.data)
        self.assertIn(b'data-iso="2026-12-29T08:05:00Z"', games_page.data)
        self.assertNotIn(b"Movies refreshed:", games_page.data)

        errors_page = self.client.get("/errors")
        self.assertNotIn(b'class="refresh-chip"', errors_page.data)

        admin_page = self.client.get("/admin")
        self.assertNotIn(b'class="refresh-chip"', admin_page.data)

    def test_admin_refresh_settings_persist_and_are_admin_only(self) -> None:
        csrf = self._login()
        page = self.client.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="refresh-movies-toggle" checked', page.data)
        self.assertIn(b'id="refresh-games-toggle" checked', page.data)
        self.assertIn(b'id="refresh-watchmode-toggle" checked', page.data)
        self.assertIn(b'id="refresh-tmdb-details-toggle" checked', page.data)
        self.assertIn(b'id="stop-refresh-button"', page.data)
        self.assertIn(b'<option value="library-tracker-web" selected>library-tracker-web (manual refreshes)</option>', page.data)
        self.assertIn(b'<option value="library-tracker">library-tracker (scheduled refreshes)</option>', page.data)
        self.assertNotIn(b"watchmode-details-toggle", page.data)
        self.assertNotIn(b"watchmode-sources-toggle", page.data)
        self.assertEqual(page.data.count(b'<header class="site-header">'), 1)

        response = self.client.post(
            "/api/admin/refresh-settings",
            json={"movies": False, "games": True, "watchmode": False, "tmdb_details": False},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"settings": {"movies": False, "games": True, "watchmode": False, "tmdb_details": False}})
        with GameDatabase(self.db_path) as db:
            self.assertEqual(db.get_refresh_settings(), {"movies": False, "games": True, "watchmode": False, "tmdb_details": False})

        self.client.post("/logout", data={"csrf_token": csrf})
        reader_csrf = self._login("reader", "reader-test-password")
        denied = self.client.post(
            "/api/admin/refresh-settings",
            json={"movies": True, "games": False, "watchmode": True, "tmdb_details": True},
            headers={"X-CSRF-Token": reader_csrf},
        )
        self.assertEqual(denied.status_code, 403)

    def test_admin_can_request_stop_of_active_refresh(self) -> None:
        csrf = self._login()
        with patch("library_tracker.web.is_refresh_running", return_value=True):
            response = self.client.post(
                "/api/admin/stop-refresh",
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["status"], "stop_requested")
        with GameDatabase(self.db_path) as db:
            self.assertEqual(db.get_metadata("refresh_cancel_requested"), "1")

        self.client.post("/logout", data={"csrf_token": csrf})
        reader_csrf = self._login("reader", "reader-test-password")
        with patch("library_tracker.web.is_refresh_running", return_value=True):
            denied = self.client.post(
                "/api/admin/stop-refresh",
                headers={"X-CSRF-Token": reader_csrf},
            )
        self.assertEqual(denied.status_code, 403)

    def test_admin_stop_refresh_requires_csrf(self) -> None:
        self._login()
        response = self.client.post("/api/admin/stop-refresh")
        self.assertEqual(response.status_code, 403)

    def test_stale_running_database_record_does_not_report_live_refresh(self) -> None:
        csrf = self._login()
        with GameDatabase(self.db_path) as db:
            db.start_refresh_run(trigger_type="test:interrupted")

        status = self.client.get("/api/refresh/status")
        self.assertEqual(status.status_code, 200)
        self.assertFalse(status.get_json()["in_progress"])

        stop = self.client.post(
            "/api/admin/stop-refresh",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(stop.status_code, 409)
        self.assertEqual(stop.get_json()["status"], "not_running")

    def test_admin_can_trigger_manual_refresh_and_readers_cannot(self) -> None:
        csrf = self._login()
        with patch("library_tracker.web.run_refresh") as mock_refresh:
            response = self.client.post(
                "/api/refresh",
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.get_json()["status"], "started")
        mock_refresh.assert_called_once_with(
            self.config,
            trigger_type="manual:web",
        )

        self.client.post("/logout", data={"csrf_token": csrf})
        reader_csrf = self._login("reader", "reader-test-password")
        response = self.client.post(
            "/api/refresh",
            headers={"X-CSRF-Token": reader_csrf},
        )
        self.assertEqual(response.status_code, 403)

    def test_manual_refresh_is_rejected_when_already_running(self) -> None:
        csrf = self._login()
        with patch("library_tracker.web.is_refresh_running", return_value=True):
            response = self.client.post(
                "/api/refresh",
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.get_json()["status"], "already_running")

    def test_manual_refresh_requires_csrf(self) -> None:
        self._login()
        response = self.client.post("/api/refresh")
        self.assertEqual(response.status_code, 403)

    def _csrf_from_session(self) -> str:
        with self.client.session_transaction() as sess:
            return sess["csrf_token"]

    def test_default_filters_and_game_serialization(self) -> None:
        self._login()
        resp = self.client.get("/api/games")
        self.assertEqual(resp.status_code, 200)
        data = resp.get_json()
        # Default systems: Switch 2 & Switch (excludes 3DS id=3)
        # Default actions: Liked, Neutral, No action (excludes Bought id=4 and Disliked id=5)
        self.assertEqual([g["fs_id"] for g in data["games"]], ["2", "1"])  # sorted discount_desc
        self.assertEqual(data["page_size"], 25)
        self.assertIn("last_games_refresh_at", data)
        self.assertEqual(data["unread_errors"], 2)

        sw2 = next(g for g in data["games"] if g["fs_id"] == "1")
        self.assertTrue(sw2["has_switch_2"])
        self.assertEqual(sw2["store_url"], "https://www.nintendo.com/en-gb/Games/Terranigma-1.html")
        self.assertEqual(sw2["pegi"], "PEGI 12")
        self.assertTrue(sw2["coop_play"])
        self.assertEqual(sw2["single_system"], "Single System (1-2)")
        self.assertEqual(sw2["local_wireless"], "Local Wireless (2-4)")
        self.assertEqual(sw2["online"], "Online (2-8)")
        self.assertTrue(sw2["demo_available"])
        self.assertEqual(sw2["user_action"], "Liked")
        self.assertFalse(sw2["bought"])
        self.assertTrue(sw2["is_available"])
        self.assertEqual(sw2["lowest_price"], 29.99)
        self.assertIsNotNone(sw2["added_at"])

    def test_availability_filter_defaults_and_explicit_selection(self) -> None:
        self._login()
        default_response = self.client.get("/api/games?systems=Nintendo+3DS")
        self.assertEqual(default_response.status_code, 200)
        self.assertEqual(default_response.get_json()["games"], [])

        unavailable_response = self.client.get(
            "/api/games?systems=Nintendo+3DS&availability=Unavailable"
        )
        self.assertEqual(unavailable_response.status_code, 200)
        games = unavailable_response.get_json()["games"]
        self.assertEqual([game["fs_id"] for game in games], ["3"])
        self.assertFalse(games[0]["is_available"])

        empty_response = self.client.get(
            "/api/games?systems=Nintendo+3DS&availability_explicit=1"
        )
        self.assertEqual(empty_response.status_code, 200)
        self.assertEqual(empty_response.get_json()["games"], [])

        library_page = self.client.get("/")
        self.assertRegex(
            library_page.data.decode(),
            r'name="availability"\s+value="Available"\s+checked',
        )

    def test_added_after_filter_in_api_and_library_page(self) -> None:
        self._login()
        with GameDatabase(self.db_path) as db:
            with db._conn:
                db._conn.executemany(
                    "UPDATE games SET added_at = ? WHERE fs_id = ?",
                    [
                        ("2026-12-20T12:00:00Z", "1"),
                        ("2026-12-21T00:00:00Z", "2"),
                    ],
                )

        response = self.client.get("/api/games?added_after=2026-12-20")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [game["fs_id"] for game in response.get_json()["games"]],
            ["2"],
        )
        invalid_response = self.client.get(
            "/api/games?added_after=2026-12-20T12:00:00Z"
        )
        self.assertEqual(invalid_response.status_code, 400)

        library_page = self.client.get("/")
        self.assertIn(b'type="date"', library_page.data)
        self.assertIn(b'id="filter-added-after"', library_page.data)
        self.assertIn(b'id="clear-added-after"', library_page.data)

    def test_game_type_filter_defaults_to_all_and_can_be_restricted(self) -> None:
        self._login()
        options = self.client.get("/api/filters").get_json()
        self.assertEqual(options["game_types"], ["DLC", "GAME"])

        default_response = self.client.get("/api/games")
        self.assertEqual(
            [game["fs_id"] for game in default_response.get_json()["games"]],
            ["2", "1"],
        )
        filtered_response = self.client.get("/api/games?game_types=GAME")
        self.assertEqual(
            [game["fs_id"] for game in filtered_response.get_json()["games"]],
            ["1"],
        )
        empty_response = self.client.get("/api/games?game_types_explicit=1")
        self.assertEqual(empty_response.get_json()["games"], [])

        library_page = self.client.get("/").data.decode()
        self.assertRegex(library_page, r'name="game_types"\s+value="DLC"\s+checked')
        self.assertRegex(library_page, r'name="game_types"\s+value="GAME"\s+checked')

    def test_all_sorts_and_filters(self) -> None:
        self._login()

        with GameDatabase(self.db_path) as db:
            with db._conn:
                db._conn.execute(
                    "UPDATE games SET added_at = ? WHERE fs_id = '1'",
                    ("2026-12-22T00:00:00Z",),
                )
                db._conn.execute(
                    "UPDATE games SET added_at = ? WHERE fs_id = '2'",
                    ("2026-12-20T00:00:00Z",),
                )

        # Price lowest (only Switch 2 & Switch + default actions -> Hollow 4.99, Terranigma 29.99)
        r = self.client.get("/api/games?sort=price_asc").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["2", "1"])

        # Price highest
        r = self.client.get("/api/games?sort=price_desc").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1", "2"])

        # Date newest
        r = self.client.get("/api/games?sort=date_desc").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1", "2"])

        # Date oldest
        r = self.client.get("/api/games?sort=date_asc").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["2", "1"])

        # Date added
        r = self.client.get("/api/games?sort=added_desc").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1", "2"])
        r = self.client.get("/api/games?sort=added_asc").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["2", "1"])

        # Co-op filter
        r = self.client.get("/api/games?coop=1").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1"])

        # Local multiplayer filter
        r = self.client.get("/api/games?local_mp=1").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1"])

        # Demo filter
        r = self.client.get("/api/games?demo=1").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1"])

        # Genre filter
        r = self.client.get("/api/games?genres=platformer").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["2"])

        # Text search matching publisher
        r = self.client.get("/api/games?q=square").get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["1"])

        # System filter including 3DS
        r = self.client.get(
            "/api/games?systems=Nintendo+3DS&availability=Unavailable"
        ).get_json()
        self.assertEqual([g["fs_id"] for g in r["games"]], ["3"])

        # Action filter for Bought & Disliked
        r = self.client.get("/api/games?actions=Bought&actions=Disliked").get_json()
        self.assertEqual({g["fs_id"] for g in r["games"]}, {"4", "5"})

    def test_action_update_persists_and_clears(self) -> None:
        csrf = self._login()
        r = self.client.post(
            "/api/games/2/action",
            json={"action": "Bought", "action_key": "Bought"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(r.status_code, 200)
        self.assertIsNone(r.get_json()["user_action"])
        self.assertTrue(r.get_json()["bought"])

        # Clearing action
        r2 = self.client.post(
            "/api/games/2/action",
            json={"action": None, "action_key": "Bought"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertIsNone(r2.get_json()["user_action"])
        self.assertFalse(r2.get_json()["bought"])

        # Missing CSRF rejected
        r3 = self.client.post("/api/games/2/action", json={"action": "Liked"})
        self.assertEqual(r3.status_code, 403)

    def test_personal_actions_are_per_user_but_bought_is_global(self) -> None:
        owner_csrf = self._login("owner", "owner-test-password")
        liked = self.client.post(
            "/api/games/2/action",
            json={"action": "Liked", "action_key": "Liked"},
            headers={"X-CSRF-Token": owner_csrf},
        )
        self.assertEqual(liked.status_code, 200)
        bought = self.client.post(
            "/api/games/2/action",
            json={"action": "Bought", "action_key": "Bought"},
            headers={"X-CSRF-Token": owner_csrf},
        )
        self.assertTrue(bought.get_json()["bought"])

        self.client.post("/logout", data={"csrf_token": owner_csrf})
        reader_csrf = self._login("reader", "reader-test-password")
        all_games = self.client.get("/api/games?systems=Nintendo+Switch&actions=Bought").get_json()["games"]
        hollow = next(game for game in all_games if game["fs_id"] == "2")
        self.assertIsNone(hollow["user_action"])
        self.assertTrue(hollow["bought"])

        liked_filter = self.client.get(
            "/api/games?systems=Nintendo+Switch&actions=Liked"
        ).get_json()
        self.assertNotIn("2", [game["fs_id"] for game in liked_filter["games"]])
        bought_filter = self.client.get(
            "/api/games?systems=Nintendo+Switch&actions=Bought"
        ).get_json()
        self.assertIn("2", [game["fs_id"] for game in bought_filter["games"]])

    def test_refresh_errors_view_and_mark_as_read(self) -> None:
        csrf = self._login()
        r = self.client.get("/api/errors")
        self.assertEqual(r.status_code, 200)
        payload = r.get_json()
        self.assertEqual(payload["unread_count"], 2)
        first_id = payload["errors"][0]["id"]

        r_one = self.client.post(
            f"/api/errors/{first_id}/read",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(r_one.status_code, 200)
        self.assertEqual(r_one.get_json()["unread_count"], 1)

        r_unread = self.client.get("/api/errors?unread_only=1").get_json()
        self.assertEqual(len(r_unread["errors"]), 1)

        r_all = self.client.post(
            "/api/errors/read-all",
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(r_all.status_code, 200)
        self.assertEqual(r_all.get_json()["unread_count"], 0)
        self.assertEqual(r_all.get_json()["marked_count"], 1)

    def test_parse_game_doc_extracts_new_fields(self) -> None:
        doc = {
            "fs_id": "99",
            "title": "Coop Test",
            "system_names_txt": ["Nintendo Switch 2"],
            "game_category": ["action,party,puzzle"],
            "product_catalog_description_s": "Fun co-op game!",
            "age_rating_value": "7",
            "coop_play_b": True,
            "players_from_system_i": 1,
            "players_to_system_i": 4,
            "players_from_local_i": 2,
            "players_to_local_i": 8,
            "players_from_online_i": 2,
            "players_to_online_i": 16,
            "demo_availability": True,
        }
        rec = parse_game_doc(doc)
        assert rec is not None
        self.assertEqual(rec.game_categories, ["action", "party", "puzzle"])
        self.assertEqual(rec.product_catalog_description, "Fun co-op game!")
        self.assertEqual(rec.age_rating_value, "7")
        self.assertTrue(rec.coop_play)
        self.assertEqual((rec.players_from_system, rec.players_to_system), (1, 4))
        self.assertEqual((rec.players_from_local, rec.players_to_local), (2, 8))
        self.assertEqual((rec.players_from_online, rec.players_to_online), (2, 16))
        self.assertTrue(rec.demo_available)

    def test_migrates_legacy_v1_database_schema(self) -> None:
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
                user_action TEXT,
                has_active_discount INTEGER NOT NULL DEFAULT 0,
                current_price REAL,
                discount_percent REAL,
                demo_available INTEGER,
                added_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "INSERT INTO games (fs_id, title, added_at, updated_at) "
            "VALUES ('old1', 'Old Game', '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z')"
        )
        conn.commit()
        conn.close()

        with GameDatabase(legacy_path) as db:
            cols = {
                row["name"]
                for row in db._conn.execute("PRAGMA table_info(games)").fetchall()
            }
            self.assertIn("game_categories_json", cols)
            self.assertIn("product_catalog_description", cols)
            self.assertIn("coop_play", cols)
            self.assertIn("players_from_local", cols)
            self.assertEqual(db.count_games(), 1)
            self.assertEqual(db.count_unread_errors(), 0)


    def test_admin_database_console_is_read_only_and_exports_csv(self) -> None:
        csrf = self._login("owner", "owner-test-password")
        page = self.client.get("/admin")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Database query", page.data)

        result = self.client.post(
            "/api/admin/database-query",
            json={"query": "SELECT fs_id, title FROM games ORDER BY fs_id LIMIT 2"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.get_json()["row_count"], 2)
        self.assertEqual(result.get_json()["columns"], ["fs_id", "title"])

        csv_result = self.client.post(
            "/api/admin/database-query",
            json={"query": "SELECT fs_id, title FROM games ORDER BY fs_id LIMIT 2"},
            headers={"X-CSRF-Token": csrf, "Accept": "text/csv"},
        )
        self.assertEqual(csv_result.status_code, 200)
        self.assertIn("text/csv", csv_result.mimetype)
        self.assertIn(b"fs_id,title", csv_result.data)

        rejected = self.client.post(
            "/api/admin/database-query",
            json={"query": "DELETE FROM games"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(rejected.status_code, 400)
        with GameDatabase(self.db_path) as db:
            self.assertEqual(db.count_games(), 5)

    def test_admin_server_actions_require_confirmation_and_are_admin_only(self) -> None:
        csrf = self._login("owner", "owner-test-password")
        page = self.client.get("/admin")
        self.assertIn(b"Pull code from GitHub", page.data)
        self.assertIn(b"Restart library-tracker-web", page.data)

        missing_confirmation = self.client.post(
            "/api/admin/server-action",
            json={"action": "restart-daemon"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(missing_confirmation.status_code, 400)

        with patch("library_tracker.web.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stdout = "Already up to date.\\n"
            run.return_value.stderr = ""
            response = self.client.post(
                "/api/admin/server-action",
                json={"action": "pull", "confirm": True},
                headers={"X-CSRF-Token": csrf},
            )
        self.assertEqual(response.status_code, 200)
        self.assertIn("Code pulled from GitHub successfully", response.get_json()["message"])
        self.assertIn("git", run.call_args.args[0])

        self.client.post("/logout", data={"csrf_token": csrf})
        reader_csrf = self._login("reader", "reader-test-password")
        denied = self.client.post(
            "/api/admin/server-action",
            json={"action": "pull", "confirm": True},
            headers={"X-CSRF-Token": reader_csrf},
        )
        self.assertEqual(denied.status_code, 403)

    def test_admin_logs_filter_by_service_count_and_search(self) -> None:
        csrf = self._login("owner", "owner-test-password")
        with patch("library_tracker.web.subprocess.run") as run:
            run.return_value.returncode = 0
            run.return_value.stderr = ""
            run.return_value.stdout = (
                "2026-12-31T10:00:00+02:00 INFO starting\\n"
                "2026-12-31T10:01:00+02:00 ERROR failed request\\n"
                "2026-12-31T10:02:00+02:00 INFO refresh complete\\n"
            )
            response = self.client.get(
                "/api/admin/logs?service=library-tracker-web&lines=1&search=error"
            )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["service"], "library-tracker-web")
        self.assertEqual(payload["requested_lines"], 1)
        self.assertEqual(len(payload["logs"]), 1)
        self.assertIn("ERROR failed request", payload["logs"][0])
        self.assertEqual(run.call_args.args[0][2], "library-tracker-web")

        invalid = self.client.get("/api/admin/logs?service=unknown")
        self.assertEqual(invalid.status_code, 400)

    def test_admin_console_is_not_available_to_non_admin(self) -> None:
        csrf = self._login("reader", "reader-test-password")
        self.assertEqual(self.client.get("/admin").status_code, 404)
        response = self.client.post(
            "/api/admin/database-query",
            json={"query": "SELECT 1"},
            headers={"X-CSRF-Token": csrf},
        )
        self.assertEqual(response.status_code, 403)



if __name__ == "__main__":
    unittest.main()
