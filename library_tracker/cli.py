"""Command-line interface for LibraryTracker."""

from __future__ import annotations

import argparse
import json
import logging
from logging.handlers import RotatingFileHandler
import sys
from typing import Sequence

from .config import AppConfig, load_config
from .database import GameDatabase
from .models import UserAction
from .scheduler import DailyScheduler, list_upcoming_runs
from .service import RefreshAlreadyRunningError, run_refresh


def _configure_logging(config: AppConfig) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if config.logging.file is not None:
        config.logging.file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                config.logging.file,
                maxBytes=5 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
        )

    logging.basicConfig(
        level=getattr(logging, config.logging.level, logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True,
    )


def _format_price(game: dict) -> str:
    currency = game.get("price_currency") or "EUR"
    current = game.get("current_price")
    regular = game.get("regular_price")
    if current is None:
        status = game.get("sales_status")
        return status or "N/A"
    if game.get("has_active_discount") and regular is not None:
        pct = game.get("discount_percent")
        pct_str = f" (-{pct:.0f}%)" if pct is not None else ""
        return f"{current:.2f} {currency} (was {regular:.2f}{pct_str})"
    return f"{current:.2f} {currency}"


def _cmd_run_once(config: AppConfig, args: argparse.Namespace) -> int:
    try:
        stats = run_refresh(
            config,
            trigger_type="manual",
            max_games=args.max_games,
            skip_prices=args.skip_prices,
        )
    except RefreshAlreadyRunningError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    print(json.dumps(stats.to_summary_dict(), indent=2))
    return 0 if stats.status in {"success", "partial"} else 1


def _cmd_daemon(config: AppConfig, _args: argparse.Namespace) -> int:
    scheduler = DailyScheduler(config)
    scheduler.run_forever()
    return 0


def _cmd_status(config: AppConfig, _args: argparse.Namespace) -> int:
    with GameDatabase(config.database.path) as db:
        stats = db.get_stats()

    print(f"Database:            {config.database.path}")
    print(f"Last refresh (UTC):  {stats['last_refresh_at'] or 'Never'}")
    print(f"Last status:         {stats['last_refresh_status'] or 'N/A'}")
    print(f"Last trigger:        {stats['last_refresh_trigger'] or 'N/A'}")
    print(f"Total games:         {stats['total_games']}")
    print(f"Games with NSUID:    {stats['games_with_nsuid']}")
    print(f"Games with price:    {stats['games_with_price']}")
    print(f"Active discounts:    {stats['games_on_sale']}")
    print("User actions:")
    for label in ("Bought", "Not bought"):
        print(f"  {label:<10} {stats['actions'].get(label, 0)}")

    print(f"\nSchedule timezone:   {config.schedule.timezone}")
    print("Configured daily refreshes:")
    for entry in config.schedule.refresh_times:
        print(f"  - {entry.name}: {entry.formatted}")

    print("Upcoming refreshes:")
    for entry, dt in list_upcoming_runs(config.schedule, count=4):
        print(f"  - {entry.name}: {dt.isoformat()}")
    return 0


def _cmd_history(config: AppConfig, args: argparse.Namespace) -> int:
    with GameDatabase(config.database.path) as db:
        runs = db.get_refresh_history(limit=args.limit)

    if not runs:
        print("No refresh runs recorded yet.")
        return 0

    for run in runs:
        print(
            f"#{run['id']} [{run['status']}] trigger={run['trigger_type']} "
            f"started={run['started_at']} finished={run['finished_at'] or '-'} "
            f"duration={run['duration_seconds'] or 0:.1f}s "
            f"fetched={run['games_fetched']} (+{run['games_added']} / ~{run['games_updated']}) "
            f"prices={run['prices_updated']} errors={run['prices_errors']}"
        )
        if run.get("error_message"):
            print(f"    error: {run['error_message']}")
    return 0


def _cmd_list(config: AppConfig, args: argparse.Namespace) -> int:
    action = UserAction.parse(args.action) if args.action else None
    with GameDatabase(config.database.path) as db:
        games = db.query_games(
            search=args.search,
            action=action,
            on_sale_only=args.on_sale,
            has_price_only=args.has_price,
            limit=args.limit,
            order_by=args.order_by,
        )

    if not games:
        print("No matching games found.")
        return 0

    for game in games:
        action_label = "Bought" if game.get("bought") else (game.get("user_action") or "-")
        nsuid = game.get("nsuid") or "-"
        print(
            f"{game['fs_id']:<10} | {nsuid:<14} | {action_label:<8} | "
            f"{_format_price(game):<28} | {game['title']}"
        )
    return 0


def _cmd_show(config: AppConfig, args: argparse.Namespace) -> int:
    with GameDatabase(config.database.path) as db:
        game = db.get_game(args.identifier)

    if game is None:
        print(f"Game not found for identifier: {args.identifier}", file=sys.stderr)
        return 1

    print(json.dumps(game, indent=2, ensure_ascii=False))
    return 0


def _cmd_set_action(config: AppConfig, args: argparse.Namespace) -> int:
    if args.action.strip().lower() in {"clear", "none", "unset"}:
        parsed_action: UserAction | None = None
    else:
        parsed_action = UserAction.parse(args.action)

    with GameDatabase(config.database.path) as db:
        updated = db.set_user_action(args.identifier, parsed_action)

    if updated is None:
        print(f"Game not found for identifier: {args.identifier}", file=sys.stderr)
        return 1

    action_label = "Bought" if parsed_action == UserAction.BOUGHT and updated.get("bought") else (updated.get("user_action") or "Unset")
    print(
        f"Updated action for '{updated['title']}' (fs_id={updated['fs_id']}) "
        f"-> {action_label}"
    )
    return 0


def _cmd_web(config: AppConfig, args: argparse.Namespace) -> int:
    from .web import create_app

    app = create_app(config=config)
    host = args.host or config.web.host
    port = args.port or config.web.port
    app.run(host=host, port=port, debug=args.debug, threaded=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="library-tracker",
        description="Track store catalog games, prices, discounts, and user actions.",
    )
    parser.add_argument(
        "-c",
        "--config",
        default="config.yaml",
        help="Path to YAML configuration file (default: config.yaml)",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("daemon", help="Run the recurring daily refresh scheduler")

    web_parser = subparsers.add_parser("web", help="Run the web interface (development server)")
    web_parser.add_argument("--host", default=None, help="Bind host (default from config.yaml)")
    web_parser.add_argument("--port", type=int, default=None, help="Bind port (default from config.yaml)")
    web_parser.add_argument("--debug", action="store_true", help="Enable Flask debug mode")

    run_once_parser = subparsers.add_parser(
        "run-once", help="Run a single store refresh immediately"
    )
    run_once_parser.add_argument(
        "--max-games",
        type=int,
        default=None,
        help="Optional cap on games fetched (useful for smoke testing)",
    )
    run_once_parser.add_argument(
        "--skip-prices",
        action="store_true",
        help="Skip fetching store prices",
    )

    subparsers.add_parser("status", help="Show library stats, last refresh time, and schedule")

    history_parser = subparsers.add_parser("history", help="Show recent refresh runs")
    history_parser.add_argument("--limit", type=int, default=10, help="Number of runs to show")

    list_parser = subparsers.add_parser("list", help="List stored games with optional filters")
    list_parser.add_argument("--search", default=None, help="Filter by title substring")
    list_parser.add_argument(
        "--action",
        default=None,
        help="Filter by user action (Liked, Disliked, Neutral, Bought)",
    )
    list_parser.add_argument("--on-sale", action="store_true", help="Only show active discounts")
    list_parser.add_argument("--has-price", action="store_true", help="Only show priced games")
    list_parser.add_argument("--limit", type=int, default=25, help="Max games to display")
    list_parser.add_argument(
        "--order-by",
        choices=("title", "added", "price", "discount"),
        default="title",
        help="Sort order (default: title)",
    )

    show_parser = subparsers.add_parser("show", help="Show full JSON record for a game")
    show_parser.add_argument("identifier", help="Game fs_id or NSUID")

    action_parser = subparsers.add_parser(
        "set-action",
        help="Set user action (Liked, Disliked, Neutral, Bought, or clear)",
    )
    action_parser.add_argument("identifier", help="Game fs_id or NSUID")
    action_parser.add_argument(
        "action",
        help="One of: Liked, Disliked, Neutral, Bought, clear",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        config = load_config(args.config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 1

    _configure_logging(config)

    handlers = {
        "daemon": _cmd_daemon,
        "web": _cmd_web,
        "run-once": _cmd_run_once,
        "status": _cmd_status,
        "history": _cmd_history,
        "list": _cmd_list,
        "show": _cmd_show,
        "set-action": _cmd_set_action,
    }
    try:
        return handlers[args.command](config, args)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
