"""Movie of the Night catalogue ingestion and persistence.

The API returns one record per movie or series. Season/episode granularity is
intentionally not requested so series remain a single library item.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterable

import requests

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.movieofthenight.com/v4"
DEFAULT_COUNTRIES = ("ro",)
DEFAULT_CATALOGS = ("netflix", "prime", "hbo", "disney", "rakutentv")


class MovieApiError(RuntimeError):
    """Raised when a Movie of the Night request or pagination is incomplete."""


def load_api_key_from_oci(secret_ocid: str) -> str:
    """Load an API key from an OCI Vault secret containing JSON or plain text."""
    if not secret_ocid.strip():
        raise ValueError("Movie of the Night API secret OCID must not be empty.")
    import oci

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    client = oci.secrets.SecretsClient(config={}, signer=signer)
    try:
        response = client.get_secret_bundle(secret_id=secret_ocid, stage="CURRENT")
    except oci.exceptions.ServiceError as exc:
        raise RuntimeError(
            f"Unable to read Movie of the Night API secret (HTTP {exc.status}, {exc.code})."
        ) from exc
    encoded = response.data.secret_bundle_content.content
    try:
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("Movie of the Night Vault secret must be UTF-8 text.") from exc
    try:
        payload = json.loads(decoded)
    except json.JSONDecodeError:
        payload = decoded
    if isinstance(payload, dict):
        key = payload.get("api_key") or payload.get("key") or payload.get("secret")
    else:
        key = payload
    if not isinstance(key, str) or not key.strip():
        raise ValueError("Movie of the Night Vault secret must contain a non-empty api_key.")
    return key.strip()


class MovieOfTheNightClient:
    """HTTP client for the v4 Streaming Availability API."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = 30,
        max_retries: int = 3,
        retry_backoff: float = 2.0,
        request_delay: float = 0.2,
        session: requests.Session | None = None,
    ) -> None:
        if not api_key.strip():
            raise ValueError("Movie of the Night API key is required.")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.request_delay = request_delay
        self.session = session or requests.Session()
        self.session.headers.update({
            "X-API-Key": api_key.strip(),
            "Accept": "application/json",
            "User-Agent": "LibraryTracker/1.0 (+https://github.com/StefanCsoregi/LibraryTracker)",
        })

    def close(self) -> None:
        self.session.close()

    def iter_country_shows(self, country: str, catalogs: Iterable[str]):
        """Yield all show pages; a broken cursor chain raises instead of truncating."""
        params: dict[str, Any] = {
            "country": country.lower(),
            "catalogs": ",".join(catalogs),
        }
        cursor: str | None = None
        seen_cursors: set[str] = set()
        while True:
            page_params = dict(params)
            if cursor:
                page_params["cursor"] = cursor
            payload = self._get_json("/shows/search/filters", page_params)
            shows = payload.get("shows")
            if not isinstance(shows, list):
                raise MovieApiError("API response is missing the shows array.")
            has_more = payload.get("hasMore")
            if not isinstance(has_more, bool):
                raise MovieApiError("API response is missing a boolean hasMore field.")
            yield shows
            if has_more is False:
                return
            next_cursor = payload.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor.strip():
                raise MovieApiError("API reported hasMore=true without a valid nextCursor.")
            next_cursor = next_cursor.strip()
            if next_cursor in seen_cursors or next_cursor == cursor:
                raise MovieApiError("API returned a repeated pagination cursor.")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
            if self.request_delay:
                time.sleep(self.request_delay)

    def fetch_country_shows(self, country: str, catalogs: Iterable[str]) -> list[dict[str, Any]]:
        shows: dict[str, dict[str, Any]] = {}
        for page in self.iter_country_shows(country, catalogs):
            for show in page:
                if not isinstance(show, dict):
                    raise MovieApiError("API returned a malformed show record.")
                show_id = show.get("id")
                show_type = show.get("showType")
                title = show.get("title")
                if not isinstance(show_id, str) or not show_id.strip():
                    raise MovieApiError("A show record is missing its stable id.")
                if show_type not in {"movie", "series"}:
                    raise MovieApiError(f"Unsupported showType for {show_id!r}: {show_type!r}.")
                if not isinstance(title, str) or not title.strip():
                    raise MovieApiError(f"Show {show_id!r} is missing its title.")
                shows[show_id] = show
        return list(shows.values())

    def _get_json(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    f"{self.base_url}{path}", params=params, timeout=self.timeout
                )
                if response.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    retry_after = response.headers.get("Retry-After")
                    wait = float(retry_after) if retry_after and retry_after.isdigit() else (
                        self.retry_backoff * (2 ** attempt)
                    )
                    time.sleep(wait)
                    continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise MovieApiError("API returned a non-object JSON response.")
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


