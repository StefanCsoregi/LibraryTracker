# Nintendo Store Tracker

A lightweight Python application that tracks games from the Nintendo Europe Store, fetches EUR prices and active discounts from the Nintendo eShop pricing API, stores everything in SQLite, preserves when each game was added to your library, and keeps a dedicated field for your personal game actions (`Liked`, `Disliked`, `Neutral`, `Bought`).

Built to run reliably on a low-resource **Oracle Cloud Always Free Linux VM** (ARM64 Ampere A1 or AMD E2.1.Micro).

## Features

- **Paginated catalog sync**: Fetches games from `https://searching.nintendo-europe.com/en/select?q=*&fq=type:GAME&start=<start>&rows=<rows>` page by page (low memory footprint). Note: Solr pagination is 0-indexed (`start=0` returns the first game).
- **Upsert behavior**: Inserts new games and updates existing ones on subsequent runs while **preserving** `added_at` and your `user_action`.
- **Configurable daily schedule**: Edit `schedule.refresh_times` and `schedule.timezone` in `config.yaml` (default: **04:00** and **16:00** — 4 AM and 4 PM). Supports both 24-hour (`"04:00"`, `"16:00"`) and 12-hour (`"4 AM"`, `"4:00 PM"`) notation.
- **Last refresh tracking**: Persists `last_refresh_at`, status, trigger, and run metrics in SQLite (`app_metadata` + `refresh_runs` history table).
- **EUR pricing & active discounts**: Queries `https://api.ec.nintendo.com/v1/price` in batches (default `country=DE`, `lang=en`, `50` NSUIDs per call). Checks `discount_price` together with `start_datetime` and `end_datetime` to store exact `regular_price`, `discount_price`, `discount_amount`, `discount_percent`, and `current_price` in EUR.
- **Library timestamp & user actions**:
  - `added_at`: UTC ISO-8601 timestamp recorded once when a game first enters the DB.
  - `user_action`: Nullable field constrained to `'Liked'`, `'Disliked'`, `'Neutral'`, or `'Bought'` (plus `user_action_updated_at`).

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Quick smoke test (fetches 50 games + their EUR prices)
python3 main.py run-once --max-games 50

# Check status, last refresh time, and upcoming schedule
python3 main.py status

# Browse active discounts
python3 main.py list --on-sale --order-by discount --limit 20

# Set your action for a game (by fs_id or NSUID)
python3 main.py set-action 1316162 Liked

# Run the recurring daily scheduler (uses config.yaml times)
python3 main.py daemon
```

For full deployment instructions on **Oracle Cloud Infrastructure (OCI)** with `systemd` (or `cron`), see [docs/ORACLE_CLOUD_SETUP.md](docs/ORACLE_CLOUD_SETUP.md).

## CLI Commands

| Command | Description |
| --- | --- |
| `python3 main.py daemon` | Runs continuously and triggers refreshes at the times configured in `config.yaml` |
| `python3 main.py run-once [--max-games N] [--skip-prices]` | Runs one refresh immediately |
| `python3 main.py status` | Displays DB stats, `last_refresh_at`, action counts, and next scheduled runs |
| `python3 main.py history [--limit N]` | Shows recent entries from `refresh_runs` |
| `python3 main.py list [--search TEXT] [--action ACTION] [--on-sale] [--has-price] [--order-by title\|added\|price\|discount] [--limit N]` | Queries stored games |
| `python3 main.py show <fs_id_or_nsuid>` | Prints the full JSON record for one game |
| `python3 main.py set-action <fs_id_or_nsuid> <Liked\|Disliked\|Neutral\|Bought\|clear>` | Sets or clears `user_action` |

## Configuration (`config.yaml`)

```yaml
schedule:
  timezone: "UTC" # e.g. "Europe/Bucharest" or "Europe/Berlin"
  refresh_times:
    - name: "Refresh 1"
      time: "04:00" # 4 AM
    - name: "Refresh 2"
      time: "16:00" # 4 PM
  run_on_startup_if_empty: true
```

When you change `config.yaml`, restart the service (`sudo systemctl restart nintendo-tracker`) to apply the new schedule.

## SQLite Database Schema

Default path: `data/nintendo_games.db` (WAL mode enabled so CLI reads work during active refreshes).

- **`games`**: Primary key `fs_id`, game metadata, `nsuid`, `nsuids_json`, EUR pricing (`regular_price`, `discount_price`, `discount_amount`, `discount_percent`, `discount_start_at`, `discount_end_at`, `has_active_discount`, `current_price`, `sales_status`, `price_currency`, `price_country`, `price_updated_at`, `price_checked_at`), `added_at`, `updated_at`, `user_action`, `user_action_updated_at`.
- **`refresh_runs`**: History of every run with timestamps, status (`running`/`success`/`partial`/`failed`), counts, duration, and errors.
- **`app_metadata`**: Key/value store containing `last_refresh_at`, `last_refresh_status`, `last_refresh_trigger`, `last_refresh_run_id`, and `last_refresh_summary`.

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
