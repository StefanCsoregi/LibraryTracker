"""Tests for validating the OCI Vault users document."""

from __future__ import annotations

import unittest

from nintendo_tracker.auth import parse_users_secret


class TestVaultUsers(unittest.TestCase):
    def test_parses_multiple_users_and_access_settings(self) -> None:
        users = parse_users_secret(
            """
            {
              "users": [
                {"username": "owner", "password": "owner-secret", "is_admin": true},
                {
                  "username": "reader",
                  "password": "reader-secret",
                  "is_admin": false,
                  "areas": ["library", "errors", "library"]
                }
              ]
            }
            """
        )

        self.assertEqual(len(users), 2)
        self.assertTrue(users[0].is_admin)
        self.assertEqual(users[0].areas, ())
        self.assertEqual(users[1].areas, ("library", "errors"))

    def test_rejects_unknown_areas_and_duplicate_usernames(self) -> None:
        with self.assertRaisesRegex(ValueError, "only 'library' and/or 'errors'"):
            parse_users_secret(
                '{"users":[{"username":"reader","password":"secret","areas":["settings"]}]}'
            )

        with self.assertRaisesRegex(ValueError, "Duplicate username"):
            parse_users_secret(
                '{"users":['
                '{"username":"reader","password":"one"},'
                '{"username":"READER","password":"two"}'
                ']}'
            )


if __name__ == "__main__":
    unittest.main()
