# LibraryTracker

A lightweight Python data aggregator and **mobile-friendly dark-theme web app** that tracks games from a configured store, fetches prices and active discounts, stores everything in SQLite, lets you record personal actions (`Liked`, `Disliked`, `Neutral`, `Bought`), and logs refresh errors you can review and mark as read.

The current store integration uses the Nintendo Europe catalog and pricing APIs. Store-specific URLs, system names, and metadata remain in the integration and configuration.

Built to run reliably on an **Oracle Cloud Always Free Linux VM** (ARM64 Ampere A1 or AMD E2.1.Micro).

## Features

- **Movies & series library:** imports Watchmode streaming availability before the Nintendo catalogue refresh. It queries Romania (`ro`) and the configured providers (Netflix, Prime Video, Max/HBO, Disney+, and Rakuten TV) using Watchmode source IDs. Store the Watchmode API key in OCI Vault and set `LIBRARY_TRACKER_WATCHMODE_API_SECRET_OCID`.
- **Country-aware availability:** movie and series availability is tracked independently per configured country. A country is reconciled only after every 250-title page and every requested title-detail/source lookup completes successfully. Watchmode's List Titles endpoint returns lightweight records, so the refresh also requests each title's details with appended regional sources.
- **Library actions:** global `Seen` and `Bought` states, plus per-user `Like`, `Dislike`, `Neutral`, and `Save for later` actions for streaming shows.
- **Watchmode usage controls:** the Admin page can independently disable per-title Details and Sources calls. With both disabled, Watchmode is used only for the provider directory and paginated List Titles requests.
- **TMDB enrichment:** optionally enriches Watchmode titles with the selected metadata (IMDb/TMDB IDs, plot, dates, runtime, genres, languages, ratings, posters, videos, age ratings, and TV seasons) and Romanian provider availability (subscription, free, ads, rent, and buy). TMDB data is stored locally; metadata defaults to a 30-day cache and provider availability to a 24-hour cache. Configure a TMDB API Read Access Token in OCI Vault and set `tmdb.enabled: true`.
- **Watchmode credit usage:** each List Titles page costs 1 credit for Romania; each title Details request with appended Sources costs 2 credits. Disabling both per-title Watchmode settings avoids those per-title Watchmode charges. The provider directory costs 1 credit per refresh.


### Store Aggregation & Scheduler
- **Paginated catalog sync**: Fetches games and DLC from `https://searching.nintendo-europe.com/en/select?q=*&fq=type::GAME%20OR%20type:DLC&start=<start>&rows=<rows>` (0-indexed Solr pagination).
- **Rich metadata**: Stores title, artwork, store URL, `system_names_txt` (including `Nintendo Switch 2`), `pretty_date_s`, `date_from`, `game_category`, `product_catalog_description_s`, `publisher`, `age_rating_value`, `coop_play_b`, `players_from_system_i` / `players_to_system_i`, `players_from_local_i` / `players_to_local_i`, `players_from_online_i` / `players_to_online_i`, and `demo_availability`.
- **Upsert & preservation**: Inserts new games and updates catalog data while preserving `added_at`, the globally shared `Bought` state, and each user’s personal Like/Dislike/Neutral action.
- **Configurable daily schedule**: Default `04:00` and `16:00` (4 AM & 4 PM) in `config.yaml`, supporting 24h (`"04:00"`) or 12h (`"4 AM"`) format and any IANA timezone.
- **EUR pricing & active discounts**: Batched calls to `https://api.ec.nintendo.com/v1/price?country=DE&lang=en`, verifying `discount_price` against `start_datetime` and `end_datetime`.
- **Refresh error tracking**: All refresh/pricing errors are saved in `refresh_errors` with read/unread state.

### Web Application (Dark Theme, Mobile-Friendly)
- **Multi-user login with captcha**: User credentials and per-user access settings are loaded from an OCI Vault secret; a user can be an admin or be granted access to the Library and/or Errors areas. Captcha state is shared across workers in SQLite, with CSRF protection and `HttpOnly` session cookies.
- **Romania-local refresh time**: The last refresh timestamp is shown in the `Europe/Bucharest` timezone.
- **Last refresh banner**: Always visible in the sticky top header with status indicator.
- **Paginated games list**: Configurable via `web.page_size` (default: **25** games per page).
- **Rich game cards**:
  - Entire card opens the game on the configured store in a new tab.
  - Clicking the game image toggles extra game and price information.
  - Bold title, image, highlighted badges for supported systems, launch date, and categories.
  - Large bold price display — strikethrough regular price + discounted price + discount % + expiry date when discounted.
  - Catalog description (`product_catalog_description_s`), publisher, `PEGI <value>`, `Co-op`, `Single System (X-Y)`, `Local Wireless (X-Y)`, `Online (X-Y)`, and `Demo available`.
  - Clickable **Like**, **Dislike**, **Neutral**, and **Bought** buttons that persist immediately and indicate the active action (click an active button again to clear it).
- **Sorting**: Discount %, Price (lowest), Price (highest), Date (newest), Date (oldest).
- **Filtering** (sidebar on desktop, slide-over drawer on mobile, synced to URL):
  - Playable on (defaults to the most common supported systems)
  - Discounted only
  - Genre (`game_category`)
  - Game type (`game_type`, all values selected by default)
  - Added After date (clearable)
  - Multiplayer (`Co-op play`, `Local multiplayer`)
  - Text search (`title` and `publisher`)
  - Actions (default: `Liked`, `Neutral`, `No action` checked; `Bought`, `Disliked` unchecked)
  - Demo available
- **Refresh Errors page (`/errors`)**: View all or unread-only errors with badge count in the nav bar, mark individual errors as read, or mark all as read.
- **Not Found page**: Unknown pages and pages outside a logged-in user's access areas show a 404 page with the appropriate Sign In or Sign Out action.

## Quick Start

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 1. Smoke test data fetch (50 games + EUR prices)
python3 main.py run-once --max-games 50

# 2. Launch the web UI (http://localhost:8080)
python3 main.py web
# Or with gunicorn (production):
# gunicorn --workers 2 --threads 4 --bind 0.0.0.0:8080 wsgi:app

# 3. Run the recurring daily scheduler
python3 main.py daemon
```

For full **Oracle Cloud Linux** deployment instructions (including creating the Vault secret, configuring instance-principal access, VCN ingress rules, firewall, `systemd` services, and HTTPS with Caddy), see [docs/ORACLE_CLOUD_SETUP.md](docs/ORACLE_CLOUD_SETUP.md).

The web server requires `LIBRARY_TRACKER_WEB_USERS_SECRET_OCID` and an OCI compute instance principal that can read that Vault secret; it intentionally does not fall back to credentials in the config file or environment variables.

## CLI Commands

| Command | Description |
| --- | --- |
| `python3 main.py web [--host H] [--port P]` | Starts the web application (dev server) |
| `python3 main.py daemon` | Runs the recurring daily refresh scheduler |
| `python3 main.py run-once [--max-games N] [--skip-prices]` | Runs one store refresh immediately |
| `python3 main.py status` | Displays DB stats, `last_refresh_at`, unread errors, and schedule |
| `python3 main.py history [--limit N]` | Shows recent entries from `refresh_runs` |
| `python3 main.py list [...]` | Queries stored games from the terminal |
| `python3 main.py show <fs_id_or_nsuid>` | Prints the full JSON record for one game |
| `python3 main.py set-action <fs_id_or_nsuid> <Liked\|Disliked\|Neutral\|Bought\|clear>` | Sets or clears `user_action` |

## Running Tests

```bash
python3 -m unittest discover -s tests -v
```
