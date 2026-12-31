"""Tests for TMDB metadata and streaming-provider enrichment."""

from __future__ import annotations

import unittest

from library_tracker.tmdb import TMDBClient


class _Response:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status_code = status
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class _Session:
    def __init__(self, responses):
        self.responses = list(responses)
        self.headers = {}
        self.calls = []

    def get(self, url, params, timeout):
        self.calls.append((url, dict(params), timeout))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def close(self):
        pass


class TestTMDBClient(unittest.TestCase):
    def test_enriches_movie_metadata_and_romanian_provider_categories(self):
        details = {
            "id": 101,
            "title": "Example Movie",
            "original_title": "Original Example",
            "overview": "A plot summary.",
            "release_date": "2024-05-01",
            "runtime": 123,
            "status": "Released",
            "genres": [{"id": 18, "name": "Drama"}],
            "original_language": "en",
            "spoken_languages": [{"iso_639_1": "en", "name": "English", "english_name": "English"}],
            "vote_average": 7.8,
            "vote_count": 1200,
            "poster_path": "/poster.jpg",
            "backdrop_path": "/backdrop.jpg",
            "imdb_id": "tt0000101",
            "images": {"posters": [{"file_path": "/poster-alt.jpg", "width": 500, "height": 750}]},
            "videos": {"results": [{"site": "YouTube", "key": "abc123", "type": "Trailer"}]},
            "release_dates": {"results": [{"iso_3166_1": "RO", "release_dates": [{"certification": "AP-12"}]}]},
        }
        providers = {
            "results": {
                "RO": {
                    "link": "https://www.themoviedb.org/movie/101/watch",
                    "flatrate": [{"provider_id": 8, "provider_name": "Netflix", "logo_path": "/netflix.png"}],
                    "free": [{"provider_id": 99, "provider_name": "Free Service", "logo_path": "/free.png"}],
                    "ads": [{"provider_id": 100, "provider_name": "Ad Service", "logo_path": "/ads.png"}],
                    "rent": [{"provider_id": 2, "provider_name": "Apple TV", "logo_path": "/apple.png"}],
                    "buy": [{"provider_id": 2, "provider_name": "Apple TV", "logo_path": "/apple.png"}],
                }
            }
        }
        session = _Session([_Response(details), _Response(providers)])
        client = TMDBClient("test-token", base_url="https://api.themoviedb.org/3", language="en-US", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, user_agent="LibraryTracker/test", session=session)
        result = client.enrich_show(
            {"showType": "movie", "title": "Example Movie", "tmdbId": 101, "imdbId": "tt0000101"},
            country="ro",
        )

        self.assertEqual(session.headers["Authorization"], "Bearer test-token")
        self.assertEqual(result["tmdbId"], 101)
        self.assertEqual(result["imdbId"], "tt0000101")
        self.assertEqual(result["originalTitle"], "Original Example")
        self.assertEqual(result["releaseDate"], "2024-05-01")
        self.assertEqual(result["runtime"], 123)
        self.assertEqual(result["status"], "Released")
        self.assertEqual(result["voteAverage"], 7.8)
        self.assertEqual(result["voteCount"], 1200)
        self.assertEqual(result["imageSet"]["verticalPoster"], "https://image.tmdb.org/t/p/w500/poster.jpg")
        self.assertEqual(result["posters"][0]["url"], "https://image.tmdb.org/t/p/w500/poster-alt.jpg")
        self.assertEqual(result["videos"][0]["url"], "https://www.youtube.com/watch?v=abc123")
        self.assertEqual(result["ageRatings"][0]["country"], "RO")
        self.assertEqual(result["streamingOptions"]["ro"][0]["service"]["name"], "Netflix")
        self.assertEqual(result["streamingOptions"]["ro"][0]["type"], "sub")
        self.assertEqual({row["category"] for row in result["streamingOptions"]["ro"]},
                         {"flatrate", "free", "ads", "rent", "buy"})
        self.assertTrue(result["tmdbMetadataCheckedAt"])
        self.assertTrue(result["tmdbProviderAvailabilityCheckedAt"])
        self.assertIn("append_to_response", session.calls[0][1])
        self.assertTrue(session.calls[1][0].endswith("/movie/101/watch/providers"))

    def test_resolves_tmdb_id_from_imdb_id_and_stores_tv_seasons(self):
        found = {"tv_results": [{"id": 202, "name": "Example Series"}]}
        details = {
            "id": 202,
            "name": "Example Series",
            "original_name": "Original Series",
            "overview": "Series plot.",
            "first_air_date": "2022-01-01",
            "last_air_date": "2024-02-01",
            "episode_run_time": [45, 50],
            "status": "Ended",
            "genres": [{"id": 18, "name": "Drama"}],
            "original_language": "en",
            "spoken_languages": [],
            "vote_average": 8.1,
            "vote_count": 300,
            "seasons": [{
                "id": 303, "season_number": 1, "name": "Season 1",
                "episode_count": 8, "poster_path": "/season.jpg",
            }],
            "videos": {"results": []},
            "images": {"posters": []},
            "content_ratings": {"results": [{"iso_3166_1": "RO", "rating": "15"}]},
            "external_ids": {"imdb_id": "tt0000202"},
        }
        providers = {"results": {"RO": {"flatrate": [], "free": [], "ads": [], "rent": [], "buy": []}}}
        session = _Session([_Response(found), _Response(details), _Response(providers)])
        client = TMDBClient("test-token", base_url="https://api.themoviedb.org/3", language="en-US", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, user_agent="LibraryTracker/test", session=session)
        result = client.enrich_show(
            {"showType": "series", "title": "Example Series", "imdbId": "tt0000202"},
            country="RO",
        )

        self.assertEqual(result["tmdbId"], 202)
        self.assertEqual(result["firstAirDate"], "2022-01-01")
        self.assertEqual(result["lastAirDate"], "2024-02-01")
        self.assertEqual(result["episodeRuntime"], [45, 50])
        self.assertEqual(result["seasons"][0]["episode_count"], 8)
        self.assertEqual(result["ageRatings"][0]["rating"], "15")
        self.assertTrue(result["providerAvailabilityFetched"])
        self.assertEqual(session.calls[0][1]["external_source"], "imdb_id")
        self.assertTrue(session.calls[1][0].endswith("/tv/202"))
        self.assertTrue(session.calls[2][0].endswith("/tv/202/watch/providers"))

    def test_logs_only_the_first_tmdb_request_and_response(self):
        session = _Session([
            _Response({"movie_results": [], "tv_results": []}),
            _Response({"results": {"RO": {}}}),
        ])
        client = TMDBClient(
            "test-token", base_url="https://api.themoviedb.org/3",
            language="en-US", timeout=30, max_retries=0, retry_backoff=0,
            request_delay=0, user_agent="LibraryTracker/test", session=session,
        )

        with self.assertLogs("library_tracker.tmdb", level="INFO") as captured:
            client.enrich_show(
                {"showType": "movie", "title": "Unknown", "imdbId": "tt9999999"},
                country="RO",
            )

        request_logs = [line for line in captured.output if "First TMDB request:" in line]
        response_logs = [line for line in captured.output if "First TMDB response body:" in line]
        self.assertEqual(len(request_logs), 1)
        self.assertEqual(len(response_logs), 1)
        self.assertIn("GET https://api.themoviedb.org/3/find/tt9999999", request_logs[0])
        self.assertIn('"movie_results":[]', response_logs[0])

    def test_existing_title_refreshes_providers_without_fetching_metadata(self):
        providers = {
            "results": {
                "RO": {
                    "link": "https://www.themoviedb.org/movie/101/watch",
                    "flatrate": [{"provider_id": 8, "provider_name": "Netflix", "logo_path": "/netflix.png"}],
                    "free": [], "ads": [], "rent": [], "buy": [],
                }
            }
        }
        session = _Session([_Response(providers)])
        client = TMDBClient("test-token", base_url="https://api.themoviedb.org/3", language="en-US", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, user_agent="LibraryTracker/test", session=session)
        result = client.enrich_show(
            {"showType": "movie", "title": "Existing Movie", "tmdbId": 101},
            country="RO",
            include_metadata=False,
            include_providers=True,
        )

        self.assertEqual(len(session.calls), 1)
        self.assertTrue(session.calls[0][0].endswith("/movie/101/watch/providers"))
        self.assertNotIn("title", result)
        self.assertNotIn("overview", result)
        self.assertEqual(result["streamingOptions"]["ro"][0]["service"]["name"], "Netflix")
        self.assertTrue(result["tmdbProviderAvailabilityCheckedAt"])

    def test_missing_tmdb_match_is_marked_checked_without_clearing_existing_providers(self):
        session = _Session([_Response({"movie_results": [], "tv_results": []})])
        client = TMDBClient("test-token", base_url="https://api.themoviedb.org/3", language="en-US", timeout=30, max_retries=0, retry_backoff=0, request_delay=0, user_agent="LibraryTracker/test", session=session)
        result = client.enrich_show(
            {"showType": "movie", "title": "Unknown", "imdbId": "tt9999999"},
            country="RO",
        )
        self.assertEqual(result["tmdbEnrichmentStatus"], "no_tmdb_match")
        self.assertTrue(result["tmdbMetadataCheckedAt"])
        self.assertTrue(result["tmdbProviderAvailabilityCheckedAt"])
        self.assertNotIn("providerAvailabilityFetched", result)


if __name__ == "__main__":
    unittest.main()
