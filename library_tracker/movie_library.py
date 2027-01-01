"""Watchmode movie and series catalogue ingestion and persistence.

The API returns one record per movie or series. Season/episode granularity is
intentionally not requested so series remain a single library item.
"""
from __future__ import annotations

import base64
import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

logger = logging.getLogger(__name__)


class MovieApiError(RuntimeError):
    """Raised when a Watchmode request or pagination is incomplete."""


def load_api_key_from_oci(secret_ocid: str) -> str:
    """Load a Watchmode API key from an OCI Vault secret containing JSON or plain text."""
    if not secret_ocid.strip():
        raise ValueError("Watchmode API secret OCID must not be empty.")
    import oci

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    client = oci.secrets.SecretsClient(config={}, signer=signer)
    try:
        response = client.get_secret_bundle(secret_id=secret_ocid, stage="CURRENT")
    except oci.exceptions.ServiceError as exc:
        raise RuntimeError(
            f"Unable to read Watchmode API secret (HTTP {exc.status}, {exc.code})."
        ) from exc
    encoded = response.data.secret_bundle_content.content
    try:
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Watchmode Vault secret must be UTF-8 text.") from exc
    try:
        payload = json.loads(decoded)
    except json.JSONDecodeError:
        payload = decoded
    if isinstance(payload, dict):
        key = payload.get("api_key") or payload.get("key") or payload.get("secret")
    else:
        key = payload
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Watchmode Vault secret must contain a non-empty api_key.")
    return key.strip()


def _normalize_provider_name(value: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]", "", value.casefold())


class WatchmodeClient:
    """HTTP client for the Watchmode v1 catalog and streaming availability API."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        timeout: int,
        max_retries: int,
        retry_backoff: float,
        request_delay: float,
        page_size: int,
        user_agent: str,
        provider_aliases: dict[str, Iterable[str]],
        session: requests.Session | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Watchmode API key is required.")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.request_delay = request_delay
        self.page_size = page_size
        self.provider_aliases = {
            _normalize_provider_name(provider): {
                _normalize_provider_name(alias) for alias in aliases
            }
            for provider, aliases in provider_aliases.items()
        }
        self.session = session or requests.Session()
        self.session.headers.update({
            "X-API-Key": api_key.strip(),
            "Accept": "application/json",
            "User-Agent": user_agent,
        })

    def close(self) -> None:
        self.session.close()

    def _get_json(self, path: str, params: dict[str, Any]) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    f"{self.base_url}{path}", params=params, timeout=self.timeout
                )
                if response.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        wait = max(0.0, float(retry_after)) if retry_after else (
                            self.retry_backoff * (2 ** attempt)
                        )
                    except (TypeError, ValueError):
                        wait = self.retry_backoff * (2 ** attempt)
                    time.sleep(wait)
                    continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, (dict, list)):
                    raise MovieApiError("Watchmode returned a non-object/non-array JSON response.")
                if isinstance(payload, dict) and payload.get("success") is False:
                    raise MovieApiError(
                        str(payload.get("statusMessage") or payload.get("errorMessage") or "Watchmode request failed.")
                    )
                return payload
            except (requests.RequestException, ValueError, MovieApiError) as exc:
                last_error = exc
                if attempt < self.max_retries and not isinstance(exc, MovieApiError):
                    time.sleep(self.retry_backoff * (2 ** attempt))
                    continue
                break
        raise MovieApiError(
            f"Failed GET {path} after {self.max_retries + 1} attempts: {last_error}"
        ) from last_error

    def _resolve_provider_ids(
        self, country: str, providers: Iterable[str]
    ) -> tuple[list[int], list[str]]:
        payload = self._get_json("/sources/", {"regions": country.upper()})
        if not isinstance(payload, list):
            raise MovieApiError("Watchmode /sources response is not an array.")

        requested = list(dict.fromkeys(str(item).strip() for item in providers if str(item).strip()))
        matches: dict[str, list[int]] = {item: [] for item in requested}
        for source in payload:
            if not isinstance(source, dict) or not isinstance(source.get("id"), int):
                continue
            source_name = _normalize_provider_name(str(source.get("name") or ""))
            for provider in requested:
                normalized = _normalize_provider_name(provider)
                aliases = self.provider_aliases.get(normalized, {normalized})
                if source_name in aliases:
                    matches[provider].append(int(source["id"]))

        source_ids = sorted({source_id for ids in matches.values() for source_id in ids})
        if not source_ids:
            raise MovieApiError(
                f"None of the configured streaming providers are available in Watchmode for {country.upper()}: "
                + ", ".join(requested)
            )
        missing = [provider for provider, ids in matches.items() if not ids]
        if missing:
            logger.warning(
                "Watchmode does not list these configured providers for %s; continuing with the matched providers: %s",
                country.upper(), ", ".join(missing),
            )
        return source_ids, [provider for provider, ids in matches.items() if ids]

    def iter_country_title_pages(
        self, country: str, source_ids: list[int],
        cancel_check: Callable[[], None] | None = None,
    ):
        """Yield every Watchmode List Titles page; fail rather than accept a truncated snapshot."""
        page = 1
        total_pages: int | None = None
        logger.info(
            "Watchmode pagination started for %s: %d streaming source(s), page size %d.",
            country.upper(), len(source_ids), self.page_size,
        )
        while total_pages is None or page <= total_pages:
            if cancel_check is not None:
                cancel_check()
            logger.info(
                "Fetching Watchmode catalogue page %d%s for %s.",
                page,
                f"/{total_pages}" if total_pages is not None else "",
                country.upper(),
            )
            payload = self._get_json("/list-titles/", {
                "regions": country.upper(),
                "types": "movie,tv_series,tv_miniseries,tv_movie,short_film",
                "source_ids": ",".join(str(item) for item in source_ids),
                "page": page,
                "limit": self.page_size,
            })
            if not isinstance(payload, dict) or not isinstance(payload.get("titles"), list):
                raise MovieApiError("Watchmode /list-titles response is missing the titles array.")
            reported_page = payload.get("page")
            reported_total = payload.get("total_pages")
            if reported_page != page:
                raise MovieApiError(
                    f"Watchmode pagination returned page {reported_page!r} while page {page} was requested."
                )
            if not isinstance(reported_total, int) or reported_total < 0:
                raise MovieApiError("Watchmode /list-titles response is missing a valid total_pages value.")
            if reported_total == 0:
                if page != 1 or payload["titles"]:
                    raise MovieApiError("Watchmode returned an inconsistent empty pagination result.")
                yield []
                return
            if total_pages is None:
                total_pages = reported_total
                logger.info(
                    "Watchmode reports %d catalogue page(s) for %s.",
                    total_pages, country.upper(),
                )
            elif reported_total != total_pages:
                raise MovieApiError("Watchmode total_pages changed during pagination.")
            logger.info(
                "Received Watchmode catalogue page %d/%d for %s: %d title record(s).",
                page, total_pages, country.upper(), len(payload["titles"]),
            )
            yield payload["titles"]
            if page < total_pages and self.request_delay:
                time.sleep(self.request_delay)
            page += 1

    def fetch_country_shows(
        self,
        country: str,
        providers: Iterable[str],
        cancel_check: Callable[[], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Fetch the Romanian Watchmode catalogue using List Titles only.

        Per-title details and source lookups are deliberately not used. TMDB
        enriches new library entries and refreshes provider availability.
        """
        if cancel_check is not None:
            cancel_check()
        source_ids, matched_providers = self._resolve_provider_ids(country, providers)
        logger.info(
            "Resolved Watchmode streaming sources for %s: %s (configured providers matched: %s).",
            country.upper(),
            ", ".join(str(source_id) for source_id in source_ids),
            ", ".join(matched_providers) or "none",
        )
        if cancel_check is not None:
            cancel_check()
        title_records: dict[int, dict[str, Any]] = {}
        for page in self.iter_country_title_pages(country, source_ids, cancel_check=cancel_check):
            for item in page:
                if not isinstance(item, dict) or not isinstance(item.get("id"), int):
                    raise MovieApiError("Watchmode returned a title without a valid numeric id.")
                title_records[int(item["id"])] = item
        logger.info(
            "Finished Watchmode pagination for %s: %d unique title(s) received.",
            country.upper(), len(title_records),
        )

        shows: list[dict[str, Any]] = []
        for title_id, listed_title in title_records.items():
            title_type = str(listed_title.get("type") or "")
            show_type = "movie" if title_type in {"movie", "tv_movie", "short_film"} else "series"
            poster = listed_title.get("poster")
            image_set = {
                "verticalPoster": poster,
                "horizontalPoster": listed_title.get("backdrop"),
            }
            genres = listed_title.get("genre_names") or []
            if not isinstance(genres, list):
                genres = []
            shows.append({
                "id": f"watchmode:{title_id}",
                "showType": show_type,
                "title": listed_title.get("title") or f"Watchmode {title_id}",
                "releaseYear": listed_title.get("year"),
                "firstAirYear": listed_title.get("year"),
                "lastAirYear": listed_title.get("end_year"),
                "genres": genres,
                "imageSet": image_set,
                "streamingOptions": {},
                "watchmodeType": title_type,
                "watchmodeId": title_id,
                "imdbId": listed_title.get("imdb_id"),
                "tmdbId": listed_title.get("tmdb_id"),
                "matchedProviders": matched_providers,
            })
        return shows

