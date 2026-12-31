"""TMDB metadata and Romanian streaming availability enrichment."""

from __future__ import annotations

import base64
import json
import logging
import time
from datetime import datetime, timezone
from typing import Any

import requests

logger = logging.getLogger(__name__)

TMDB_IMAGE_BASE_URL = "https://image.tmdb.org/t/p"


def load_tmdb_access_token_from_oci(secret_ocid: str) -> str:
    """Load a TMDB API Read Access Token from an OCI Vault secret."""
    if not secret_ocid.strip():
        raise ValueError("TMDB API Read Access Token secret OCID must not be empty.")
    import oci

    signer = oci.auth.signers.InstancePrincipalsSecurityTokenSigner()
    client = oci.secrets.SecretsClient(config={}, signer=signer)
    try:
        response = client.get_secret_bundle(secret_id=secret_ocid, stage="CURRENT")
    except oci.exceptions.ServiceError as exc:
        raise RuntimeError(
            f"Unable to read TMDB Vault secret (HTTP {exc.status}, {exc.code})."
        ) from exc
    encoded = response.data.secret_bundle_content.content
    try:
        decoded = base64.b64decode(encoded, validate=True).decode("utf-8").strip()
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError("TMDB Vault secret must contain UTF-8 text.") from exc
    try:
        payload = json.loads(decoded)
    except json.JSONDecodeError:
        payload = decoded
    if isinstance(payload, dict):
        token = (
            payload.get("access_token")
            or payload.get("api_read_access_token")
            or payload.get("token")
            or payload.get("secret")
        )
    else:
        token = payload
    if not isinstance(token, str) or not token.strip():
        raise ValueError("TMDB Vault secret must contain a non-empty API Read Access Token.")
    return token.strip()


def _image_url(path: Any, size: str = "w500") -> str | None:
    if not isinstance(path, str) or not path.strip():
        return None
    return f"{TMDB_IMAGE_BASE_URL}/{size}{path}"


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class TMDBApiError(RuntimeError):
    """Raised when a TMDB request fails or returns an invalid response."""


