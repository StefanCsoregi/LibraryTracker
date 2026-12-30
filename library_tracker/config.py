"""Configuration loader and validator for LibraryTracker."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml

_TIME_24H_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_TIME_12H_RE = re.compile(r"^(1[0-2]|0?[1-9])(?::([0-5]\d))?\s*(am|pm)$", re.IGNORECASE)


def parse_refresh_time(raw: str) -> tuple[int, int]:
    """Parse a refresh time like '04:00', '16:00', '4 AM', or '4:30 PM' into (hour, minute)."""
    text = str(raw).strip()
    match_24 = _TIME_24H_RE.match(text)
    if match_24:
        return int(match_24.group(1)), int(match_24.group(2))

    match_12 = _TIME_12H_RE.match(text)
    if match_12:
        hour = int(match_12.group(1))
        minute = int(match_12.group(2) or "0")
        meridiem = match_12.group(3).lower()
        if meridiem == "am":
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
        return hour, minute

    raise ValueError(
        f"Invalid refresh time {raw!r}. Use 24-hour 'HH:MM' (e.g. '04:00', '16:00') "
        "or 12-hour format (e.g. '4 AM', '4:00 PM')."
    )


@dataclass(frozen=True)
class RefreshTimeEntry:
    """A single daily scheduled refresh time."""

    name: str
    hour: int
    minute: int

    @property
    def formatted(self) -> str:
        return f"{self.hour:02d}:{self.minute:02d}"


@dataclass(frozen=True)
class ScheduleConfig:
    """Recurring daily schedule settings."""

    timezone: str = "Europe/Bucharest"
    refresh_times: list[RefreshTimeEntry] = field(
        default_factory=lambda: [
            RefreshTimeEntry(name="Refresh 1", hour=4, minute=0),
            RefreshTimeEntry(name="Refresh 2", hour=16, minute=0),
        ]
    )
    run_on_startup_if_empty: bool = True

    @property
    def zoneinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


@dataclass(frozen=True)
class StoreApiConfig:
    """Store catalog and pricing API settings."""

    search_url: str = "https://searching.nintendo-europe.com/en/select"
    search_query: str = "*"
    search_filter_query: str = "type:GAME OR type:DLC"
    page_size: int = 200
    price_url: str = "https://api.ec.nintendo.com/v1/price"
    price_country: str = "DE"
    price_lang: str = "en"
    price_batch_size: int = 50
    request_timeout_seconds: int = 30
    request_delay_seconds: float = 0.2
    max_retries: int = 3
    retry_backoff_seconds: float = 2.0
    user_agent: str = "LibraryTracker/1.0 (+https://github.com/StefanCsoregi/LibraryTracker)"


@dataclass(frozen=True)
class MovieApiConfig:
    """Watchmode API and streaming-provider settings."""

    enabled: bool = False
    api_key_secret_ocid: str | None = None
    base_url: str = "https://api.watchmode.com/v1"
    countries: tuple[str, ...] = ("ro",)
    providers: tuple[str, ...] = ("netflix", "prime", "hbo", "disney", "rakutentv")
    request_timeout_seconds: int = 30
    request_delay_seconds: float = 0.2
    max_retries: int = 3
    retry_backoff_seconds: float = 2.0

    @property
    def catalogs(self) -> tuple[str, ...]:
        """Legacy alias retained for integrations that read the former setting."""
        return self.providers


@dataclass(frozen=True)
class TmdbApiConfig:
    """TMDB metadata and streaming-provider enrichment settings."""

    enabled: bool = False
    access_token_secret_ocid: str | None = None
    base_url: str = "https://api.themoviedb.org/3"
    language: str = "en-US"
    metadata_refresh_days: int = 30
    availability_refresh_hours: int = 24
    request_timeout_seconds: int = 30
    request_delay_seconds: float = 0.05
    max_retries: int = 3
    retry_backoff_seconds: float = 1.0


@dataclass(frozen=True)
class DatabaseConfig:
    """SQLite database configuration."""

    path: Path = Path("data/library_tracker.db")


@dataclass(frozen=True)
class LoggingConfig:
    """Logging configuration."""

    level: str = "INFO"
    file: Path | None = None


@dataclass(frozen=True)
class WebUserConfig:
    """A user allowed to sign in to the web application."""

    username: str
    password: str
    is_admin: bool = False
    areas: tuple[str, ...] = ()


@dataclass(frozen=True)
class WebAuthConfig:
    """OCI Vault reference and optional injected users for tests."""

    users_secret_ocid: str | None = None
    users: tuple[WebUserConfig, ...] = ()


@dataclass(frozen=True)
class WebConfig:
    """Web application server, pagination, and authentication settings."""

    host: str = "0.0.0.0"
    port: int = 8080
    page_size: int = 25
    store_base_url: str = "https://www.nintendo.com"
    secret_key: str | None = None
    secure_cookie: bool = False
    session_lifetime_hours: int = 168
    captcha_length: int = 5
    captcha_ttl_seconds: int = 300
    auth: WebAuthConfig = field(default_factory=WebAuthConfig)


@dataclass(frozen=True)
class AppConfig:
    """Top-level application configuration."""

    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    api: StoreApiConfig = field(default_factory=StoreApiConfig)
    movie_api: MovieApiConfig = field(default_factory=MovieApiConfig)
    database: DatabaseConfig = field(default_factory=DatabaseConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)
    web: WebConfig = field(default_factory=WebConfig)
    config_path: Path | None = None
    tmdb: TmdbApiConfig = field(default_factory=TmdbApiConfig)


def _parse_refresh_entries(raw_entries: Any) -> list[RefreshTimeEntry]:
    if not isinstance(raw_entries, list) or not raw_entries:
        raise ValueError("schedule.refresh_times must be a non-empty list.")

    entries: list[RefreshTimeEntry] = []
    seen: set[tuple[int, int]] = set()
    for idx, item in enumerate(raw_entries, start=1):
        if isinstance(item, dict):
            name = str(item.get("name") or f"Refresh {idx}").strip()
            raw_time = item.get("time")
            if raw_time is None:
                raise ValueError(f"schedule.refresh_times[{idx - 1}] is missing 'time'.")
            hour, minute = parse_refresh_time(str(raw_time))
        elif isinstance(item, str):
            name = f"Refresh {idx}"
            hour, minute = parse_refresh_time(item)
        else:
            raise ValueError(
                f"schedule.refresh_times[{idx - 1}] must be a string or mapping with 'time'."
            )

        if (hour, minute) in seen:
            continue
        seen.add((hour, minute))
        entries.append(RefreshTimeEntry(name=name, hour=hour, minute=minute))

    entries.sort(key=lambda entry: (entry.hour, entry.minute))
    return entries


def _resolve_relative_path(raw_path: str, base_dir: Path) -> Path:
    path = Path(raw_path).expanduser()
    if path.is_absolute():
        return path
    return (base_dir / path).resolve()


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load and validate application configuration from a YAML file."""
    config_path = Path(path).expanduser().resolve()
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}

    if not isinstance(data, dict):
        raise ValueError("Config root must be a YAML mapping.")

    base_dir = config_path.parent

    # Schedule
    raw_schedule = data.get("schedule") or {}
    tz_name = str(raw_schedule.get("timezone", "UTC")).strip()
    try:
        ZoneInfo(tz_name)
    except ZoneInfoNotFoundError as exc:
        raise ValueError(
            f"Unknown timezone {tz_name!r} in schedule.timezone. "
            "Use an IANA timezone name such as 'UTC', 'Europe/Bucharest', or 'Europe/Berlin'."
        ) from exc

    if "refresh_times" in raw_schedule and raw_schedule["refresh_times"] is not None:
        refresh_times = _parse_refresh_entries(raw_schedule["refresh_times"])
    else:
        refresh_times = ScheduleConfig().refresh_times

    schedule_cfg = ScheduleConfig(
        timezone=tz_name,
        refresh_times=refresh_times,
        run_on_startup_if_empty=bool(raw_schedule.get("run_on_startup_if_empty", True)),
    )

    # API
    raw_api = data.get("api") or {}
    page_size = int(raw_api.get("page_size", 200))
    if page_size < 1 or page_size > 1000:
        raise ValueError("api.page_size must be between 1 and 1000.")

    price_batch_size = int(raw_api.get("price_batch_size", 50))
    if price_batch_size < 1 or price_batch_size > 50:
        raise ValueError("api.price_batch_size must be between 1 and 50.")

    timeout = int(raw_api.get("request_timeout_seconds", 30))
    if timeout < 1:
        raise ValueError("api.request_timeout_seconds must be >= 1.")

    delay = float(raw_api.get("request_delay_seconds", 0.2))
    if delay < 0:
        raise ValueError("api.request_delay_seconds must be >= 0.")

    max_retries = int(raw_api.get("max_retries", 3))
    if max_retries < 0:
        raise ValueError("api.max_retries must be >= 0.")

    retry_backoff = float(raw_api.get("retry_backoff_seconds", 2.0))
    if retry_backoff < 0:
        raise ValueError("api.retry_backoff_seconds must be >= 0.")

    country = str(raw_api.get("price_country", "DE")).strip().upper()
    if len(country) != 2 or not country.isalpha():
        raise ValueError("api.price_country must be a 2-letter ISO country code (e.g. 'DE').")

    api_cfg = StoreApiConfig(
        search_url=str(raw_api.get("search_url", StoreApiConfig.search_url)).strip(),
        search_query=str(raw_api.get("search_query", "*")).strip(),
        search_filter_query=str(
            raw_api.get("search_filter_query", "type:GAME OR type:DLC")
        ).strip(),
        page_size=page_size,
        price_url=str(raw_api.get("price_url", StoreApiConfig.price_url)).strip(),
        price_country=country,
        price_lang=str(raw_api.get("price_lang", "en")).strip().lower(),
        price_batch_size=price_batch_size,
        request_timeout_seconds=timeout,
        request_delay_seconds=delay,
        max_retries=max_retries,
        retry_backoff_seconds=retry_backoff,
        user_agent=str(raw_api.get("user_agent", StoreApiConfig.user_agent)).strip(),
    )

    # Watchmode (movies and series)
    raw_movie = data.get("watchmode") or data.get("movie_of_the_night") or {}
    import os
    movie_secret_ocid = (
        os.environ.get("LIBRARY_TRACKER_WATCHMODE_API_SECRET_OCID")
        or os.environ.get("LIBRARY_TRACKER_MOVIE_API_SECRET_OCID")
        or raw_movie.get("api_key_secret_ocid")
    )
    raw_countries = raw_movie.get("countries", ["ro"])
    raw_providers = raw_movie.get(
        "providers",
        raw_movie.get("catalogs", ["netflix", "prime", "hbo", "disney", "rakutentv"]),
    )
    if isinstance(raw_countries, str):
        raw_countries = [part.strip() for part in raw_countries.split(",")]
    if isinstance(raw_providers, str):
        raw_providers = [part.strip() for part in raw_providers.split(",")]
    if not isinstance(raw_countries, list) or not raw_countries:
        raise ValueError("watchmode.countries must be a non-empty list.")
    if not isinstance(raw_providers, list) or not raw_providers or len(raw_providers) > 32:
        raise ValueError("watchmode.providers must contain 1 to 32 provider names.")
    movie_countries = tuple(dict.fromkeys(str(x).strip().lower() for x in raw_countries if str(x).strip()))
    movie_providers = tuple(dict.fromkeys(str(x).strip() for x in raw_providers if str(x).strip()))
    if not movie_countries or any(len(x) != 2 or not x.isalpha() for x in movie_countries):
        raise ValueError("watchmode.countries must contain ISO 3166-1 alpha-2 codes.")
    if not movie_providers:
        raise ValueError("watchmode.providers must contain at least one provider name.")
    movie_timeout = int(raw_movie.get("request_timeout_seconds", 30))
    movie_delay = float(raw_movie.get("request_delay_seconds", 0.2))
    movie_retries = int(raw_movie.get("max_retries", 3))
    movie_backoff = float(raw_movie.get("retry_backoff_seconds", 2.0))
    if movie_timeout < 1 or movie_delay < 0 or movie_retries < 0 or movie_backoff < 0:
        raise ValueError("Invalid Watchmode request timeout, delay, retry count, or backoff.")
    movie_api_cfg = MovieApiConfig(
        enabled=bool(raw_movie.get("enabled", False)),
        api_key_secret_ocid=str(movie_secret_ocid).strip() if movie_secret_ocid else None,
        base_url=str(raw_movie.get("base_url", "https://api.watchmode.com/v1")).strip().rstrip("/"),
        countries=movie_countries,
        providers=movie_providers,
        request_timeout_seconds=movie_timeout,
        request_delay_seconds=movie_delay,
        max_retries=movie_retries,
        retry_backoff_seconds=movie_backoff,
    )

    # TMDB enrichment (optional; uses an OCI Vault API Read Access Token).
    raw_tmdb = data.get("tmdb") or {}
    tmdb_secret_ocid = (
        os.environ.get("LIBRARY_TRACKER_TMDB_API_READ_ACCESS_TOKEN_SECRET_OCID")
        or raw_tmdb.get("access_token_secret_ocid")
    )
    tmdb_timeout = int(raw_tmdb.get("request_timeout_seconds", 30))
    tmdb_delay = float(raw_tmdb.get("request_delay_seconds", 0.05))
    tmdb_retries = int(raw_tmdb.get("max_retries", 3))
    tmdb_backoff = float(raw_tmdb.get("retry_backoff_seconds", 1.0))
    tmdb_metadata_days = int(raw_tmdb.get("metadata_refresh_days", 30))
    tmdb_availability_hours = int(raw_tmdb.get("availability_refresh_hours", 24))
    if (
        tmdb_timeout < 1 or tmdb_delay < 0 or tmdb_retries < 0 or tmdb_backoff < 0
        or tmdb_metadata_days < 1 or tmdb_availability_hours < 1
    ):
        raise ValueError("Invalid TMDB timeout, delay, retry, or cache-expiration setting.")
    tmdb_cfg = TmdbApiConfig(
        enabled=bool(raw_tmdb.get("enabled", bool(tmdb_secret_ocid))),
        access_token_secret_ocid=str(tmdb_secret_ocid).strip() if tmdb_secret_ocid else None,
        base_url=str(raw_tmdb.get("base_url", TmdbApiConfig.base_url)).strip().rstrip("/"),
        language=str(raw_tmdb.get("language", "en-US")).strip() or "en-US",
        metadata_refresh_days=tmdb_metadata_days,
        availability_refresh_hours=tmdb_availability_hours,
        request_timeout_seconds=tmdb_timeout,
        request_delay_seconds=tmdb_delay,
        max_retries=tmdb_retries,
        retry_backoff_seconds=tmdb_backoff,
    )

    # Database
    raw_db = data.get("database") or {}
    db_path = _resolve_relative_path(str(raw_db.get("path", "data/library_tracker.db")), base_dir)
    db_cfg = DatabaseConfig(path=db_path)

    # Logging
    raw_log = data.get("logging") or {}
    level = str(raw_log.get("level", "INFO")).strip().upper()
    if level not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
        raise ValueError(f"Invalid logging.level {level!r}.")
    log_file_raw = raw_log.get("file")
    log_file = _resolve_relative_path(str(log_file_raw), base_dir) if log_file_raw else None
    log_cfg = LoggingConfig(level=level, file=log_file)

    # Web
    import os

    raw_web = data.get("web") or {}
    web_host = str(raw_web.get("host", WebConfig.host)).strip()
    web_port = int(raw_web.get("port", WebConfig.port))
    if web_port < 1 or web_port > 65535:
        raise ValueError("web.port must be between 1 and 65535.")

    web_page_size = int(raw_web.get("page_size", WebConfig.page_size))
    if web_page_size < 1 or web_page_size > 200:
        raise ValueError("web.page_size must be between 1 and 200.")

    store_base_url = str(raw_web.get("store_base_url", WebConfig.store_base_url)).strip().rstrip("/")
    if not store_base_url.startswith(("http://", "https://")):
        raise ValueError("web.store_base_url must start with http:// or https://.")

    secret_key_raw = os.environ.get("LIBRARY_TRACKER_WEB_SECRET_KEY") or raw_web.get("secret_key")
    secret_key = str(secret_key_raw).strip() if secret_key_raw else None

    captcha_length = int(raw_web.get("captcha_length", WebConfig.captcha_length))
    if captcha_length < 4 or captcha_length > 8:
        raise ValueError("web.captcha_length must be between 4 and 8.")

    captcha_ttl = int(raw_web.get("captcha_ttl_seconds", WebConfig.captcha_ttl_seconds))
    if captcha_ttl < 30:
        raise ValueError("web.captcha_ttl_seconds must be >= 30.")

    session_hours = int(raw_web.get("session_lifetime_hours", WebConfig.session_lifetime_hours))
    if session_hours < 1:
        raise ValueError("web.session_lifetime_hours must be >= 1.")

    raw_auth = raw_web.get("auth") or {}
    if {"username", "password", "users"} & raw_auth.keys():
        raise ValueError(
            "Login credentials or user lists are not allowed in config.yaml. Store users "
            "in OCI Vault and set web.auth.users_secret_ocid."
        )
    users_secret_ocid = (
        os.environ.get("LIBRARY_TRACKER_WEB_USERS_SECRET_OCID")
        or raw_auth.get("users_secret_ocid")
    )

    web_cfg = WebConfig(
        host=web_host,
        port=web_port,
        page_size=web_page_size,
        store_base_url=store_base_url,
        secret_key=secret_key,
        secure_cookie=bool(raw_web.get("secure_cookie", False)),
        session_lifetime_hours=session_hours,
        captcha_length=captcha_length,
        captcha_ttl_seconds=captcha_ttl,
        auth=WebAuthConfig(
            users_secret_ocid=str(users_secret_ocid).strip() if users_secret_ocid else None
        ),
    )

    return AppConfig(
        schedule=schedule_cfg,
        api=api_cfg,
        movie_api=movie_api_cfg,
        tmdb=tmdb_cfg,
        database=db_cfg,
        logging=log_cfg,
        web=web_cfg,
        config_path=config_path,
    )
