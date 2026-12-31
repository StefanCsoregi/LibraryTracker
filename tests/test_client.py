"""Tests for StoreClient parsing, pagination, discounts, and retries."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from library_tracker.client import (
    StoreClient,
    parse_game_doc,
    parse_price_entry,
)
from library_tracker.config import load_config


class TestClientParsing(unittest.TestCase):
    def test_parse_game_doc_prefers_base_switch_nsuid(self) -> None:
        doc = {
            "fs_id": "1333359",
            "title": "Dead Cells",
            "nsuid_txt": ["70070000016682", "70010000007705"],
            "system_names_txt": ["Nintendo Switch"],
            "pretty_game_categories_txt": ["Action", "Platformer"],
            "publisher": "Motion Twin",
            "date_from": "2018-08-07T00:00:00Z",
            "pretty_date_s": "07/08/2018",
            "type": "GAME",
            "digital_version_b": True,
            "physical_version_b": False,
        }
        record = parse_game_doc(doc)
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(record.fs_id, "1333359")
        self.assertEqual(record.nsuid, "70010000007705")
        self.assertEqual(record.nsuids, ["70070000016682", "70010000007705"])
        self.assertEqual(record.categories, ["Action", "Platformer"])
        self.assertTrue(record.digital_version)
        self.assertFalse(record.physical_version)

    def test_parse_price_entry_active_discount(self) -> None:
        now = datetime(2026, 12, 26, 10, 0, 0, tzinfo=timezone.utc)
        entry = {
            "title_id": 70010000000443,
            "sales_status": "onsale",
            "regular_price": {"amount": "49,99 €", "currency": "EUR", "raw_value": "49.99"},
            "discount_price": {
                "amount": "12,49 €",
                "currency": "EUR",
                "raw_value": "12.49",
                "start_datetime": "2026-12-17T14:00:00Z",
                "end_datetime": "2026-12-31T22:59:59Z",
            },
        }
        price = parse_price_entry(entry, country="DE", now=now)
        assert price is not None
        self.assertEqual(price.nsuid, "70010000000443")
        self.assertEqual(price.currency, "EUR")
        self.assertTrue(price.has_active_discount)
        self.assertEqual(price.regular_price, Decimal("49.99"))
        self.assertEqual(price.discount_price, Decimal("12.49"))
        self.assertEqual(price.discount_amount, Decimal("37.50"))
        self.assertEqual(price.discount_percent, 75.02)
        self.assertEqual(price.current_price, Decimal("12.49"))
        self.assertEqual(price.discount_end_at, "2026-12-31T22:59:59Z")

    def test_parse_price_entry_expired_discount_ignored(self) -> None:
        now = datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        entry = {
            "title_id": 70010000000443,
            "sales_status": "onsale",
            "regular_price": {"amount": "49,99 €", "currency": "EUR", "raw_value": "49.99"},
            "discount_price": {
                "amount": "12,49 €",
                "currency": "EUR",
                "raw_value": "12.49",
                "start_datetime": "2026-12-17T14:00:00Z",
                "end_datetime": "2026-12-31T22:59:59Z",
            },
        }
        price = parse_price_entry(entry, country="DE", now=now)
        assert price is not None
        self.assertFalse(price.has_active_discount)
        self.assertIsNone(price.discount_price)
        self.assertIsNone(price.discount_end_at)
        self.assertEqual(price.current_price, Decimal("49.99"))

    def test_parse_price_entry_future_discount_ignored(self) -> None:
        now = datetime(2026, 12, 10, 0, 0, 0, tzinfo=timezone.utc)
        entry = {
            "title_id": 70010000000443,
            "sales_status": "onsale",
            "regular_price": {"amount": "19,99 €", "currency": "EUR", "raw_value": "19.99"},
            "discount_price": {
                "amount": "9,99 €",
                "currency": "EUR",
                "raw_value": "9.99",
                "start_datetime": "2026-12-17T14:00:00Z",
                "end_datetime": "2026-12-31T22:59:59Z",
            },
        }
        price = parse_price_entry(entry, country="DE", now=now)
        assert price is not None
        self.assertFalse(price.has_active_discount)
        self.assertEqual(price.current_price, Decimal("19.99"))


class TestClientPaginationAndRetries(unittest.TestCase):
    def test_iter_game_pages_advances_start_and_rows(self) -> None:
        cfg = replace(load_config(Path(__file__).resolve().parent.parent / "config.yaml").api, page_size=2, request_delay_seconds=0)
        session = MagicMock()

        def make_resp(num_found: int, start: int, docs: list[dict]) -> MagicMock:
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {
                "response": {"numFound": num_found, "start": start, "docs": docs}
            }
            return resp

        session.get.side_effect = [
            make_resp(3, 0, [{"fs_id": "1", "title": "Game 1"}, {"fs_id": "2", "title": "Game 2"}]),
            make_resp(3, 2, [{"fs_id": "3", "title": "Game 3"}]),
        ]

        client = StoreClient(cfg, session=session)
        pages = list(client.iter_game_pages())
        self.assertEqual(len(pages), 2)
        self.assertEqual(pages[0][0], 3)
        self.assertEqual(pages[0][1], 0)
        self.assertEqual([g.fs_id for g in pages[0][2]], ["1", "2"])
        self.assertEqual(pages[1][1], 2)
        self.assertEqual([g.fs_id for g in pages[1][2]], ["3"])

        calls = session.get.call_args_list
        self.assertEqual(calls[0].kwargs["params"]["start"], 0)
        self.assertEqual(calls[0].kwargs["params"]["rows"], 2)
        self.assertEqual(calls[1].kwargs["params"]["start"], 2)
        self.assertEqual(calls[1].kwargs["params"]["rows"], 2)

    @patch("library_tracker.client.time.sleep")
    def test_retries_on_http_429(self, mock_sleep: MagicMock) -> None:
        cfg = replace(load_config(Path(__file__).resolve().parent.parent / "config.yaml").api, max_retries=2, retry_backoff_seconds=0.5, request_delay_seconds=0)
        session = MagicMock()

        resp_429 = MagicMock(status_code=429, headers={"Retry-After": "1"})
        resp_200 = MagicMock(status_code=200)
        resp_200.json.return_value = {"country": "DE", "prices": []}
        session.get.side_effect = [resp_429, resp_200]

        client = StoreClient(cfg, session=session)
        prices = client.fetch_prices_batch(["70010000000443"])
        self.assertEqual(prices, [])
        self.assertEqual(session.get.call_count, 2)
        mock_sleep.assert_called_once_with(1.0)


if __name__ == "__main__":
    unittest.main()