class TMDBClient:
    """Client for TMDB movie/TV metadata and watch-provider endpoints."""

    def __init__(
        self,
        access_token: str,
        *,
        base_url: str,
        language: str,
        timeout: int,
        max_retries: int,
        retry_backoff: float,
        request_delay: float,
        user_agent: str,
        session: requests.Session | None = None,
    ) -> None:
        if not access_token.strip():
            raise ValueError("TMDB API Read Access Token is required.")
        self.base_url = base_url.rstrip("/")
        self.language = language
        self.timeout = timeout
        self.max_retries = max_retries
        self.retry_backoff = retry_backoff
        self.request_delay = request_delay
        self.session = session or requests.Session()
        self._logged_first_request = False
        self.session.headers.update({
            "Authorization": f"Bearer {access_token.strip()}",
            "Accept": "application/json",
            "User-Agent": user_agent,
        })

    def close(self) -> None:
        self.session.close()

    def _get_json(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = dict(params or {})
        params.setdefault("language", self.language)
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    f"{self.base_url}{path}", params=params, timeout=self.timeout
                )
                if not self._logged_first_request:
                    self._logged_first_request = True
                    logger.info(
                        "First TMDB request: GET %s (status=%s).",
                        getattr(response, "url", f"{self.base_url}{path}"),
                        response.status_code,
                    )
                    try:
                        response_preview = json.dumps(
                            response.json(), ensure_ascii=False, separators=(",", ":")
                        )
                    except ValueError:
                        response_preview = response.text
                    max_preview_chars = 4000
                    if len(response_preview) > max_preview_chars:
                        response_preview = (
                            response_preview[:max_preview_chars]
                            + f"... [truncated; total_chars={len(response_preview)}]"
                        )
                    logger.info("First TMDB response body: %s", response_preview)
                if response.status_code in {429, 500, 502, 503, 504} and attempt < self.max_retries:
                    retry_after = response.headers.get("Retry-After")
                    try:
                        wait = max(0.0, float(retry_after)) if retry_after else self.retry_backoff * (2 ** attempt)
                    except (TypeError, ValueError):
                        wait = self.retry_backoff * (2 ** attempt)
                    time.sleep(wait)
                    continue
                response.raise_for_status()
                payload = response.json()
                if not isinstance(payload, dict):
                    raise TMDBApiError("TMDB returned a non-object JSON response.")
                return payload
            except (requests.RequestException, ValueError, TMDBApiError) as exc:
                last_error = exc
                if attempt < self.max_retries and not isinstance(exc, TMDBApiError):
                    time.sleep(self.retry_backoff * (2 ** attempt))
                    continue
                break
        raise TMDBApiError(
            f"Failed GET {path} after {self.max_retries + 1} attempts: {last_error}"
        ) from last_error

    def _resolve_tmdb_id(self, show: dict[str, Any]) -> int | None:
        raw_id = show.get("tmdbId")
        if raw_id not in (None, ""):
            try:
                return int(raw_id)
            except (TypeError, ValueError):
                logger.warning("Ignoring invalid TMDB ID %r for %s", raw_id, show.get("title"))
        imdb_id = show.get("imdbId")
        if not isinstance(imdb_id, str) or not imdb_id.strip():
            return None
        found = self._get_json(f"/find/{imdb_id.strip()}", {"external_source": "imdb_id"})
        key = "movie_results" if show.get("showType") == "movie" else "tv_results"
        results = found.get(key) or []
        if not results or not isinstance(results[0], dict) or not results[0].get("id"):
            return None
        return int(results[0]["id"])

    @staticmethod
    def _normalise_age_ratings(details: dict[str, Any], show_type: str) -> list[dict[str, Any]]:
        if show_type == "movie":
            return [
                {"country": item.get("iso_3166_1"), "releases": item.get("release_dates") or []}
                for item in details.get("release_dates", {}).get("results", [])
                if isinstance(item, dict)
            ]
        return [
            {"country": item.get("iso_3166_1"), "rating": item.get("rating")}
            for item in details.get("content_ratings", {}).get("results", [])
            if isinstance(item, dict)
        ]

    def _fetch_metadata(self, show: dict[str, Any], tmdb_id: int) -> dict[str, Any]:
        show_type = "movie" if show.get("showType") == "movie" else "tv"
        title = str(show.get("title") or f"TMDB {tmdb_id}")
        appended = "images,videos,release_dates,external_ids" if show_type == "movie" else "images,videos,content_ratings,external_ids"
        started_at = time.monotonic()
        logger.info(
            "Starting TMDB detailed metadata retrieval: type=%s title=%r tmdb_id=%d.",
            show_type, title, tmdb_id,
        )
        try:
            details = self._get_json(
                f"/{show_type}/{tmdb_id}",
                {
                    "language": self.language,
                    "append_to_response": appended,
                    "include_image_language": f"{self.language.split('-')[0]},null",
                },
            )
        except Exception:
            logger.exception(
                "TMDB detailed metadata retrieval failed: type=%s title=%r tmdb_id=%d.",
                show_type, title, tmdb_id,
            )
            raise
        if not details.get("id"):
            raise TMDBApiError(f"TMDB returned incomplete details for {show_type} {tmdb_id}.")

        images = details.get("images") or {}
        posters = []
        poster_rows = images.get("posters", []) if isinstance(images, dict) else []
        for poster in poster_rows:
            if not isinstance(poster, dict):
                continue
            posters.append({
                "file_path": poster.get("file_path"),
                "url": _image_url(poster.get("file_path")),
                "language": poster.get("iso_639_1"),
                "width": poster.get("width"),
                "height": poster.get("height"),
                "vote_average": poster.get("vote_average"),
                "vote_count": poster.get("vote_count"),
            })

        videos = []
        video_results = (details.get("videos") or {}).get("results", [])
        if not isinstance(video_results, list):
            video_results = []
        for video in video_results:
            if not isinstance(video, dict):
                continue
            item = dict(video)
            if item.get("site") == "YouTube" and item.get("key"):
                item["url"] = f"https://www.youtube.com/watch?v={item['key']}"
            videos.append(item)

        genres = [
            {"id": item.get("id"), "name": item.get("name")}
            for item in details.get("genres", [])
            if isinstance(item, dict) and item.get("name")
        ]
        spoken_languages = [
            {
                "iso_639_1": item.get("iso_639_1"),
                "name": item.get("name"),
                "english_name": item.get("english_name"),
            }
            for item in details.get("spoken_languages", [])
            if isinstance(item, dict)
        ]
        seasons = []
        season_rows = details.get("seasons", []) if show_type == "tv" else []
        for season in season_rows:
            if not isinstance(season, dict):
                continue
            seasons.append({
                "id": season.get("id"),
                "season_number": season.get("season_number"),
                "name": season.get("name"),
                "overview": season.get("overview"),
                "air_date": season.get("air_date"),
                "episode_count": season.get("episode_count"),
                "poster_path": season.get("poster_path"),
                "poster_url": _image_url(season.get("poster_path")),
            })

        external_ids = details.get("external_ids") or {}
        imdb_id = details.get("imdb_id") or external_ids.get("imdb_id") or show.get("imdbId")
        poster_path = details.get("poster_path")
        backdrop_path = details.get("backdrop_path")
        result = {
            "tmdbId": int(details["id"]),
            "imdbId": imdb_id,
            "title": details.get("title") or details.get("name") or show.get("title"),
            "originalTitle": details.get("original_title") or details.get("original_name"),
            "overview": details.get("overview"),
            "releaseDate": details.get("release_date"),
            "firstAirDate": details.get("first_air_date"),
            "lastAirDate": details.get("last_air_date"),
            "releaseYear": (details.get("release_date") or "")[:4] or show.get("releaseYear"),
            "firstAirYear": (details.get("first_air_date") or "")[:4] or show.get("firstAirYear"),
            "lastAirYear": (details.get("last_air_date") or "")[:4] or show.get("lastAirYear"),
            "runtime": details.get("runtime") or show.get("runtime"),
            "episodeRuntime": details.get("episode_run_time") or [],
            "status": details.get("status"),
            "genres": genres or show.get("genres") or [],
            "originalLanguage": details.get("original_language"),
            "spokenLanguages": spoken_languages,
            "voteAverage": details.get("vote_average"),
            "voteCount": details.get("vote_count"),
            "imageSet": {
                **(show.get("imageSet") or {}),
                "verticalPoster": _image_url(poster_path) or (show.get("imageSet") or {}).get("verticalPoster"),
                "horizontalPoster": _image_url(backdrop_path, "w780") or (show.get("imageSet") or {}).get("horizontalPoster"),
            },
            "posters": posters,
            "videos": videos,
            "ageRatings": self._normalise_age_ratings(details, show.get("showType", "movie")),
            "seasons": seasons,
            "tmdbMetadataCheckedAt": _utc_now(),
        }
        logger.info(
            "Completed TMDB detailed metadata retrieval: type=%s title=%r tmdb_id=%d "
            "posters=%d videos=%d genres=%d seasons=%d duration=%.2fs.",
            show_type, title, tmdb_id, len(posters), len(videos), len(genres),
            len(seasons), time.monotonic() - started_at,
        )
        return result

    def _fetch_providers(self, show: dict[str, Any], tmdb_id: int, country: str) -> dict[str, Any]:
        show_type = "movie" if show.get("showType") == "movie" else "tv"
        payload = self._get_json(f"/{show_type}/{tmdb_id}/watch/providers", {})
        regional = (payload.get("results") or {}).get(country.upper()) or {}
        provider_rows: list[dict[str, Any]] = []
        category_map = {
            "flatrate": "sub",
            "free": "free",
            "ads": "ads",
            "rent": "rent",
            "buy": "buy",
        }
        for category, legacy_type in category_map.items():
            for provider in regional.get(category, []) or []:
                if not isinstance(provider, dict):
                    continue
                provider_id = provider.get("provider_id")
                provider_name = provider.get("provider_name")
                if provider_id is None or not provider_name:
                    continue
                provider_rows.append({
                    "service": {
                        "id": str(provider_id),
                        "name": str(provider_name),
                        "logo": _image_url(provider.get("logo_path"), "w92"),
                    },
                    "type": legacy_type,
                    "category": category,
                    "link": regional.get("link"),
                })
        return {
            "streamingOptions": {country.lower(): provider_rows},
            "tmdbProviderLink": regional.get("link"),
            "tmdbProviderAvailabilityCheckedAt": _utc_now(),
            "tmdbProviderCategories": {
                category: regional.get(category) or []
                for category in category_map
            },
            "providerAvailabilityFetched": True,
        }

    def enrich_show(
        self,
        show: dict[str, Any],
        *,
        country: str = "RO",
        include_metadata: bool = True,
        include_providers: bool = True,
    ) -> dict[str, Any]:
        """Return selected TMDB metadata and/or regional providers for one Watchmode title."""
        tmdb_id = self._resolve_tmdb_id(show)
        if tmdb_id is None:
            result: dict[str, Any] = {"tmdbEnrichmentStatus": "no_tmdb_match"}
            if include_metadata:
                result["tmdbMetadataCheckedAt"] = _utc_now()
            if include_providers:
                result["tmdbProviderAvailabilityCheckedAt"] = _utc_now()
            return result
        enriched: dict[str, Any] = {"tmdbId": tmdb_id, "tmdbEnrichmentStatus": "matched"}
        errors: list[str] = []
        if include_metadata:
            try:
                enriched.update(self._fetch_metadata(show, tmdb_id))
            except Exception as exc:
                errors.append(f"metadata: {exc}")
        if include_providers:
            try:
                enriched.update(self._fetch_providers(show, tmdb_id, country))
            except Exception as exc:
                errors.append(f"providers: {exc}")
        if errors:
            enriched["tmdbEnrichmentErrors"] = errors
        return enriched
