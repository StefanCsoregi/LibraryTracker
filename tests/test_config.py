"""Tests for configuration loading and validation."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from library_tracker.config import StoreApiConfig, load_config, parse_refresh_time

REPO_CONFIG = Path(__file__).resolve().parent.parent / "config.yaml"


class TestConfig(unittest.TestCase):
    def test_default_search_filter_includes_games_and_dlc(self) -> None:
        self.assertEqual(
            StoreApiConfig().search_filter_query,
            "type:GAME OR type:DLC",
        )
        
    def test_repo_default_config(self) -> None:
        with patch.dict(os.environ, {"LIBRARY_TRACKER_WEB_USERS_SECRET_OCID": ""}):
            cfg = load_config(REPO_CONFIG)
        self.assertEqual(cfg.schedule.timezone, "UTC")
        self.assertEqual(
            [(e.name, e.formatted) for e in cfg.schedule.refresh_times],
            [("Refresh 1", "04:00"), ("Refresh 2", "16:00")],
        )
        self.assertEqual(cfg.api.price_country, "DE")
        self.assertEqual(cfg.api.search_url, "https://searching.nintendo-europe.com/en/select")
        self.assertEqual(cfg.api.price_url, "https://api.ec.nintendo.com/v1/price")
        self.assertEqual(
            cfg.web.auth.users_secret_ocid,
            "ocid1.vaultsecret.oc1.eu-frankfurt-1.amaaaaaaa6zg52qavdzjoh46vupagcocr4fwjuxcqninjtixjmpkejxzuvza",
        )
        self.assertEqual(cfg.web.auth.users, ())
        self.assertEqual(cfg.movie_api.base_url, "https://api.watchmode.com/v1")
        self.assertEqual(cfg.movie_api.countries, ("ro",))
        self.assertEqual(
            cfg.movie_api.providers,
            ("netflix", "prime", "hbo", "disney", "rakutentv"),
        )

    def test_vault_secret_ocid_can_be_set_by_environment(self) -> None:
        with patch.dict(
            os.environ, {"LIBRARY_TRACKER_WEB_USERS_SECRET_OCID": "ocid1.vaultsecret.example"}
        ):
            cfg = load_config(REPO_CONFIG)
        self.assertEqual(
            cfg.web.auth.users_secret_ocid, "ocid1.vaultsecret.example"
        )

    def test_config_rejects_credentials_in_yaml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "credentials.yaml"
            cfg_file.write_text(
                "web:\n  auth:\n    username: example\n    password: example\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "not allowed in config.yaml"):
                load_config(cfg_file)

    def test_tmdb_settings_can_be_configured_with_vault_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "tmdb.yaml"
            cfg_file.write_text(
                "tmdb:\\n  enabled: true\\n  access_token_secret_ocid: ocid1.vaultsecret.example\\n"
                "  metadata_refresh_days: 14\\n  availability_refresh_hours: 12\\n",
                encoding="utf-8",
            )
            cfg = load_config(cfg_file)
            self.assertTrue(cfg.tmdb.enabled)
            self.assertEqual(cfg.tmdb.access_token_secret_ocid, "ocid1.vaultsecret.example")
            self.assertEqual(cfg.tmdb.metadata_refresh_days, 14)
            self.assertEqual(cfg.tmdb.availability_refresh_hours, 12)

        with patch.dict(
            os.environ,
            {"LIBRARY_TRACKER_TMDB_API_READ_ACCESS_TOKEN_SECRET_OCID": "ocid1.vaultsecret.env"},
        ):
            cfg = load_config(REPO_CONFIG)
        self.assertTrue(cfg.tmdb.enabled)
        self.assertEqual(cfg.tmdb.access_token_secret_ocid, "ocid1.vaultsecret.env")

    def test_parse_refresh_time_formats(self) -> None:
        self.assertEqual(parse_refresh_time("04:00"), (4, 0))
        self.assertEqual(parse_refresh_time("16:30"), (16, 30))
        self.assertEqual(parse_refresh_time("4 AM"), (4, 0))
        self.assertEqual(parse_refresh_time("4:15 pm"), (16, 15))
        self.assertEqual(parse_refresh_time("12 AM"), (0, 0))
        self.assertEqual(parse_refresh_time("12 PM"), (12, 0))

        for bad in ("25:00", "13 PM", "04:99", "not-a-time"):
            with self.assertRaises(ValueError):
                parse_refresh_time(bad)

    def test_custom_yaml_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "custom.yaml"
            cfg_file.write_text(
                """
schedule:
  timezone: "Europe/Bucharest"
  refresh_times:
    - "6:30 PM"
    - name: "Morning"
      time: "07:00"
    - "07:00"
api:
  page_size: 25
  price_country: "de"
""",
                encoding="utf-8",
            )
            cfg = load_config(cfg_file)
            self.assertEqual(cfg.schedule.timezone, "Europe/Bucharest")
            self.assertEqual(
                [(e.name, e.formatted) for e in cfg.schedule.refresh_times],
                [("Morning", "07:00"), ("Refresh 1", "18:30")],
            )
            self.assertEqual(cfg.api.page_size, 25)
            self.assertEqual(cfg.api.price_country, "DE")
            self.assertEqual(cfg.api.search_filter_query, "type:GAME OR type:DLC")

    def test_invalid_timezone_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "bad.yaml"
            cfg_file.write_text(
                'schedule:\n  timezone: "Mars/Olympus"\n', encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                load_config(cfg_file)

    def test_invalid_batch_size_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "bad.yaml"
            cfg_file.write_text("api:\n  price_batch_size: 100\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_config(cfg_file)


if __name__ == "__main__":
    unittest.main()
