"""Flask web application for browsing, filtering, sorting, and managing the game library."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import csv
import io
import sqlite3
from urllib.parse import parse_qsl, urlsplit
from functools import wraps
import hmac
import json
import os
from pathlib import Path
import secrets
import subprocess
from typing import Any, Callable
import threading
import time

from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from .auth import load_users_from_oci
from .captcha import generate_captcha_code, render_captcha_svg
from .config import AppConfig, load_config
from .logging_config import configure_logging
from .database import GameDatabase
from .models import UserAction, utc_now
from .movie_library import MovieDatabase, WatchmodeClient, load_api_key_from_oci
from .service import (
    RefreshAlreadyRunningError,
    is_refresh_running,
    run_refresh,
)

_DEFAULT_SYSTEMS = ["Nintendo Switch 2", "Nintendo Switch"]
_DEFAULT_ACTIONS = ["No action"]
_DEFAULT_AVAILABILITY = ["Available"]
_ALL_FILTER_ACTIONS = ["Liked", "Neutral", "No action", "Bought", "Disliked"]
_SORT_OPTIONS = [
    ("discount_desc", "Discount % (highest)"),
    ("price_asc", "Price (lowest)"),
    ("price_desc", "Price (highest)"),
    ("date_desc", "Date (newest)"),
    ("date_asc", "Date (oldest)"),
    ("added_desc", "Date added (newest)"),
    ("added_asc", "Date added (oldest)"),
]


def _load_or_create_secret_key(config: AppConfig) -> str:
    if config.web.secret_key:
        return config.web.secret_key
    key_file = config.database.path.parent / ".secret_key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    if key_file.exists():
        stored = key_file.read_text(encoding="utf-8").strip()
        if stored:
            return stored
    generated = secrets.token_hex(32)
    key_file.write_text(generated, encoding="utf-8")
    try:
        os.chmod(key_file, 0o600)
    except OSError:
        pass
    return generated


def _safe_json_list(raw: Any) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        if isinstance(data, list):
            return [str(x).strip() for x in data if str(x).strip()]
    except (TypeError, ValueError):
        pass
    return []


def _format_player_range(p_from: int | None, p_to: int | None) -> str | None:
    if p_from is None and p_to is None:
        return None
    if p_from is not None and p_to is not None:
        if p_from == p_to:
            return f"{p_from}"
        return f"{p_from}-{p_to}"
    val = p_from if p_from is not None else p_to
    return f"{val}"


def _build_store_url(raw_url: str | None, base_url: str) -> str:
    if not raw_url:
        return base_url
    cleaned = raw_url.strip()
    if cleaned.startswith(("https://", "http://")):
        return cleaned
    if not cleaned.startswith("/"):
        cleaned = "/" + cleaned
    return f"{base_url}{cleaned}"


def _serialize_game(row: dict[str, Any], store_base_url: str) -> dict[str, Any]:
    systems = _safe_json_list(row.get("systems_json"))
    raw_game_cats = _safe_json_list(row.get("game_categories_json"))
    pretty_cats = _safe_json_list(row.get("categories_json"))

    # Display categories derived from game_category field (split cleanly on commas)
    display_cats: list[str] = []
    seen: set[str] = set()
    source_cats = raw_game_cats if raw_game_cats else pretty_cats
    for entry in source_cats:
        for part in entry.split(","):
            cleaned = part.strip()
            if cleaned and cleaned.lower() not in seen:
                seen.add(cleaned.lower())
                display_cats.append(cleaned)

    single_range = _format_player_range(
        row.get("players_from_system"), row.get("players_to_system")
    )
    local_range = _format_player_range(
        row.get("players_from_local"), row.get("players_to_local")
    )
    online_range = _format_player_range(
        row.get("players_from_online"), row.get("players_to_online")
    )

    age_val = row.get("age_rating_value")
    pegi_text = f"PEGI {age_val}" if age_val not in (None, "") else None

    description = row.get("product_catalog_description") or row.get("excerpt") or ""
    has_discount = bool(row.get("has_active_discount")) and row.get("discount_price") is not None

    return {
        "fs_id": row["fs_id"],
        "nsuid": row.get("nsuid"),
        "title": row["title"],
        "image_url": row.get("image_url"),
        "store_url": _build_store_url(row.get("url"), store_base_url),
        "systems": systems,
        "has_switch_2": "Nintendo Switch 2" in systems,
        "launch_date": row.get("pretty_release_date"),
        "release_date_iso": row.get("release_date"),
        "categories": display_cats,
        "description": description,
        "publisher": row.get("publisher"),
        "developer": row.get("developer"),
        "game_type": row.get("game_type"),
        "pegi": pegi_text,
        "age_rating_value": age_val,
        "coop_play": bool(row.get("coop_play")),
        "single_system": f"Single System ({single_range})" if single_range else None,
        "local_wireless": f"Local Wireless ({local_range})" if local_range else None,
        "online": f"Online ({online_range})" if online_range else None,
        "demo_available": bool(row.get("demo_available")),
        "is_available": bool(row.get("is_available", 1)),
        "digital_version": (
            None
            if row.get("digital_version") is None
            else bool(row.get("digital_version"))
        ),
        "physical_version": (
            None
            if row.get("physical_version") is None
            else bool(row.get("physical_version"))
        ),
        "price_currency": row.get("price_currency") or "EUR",
        "sales_status": row.get("sales_status"),
        "regular_price": row.get("regular_price"),
        "discount_price": row.get("discount_price") if has_discount else None,
        "discount_percent": row.get("discount_percent") if has_discount else None,
        "discount_end_at": row.get("discount_end_at") if has_discount else None,
        "has_active_discount": has_discount,
        "current_price": row.get("current_price"),
        "lowest_price": row.get("lowest_price"),
        "price_checked_at": row.get("price_checked_at"),
        "added_at": row.get("added_at"),
        "user_action": row.get("user_action"),
        "user_action_updated_at": row.get("user_action_updated_at"),
        "bought": bool(row.get("bought")),
        "bought_updated_at": row.get("bought_updated_at"),
        "source_change_date": row.get("source_change_date"),
    }


def _ensure_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def _validate_csrf() -> bool:
    expected = session.get("csrf_token")
    if not expected:
        return False
    submitted = (
        request.headers.get("X-CSRF-Token")
        or request.form.get("csrf_token")
        or (request.get_json(silent=True) or {}).get("csrf_token")
    )
    if not submitted:
        return False
    return hmac.compare_digest(str(expected), str(submitted))


def _issue_captcha(db: GameDatabase, config: AppConfig) -> str:
    captcha_id = secrets.token_urlsafe(24)
    code = generate_captcha_code(config.web.captcha_length)
    expires_at = utc_now() + timedelta(seconds=config.web.captcha_ttl_seconds)
    db.create_captcha(captcha_id, code, expires_at=expires_at)
    session["captcha_id"] = captcha_id
    return code


def create_app(
    config_path: str | Path | None = None,
    config: AppConfig | None = None,
) -> Flask:
    """Create and configure the Flask web application."""
    if config is None:
        resolved_path = config_path or os.environ.get("LIBRARY_TRACKER_CONFIG") or "config.yaml"
        app_config = load_config(resolved_path)
    else:
        app_config = config

    # Keep the web process at the configured level and format. Gunicorn sends
    # stdout to journald; avoid sharing the daemon's rotating file handler
    # across processes because RotatingFileHandler is not process-safe.
    configure_logging(app_config, include_file=False)

    users = app_config.web.auth.users
    if not users:
        secret_ocid = app_config.web.auth.users_secret_ocid
        if not secret_ocid:
            raise RuntimeError(
                "Web authentication is not configured. Set "
                "LIBRARY_TRACKER_WEB_USERS_SECRET_OCID to an OCI Vault secret OCID."
            )
        users = load_users_from_oci(secret_ocid)

    pkg_dir = Path(__file__).resolve().parent
    app = Flask(
        __name__,
        template_folder=str(pkg_dir / "templates"),
        static_folder=str(pkg_dir / "static"),
    )
    app.config["APP_CONFIG"] = app_config
    app.config["AUTH_USERS"] = users
    app.secret_key = _load_or_create_secret_key(app_config)
    app.config.update(
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=app_config.web.secure_cookie,
        PERMANENT_SESSION_LIFETIME=timedelta(hours=app_config.web.session_lifetime_hours),
    )

    def get_db() -> GameDatabase:
        if "db" not in g:
            g.db = GameDatabase(app_config.database.path)
        return g.db

    def get_movie_db() -> MovieDatabase:
        if "movie_db" not in g:
            g.movie_db = MovieDatabase(app_config.database.path)
        return g.movie_db

    refresh_state_lock = threading.Lock()
    refresh_state = {"in_progress": False}

    def refresh_is_in_progress() -> bool:
        with refresh_state_lock:
            if refresh_state["in_progress"]:
                return True
        # The refresh lock is the cross-process source of truth. A database
        # row can remain in "running" state if the process is killed before its
        # finally block runs; treating that historical row as live leaves the
        # header spinner stuck after the refresh process has exited.
        try:
            return is_refresh_running(app_config)
        except OSError:
            app.logger.exception("Could not determine refresh lock state.")
            return False

    @app.teardown_appcontext
    def close_db(_exc: BaseException | None) -> None:
        db = g.pop("db", None)
        if db is not None:
            db.close()
        movie_db = g.pop("movie_db", None)
        if movie_db is not None:
            movie_db.close()

    @app.after_request
    def add_security_headers(response: Response) -> Response:
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        return response

    def login_required(area: str | None) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
        def decorate(view: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(view)
            def wrapped(*args: Any, **kwargs: Any) -> Any:
                if not session.get("authenticated"):
                    if request.path.startswith("/api/"):
                        return jsonify({"error": "Authentication required."}), 401
                    return redirect(url_for("login", next=request.full_path.rstrip("?")))
                if area and not session.get("is_admin") and area not in session.get("areas", []):
                    if request.path.startswith("/api/"):
                        return jsonify({"error": "You do not have access to this area."}), 403
                    return render_not_found()
                return view(*args, **kwargs)

            return wrapped

        return decorate

    def render_not_found() -> tuple[str, int]:
        authenticated = bool(session.get("authenticated"))
        csrf_token = _ensure_csrf_token() if authenticated else None
        return render_template(
            "not_found.html",
            authenticated=authenticated,
            csrf_token=csrf_token,
        ), 404

    @app.errorhandler(404)
    def page_not_found(_error: Any) -> Any:
        if request.path.startswith("/api/"):
            return jsonify({"error": "Not found."}), 404
        return render_not_found()

    @app.get("/health")
    def health() -> Response:
        db = get_db()
        return jsonify(
            {
                "status": "ok",
                "games": db.count_games(),
                "last_refresh_at": db.get_last_refresh_at(),
            }
        )

    @app.get("/captcha.svg")
    def captcha_image() -> Response:
        db = get_db()
        code = _issue_captcha(db, app_config)
        svg = render_captcha_svg(code)
        resp = Response(svg, mimetype="image/svg+xml")
        resp.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp.headers["Pragma"] = "no-cache"
        return resp

    @app.route("/login", methods=["GET", "POST"])
    def login() -> Any:
        if session.get("authenticated"):
            return redirect(url_for("movies"))

        error: str | None = None
        username_value = ""
        csrf_token = _ensure_csrf_token()
        next_url = request.args.get("next") or request.form.get("next") or ""
        if not next_url.startswith("/") or next_url.startswith("//"):
            next_url = url_for("movies")

        if request.method == "POST":
            db = get_db()
            username_value = request.form.get("username", "").strip()
            password_value = request.form.get("password", "")
            captcha_value = request.form.get("captcha", "").strip()
            captcha_id = session.pop("captcha_id", None)

            if not _validate_csrf():
                error = "Your session expired. Please try again."
            elif not db.verify_and_consume_captcha(captcha_id, captcha_value):
                error = "Invalid or expired captcha code. Please try again."
            else:
                matched_user = next(
                    (
                        user
                        for user in users
                        if hmac.compare_digest(username_value, user.username)
                        and hmac.compare_digest(password_value, user.password)
                    ),
                    None,
                )
                if matched_user is not None:
                    session.clear()
                    session.permanent = True
                    session["authenticated"] = True
                    session["username"] = matched_user.username
                    session["is_admin"] = matched_user.is_admin
                    session["areas"] = list(matched_user.areas)
                    session["csrf_token"] = secrets.token_urlsafe(32)
                    return redirect(next_url)
                error = "Invalid username or password."

        return render_template(
            "login.html",
            error=error,
            username=username_value,
            csrf_token=csrf_token,
            next_url=next_url,
            captcha_ts=int(datetime.now(timezone.utc).timestamp() * 1000),
        )

    @app.post("/logout")
    @login_required(None)
    def logout() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        session.clear()
        return redirect(url_for("login"))

    def admin_required(view: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(view)
        def wrapped(*args: Any, **kwargs: Any) -> Any:
            if not session.get("authenticated"):
                return jsonify({"error": "Authentication required."}), 401
            if not session.get("is_admin"):
                return jsonify({"error": "Administrator access required."}), 403
            return view(*args, **kwargs)

        return wrapped

    @app.get("/admin")
    @login_required(None)
    def admin_page() -> str:
        if not session.get("is_admin"):
            return render_not_found()
        db = get_db()
        stats = db.get_stats()
        return render_template(
            "admin.html",
            username=session.get("username", ""),
            is_admin=True,
            user_areas=session.get("areas", []),
            csrf_token=_ensure_csrf_token(),
            last_refresh_at=stats["last_refresh_at"],
            last_refresh_status=stats["last_refresh_status"],
            unread_errors=stats["unread_errors"],
            active_nav="admin",
            database_path=str(app_config.database.path),
            movie_api_base_url=app_config.movie_api.base_url,
            refresh_settings=db.get_refresh_settings(),
            last_movies_refresh_at=db.get_last_movies_refresh_at(),
            last_games_refresh_at=db.get_last_games_refresh_at(),
        )

    @app.post("/api/admin/stop-refresh")
    @admin_required
    def api_admin_stop_refresh() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        with refresh_state_lock:
            web_refresh_active = refresh_state["in_progress"]
        if not web_refresh_active and not is_refresh_running(app_config):
            return jsonify({
                "status": "not_running",
                "message": "There is no active data refresh to stop.",
            }), 409
        db = get_db()
        db.set_metadata("refresh_cancel_requested", "1")
        app.logger.warning("Administrator %s requested cancellation of the active data refresh.", session.get("username", ""))
        return jsonify({
            "status": "stop_requested",
            "message": "Stop requested. The refresh will stop at its next safe checkpoint.",
        }), 202

    @app.post("/api/admin/refresh-settings")
    @admin_required
    def api_admin_refresh_settings() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        payload = request.get_json(silent=True) or {}
        movies_enabled = payload.get("movies")
        games_enabled = payload.get("games")
        watchmode_enabled = payload.get("watchmode")
        tmdb_details_enabled = payload.get("tmdb_details")
        if (
            not isinstance(movies_enabled, bool)
            or not isinstance(games_enabled, bool)
            or not isinstance(watchmode_enabled, bool)
            or not isinstance(tmdb_details_enabled, bool)
        ):
            return jsonify({"error": "Movies, games, Watchmode, and TMDB details must be boolean values."}), 400
        db = get_db()
        db.set_refresh_settings(
            movies=movies_enabled, games=games_enabled, watchmode=watchmode_enabled,
            tmdb_details=tmdb_details_enabled,
        )
        return jsonify({"settings": db.get_refresh_settings()})

    @app.post("/api/admin/server-action")
    @admin_required
    def api_admin_server_action() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        payload = request.get_json(silent=True) or {}
        action = str(payload.get("action") or "").strip()
        if payload.get("confirm") is not True:
            return jsonify({"error": "Confirmation is required."}), 400

        if action == "pull":
            repo_path = Path(__file__).resolve().parents[1]
            command = ["/usr/bin/git", "-C", str(repo_path), "pull", "--ff-only", "origin", "main"]
            success_message = "Code pulled from GitHub successfully."
        elif action in {"restart-daemon", "restart-web"}:
            service_name = {
                "restart-daemon": "library-tracker",
                "restart-web": "library-tracker-web",
            }[action]
            if action == "restart-web":
                command = [
                    "/usr/bin/sudo", "-n", "/usr/bin/systemd-run",
                    "--unit=library-tracker-web-admin-restart",
                    "--on-active=3s",
                    "/usr/bin/systemctl", "restart", service_name,
                ]
                success_message = "Restart scheduled; waiting for the web service to return."
            else:
                command = ["/usr/bin/sudo", "-n", "/usr/bin/systemctl", "restart", service_name]
                success_message = f"{service_name} restarted successfully."
        else:
            return jsonify({"error": "Unsupported server action."}), 400

        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=180, check=False
            )
        except subprocess.TimeoutExpired:
            return jsonify({"error": "The operation timed out."}), 504
        except OSError as exc:
            return jsonify({"error": f"Could not run operation: {exc}"}), 500

        output = (result.stdout or "") + (result.stderr or "")
        if result.returncode != 0:
            return jsonify({
                "error": f"Operation failed (exit code {result.returncode}).",
                "output": output[-12000:],
            }), 500
        return jsonify({"message": success_message, "output": output[-12000:]})

    @app.get("/api/admin/logs")
    @admin_required
    def api_admin_logs() -> Any:
        service = request.args.get("service", "library-tracker")
        if service not in {"library-tracker", "library-tracker-web"}:
            return jsonify({"error": "Unsupported service."}), 400
        try:
            requested_lines = int(request.args.get("lines", "150"))
        except (TypeError, ValueError):
            return jsonify({"error": "Log count must be a whole number."}), 400
        if not 1 <= requested_lines <= 2000:
            return jsonify({"error": "Log count must be between 1 and 2000."}), 400

        search_text = request.args.get("search", "").strip()
        command = [
            "/usr/bin/journalctl", "-u", service, "--no-pager", "--reverse",
            "-o", "short-iso", "-n", "5000",
        ]
        try:
            result = subprocess.run(
                command, capture_output=True, text=True, timeout=30, check=False
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return jsonify({"error": f"Could not read service logs: {exc}"}), 500
        if result.returncode != 0:
            return jsonify({
                "error": "Could not read service logs. Ensure the web-service user can read the systemd journal.",
                "details": (result.stderr or "")[-4000:],
            }), 500

        log_lines = result.stdout.splitlines()
        if search_text:
            needle = search_text.casefold()
            log_lines = [line for line in log_lines if needle in line.casefold()]
        # journalctl --reverse returns newest entries first; preserve that
        # order after filtering and apply the requested limit from the top.
        selected = log_lines[:requested_lines]
        return jsonify({
            "service": service,
            "requested_lines": requested_lines,
            "search": search_text,
            "total_matching_lines": len(log_lines),
            "logs": selected,
        })

    @app.post("/api/admin/database-query")
    @admin_required
    def api_admin_database_query() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        payload = request.get_json(silent=True) or {}
        query = str(payload.get("query") or "").strip()
        if not query:
            return jsonify({"error": "Enter a SQL query."}), 400
        # The connection is opened read-only and query_only is also enabled as
        # defence in depth. SQLite permits a single statement per execute().
        first_token = query.lstrip().split(None, 1)[0].rstrip(";").upper()
        if first_token not in {"SELECT", "WITH", "EXPLAIN"}:
            return jsonify({"error": "Only read-only SELECT, WITH, and EXPLAIN queries are allowed."}), 400
        connection = None
        try:
            db_uri = app_config.database.path.resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(db_uri, uri=True, timeout=10)
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA query_only = ON")
            cursor = connection.execute(query)
            columns = [item[0] for item in (cursor.description or [])]
            if not columns:
                return jsonify({"error": "The query did not return a result set."}), 400
            rows = cursor.fetchmany(10001)
            if len(rows) > 10000:
                return jsonify({"error": "Query returned more than 10,000 rows. Add a LIMIT clause and try again."}), 413
            if request.headers.get("Accept", "").startswith("text/csv"):
                output = io.StringIO(newline="")
                writer = csv.writer(output)
                writer.writerow(columns)
                for row in rows:
                    values = []
                    for value in row:
                        if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
                            value = "'" + value
                        values.append(value)
                    writer.writerow(values)
                response = Response(output.getvalue(), mimetype="text/csv; charset=utf-8")
                response.headers["Content-Disposition"] = 'attachment; filename="library-tracker-query.csv"'
                response.headers["Cache-Control"] = "no-store"
                return response
            return jsonify({
                "columns": columns,
                "rows": [list(row) for row in rows],
                "row_count": len(rows),
                "max_rows": 10000,
            })
        except sqlite3.Error as exc:
            return jsonify({"error": f"SQLite error: {exc}"}), 400
        finally:
            if connection is not None:
                connection.close()

    @app.post("/api/admin/movie-api-query")
    @admin_required
    def api_admin_movie_api_query() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        payload = request.get_json(silent=True) or {}
        endpoint = str(payload.get("endpoint") or "").strip()
        if not endpoint:
            return jsonify({"error": "Enter an API endpoint path."}), 400
        parsed = urlsplit(endpoint)
        path = parsed.path
        if parsed.scheme or parsed.netloc or not path.startswith("/") or path.startswith("//") or ".." in path.split("/") or "\\\\" in path:
            return jsonify({"error": "Use a relative API path on the configured Watchmode API host."}), 400
        if not all(part and all(ch.isalnum() or ch in "_-" for ch in part) for part in path.strip("/").split("/")):
            return jsonify({"error": "The endpoint path contains unsupported characters."}), 400
        params = dict(parse_qsl(parsed.query, keep_blank_values=True))
        extra_params = payload.get("params")
        if extra_params is not None:
            if not isinstance(extra_params, dict):
                return jsonify({"error": "Additional parameters must be a JSON object."}), 400
            params.update({str(key): str(value) for key, value in extra_params.items()})
        movie_cfg = app_config.movie_api
        if not movie_cfg.enabled or not movie_cfg.api_key_secret_ocid:
            return jsonify({"error": "Watchmode API is not enabled or its OCI Vault secret is not configured."}), 503
        client = None
        try:
            api_key = load_api_key_from_oci(movie_cfg.api_key_secret_ocid)
            client = WatchmodeClient(
                api_key,
                base_url=movie_cfg.base_url,
                timeout=movie_cfg.request_timeout_seconds,
                max_retries=movie_cfg.max_retries,
                retry_backoff=movie_cfg.retry_backoff_seconds,
                request_delay=movie_cfg.request_delay_seconds,
                page_size=movie_cfg.page_size,
                user_agent=app_config.api.user_agent,
                provider_aliases=movie_cfg.provider_aliases,
            )
            result = client._get_json(path, params)
            return jsonify({"endpoint": path, "params": params, "result": result})
        except Exception as exc:
            app.logger.exception("Admin Watchmode API query failed")
            return jsonify({"error": str(exc)}), 502
        finally:
            if client is not None:
                client.close()

    @app.get("/api/refresh/status")
    @login_required(None)
    def api_refresh_status() -> Response:
        in_progress = refresh_is_in_progress()
        db = get_db()
        return jsonify(
            {
                "in_progress": in_progress,
                "last_refresh_at": db.get_last_refresh_at(),
            }
        )

    @app.post("/api/refresh")
    @admin_required
    def api_refresh() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403

        with refresh_state_lock:
            if refresh_state["in_progress"] or is_refresh_running(app_config):
                return jsonify(
                    {
                        "status": "already_running",
                        "error": "A data refresh is already in progress.",
                    }
                ), 409
            refresh_state["in_progress"] = True

        def execute_refresh() -> None:
            try:
                run_refresh(app_config, trigger_type="manual:web")
            except RefreshAlreadyRunningError:
                pass
            except Exception:
                app.logger.exception("Manual web data refresh failed")
            finally:
                with refresh_state_lock:
                    refresh_state["in_progress"] = False

        if app.config["TESTING"]:
            execute_refresh()
            status = "started"
        else:
            threading.Thread(
                target=execute_refresh,
                name="library-tracker-manual-refresh",
                daemon=True,
            ).start()
            status = "started"

        return jsonify(
            {
                "status": status,
                "in_progress": True,
                "message": "Data refresh started.",
            }
        ), 202

    @app.get("/library")
    @login_required("library")
    def library() -> str:
        db = get_db()
        stats = db.get_stats()
        filter_options = db.get_filter_options()
        return render_template(
            "library.html",
            username=session.get("username", ""),
            is_admin=session.get("is_admin", False),
            user_areas=session.get("areas", []),
            csrf_token=_ensure_csrf_token(),
            page_refresh_at=db.get_last_games_refresh_at(),
            last_refresh_status=stats["last_refresh_status"],
            unread_errors=stats["unread_errors"],
            total_library_games=stats["total_games"],
            page_size=app_config.web.page_size,
            systems=filter_options["systems"],
            genres=filter_options["genres"],
            game_types=filter_options["game_types"],
            default_systems=_DEFAULT_SYSTEMS,
            default_game_types=filter_options["game_types"],
            all_actions=_ALL_FILTER_ACTIONS,
            default_actions=_DEFAULT_ACTIONS,
            default_availability=_DEFAULT_AVAILABILITY,
            sort_options=_SORT_OPTIONS,
            active_nav="library",
        )

    @app.get("/")
    @login_required(None)
    def movies() -> str:
        db = get_db()
        stats = db.get_stats()
        return render_template(
            "movies.html",
            username=session.get("username", ""),
            is_admin=session.get("is_admin", False),
            user_areas=session.get("areas", []),
            csrf_token=_ensure_csrf_token(),
            page_refresh_at=db.get_last_movies_refresh_at(),
            last_refresh_status=stats["last_refresh_status"],
            unread_errors=stats["unread_errors"],
            active_nav="movies",
            default_country=app_config.movie_api.countries[0],
            page_size=app_config.web.page_size,
            configured_providers=list(app_config.movie_api.providers),
            provider_aliases=app_config.movie_api.provider_aliases,
        )
    
    @app.get("/api/shows")
    @login_required(None)
    def api_shows() -> Response:
        api_started = time.perf_counter()
        movie_db = get_movie_db()
        # Movies use the first configured country internally; country is not a user-facing filter.
        country = app_config.movie_api.countries[0].strip().lower()

        def selected_values(name: str) -> list[str] | None:
            if name in request.args:
                return request.args.getlist(name)
            if request.args.get(f"{name}_explicit") == "1":
                return []
            return None

        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1
        search_started = time.perf_counter()
        rows, total = movie_db.search_shows(
            query=request.args.get("q", ""),
            country=country,
            user_id=session.get("username", ""),
            page=page,
            page_size=app_config.web.page_size,
            show_types=selected_values("types"),
            availabilities=selected_values("availability"),
            actions=selected_values("actions"),
            genres=selected_values("genres"),
            providers=selected_values("providers"),
            age_ratings=selected_values("age_ratings"),
        )
        search_ms = (time.perf_counter() - search_started) * 1000

        serialization_started = time.perf_counter()
        shows = []
        json_fields = ("genres_json", "image_set_json", "streaming_options_json", "actions_json", "age_ratings_json")
        for row in rows:
            item = dict(row)
            for key in json_fields:
                try:
                    item[key.removesuffix("_json")] = json.loads(item.pop(key) or ("[]" if key in {
                        "genres_json", "actions_json", "age_ratings_json"
                    } else "{}"))
                except (TypeError, ValueError):
                    item[key.removesuffix("_json")] = [] if key in {
                        "genres_json", "actions_json", "age_ratings_json"
                    } else {}
            shows.append(item)
        serialization_ms = (time.perf_counter() - serialization_started) * 1000

        filters_started = time.perf_counter()
        filter_options = movie_db.get_filter_options(
            country, list(app_config.movie_api.providers), app_config.movie_api.provider_aliases
        )
        filters_ms = (time.perf_counter() - filters_started) * 1000
        response = jsonify({
            "shows": shows,
            "total": total,
            "page": page,
            "page_size": app_config.web.page_size,
            "filter_options": filter_options,
            "configured_providers": list(app_config.movie_api.providers),
            "provider_aliases": app_config.movie_api.provider_aliases,
            "action_types": movie_db.list_action_types(),
        })
        response_bytes = len(response.get_data())
        app.logger.info(
            "Movies API timing: country=%s page=%d returned=%d total=%d search_ms=%.1f serialization_ms=%.1f filters_ms=%.1f total_ms=%.1f response_bytes=%d",
            country, page, len(shows), total, search_ms, serialization_ms, filters_ms,
            (time.perf_counter() - api_started) * 1000, response_bytes,
        )
        return response

    @app.post("/api/shows/<path:show_id>/actions")
    @login_required(None)
    def api_set_show_action(show_id: str) -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        payload = request.get_json(silent=True) or {}
        action = str(payload.get("action") or "")
        active = payload.get("active", True)
        if not isinstance(active, bool):
            return jsonify({"error": "The active field must be true or false."}), 400
        try:
            updated = get_movie_db().set_action(
                show_id, action, user_id=session.get("username", ""), active=active
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if not updated:
            return jsonify({"error": "Show not found."}), 404
        return jsonify({"show_id": show_id, "action": action, "active": active})

    @app.get("/errors")
    @login_required("errors")
    def errors_page() -> str:
        db = get_db()
        stats = db.get_stats()
        return render_template(
            "errors.html",
            username=session.get("username", ""),
            is_admin=session.get("is_admin", False),
            user_areas=session.get("areas", []),
            csrf_token=_ensure_csrf_token(),
            last_refresh_at=stats["last_refresh_at"],
            last_refresh_status=stats["last_refresh_status"],
            unread_errors=stats["unread_errors"],
            total_library_games=stats["total_games"],
            active_nav="errors",
        )

    @app.get("/api/filters")
    @login_required("library")
    def api_filters() -> Response:
        db = get_db()
        opts = db.get_filter_options()
        return jsonify(
            {
                "systems": opts["systems"],
                "genres": opts["genres"],
                "game_types": opts["game_types"],
                "default_systems": _DEFAULT_SYSTEMS,
                "all_actions": _ALL_FILTER_ACTIONS,
                "default_actions": _DEFAULT_ACTIONS,
                "default_availability": _DEFAULT_AVAILABILITY,
            }
        )

    @app.get("/api/games")
    @login_required("library")
    def api_games() -> Response:
        db = get_db()

        def _get_list_param(name: str, default: list[str] | None) -> list[str] | None:
            # Explicit empty markers let multi-select filters represent "0 checked".
            if name in request.args:
                return request.args.getlist(name)
            if request.args.get(f"{name}_explicit") == "1":
                return []
            return default

        search = request.args.get("q", "").strip()
        systems = _get_list_param("systems", _DEFAULT_SYSTEMS)
        genres = _get_list_param("genres", None)
        game_types = _get_list_param("game_types", None)
        actions = _get_list_param("actions", _DEFAULT_ACTIONS)
        availability = _get_list_param("availability", _DEFAULT_AVAILABILITY)
        added_after = request.args.get("added_after", "").strip() or None

        discounted_only = request.args.get("discounted") in {"1", "true", "on"}
        coop_only = request.args.get("coop") in {"1", "true", "on"}
        local_mp_only = request.args.get("local_mp") in {"1", "true", "on"}
        demo_only = request.args.get("demo") in {"1", "true", "on"}

        sort = request.args.get("sort", "discount_desc").strip()
        valid_sorts = {key for key, _ in _SORT_OPTIONS}
        if sort not in valid_sorts:
            sort = "discount_desc"

        try:
            page = max(1, int(request.args.get("page", "1")))
        except ValueError:
            page = 1

        try:
            page_size = int(request.args.get("page_size", str(app_config.web.page_size)))
        except ValueError:
            page_size = app_config.web.page_size
        page_size = max(1, min(200, page_size))

        # Validate actions gracefully before querying
        try:
            rows, total = db.search_games(
                search=search or None,
                systems=systems,
                genres=genres,
                game_types=game_types,
                availability=availability,
                added_after=added_after,
                discounted_only=discounted_only,
                coop_only=coop_only,
                local_multiplayer_only=local_mp_only,
                demo_only=demo_only,
                actions=actions,
                user_id=session.get("username", ""),
                sort=sort,
                page=page,
                page_size=page_size,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400

        total_pages = max(1, (total + page_size - 1) // page_size) if total > 0 else 1
        if page > total_pages and total > 0:
            page = total_pages
            rows, total = db.search_games(
                search=search or None,
                systems=systems,
                genres=genres,
                game_types=game_types,
                availability=availability,
                added_after=added_after,
                discounted_only=discounted_only,
                coop_only=coop_only,
                local_multiplayer_only=local_mp_only,
                demo_only=demo_only,
                actions=actions,
                user_id=session.get("username", ""),
                sort=sort,
                page=page,
                page_size=page_size,
            )

        serialized = [_serialize_game(row, app_config.web.store_base_url) for row in rows]
        return jsonify(
            {
                "games": serialized,
                "total": total,
                "page": page,
                "page_size": page_size,
                "total_pages": total_pages,
                "sort": sort,
                "last_refresh_at": db.get_last_refresh_at(),
                "last_games_refresh_at": db.get_last_games_refresh_at(),
                "unread_errors": db.count_unread_errors(),
            }
        )

    @app.post("/api/games/<fs_id>/action")
    @login_required("library")
    def api_set_action(fs_id: str) -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403

        payload = request.get_json(silent=True) or {}
        raw_action = payload.get("action")

        parsed: UserAction | None
        if raw_action is None or str(raw_action).strip().lower() in {
            "",
            "none",
            "clear",
            "unset",
        }:
            parsed = None
        else:
            try:
                parsed = UserAction.parse(str(raw_action))
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400

        db = get_db()
        clear_action = str(payload.get("action_key") or "")
        updated = db.set_user_action(
            fs_id,
            parsed,
            user_id=session.get("username", ""),
            clear_action=clear_action,
        )
        if updated is None:
            return jsonify({"error": "Game not found."}), 404

        return jsonify(
            {
                "fs_id": updated["fs_id"],
                "user_action": updated["user_action"],
                "user_action_updated_at": updated["user_action_updated_at"],
                "bought": bool(updated.get("bought")),
                "bought_updated_at": updated.get("bought_updated_at"),
            }
        )

    @app.get("/api/errors")
    @login_required("errors")
    def api_errors() -> Response:
        db = get_db()
        unread_only = request.args.get("unread_only") in {"1", "true"}
        try:
            limit = max(1, min(500, int(request.args.get("limit", "200"))))
        except ValueError:
            limit = 200
        items = db.get_refresh_errors(unread_only=unread_only, limit=limit)
        return jsonify(
            {
                "errors": items,
                "unread_count": db.count_unread_errors(),
            }
        )

    @app.post("/api/errors/<int:error_id>/read")
    @login_required("errors")
    def api_mark_error_read(error_id: int) -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        db = get_db()
        updated = db.mark_error_read(error_id)
        if not updated:
            return jsonify({"error": "Error record not found."}), 404
        return jsonify(
            {
                "id": error_id,
                "is_read": True,
                "unread_count": db.count_unread_errors(),
            }
        )

    @app.post("/api/errors/read-all")
    @login_required("errors")
    def api_mark_all_errors_read() -> Any:
        if not _validate_csrf():
            return jsonify({"error": "Invalid CSRF token."}), 403
        db = get_db()
        marked = db.mark_all_errors_read()
        return jsonify(
            {
                "marked_count": marked,
                "unread_count": db.count_unread_errors(),
            }
        )

    return app