class MovieDatabase:
    """Movie/series storage sharing the application's SQLite database file."""

    def __init__(self, db_path: str | Path) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(self.path), timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout = 30000")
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
                    ('Save for later', 'user');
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

    def refresh_country(
        self, country: str, catalogs: list[str], shows: list[dict[str, Any]]
    ) -> tuple[int, int]:
        """Apply one fully fetched country snapshot atomically."""
        from datetime import datetime, timezone

        now = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        country = country.lower()
        ids = [str(item["id"]) for item in shows]
        added = updated = 0
        with self.conn:
            # Upsert metadata first. Action rows are in a separate table and are never touched.
            for item in shows:
                show_id = str(item["id"])
                exists = self.conn.execute(
                    "SELECT 1 FROM shows WHERE show_id = ?", (show_id,)
                ).fetchone()
                added += int(exists is None)
                updated += int(exists is not None)
                image_set = item.get("imageSet") or {}
                streaming = item.get("streamingOptions") or {}
                genres = item.get("genres") or []
                self.conn.execute("""
                    INSERT INTO shows (
                        show_id, show_type, title, original_title, overview,
                        release_year, first_air_year, last_air_year, runtime,
                        genres_json, image_set_json, streaming_options_json,
                        raw_json, added_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(show_id) DO UPDATE SET
                        show_type=excluded.show_type, title=excluded.title,
                        original_title=excluded.original_title, overview=excluded.overview,
                        release_year=excluded.release_year, first_air_year=excluded.first_air_year,
                        last_air_year=excluded.last_air_year, runtime=excluded.runtime,
                        genres_json=excluded.genres_json, image_set_json=excluded.image_set_json,
                        streaming_options_json=excluded.streaming_options_json,
                        raw_json=excluded.raw_json, updated_at=excluded.updated_at
                """, (
                    show_id, item["showType"], item["title"], item.get("originalTitle"),
                    item.get("overview"), item.get("releaseYear"), item.get("firstAirYear"),
                    item.get("lastAirYear"), item.get("runtime"),
                    json.dumps(genres, ensure_ascii=False),
                    json.dumps(image_set, ensure_ascii=False),
                    json.dumps(streaming, ensure_ascii=False),
                    json.dumps(item, ensure_ascii=False), now, now,
                ))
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

    def search_shows(
        self, *, query: str = "", show_type: str = "", country: str = "ro",
        availability: str = "all", action: str = "", user_id: str = "", page: int = 1,
        page_size: int = 30,
    ) -> tuple[list[dict[str, Any]], int]:
        clauses = ["a.country = ?"]
        params: list[Any] = [country.lower()]
        if query.strip():
            clauses.append("LOWER(s.title) LIKE ?")
            params.append(f"%{query.strip().lower()}%")
        if show_type in {"movie", "series"}:
            clauses.append("s.show_type = ?")
            params.append(show_type)
        if availability == "available":
            clauses.append("a.is_available = 1")
        elif availability == "unavailable":
            clauses.append("a.is_available = 0")
        if action == "none":
            clauses.append("""NOT EXISTS (
                SELECT 1 FROM library_item_actions x
                WHERE x.item_type='show' AND x.item_id=s.show_id AND x.is_active=1
                  AND (x.scope='global' OR (x.scope='user' AND x.user_id=?))
            )""")
            params.append(user_id)
        elif action:
            clauses.append("""EXISTS (
                SELECT 1 FROM library_item_actions x
                WHERE x.item_type='show' AND x.item_id=s.show_id
                  AND x.action=? AND x.is_active=1
                  AND (x.scope='global' OR (x.scope='user' AND x.user_id=?))
            )""")
            params.extend([action, user_id])
        where = " AND ".join(clauses)
        page = max(1, int(page))
        page_size = max(1, min(100, int(page_size)))
        total = self.conn.execute(
            f"SELECT COUNT(*) FROM shows s JOIN show_availability a ON a.show_id=s.show_id WHERE {where}",
            params,
        ).fetchone()[0]
        rows = self.conn.execute(f"""
            SELECT s.*, a.country, a.is_available, a.catalogs_json,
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
        rows = self.conn.execute(
            "SELECT action, scope FROM library_action_types ORDER BY scope, action"
        ).fetchall()
        return [dict(row) for row in rows]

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
