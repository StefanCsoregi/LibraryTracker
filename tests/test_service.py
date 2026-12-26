"""Integration tests for run_refresh orchestration."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
import tempfile
import unittest

from nintendo_tracker.client import NintendoApiError
from nintendo_tracker.config import AppConfig, DatabaseConfig, NintendoApiConfig
from nintendo_tracker.database import GameDatabase
from nintendo_tracker.models import GameRecord, PriceInfo, UserAction
from nintendo_tracker.service import run_refresh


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


class TestRefreshService(unittest.TestCase):
    def test_two_consecutive_refreshes_preserve_added_at_and_action(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = AppConfig(
                api=NintendoApiConfig(price_batch_size=50, request_delay_seconds=0),
                database=DatabaseConfig(path=db_path),
            )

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
                self.assertEqual(g1["user_action"], "Bought")
                self.assertEqual(g1["has_active_discount"], 0)
                self.assertEqual(g1["current_price"], 39.99)
                self.assertIsNotNone(db.get_last_refresh_at())

    def test_partial_status_on_price_batch_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "games.db"
            cfg = AppConfig(
                api=NintendoApiConfig(price_batch_size=1, request_delay_seconds=0),
                database=DatabaseConfig(path=db_path),
            )

            def flaky_prices(ids):
                if ids == ["70010000000001"]:
                    return NintendoApiError("Timeout")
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
