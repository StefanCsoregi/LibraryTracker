"""HTTP client for Nintendo Europe Search API and Nintendo eShop Pricing API."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging
import time
from typing import Any, Iterator

import requests

from .config import StoreApiConfig
from .models import GameRecord, PriceInfo, format_utc_iso, parse_iso_datetime, utc_now

logger = logging.getLogger(__name__)

_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 504}


class StoreApiError(RuntimeError):
    """Raised when a store API request fails after exhausting retries."""


def _as_str_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    text = str(value).strip()
    return [text] if text else []


def _parse_decimal(raw: Any) -> Decimal | None:
    if raw is None:
        return None
    try:
        return Decimal(str(raw).strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        return None


def _select_primary_nsuid(nsuids: list[str]) -> str | None:
    """Pick the base game NSUID (preferring Switch '7001...' IDs when multiple exist)."""
    if not nsuids:
        return None
    for nsuid in nsuids:
        if nsuid.startswith("7001"):
            return nsuid
    return nsuids[0]


def _parse_game_categories(value: Any) -> list[str]:
    """Split comma-separated game_category entries into a deduplicated ordered list."""
    raw_items = _as_str_list(value)
    result: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        for part in item.split(","):
            cleaned = part.strip()
            if not cleaned:
                continue
            key = cleaned.lower()
            if key not in seen:
                seen.add(key)
                result.append(cleaned)
    return result


def _parse_optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        return int(str(value).strip())
    except ValueError:
        return None


def parse_game_doc(doc: dict[str, Any]) -> GameRecord | None:
    """Convert a single Solr document from searching.nintendo-europe.com into a GameRecord."""
    fs_id_raw = doc.get("fs_id")
    title_raw = doc.get("title")
    if not fs_id_raw or not title_raw:
        return None

    nsuids = _as_str_list(doc.get("nsuid_txt"))
    primary_nsuid = _select_primary_nsuid(nsuids)
    image_url = (
        doc.get("image_url")
        or doc.get("image_url_sq_s")
        or doc.get("image_url_h2x1_s")
        or doc.get("image_url_h16x9_s")
    )

    game_categories = _parse_game_categories(doc.get("game_category"))
    pretty_categories = _as_str_list(doc.get("pretty_game_categories_txt"))
    if not game_categories and pretty_categories:
        game_categories = [c.lower() for c in pretty_categories]

    catalog_desc_raw = doc.get("product_catalog_description_s")
    age_rating_val_raw = doc.get("age_rating_value")

    system_names = _as_str_list(doc.get("system_names_txt"))
    if not system_names:
        system_names = _as_str_list(doc.get("required_system_txt"))

    return GameRecord(
        fs_id=str(fs_id_raw).strip(),
        title=str(title_raw).strip(),
        nsuid=primary_nsuid,
        nsuids=nsuids,
        url=str(doc["url"]).strip() if doc.get("url") else None,
        game_type=str(doc["type"]).strip() if doc.get("type") else None,
        systems=system_names,
        system_types=_as_str_list(doc.get("system_type")),
        categories=pretty_categories or _as_str_list(doc.get("game_categories_txt")),
        game_categories=game_categories,
        publisher=str(doc["publisher"]).strip() if doc.get("publisher") else None,
        developer=str(doc["developer"]).strip() if doc.get("developer") else None,
        release_date=str(doc["date_from"]).strip() if doc.get("date_from") else None,
        pretty_release_date=str(doc["pretty_date_s"]).strip() if doc.get("pretty_date_s") else None,
        excerpt=str(doc["excerpt"]).strip() if doc.get("excerpt") else None,
        product_catalog_description=(
            str(catalog_desc_raw).strip() if catalog_desc_raw else None
        ),
        image_url=str(image_url).strip() if image_url else None,
        age_rating=str(doc["pretty_agerating_s"]).strip() if doc.get("pretty_agerating_s") else None,
        age_rating_value=str(age_rating_val_raw).strip() if age_rating_val_raw not in (None, "") else None,
        players_from=_parse_optional_int(doc.get("players_from")),
        players_to=_parse_optional_int(doc.get("players_to")),
        coop_play=bool(doc["coop_play_b"]) if "coop_play_b" in doc else None,
        players_from_system=_parse_optional_int(doc.get("players_from_system_i")),
        players_to_system=_parse_optional_int(doc.get("players_to_system_i")),
        players_from_local=_parse_optional_int(doc.get("players_from_local_i")),
        players_to_local=_parse_optional_int(doc.get("players_to_local_i")),
        players_from_online=_parse_optional_int(doc.get("players_from_online_i")),
        players_to_online=_parse_optional_int(doc.get("players_to_online_i")),
        digital_version=bool(doc["digital_version_b"]) if "digital_version_b" in doc else None,
        physical_version=bool(doc["physical_version_b"]) if "physical_version_b" in doc else None,
        demo_available=bool(doc["demo_availability"]) if "demo_availability" in doc else None,
        eshop_removed=bool(doc["eshop_removed_b"]) if "eshop_removed_b" in doc else None,
        source_change_date=str(doc["change_date"]).strip() if doc.get("change_date") else None,
    )


def parse_price_entry(
    entry: dict[str, Any], country: str, now: datetime | None = None
) -> PriceInfo | None:
    """Parse a single item from api.ec.nintendo.com/v1/price and evaluate active discounts."""
    title_id = entry.get("title_id")
    if title_id is None:
        return None

    check_time = now or utc_now()
    checked_iso = format_utc_iso(check_time)

    regular_obj = entry.get("regular_price") or {}
    regular_price = _parse_decimal(regular_obj.get("raw_value"))
    regular_formatted = regular_obj.get("amount")
    currency = regular_obj.get("currency")

    discount_obj = entry.get("discount_price")
    discount_price: Decimal | None = None
    discount_formatted: str | None = None
    discount_amount: Decimal | None = None
    discount_percent: float | None = None
    discount_start_at: str | None = None
    discount_end_at: str | None = None
    has_active_discount = False

    if isinstance(discount_obj, dict):
        parsed_discount = _parse_decimal(discount_obj.get("raw_value"))
        start_raw = discount_obj.get("start_datetime")
        end_raw = discount_obj.get("end_datetime")

        start_dt = parse_iso_datetime(start_raw) if start_raw else None
        end_dt = parse_iso_datetime(end_raw) if end_raw else None

        is_started = start_dt is None or check_time >= start_dt
        is_not_ended = end_dt is None or check_time < end_dt

        if parsed_discount is not None and is_started and is_not_ended:
            has_active_discount = True
            discount_price = parsed_discount
            discount_formatted = discount_obj.get("amount")
            discount_start_at = format_utc_iso(start_dt)
            discount_end_at = format_utc_iso(end_dt)
            if currency is None:
                currency = discount_obj.get("currency")
            if regular_price is not None and regular_price > Decimal("0"):
                discount_amount = (regular_price - discount_price).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
                discount_percent = round(float((discount_amount / regular_price) * Decimal("100")), 2)

    current_price = discount_price if has_active_discount else regular_price

    return PriceInfo(
        nsuid=str(title_id).strip(),
        country=country,
        sales_status=str(entry["sales_status"]).strip() if entry.get("sales_status") else None,
        currency=str(currency).strip() if currency else None,
        regular_price=regular_price,
        regular_price_formatted=str(regular_formatted).strip() if regular_formatted else None,
        discount_price=discount_price,
        discount_price_formatted=str(discount_formatted).strip() if discount_formatted else None,
        discount_amount=discount_amount,
        discount_percent=discount_percent,
        discount_start_at=discount_start_at,
        discount_end_at=discount_end_at,
        has_active_discount=has_active_discount,
        current_price=current_price,
        checked_at=checked_iso,
    )


class StoreClient:
    """Client with retries and polite pacing for Nintendo Europe APIs."""

    def __init__(
        self, config: StoreApiConfig, session: requests.Session | None = None
    ) -> None:
        self.config = config
        self.session = session or requests.Session()
        self.session.headers.setdefault("User-Agent", config.user_agent)
        self.session.headers.setdefault("Accept", "application/json")

    def close(self) -> None:
        self.session.close()

    def _get_json(self, url: str, params: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.config.max_retries + 1):
            try:
                response = self.session.get(
                    url,
                    params=params,
                    timeout=self.config.request_timeout_seconds,
                )
                if response.status_code in _RETRYABLE_STATUS_CODES:
                    retry_after = response.headers.get("Retry-After")
                    wait_seconds = (
                        float(retry_after)
                        if retry_after and retry_after.isdigit()
                        else self.config.retry_backoff_seconds * (2**attempt)
                    )
                    if attempt < self.config.max_retries:
                        logger.warning(
                            "HTTP %s from %s; retrying in %.1fs (attempt %d/%d)",
                            response.status_code,
                            url,
                            wait_seconds,
                            attempt + 1,
                            self.config.max_retries,
                        )
                        time.sleep(wait_seconds)
                        continue
                response.raise_for_status()
                return response.json()
            except (requests.RequestException, ValueError) as exc:
                last_error = exc
                if attempt < self.config.max_retries:
                    wait_seconds = self.config.retry_backoff_seconds * (2**attempt)
                    logger.warning(
                        "Request error for %s (%s); retrying in %.1fs (attempt %d/%d)",
                        url,
                        exc,
                        wait_seconds,
                        attempt + 1,
                        self.config.max_retries,
                    )
                    time.sleep(wait_seconds)
                    continue
                break

        raise StoreApiError(f"Failed GET {url} after {self.config.max_retries + 1} attempts: {last_error}")

    def iter_game_pages(
        self, max_games: int | None = None
    ) -> Iterator[tuple[int, int, list[GameRecord]]]:
        """Paginate through searching.nintendo-europe.com using start and rows.

        Yields (total_found, page_start, games_on_page).
        Note: Solr's `start` parameter is 0-indexed (start=0 returns the first game).
        """
        start = 0
        total_found: int | None = None
        yielded_count = 0

        while True:
            rows = self.config.page_size
            if max_games is not None:
                remaining = max_games - yielded_count
                if remaining <= 0:
                    break
                rows = min(rows, remaining)

            params = {
                "q": self.config.search_query,
                "fq": self.config.search_filter_query,
                "start": start,
                "rows": rows,
            }
            payload = self._get_json(self.config.search_url, params=params)
            response_obj = payload.get("response") or {}
            if total_found is None:
                total_found = int(response_obj.get("numFound") or 0)

            docs = response_obj.get("docs") or []
            if not docs:
                break

            games: list[GameRecord] = []
            for doc in docs:
                record = parse_game_doc(doc)
                if record is not None:
                    games.append(record)

            yield total_found, start, games
            yielded_count += len(docs)
            start += len(docs)

            if start >= total_found:
                break
            if max_games is not None and yielded_count >= max_games:
                break
            if self.config.request_delay_seconds > 0:
                time.sleep(self.config.request_delay_seconds)

    def fetch_prices_batch(
        self, nsuids: list[str], now: datetime | None = None
    ) -> list[PriceInfo]:
        """Fetch EUR prices for a single batch of NSUIDs from api.ec.nintendo.com/v1/price."""
        clean_ids = [nsuid.strip() for nsuid in nsuids if nsuid and nsuid.strip()]
        if not clean_ids:
            return []

        params = {
            "country": self.config.price_country,
            "lang": self.config.price_lang,
            "ids": ",".join(clean_ids),
        }
        payload = self._get_json(self.config.price_url, params=params)
        entries = payload.get("prices") or []
        country = str(payload.get("country") or self.config.price_country).upper()

        results: list[PriceInfo] = []
        check_time = now or utc_now()
        for entry in entries:
            price = parse_price_entry(entry, country=country, now=check_time)
            if price is not None:
                results.append(price)
        return results
