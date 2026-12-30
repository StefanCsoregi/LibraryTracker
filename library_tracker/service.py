"""Refresh orchestration service tying together client, database, and locking."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import fcntl
import logging
from pathlib import Path
import time
from typing import Iterator

from .client import StoreApiError, StoreClient
from .config import AppConfig
from .database import GameDatabase
from .models import RefreshStats, utc_now
from .movie_library import (
    MovieDatabase,
    WatchmodeClient,
    load_api_key_from_oci,
)
from .tmdb import TMDBClient, load_tmdb_access_token_from_oci

logger = logging.getLogger(__name__)


def _timestamp_is_stale(value: str | None, *, max_age: timedelta) -> bool:
    """Return true when a stored UTC timestamp is missing or older than max_age."""
    if not value:
        return True
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - parsed.astimezone(timezone.utc) >= max_age
    except (TypeError, ValueError):
        return True


class RefreshAlreadyRunningError(RuntimeError):
    """Raised when another refresh holds the lock file."""


@contextmanager
def _refresh_lock(lock_path: Path) -> Iterator[None]:
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("w", encoding="utf-8") as lock_file:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RefreshAlreadyRunningError(
                f"Another refresh is currently running (lock: {lock_path})."
            ) from exc
        try:
            yield
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def is_refresh_running(config: AppConfig) -> bool:
    """Return whether another process currently holds the refresh lock."""
    lock_path = config.database.path.with_suffix(config.database.path.suffix + ".lock")
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_file = lock_path.open("w", encoding="utf-8")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_file.close()
    return False


def run_refresh(
    config: AppConfig,
    *,
    trigger_type: str = "manual",
    max_games: int | None = None,
    skip_prices: bool = False,
    client: StoreClient | None = None,
    db: GameDatabase | None = None,
) -> RefreshStats:
    """Execute one full refresh: fetch games, upsert into DB, fetch EUR prices, record run."""
    lock_path = config.database.path.with_suffix(config.database.path.suffix + ".lock")

    with _refresh_lock(lock_path):
        owns_db = db is None
        owns_client = client is None
        database = db or GameDatabase(config.database.path)
        refresh_settings = database.get_refresh_settings()
        try:
            backup_path = database.create_backup()
            logger.info("Created refresh database backup: %s", backup_path)
            api_client = (client or StoreClient(config.api)) if refresh_settings["games"] else client
        except Exception:
            if owns_db:
                database.close()
            raise

        start_monotonic = time.monotonic()
        try:
            stats = database.start_refresh_run(
                trigger_type=trigger_type, started_at=utc_now()
            )
        except Exception:
            if owns_client and api_client is not None:
                api_client.close()
            if owns_db:
                database.close()
            raise
        logger.info(
            "Starting store refresh (run_id=%s, trigger=%s, country=%s, max_games=%s, skip_prices=%s)",
            stats.run_id,
            trigger_type,
            config.api.price_country,
            max_games,
            skip_prices,
        )

        fetched_nsuids: list[str] = []
        seen_nsuids: set[str] = set()
        catalog_fs_ids: set[str] = set()
        available_fs_ids: set[str] = set()
        errors: list[str] = []

        try:
            # Step 0: Refresh Watchmode before the Nintendo catalogue.
            # A country is reconciled only after every List Titles page and every title detail
            # request (including regional streaming sources) has completed successfully.
            movie_cfg = config.movie_api
            movie_refresh_success = bool(movie_cfg.countries)
            if refresh_settings["movies"] and movie_cfg.enabled:
                if not movie_cfg.api_key_secret_ocid:
                    msg = (
                        "Watchmode refresh skipped: configure "
                        "watchmode.api_key_secret_ocid or "
                        "LIBRARY_TRACKER_WATCHMODE_API_SECRET_OCID."
                    )
                    movie_refresh_success = False
                    errors.append(msg)
                    database.record_refresh_error(
                        run_id=stats.run_id, stage="watchmode",
                        message=msg, details="No OCI Vault secret OCID configured.",
                    )
                    logger.warning(msg)
                else:
                    movie_db = MovieDatabase(config.database.path)
                    movie_client = None
                    tmdb_client = None
                    try:
                        api_key = load_api_key_from_oci(movie_cfg.api_key_secret_ocid)
                        movie_client = WatchmodeClient(
                            api_key,
                            base_url=movie_cfg.base_url,
                            timeout=movie_cfg.request_timeout_seconds,
                            max_retries=movie_cfg.max_retries,
                            retry_backoff=movie_cfg.retry_backoff_seconds,
                            request_delay=movie_cfg.request_delay_seconds,
                        )
                        tmdb_cfg = config.tmdb
                        if tmdb_cfg.enabled:
                            try:
                                if not tmdb_cfg.access_token_secret_ocid:
                                    raise ValueError(
                                        "TMDB enrichment is enabled but no API Read Access Token secret is configured. "
                                        "Set tmdb.access_token_secret_ocid or "
                                        "LIBRARY_TRACKER_TMDB_API_READ_ACCESS_TOKEN_SECRET_OCID."
                                    )
                                token = load_tmdb_access_token_from_oci(tmdb_cfg.access_token_secret_ocid)
                                tmdb_client = TMDBClient(
                                    token,
                                    base_url=tmdb_cfg.base_url,
                                    language=tmdb_cfg.language,
                                    timeout=tmdb_cfg.request_timeout_seconds,
                                    max_retries=tmdb_cfg.max_retries,
                                    retry_backoff=tmdb_cfg.retry_backoff_seconds,
                                    request_delay=tmdb_cfg.request_delay_seconds,
                                )
                            except Exception as tmdb_init_exc:
                                msg = f"TMDB enrichment initialization failed; Watchmode refresh will continue: {tmdb_init_exc}"
                                errors.append(msg)
                                database.record_refresh_error(
                                    run_id=stats.run_id, stage="tmdb",
                                    message=msg, details="TMDB enrichment was skipped; Watchmode refresh will continue.",
                                )
                                logger.exception(msg)
                        for country in movie_cfg.countries:
                            try:
                                country_shows = movie_client.fetch_country_shows(
                                    country, movie_cfg.providers,
                                    include_details=database.get_watchmode_details_enabled(),
                                    include_sources=database.get_watchmode_sources_enabled(),
                                )
                                if tmdb_client is not None:
                                    cached = movie_db.get_tmdb_refresh_state(
                                        [str(show["id"]) for show in country_shows]
                                    )
                                    metadata_age = timedelta(days=tmdb_cfg.metadata_refresh_days)
                                    provider_age = timedelta(hours=tmdb_cfg.availability_refresh_hours)
                                    tmdb_errors: list[str] = []
                                    for show in country_shows:
                                        state = cached.get(str(show["id"]), {})
                                        if not show.get("tmdbId") and state.get("tmdb_id"):
                                            show["tmdbId"] = state["tmdb_id"]
                                        if not show.get("imdbId") and state.get("imdb_id"):
                                            show["imdbId"] = state["imdb_id"]
                                        refresh_metadata = _timestamp_is_stale(
                                            state.get("tmdb_metadata_checked_at"), max_age=metadata_age
                                        )
                                        refresh_providers = _timestamp_is_stale(
                                            state.get("tmdb_provider_availability_checked_at"), max_age=provider_age
                                        )
                                        if not refresh_metadata and not refresh_providers:
                                            continue
                                        try:
                                            enriched = tmdb_client.enrich_show(
                                                show,
                                                country=country,
                                                include_metadata=refresh_metadata,
                                                include_providers=refresh_providers,
                                            )
                                            show.update(enriched)
                                            if enriched.get("tmdbEnrichmentErrors"):
                                                tmdb_errors.extend(
                                                    f"{show.get('title')}: {message}"
                                                    for message in enriched["tmdbEnrichmentErrors"]
                                                )
                                        except Exception as tmdb_exc:
                                            tmdb_errors.append(f"{show.get('title')}: {tmdb_exc}")
                                            logger.warning(
                                                "TMDB enrichment failed for %s (%s): %s",
                                                show.get("title"), show.get("id"), tmdb_exc,
                                            )
                                        if tmdb_client.request_delay:
                                            time.sleep(tmdb_client.request_delay)
                                    if tmdb_errors:
                                        sample = "; ".join(tmdb_errors[:5])
                                        msg = (
                                            f"TMDB enrichment failed for {len(tmdb_errors)} title(s) "
                                            f"in {country.upper()}; existing cached metadata was preserved. "
                                            f"Examples: {sample}"
                                        )
                                        errors.append(msg)
                                        database.record_refresh_error(
                                            run_id=stats.run_id, stage=f"tmdb:{country}",
                                            message=msg,
                                            details="TMDB enrichment failures do not block the Watchmode catalogue snapshot.",
                                        )
                                added_shows, updated_shows = movie_db.refresh_country(
                                    country, list(movie_cfg.providers), country_shows,
                                    clear_legacy_library_once=True,
                                )
                                logger.info(
                                    "Watchmode country=%s completed: fetched=%d added=%d updated=%d",
                                    country, len(country_shows), added_shows, updated_shows,
                                )
                            except Exception as exc:
                                msg = f"Watchmode refresh failed for country {country}: {exc}"
                                movie_refresh_success = False
                                errors.append(msg)
                                database.record_refresh_error(
                                    run_id=stats.run_id,
                                    stage=f"watchmode:{country}",
                                    message=msg,
                                    details="Country availability was left unchanged because the Watchmode snapshot was incomplete.",
                                )
                                logger.exception(msg)
                    except Exception as exc:
                        msg = f"Watchmode API initialization failed: {exc}"
                        movie_refresh_success = False
                        errors.append(msg)
                        database.record_refresh_error(
                            run_id=stats.run_id, stage="watchmode",
                            message=msg, details="Nintendo catalogue refresh will continue.",
                        )
                        logger.exception(msg)
                    finally:
                        if movie_client is not None:
                            movie_client.close()
                        if tmdb_client is not None:
                            tmdb_client.close()
                        movie_db.close()
                if movie_refresh_success:
                    completed_at = utc_now().isoformat().replace("+00:00", "Z")
                    database.set_metadata("last_movies_refresh_at", completed_at)
                    stats.movies_refreshed = True

            if refresh_settings["games"]:
                # Step 1: Paginate through Nintendo search endpoint and upsert page by page (low memory usage)
                for total_found, page_start, games_page in api_client.iter_game_pages(
                    max_games=max_games
                ):
                    stats.total_found = total_found
                    stats.games_fetched += len(games_page)
                    added, updated = database.upsert_games(games_page)
                    stats.games_added += added
                    stats.games_updated += updated
    
                    for game in games_page:
                        catalog_fs_ids.add(game.fs_id)
                        if game.eshop_removed is not True:
                            available_fs_ids.add(game.fs_id)
                        if game.nsuid and game.nsuid not in seen_nsuids:
                            seen_nsuids.add(game.nsuid)
                            fetched_nsuids.append(game.nsuid)
    
                    logger.info(
                        "Fetched page start=%d (%d games); progress=%d/%d (added=%d, updated=%d)",
                        page_start,
                        len(games_page),
                        stats.games_fetched,
                        total_found,
                        stats.games_added,
                        stats.games_updated,
                    )
    
                if (
                    max_games is None
                    and stats.total_found > 0
                    and len(catalog_fs_ids) == stats.total_found
                ):
                    changed = database.reconcile_catalog_availability(available_fs_ids)
                    if changed:
                        logger.info(
                            "Marked %d catalog game(s) unavailable", changed
                        )
    
                # Clear any stale active discounts whose end_datetime has already passed
                expired_count = database.expire_stale_discounts()
                if expired_count:
                    logger.info("Expired %d stale active discount(s)", expired_count)
    
                # Step 2: Fetch prices in EUR in batches from api.ec.nintendo.com/v1/price
                if not skip_prices and fetched_nsuids:
                    stats.prices_requested = len(fetched_nsuids)
                    batch_size = config.api.price_batch_size
                    total_batches = (len(fetched_nsuids) + batch_size - 1) // batch_size
    
                    for batch_idx in range(0, len(fetched_nsuids), batch_size):
                        batch = fetched_nsuids[batch_idx : batch_idx + batch_size]
                        batch_num = (batch_idx // batch_size) + 1
                        try:
                            prices = api_client.fetch_prices_batch(batch)
                            updated_rows, not_found = database.update_prices(
                                prices,
                                queried_nsuids=batch,
                                country=config.api.price_country,
                            )
                            stats.prices_updated += updated_rows
                            stats.prices_not_found += not_found
                        except StoreApiError as exc:
                            stats.prices_errors += 1
                            msg = f"Price batch {batch_num}/{total_batches} failed: {exc}"
                            errors.append(msg)
                            database.record_refresh_error(
                                run_id=stats.run_id,
                                stage="pricing",
                                message=msg,
                                details=f"NSUIDs: {','.join(batch[:10])}{'...' if len(batch) > 10 else ''}",
                            )
                            logger.error(msg)
    
                        if batch_num % 25 == 0 or batch_num == total_batches:
                            logger.info(
                                "Price batch %d/%d complete (updated=%d, not_found=%d, errors=%d)",
                                batch_num,
                                total_batches,
                                stats.prices_updated,
                                stats.prices_not_found,
                                stats.prices_errors,
                            )
    
                        if (
                            batch_num < total_batches
                            and config.api.request_delay_seconds > 0
                        ):
                            time.sleep(config.api.request_delay_seconds)
    
                # Record the Games timestamp only after the complete Games refresh
                # workflow (catalogue and optional pricing) has finished.
                completed_at = utc_now().isoformat().replace("+00:00", "Z")
                database.set_metadata("last_games_refresh_at", completed_at)
                stats.games_refreshed = True

            stats.status = "partial" if errors else "success"
            if errors:
                stats.error_message = "; ".join(errors[:5])

        except Exception as exc:
            stats.status = "failed"
            stats.error_message = str(exc)
            database.record_refresh_error(
                run_id=stats.run_id,
                stage="refresh",
                message=str(exc),
                details=f"Fetched {stats.games_fetched} games before failure.",
            )
            logger.exception("Refresh run %s failed: %s", stats.run_id, exc)
            raise
        finally:
            stats.duration_seconds = round(time.monotonic() - start_monotonic, 2)
            database.finish_refresh_run(stats, finished_at=utc_now())
            logger.info(
                "Finished refresh run %s status=%s duration=%.2fs added=%d updated=%d prices_updated=%d errors=%d",
                stats.run_id,
                stats.status,
                stats.duration_seconds,
                stats.games_added,
                stats.games_updated,
                stats.prices_updated,
                stats.prices_errors,
            )
            if owns_client and api_client is not None:
                api_client.close()
            if owns_db:
                database.close()

        return stats