# Backwards-compatible import name for any external scripts using the previous class.
MovieOfTheNightClient = WatchmodeClient


class MovieDatabase:
    """Movie/series storage sharing the application's SQLite database file."""

    def __init__(self, db_path: str | Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 30000")
        self.conn.create_function("normalize_age_rating", 1, self._normalize_age_rating)
        self.init_schema()

    def close(self) -> None:
        self.conn.close()

    def init_schema(self) -> None:
        with self.conn:
            self.conn.executescript("""
                CREATE TABLE IF NOT EXISTS shows (
                    show_id TEXT PRIMARY KEY,
                    show_type TEXT NOT NULL CHECK(show_type IN ('movie', 'series')),
                    title TEXT NOT NULL,
                    original_title TEXT,
                    overview TEXT,
                    release_year INTEGER,
                    first_air_year INTEGER,
                    last_air_year INTEGER,
                    runtime INTEGER,
                    genres_json TEXT NOT NULL DEFAULT '[]',
                    image_set_json TEXT NOT NULL DEFAULT '{}',
                    streaming_options_json TEXT NOT NULL DEFAULT '{}',
                    raw_json TEXT NOT NULL DEFAULT '{}',
                    tmdb_id INTEGER,
                    imdb_id TEXT,
                    release_date TEXT,
                    first_air_date TEXT,
                    last_air_date TEXT,
                    status TEXT,
                    original_language TEXT,
                    spoken_languages_json TEXT,
                    vote_average REAL,
                    vote_count INTEGER,
                    episode_runtime_json TEXT,
                    posters_json TEXT,
                    videos_json TEXT,
                    age_ratings_json TEXT,
                    seasons_json TEXT,
                    tmdb_metadata_checked_at TEXT,
                    tmdb_provider_link TEXT,
                    tmdb_provider_categories_json TEXT,
                    tmdb_provider_availability_checked_at TEXT,
                    added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE INDEX IF NOT EXISTS idx_shows_title ON shows(title);
                CREATE INDEX IF NOT EXISTS idx_shows_type ON shows(show_type);
                CREATE TABLE IF NOT EXISTS show_availability (
                    show_id TEXT NOT NULL REFERENCES shows(show_id) ON DELETE CASCADE,
                    country TEXT NOT NULL,
                    is_available INTEGER NOT NULL DEFAULT 1,
                    catalogs_json TEXT NOT NULL DEFAULT '[]',
                    checked_at TEXT NOT NULL,
                    PRIMARY KEY(show_id, country)
                );
                CREATE INDEX IF NOT EXISTS idx_show_availability_country
                    ON show_availability(country, is_available);
                CREATE TABLE IF NOT EXISTS show_genres (
                    show_id TEXT NOT NULL,
                    genre_key TEXT NOT NULL,
                    PRIMARY KEY(show_id, genre_key)
                );
                CREATE INDEX IF NOT EXISTS idx_show_genres_lookup
                    ON show_genres(genre_key, show_id);
                CREATE TABLE IF NOT EXISTS show_providers (
                    show_id TEXT NOT NULL,
                    country TEXT NOT NULL,
                    provider_value TEXT NOT NULL,
                    PRIMARY KEY(show_id, country, provider_value)
                );
                CREATE INDEX IF NOT EXISTS idx_show_providers_lookup
                    ON show_providers(country, provider_value, show_id);
                CREATE TABLE IF NOT EXISTS show_age_ratings (
                    show_id TEXT NOT NULL,
                    country TEXT NOT NULL,
                    rating TEXT NOT NULL,
                    PRIMARY KEY(show_id, country, rating)
                );
                CREATE INDEX IF NOT EXISTS idx_show_age_ratings_lookup
                    ON show_age_ratings(country, rating, show_id);
                CREATE TABLE IF NOT EXISTS movie_library_migrations (
                    migration_key TEXT PRIMARY KEY,
                    applied_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS movie_filter_options (
                    country TEXT PRIMARY KEY,
                    options_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS library_action_types (
                    action TEXT PRIMARY KEY,
                    scope TEXT NOT NULL CHECK(scope IN ('global', 'user'))
                );
                INSERT OR IGNORE INTO library_action_types(action, scope) VALUES
                    ('Seen', 'global'),
                    ('Bought', 'global'),
                    ('Like', 'user'),
                    ('Dislike', 'user'),
                    ('Neutral', 'user'),
                    ('Save for later', 'user'),
                    ('Private like', 'user');
                CREATE TABLE IF NOT EXISTS library_item_actions (
                    item_type TEXT NOT NULL,
                    item_id TEXT NOT NULL,
                    scope TEXT NOT NULL CHECK(scope IN ('global', 'user')),
                    user_id TEXT NOT NULL DEFAULT '',
                    action TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(item_type, item_id, scope, user_id, action)
                );
                CREATE INDEX IF NOT EXISTS idx_library_actions_user
                    ON library_item_actions(item_type, user_id, action, is_active);
                CREATE INDEX IF NOT EXISTS idx_library_actions_global
                    ON library_item_actions(item_type, action, is_active);
            """)
            # Keep the Movies action vocabulary limited to the five supported actions.
            self.conn.execute("""
                DELETE FROM library_item_actions
                WHERE item_type='show'
                  AND action NOT IN ('Like', 'Private like', 'Dislike', 'Neutral', 'Save for later', 'Seen')
            """)
            self.conn.execute("""
                DELETE FROM library_action_types
                WHERE action NOT IN ('Like', 'Private like', 'Dislike', 'Neutral', 'Save for later', 'Seen')
            """)
            # Additive migrations keep existing SQLite databases intact.
            existing_columns = {
                row["name"] for row in self.conn.execute("PRAGMA table_info(shows)").fetchall()
            }
            for column, definition in {
                "tmdb_id": "INTEGER",
                "imdb_id": "TEXT",
                "release_date": "TEXT",
                "first_air_date": "TEXT",
                "last_air_date": "TEXT",
                "status": "TEXT",
                "original_language": "TEXT",
                "spoken_languages_json": "TEXT",
                "vote_average": "REAL",
                "vote_count": "INTEGER",
                "episode_runtime_json": "TEXT",
                "posters_json": "TEXT",
                "videos_json": "TEXT",
                "age_ratings_json": "TEXT",
                "seasons_json": "TEXT",
                "tmdb_metadata_checked_at": "TEXT",
                "tmdb_provider_link": "TEXT",
                "tmdb_provider_categories_json": "TEXT",
                "tmdb_provider_availability_checked_at": "TEXT",
            }.items():
                if column not in existing_columns:
                    self.conn.execute(f"ALTER TABLE shows ADD COLUMN {column} {definition}")

            # Build indexed filter data once for catalogues created before this migration.
            migration_key = "normalized_movie_filter_indexes_v1"
            migrated = self.conn.execute(
                "SELECT 1 FROM movie_library_migrations WHERE migration_key=?",
                (migration_key,),
            ).fetchone()
            if migrated is None:
                for row in self.conn.execute("SELECT show_id FROM shows").fetchall():
                    self._rebuild_show_filter_indexes(row["show_id"])
                from datetime import datetime, timezone
                applied_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
                self.conn.execute(
                    "INSERT INTO movie_library_migrations(migration_key, applied_at) VALUES (?, ?)",
                    (migration_key, applied_at),
                )

    @staticmethod
    def _json_value(value: Any, fallback: Any) -> Any:
        try:
            parsed = json.loads(value or "")
            return parsed
        except (TypeError, ValueError):
            return fallback

    def _rebuild_show_filter_indexes(self, show_id: str) -> None:
        """Refresh normalized, indexed filter values from the persisted show metadata."""
        row = self.conn.execute(
            "SELECT genres_json, streaming_options_json, age_ratings_json FROM shows WHERE show_id=?",
            (show_id,),
        ).fetchone()
        if row is None:
            return

        self.conn.execute("DELETE FROM show_genres WHERE show_id=?", (show_id,))
        self.conn.execute("DELETE FROM show_providers WHERE show_id=?", (show_id,))
        self.conn.execute("DELETE FROM show_age_ratings WHERE show_id=?", (show_id,))

        genres = self._json_value(row["genres_json"], [])
        genre_values = set()
        for genre in genres if isinstance(genres, list) else []:
            name = genre if isinstance(genre, str) else genre.get("name") if isinstance(genre, dict) else None
            if name is not None and str(name).strip():
                genre_values.add(str(name).strip().casefold())
        self.conn.executemany(
            "INSERT OR IGNORE INTO show_genres(show_id, genre_key) VALUES (?, ?)",
            [(show_id, value) for value in genre_values],
        )

        streaming = self._json_value(row["streaming_options_json"], {})
        provider_rows = set()
        if isinstance(streaming, dict):
            for country_key, options in streaming.items():
                if not isinstance(options, list):
                    continue
                for option in options:
                    service = option.get("service") if isinstance(option, dict) else None
                    if not isinstance(service, dict):
                        continue
                    value = service.get("id") or service.get("name")
                    if value is not None and str(value).strip():
                        provider_rows.add((str(country_key).lower(), str(value).strip()))
        self.conn.executemany(
            "INSERT OR IGNORE INTO show_providers(show_id, country, provider_value) VALUES (?, ?, ?)",
            [(show_id, country_key, value) for country_key, value in provider_rows],
        )

        age_rows = self._json_value(row["age_ratings_json"], [])
        rating_rows = set()
        for age_row in age_rows if isinstance(age_rows, list) else []:
            if not isinstance(age_row, dict) or not age_row.get("country"):
                continue
            country_key = str(age_row["country"]).lower()
            candidates = [age_row.get("rating")]
            releases = age_row.get("releases") or []
            if isinstance(releases, list):
                candidates.extend(
                    release.get("certification") for release in releases if isinstance(release, dict)
                )
            for candidate in candidates:
                normalized = self._normalize_age_rating(candidate)
                if normalized:
                    rating_rows.add((country_key, normalized))
        self.conn.executemany(
            "INSERT OR IGNORE INTO show_age_ratings(show_id, country, rating) VALUES (?, ?, ?)",
            [(show_id, country_key, rating) for country_key, rating in rating_rows],
        )

    def refresh_country(
        self, country: str, catalogs: list[str], shows: list[dict[str, Any]],
        *, clear_legacy_library_once: bool = False,
    ) -> tuple[int, int]:
        """Apply one fully fetched country snapshot atomically."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        country = country.lower()
        ids = [str(item["id"]) for item in shows]
        added = updated = 0
        with self.conn:
            # The first complete Watchmode snapshot replaces the old provider's catalogue
            # and its per-show actions. The marker and replacement are committed atomically.
            if clear_legacy_library_once:
                migration = self.conn.execute(
                    "SELECT 1 FROM movie_library_migrations WHERE migration_key=?",
                    ("watchmode_catalog_reset_v1",),
                ).fetchone()
                if migration is None:
                    self.conn.execute("DELETE FROM library_item_actions WHERE item_type='show'")
                    self.conn.execute("DELETE FROM show_availability")
                    self.conn.execute("DELETE FROM shows")
                    self.conn.execute(
                        "INSERT INTO movie_library_migrations(migration_key, applied_at) VALUES (?, ?)",
                        ("watchmode_catalog_reset_v1", now),
                    )
            # Upsert metadata first. Action rows are preserved after the one-time provider migration.
            for item in shows:
                show_id = str(item["id"])
                exists = self.conn.execute(
                    "SELECT 1 FROM shows WHERE show_id = ?", (show_id,)
                ).fetchone()
                added += int(exists is None)
                updated += int(exists is not None)
                image_set = item.get("imageSet") or {}
                if not any(value for value in image_set.values() if value):
                    image_set = {}
                streaming = item.get("streamingOptions") or {}
                genres = item.get("genres") or []
                provider_availability_fetched = bool(item.get("providerAvailabilityFetched"))
                if not provider_availability_fetched:
                    provider_availability_fetched = any(
                        isinstance(options, list) and options
                        for options in streaming.values()
                    )
                self.conn.execute("""
                    INSERT INTO shows (
                        show_id, show_type, title, original_title, overview,
                        release_year, first_air_year, last_air_year, runtime,
                        genres_json, image_set_json, streaming_options_json,
                        raw_json, tmdb_id, imdb_id, release_date, first_air_date,
                        last_air_date, status, original_language, spoken_languages_json,
                        vote_average, vote_count, episode_runtime_json, posters_json,
                        videos_json, age_ratings_json, seasons_json,
                        tmdb_metadata_checked_at, tmdb_provider_link,
                        tmdb_provider_categories_json, tmdb_provider_availability_checked_at,
                        added_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(show_id) DO UPDATE SET
                        show_type=excluded.show_type,
                        title=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                   THEN excluded.title ELSE shows.title END,
                        original_title=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                            THEN COALESCE(excluded.original_title, shows.original_title) ELSE shows.original_title END,
                        overview=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                      THEN COALESCE(excluded.overview, shows.overview) ELSE shows.overview END,
                        release_year=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                          THEN COALESCE(excluded.release_year, shows.release_year) ELSE shows.release_year END,
                        first_air_year=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                            THEN COALESCE(excluded.first_air_year, shows.first_air_year) ELSE shows.first_air_year END,
                        last_air_year=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                           THEN COALESCE(excluded.last_air_year, shows.last_air_year) ELSE shows.last_air_year END,
                        runtime=CASE WHEN excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL
                                     THEN COALESCE(excluded.runtime, shows.runtime) ELSE shows.runtime END,
                        genres_json=CASE WHEN (excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL)
                                              AND excluded.genres_json != '[]'
                                         THEN excluded.genres_json ELSE shows.genres_json END,
                        image_set_json=CASE WHEN (excluded.tmdb_metadata_checked_at IS NOT NULL OR shows.tmdb_metadata_checked_at IS NULL)
                                                 AND excluded.image_set_json != '{}'
                                            THEN excluded.image_set_json ELSE shows.image_set_json END,
                        streaming_options_json=CASE WHEN ? THEN excluded.streaming_options_json ELSE shows.streaming_options_json END,
                        raw_json=excluded.raw_json,
                        tmdb_id=COALESCE(excluded.tmdb_id, shows.tmdb_id),
                        imdb_id=COALESCE(excluded.imdb_id, shows.imdb_id),
                        release_date=COALESCE(excluded.release_date, shows.release_date),
                        first_air_date=COALESCE(excluded.first_air_date, shows.first_air_date),
                        last_air_date=COALESCE(excluded.last_air_date, shows.last_air_date),
                        status=COALESCE(excluded.status, shows.status),
                        original_language=COALESCE(excluded.original_language, shows.original_language),
                        spoken_languages_json=COALESCE(excluded.spoken_languages_json, shows.spoken_languages_json),
                        vote_average=COALESCE(excluded.vote_average, shows.vote_average),
                        vote_count=COALESCE(excluded.vote_count, shows.vote_count),
                        episode_runtime_json=COALESCE(excluded.episode_runtime_json, shows.episode_runtime_json),
                        posters_json=COALESCE(excluded.posters_json, shows.posters_json),
                        videos_json=COALESCE(excluded.videos_json, shows.videos_json),
                        age_ratings_json=COALESCE(excluded.age_ratings_json, shows.age_ratings_json),
                        seasons_json=COALESCE(excluded.seasons_json, shows.seasons_json),
                        tmdb_metadata_checked_at=COALESCE(excluded.tmdb_metadata_checked_at, shows.tmdb_metadata_checked_at),
                        tmdb_provider_link=CASE WHEN ? THEN excluded.tmdb_provider_link ELSE shows.tmdb_provider_link END,
                        tmdb_provider_categories_json=CASE WHEN ? THEN excluded.tmdb_provider_categories_json ELSE shows.tmdb_provider_categories_json END,
                        tmdb_provider_availability_checked_at=COALESCE(excluded.tmdb_provider_availability_checked_at, shows.tmdb_provider_availability_checked_at),
                        updated_at=excluded.updated_at
                """, (
                    show_id, item["showType"], item["title"], item.get("originalTitle"),
                    item.get("overview"), item.get("releaseYear"), item.get("firstAirYear"),
                    item.get("lastAirYear"), item.get("runtime"),
                    json.dumps(genres, ensure_ascii=False),
                    json.dumps(image_set, ensure_ascii=False),
                    json.dumps(streaming, ensure_ascii=False),
                    json.dumps(item, ensure_ascii=False),
                    item.get("tmdbId"), item.get("imdbId"), item.get("releaseDate"),
                    item.get("firstAirDate"), item.get("lastAirDate"), item.get("status"),
                    item.get("originalLanguage"),
                    json.dumps(item["spokenLanguages"], ensure_ascii=False) if "spokenLanguages" in item else None,
                    item.get("voteAverage"), item.get("voteCount"),
                    json.dumps(item["episodeRuntime"], ensure_ascii=False) if "episodeRuntime" in item else None,
                    json.dumps(item["posters"], ensure_ascii=False) if "posters" in item else None,
                    json.dumps(item["videos"], ensure_ascii=False) if "videos" in item else None,
                    json.dumps(item["ageRatings"], ensure_ascii=False) if "ageRatings" in item else None,
                    json.dumps(item["seasons"], ensure_ascii=False) if "seasons" in item else None,
                    item.get("tmdbMetadataCheckedAt"), item.get("tmdbProviderLink"),
                    json.dumps(item["tmdbProviderCategories"], ensure_ascii=False) if "tmdbProviderCategories" in item else None,
                    item.get("tmdbProviderAvailabilityCheckedAt"), now, now,
                    int(provider_availability_fetched), int(provider_availability_fetched),
                    int(provider_availability_fetched),
                ))
            # Keep indexed filter values in sync with the final persisted metadata. This
            # also preserves TMDB metadata when the Watchmode list-only response is sparse.
            for show_id in set(ids):
                self._rebuild_show_filter_indexes(show_id)

            # Only this country is reconciled, and only after all pages completed.
            self.conn.execute(
                "UPDATE show_availability SET is_available=0, checked_at=? WHERE country=?",
                (now, country),
            )
            for show_id in ids:
                self.conn.execute("""
                    INSERT INTO show_availability(show_id, country, is_available, catalogs_json, checked_at)
                    VALUES (?, ?, 1, ?, ?)
                    ON CONFLICT(show_id, country) DO UPDATE SET
                        is_available=1, catalogs_json=excluded.catalogs_json,
                        checked_at=excluded.checked_at
                """, (show_id, country, json.dumps(catalogs), now))
        return added, updated

    def update_tmdb_enrichment(self, shows: list[dict[str, Any]]) -> int:
        """Persist TMDB enrichment without reconciling Watchmode availability or user actions."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        updated = 0
        with self.conn:
            for item in shows:
                show_id = str(item["id"])
                metadata_fetched = bool(item.get("tmdbMetadataCheckedAt"))
                provider_fetched = bool(item.get("providerAvailabilityFetched"))
                metadata_value = lambda key: item.get(key) if metadata_fetched else None
                streaming = item.get("streamingOptions") if provider_fetched else None
                values = (
                    item.get("tmdbId"), item.get("imdbId"),
                    metadata_value("title"), metadata_value("originalTitle"),
                    metadata_value("overview"), metadata_value("releaseYear"),
                    metadata_value("firstAirYear"), metadata_value("lastAirYear"),
                    metadata_value("runtime"), metadata_value("releaseDate"),
                    metadata_value("firstAirDate"), metadata_value("lastAirDate"),
                    metadata_value("status"), metadata_value("originalLanguage"),
                    json.dumps(item["spokenLanguages"], ensure_ascii=False) if metadata_fetched and "spokenLanguages" in item else None,
                    item.get("voteAverage") if metadata_fetched else None,
                    item.get("voteCount") if metadata_fetched else None,
                    json.dumps(item["episodeRuntime"], ensure_ascii=False) if metadata_fetched and "episodeRuntime" in item else None,
                    json.dumps(item["posters"], ensure_ascii=False) if metadata_fetched and "posters" in item else None,
                    json.dumps(item["videos"], ensure_ascii=False) if metadata_fetched and "videos" in item else None,
                    json.dumps(item["ageRatings"], ensure_ascii=False) if metadata_fetched and "ageRatings" in item else None,
                    json.dumps(item["seasons"], ensure_ascii=False) if metadata_fetched and "seasons" in item else None,
                    item.get("tmdbMetadataCheckedAt"),
                    item.get("tmdbProviderLink") if provider_fetched else None,
                    json.dumps(item["tmdbProviderCategories"], ensure_ascii=False)
                        if provider_fetched and "tmdbProviderCategories" in item else None,
                    item.get("tmdbProviderAvailabilityCheckedAt"),
                    json.dumps(streaming, ensure_ascii=False) if streaming is not None else None,
                    json.dumps(item.get("imageSet"), ensure_ascii=False) if metadata_fetched and item.get("imageSet") is not None else None,
                    json.dumps(item.get("genres"), ensure_ascii=False) if metadata_fetched and item.get("genres") is not None else None,
                    json.dumps(item, ensure_ascii=False) if metadata_fetched or provider_fetched else None,
                    now, show_id,
                )
                cursor = self.conn.execute("""
                    UPDATE shows SET
                        tmdb_id=COALESCE(?, tmdb_id), imdb_id=COALESCE(?, imdb_id),
                        title=COALESCE(?, title), original_title=COALESCE(?, original_title),
                        overview=COALESCE(?, overview), release_year=COALESCE(?, release_year),
                        first_air_year=COALESCE(?, first_air_year), last_air_year=COALESCE(?, last_air_year),
                        runtime=COALESCE(?, runtime), release_date=COALESCE(?, release_date),
                        first_air_date=COALESCE(?, first_air_date), last_air_date=COALESCE(?, last_air_date),
                        status=COALESCE(?, status), original_language=COALESCE(?, original_language),
                        spoken_languages_json=COALESCE(?, spoken_languages_json),
                        vote_average=COALESCE(?, vote_average), vote_count=COALESCE(?, vote_count),
                        episode_runtime_json=COALESCE(?, episode_runtime_json),
                        posters_json=COALESCE(?, posters_json), videos_json=COALESCE(?, videos_json),
                        age_ratings_json=COALESCE(?, age_ratings_json), seasons_json=COALESCE(?, seasons_json),
                        tmdb_metadata_checked_at=COALESCE(?, tmdb_metadata_checked_at),
                        tmdb_provider_link=COALESCE(?, tmdb_provider_link),
                        tmdb_provider_categories_json=COALESCE(?, tmdb_provider_categories_json),
                        tmdb_provider_availability_checked_at=COALESCE(?, tmdb_provider_availability_checked_at),
                        streaming_options_json=COALESCE(?, streaming_options_json),
                        image_set_json=COALESCE(?, image_set_json), genres_json=COALESCE(?, genres_json),
                        raw_json=COALESCE(?, raw_json), updated_at=?
                    WHERE show_id=?
                """, values)
                updated += cursor.rowcount
                if cursor.rowcount:
                    self._rebuild_show_filter_indexes(show_id)
        return updated

    def get_country_shows(self, country: str) -> list[dict[str, Any]]:
        """Load the existing country catalogue for TMDB-only refreshes."""
        rows = self.conn.execute("""
            SELECT s.show_id, s.show_type, s.title, s.tmdb_id, s.imdb_id, s.raw_json
            FROM shows s
            JOIN show_availability a ON a.show_id = s.show_id
            WHERE a.country = ?
            ORDER BY s.title COLLATE NOCASE
        """, (country.lower(),)).fetchall()
        shows: list[dict[str, Any]] = []
        for row in rows:
            try:
                item = json.loads(row["raw_json"] or "{}")
            except (TypeError, ValueError):
                item = {}
            if not isinstance(item, dict):
                item = {}
            item.setdefault("id", row["show_id"])
            item.setdefault("showType", row["show_type"])
            item.setdefault("title", row["title"])
            item.setdefault("tmdbId", row["tmdb_id"])
            item.setdefault("imdbId", row["imdb_id"])
            shows.append(item)
        return shows

    def get_tmdb_identifiers(self, show_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Return locally stored TMDB and IMDb IDs for a set of shows."""
        result: dict[str, dict[str, Any]] = {}
        for offset in range(0, len(show_ids), 500):
            batch = show_ids[offset:offset + 500]
            if not batch:
                continue
            placeholders = ",".join("?" for _ in batch)
            rows = self.conn.execute(
                f"SELECT show_id, tmdb_id, imdb_id, tmdb_metadata_checked_at FROM shows WHERE show_id IN ({placeholders})",
                batch,
            ).fetchall()
            for row in rows:
                result[row["show_id"]] = dict(row)
        return result

    @staticmethod
    def _normalize_age_rating(value: Any) -> str:
        raw = str(value or "").strip().upper()
        compact = "".join(character for character in raw if character.isalnum())
        if compact == "UNRATED":
            return "Unrated"
        if compact == "AG":
            return "AG"
        if compact == "AP":
            return "AP"
        digits = "".join(character for character in raw if character.isdigit())
        if digits:
            return digits
        # Treat punctuation/spacing variants of alphabetic ratings as identical.
        return "".join(character for character in raw if character.isalnum())

    def _collect_filter_options(
        self, country: str = "ro", configured_providers: list[str] | tuple[str, ...] | None = None,
        provider_aliases: dict[str, tuple[str, ...] | list[str]] | None = None,
    ) -> dict[str, list[dict[str, str]]]:
        """Collect distinct genres, configured providers, and normalized regional age ratings."""
        country_key = country.lower()
        allowed: dict[str, str] = {}
        if configured_providers is not None:
            aliases = provider_aliases or {}
            for provider in configured_providers:
                key = "".join(ch for ch in str(provider).casefold() if ch.isalnum())
                allowed[key] = str(provider)
                for alias in aliases.get(provider, ()):
                    allowed["".join(ch for ch in str(alias).casefold() if ch.isalnum())] = str(provider)
        rows = self.conn.execute("""
            SELECT s.genres_json, s.streaming_options_json, s.age_ratings_json
            FROM shows s JOIN show_availability a ON a.show_id = s.show_id
            WHERE a.country = ?
        """, (country_key,)).fetchall()
        genres: dict[str, str] = {}
        providers: dict[str, dict[str, str]] = {}
        age_ratings: set[str] = set()
        has_unrated = False
        for row in rows:
            try:
                genre_rows = json.loads(row["genres_json"] or "[]")
            except (TypeError, ValueError):
                genre_rows = []
            for genre in genre_rows if isinstance(genre_rows, list) else []:
                name = genre if isinstance(genre, str) else genre.get("name") if isinstance(genre, dict) else None
                if name and str(name).strip():
                    cleaned = str(name).strip()
                    genres.setdefault(cleaned.casefold(), cleaned)
            try:
                streaming = json.loads(row["streaming_options_json"] or "{}")
            except (TypeError, ValueError):
                streaming = {}
            country_options = streaming.get(country_key, []) if isinstance(streaming, dict) else []
            for option in country_options if isinstance(country_options, list) else []:
                service = option.get("service") if isinstance(option, dict) else None
                if not isinstance(service, dict):
                    continue
                name = str(service.get("name") or service.get("id") or "").strip()
                if not name:
                    continue
                raw_names = [name, str(service.get("id") or "")]
                normalized = ["".join(ch for ch in value.casefold() if ch.isalnum()) for value in raw_names]
                configured = next((allowed[value] for value in normalized if value in allowed), None) if configured_providers is not None else name
                if not configured:
                    continue
                value = str(service.get("id") or configured)
                providers.setdefault(value, {"value": value, "name": name, "logo": str(service.get("logo") or "")})
                if not providers[value]["logo"] and service.get("logo"):
                    providers[value]["logo"] = str(service["logo"])
            try:
                age_rows = json.loads(row["age_ratings_json"] or "[]")
            except (TypeError, ValueError):
                age_rows = []
            regional_ratings: set[str] = set()
            for age_row in age_rows if isinstance(age_rows, list) else []:
                if not isinstance(age_row, dict) or str(age_row.get("country") or "").upper() != country_key.upper():
                    continue
                if age_row.get("rating"):
                    regional_ratings.add(self._normalize_age_rating(age_row["rating"]))
                for release in age_row.get("releases") or []:
                    if isinstance(release, dict) and release.get("certification"):
                        regional_ratings.add(self._normalize_age_rating(release["certification"]))
            if regional_ratings:
                age_ratings.update(regional_ratings)
            else:
                has_unrated = True
        if has_unrated:
            age_ratings.add("Unrated")
        return {
            "genres": [{"value": value, "name": value} for value in sorted(genres.values(), key=str.casefold)],
            "providers": sorted(providers.values(), key=lambda item: item["name"].casefold()),
            "age_ratings": [{"value": value, "name": value} for value in sorted(age_ratings, key=lambda value: (value == "Unrated", value.casefold()))],
        }

    def _save_filter_options(
        self, country: str, options: dict[str, list[dict[str, str]]]
    ) -> None:
        """Persist the computed filter options for a country."""
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with self.conn:
            self.conn.execute(
                """INSERT INTO movie_filter_options(country, options_json, updated_at)
                   VALUES (?, ?, ?)
                   ON CONFLICT(country) DO UPDATE SET options_json=excluded.options_json,
                       updated_at=excluded.updated_at""",
                (country.lower(), json.dumps(options, ensure_ascii=False), now),
            )

    def refresh_filter_options(
        self, country: str, configured_providers: list[str] | tuple[str, ...],
        provider_aliases: dict[str, tuple[str, ...] | list[str]] | None = None,
    ) -> None:
        """Rebuild and persist distinct filter options after a catalogue refresh."""
        options = self._collect_filter_options(country, configured_providers, provider_aliases)
        self._save_filter_options(country, options)

    def get_filter_options(
        self, country: str = "ro", configured_providers: list[str] | tuple[str, ...] | None = None,
        provider_aliases: dict[str, tuple[str, ...] | list[str]] | None = None,
    ) -> dict[str, list[dict[str, str]]]:
        started = time.perf_counter()
        row = self.conn.execute(
            "SELECT options_json FROM movie_filter_options WHERE country=?", (country.lower(),)
        ).fetchone()
        if row:
            try:
                cached = json.loads(row["options_json"])
                if isinstance(cached, dict):
                    logger.info(
                        "Movies filter options: country=%s source=cache duration_ms=%.1f",
                        country.lower(), (time.perf_counter() - started) * 1000,
                    )
                    return cached
            except (TypeError, ValueError):
                logger.warning(
                    "Movies filter options cache is invalid for country=%s; rebuilding it.",
                    country.lower(),
                )

        options = self._collect_filter_options(country, configured_providers, provider_aliases)
        self._save_filter_options(country, options)
        logger.info(
            "Movies filter options: country=%s source=rebuilt duration_ms=%.1f",
            country.lower(), (time.perf_counter() - started) * 1000,
        )
        return options

    def search_shows(
        self, *, query: str = "", show_type: str = "", country: str = "ro",
        availability: str = "all", action: str = "", user_id: str = "", page: int = 1,
        page_size: int = 30, show_types: list[str] | None = None,
        availabilities: list[str] | None = None, actions: list[str] | None = None,
        genres: list[str] | None = None, providers: list[str] | None = None,
        age_ratings: list[str] | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses = ["a.country = ?"]
        params: list[Any] = [country.lower()]
        if query.strip():
            clauses.append("LOWER(s.title) LIKE ?")
            params.append(f"%{query.strip().lower()}%")

        selected_types = show_types if show_types is not None else ([show_type] if show_type in {"movie", "series"} else None)
        if selected_types is not None:
            selected_types = [value for value in selected_types if value in {"movie", "series"}]
            if not selected_types:
                clauses.append("0")
            else:
                clauses.append("s.show_type IN (" + ",".join("?" for _ in selected_types) + ")")
                params.extend(selected_types)

        selected_availability = availabilities if availabilities is not None else (
            [availability] if availability in {"available", "unavailable"} else ["available", "unavailable"]
        )
        selected_availability = [value for value in selected_availability if value in {"available", "unavailable"}]
        if not selected_availability:
            clauses.append("0")
        elif len(selected_availability) == 1:
            clauses.append("a.is_available = ?")
            params.append(1 if selected_availability[0] == "available" else 0)

        selected_actions = actions if actions is not None else ([action] if action else None)
        if selected_actions is not None:
            action_parts: list[str] = []
            actual_actions = [value for value in selected_actions if value not in {"", "none", "No action"}]
            if "none" in selected_actions or "No action" in selected_actions:
                action_parts.append("""NOT EXISTS (
                    SELECT 1 FROM library_item_actions x
                    WHERE x.item_type='show' AND x.item_id=s.show_id AND x.is_active=1
                      AND (x.scope='global' OR (x.scope='user' AND x.user_id=?))
                )""")
                params.append(user_id)
            if actual_actions:
                action_parts.append("""EXISTS (
                    SELECT 1 FROM library_item_actions x
                    WHERE x.item_type='show' AND x.item_id=s.show_id
                      AND x.action IN (""" + ",".join("?" for _ in actual_actions) + """)
                      AND x.is_active=1
                      AND (x.scope='global' OR (x.scope='user' AND x.user_id=?))
                )""")
                params.extend(actual_actions)
                params.append(user_id)
            clauses.append("(" + " OR ".join(action_parts) + ")" if action_parts else "0")

        if genres is not None:
            if not genres:
                clauses.append("0")
            else:
                clauses.append("""EXISTS (
                    SELECT 1 FROM show_genres genre
                    WHERE genre.show_id=s.show_id
                      AND genre.genre_key IN (""" + ",".join("?" for _ in genres) + """)
                )""")
                params.extend([str(value).strip().casefold() for value in genres])

        if providers is not None:
            if not providers:
                clauses.append("0")
            else:
                clauses.append("""EXISTS (
                    SELECT 1 FROM show_providers provider
                    WHERE provider.show_id=s.show_id AND provider.country=?
                      AND provider.provider_value IN (""" + ",".join("?" for _ in providers) + """)
                )""")
                params.append(country.lower())
                params.extend([str(value) for value in providers])

        if age_ratings is not None:
            if not age_ratings:
                clauses.append("0")
            else:
                rating_values = [
                    self._normalize_age_rating(value)
                    for value in age_ratings if value != "Unrated"
                ]
                rating_values = [value for value in rating_values if value]
                rating_parts: list[str] = []
                if rating_values:
                    rating_parts.append("""EXISTS (
                        SELECT 1 FROM show_age_ratings age
                        WHERE age.show_id=s.show_id AND age.country=?
                          AND age.rating IN (""" + ",".join("?" for _ in rating_values) + """)
                    )""")
                    params.append(country.lower())
                    params.extend(rating_values)
                if "Unrated" in age_ratings:
                    # Include both titles with no rating record and titles whose
                    # source explicitly supplies an Unrated certification.
                    rating_parts.append("""(
                        NOT EXISTS (
                            SELECT 1 FROM show_age_ratings age
                            WHERE age.show_id=s.show_id AND age.country=?
                        )
                        OR EXISTS (
                            SELECT 1 FROM show_age_ratings age
                            WHERE age.show_id=s.show_id AND age.country=? AND age.rating='Unrated'
                        )
                    )""")
                    params.extend([country.lower(), country.lower()])
                clauses.append("(" + " OR ".join(rating_parts) + ")" if rating_parts else "0")

        where = " AND ".join(clauses)
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        count_started = time.perf_counter()
        total = self.conn.execute(
            f"SELECT COUNT(*) FROM shows s JOIN show_availability a ON a.show_id=s.show_id WHERE {where}",
            params,
        ).fetchone()[0]
        count_ms = (time.perf_counter() - count_started) * 1000

        page_started = time.perf_counter()
        rows = self.conn.execute(f"""
            SELECT s.show_id, s.show_type, s.title, s.original_title, s.overview,
                   s.release_year, s.first_air_year, s.last_air_year, s.runtime,
                   s.genres_json, s.image_set_json, s.streaming_options_json,
                   s.tmdb_id, s.age_ratings_json,
                   a.country, a.is_available,
                   (SELECT json_group_array(json_object('action', x.action, 'scope', x.scope))
                    FROM library_item_actions x
                    WHERE x.item_type='show' AND x.item_id=s.show_id AND x.is_active=1
                      AND (x.scope='global' OR (x.scope='user' AND x.user_id=?))
                   ) AS actions_json
            FROM shows s JOIN show_availability a ON a.show_id=s.show_id
            WHERE {where}
            ORDER BY s.title COLLATE NOCASE
            LIMIT ? OFFSET ?
        """, [user_id, *params, page_size, (page - 1) * page_size]).fetchall()
        page_ms = (time.perf_counter() - page_started) * 1000
        logger.info(
            "Movies database search timing: country=%s page=%d page_size=%d total=%d returned=%d count_ms=%.1f page_ms=%.1f",
            country.lower(), page, page_size, total, len(rows), count_ms, page_ms,
        )
        return [dict(row) for row in rows], int(total)

    def register_action_type(self, action: str, scope: str) -> None:
        """Register an additional action type with global or per-user ownership."""
        cleaned = action.strip()
        if not cleaned or scope not in {"global", "user"}:
            raise ValueError("Action name must be non-empty and scope must be global or user.")
        with self.conn:
            self.conn.execute(
                "INSERT OR IGNORE INTO library_action_types(action, scope) VALUES (?, ?)",
                (cleaned, scope),
            )

    def list_action_types(self) -> list[dict[str, str]]:
        """Return the supported Movies actions in the order used by the card controls."""
        return [
            {"action": "Like", "scope": "user"},
            {"action": "Private like", "scope": "user"},
            {"action": "Dislike", "scope": "user"},
            {"action": "Neutral", "scope": "user"},
            {"action": "Save for later", "scope": "user"},
            {"action": "Seen", "scope": "global"},
        ]

    def set_action(
        self, show_id: str, action: str, *, user_id: str, active: bool
    ) -> bool:
        definition = self.conn.execute(
            "SELECT scope FROM library_action_types WHERE action=?", (action,)
        ).fetchone()
        if definition is None:
            raise ValueError(f"Unsupported show action: {action}")
        scope = definition["scope"]
        owner = user_id if scope == "user" else ""
        exists = self.conn.execute(
            "SELECT 1 FROM shows WHERE show_id=?", (show_id,)
        ).fetchone()
        if not exists:
            return False
        from datetime import datetime, timezone
        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        with self.conn:
            self.conn.execute("""
                INSERT INTO library_item_actions
                    (item_type, item_id, scope, user_id, action, is_active, updated_at)
                VALUES ('show', ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_type, item_id, scope, user_id, action)
                DO UPDATE SET is_active=excluded.is_active, updated_at=excluded.updated_at
            """, (show_id, scope, owner, action, int(active), now))
        return True
