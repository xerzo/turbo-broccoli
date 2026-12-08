# Changelog

## [2.1.1] - 2026-12-08

### 🐛 `tg-comment` Database Lock & Long-Run Reliability Fix

Resolved `_gdbm.error: [Errno 11] Resource temporarily unavailable` on `data/tg-feed-bot.db` during long production runs by replacing exclusive-locked `dbm`/`gdbm` handles with explicit-lifecycle `sqlite3` storage and adding network timeouts.

### Fixed
- **Database Lock Contention (`_gdbm` Errno 11) in `tg-comment/anidl.py`** — Replaced `dbm.open()` (`_gdbm` in Python 3.12 containers, which holds exclusive non-blocking file locks and was never closed) with a `PostedDB` store backed by Python's built-in `sqlite3` (`timeout=30.0`), closing deterministically via context manager (`with FeedBot(config) as bot:`) after every polling cycle.
- **Automatic Legacy DB Migration** — Added transparent one-time migration in `PostedDB` to import existing keys from both legacy `dbm`/`gdbm` files (saving a `.dbm.bak` backup and falling back to a snapshot copy if locked) and Python 3.13 `dbm.sqlite3` (`Dict` table) databases without losing posted history.
- **Missing HTTP Timeouts in `tg-comment/anidl.py`** — Switched HTTP(S) RSS fetching in `parse_rss_entries()` to `requests.get(..., timeout=30)` before `feedparser.parse(res.content)` and added `timeout=30` to `requests.post()` in `send_telegram_message()`, preventing stalled connections from hanging a cycle indefinitely.
- **Null-Safe RSS & JSON Field Parsing** — Guarded optional/null fields (`links`, `description`, `author`, `title`, `data`, `target`, `parent`) in `parse_rss_entries()` and `parse_api_entries()`.

## [2.1.0] - 2026-11-07

### 🔒 Security, Multi-Feed API Support, & Unified Service Refactor

Refactored all three services (`tg-comment`, `anisearch`, `mongosync`) to decouple application secrets and state from image builds and git tracking, add rate-limit protection, and support both RSS and JSON API feeds.

### Added
- **API Feed Support in `tg-comment`** — Supports both RSS/Atom and JSON API feeds (`feed_type: "api"`) with customizable `base_url` for resolving relative paths to full URLs.
- **Comment Timestamp Footer in Telegram Messages** — Parses ISO 8601 (`createdAt`) and RFC/RSS dates to display a formatted timestamp footer (e.g. `🕒 Nov 04, 2026 • 20:47 UTC`) in each Telegram notification.
- **Rate Limit & Retry Handling** — Automatically detects Telegram HTTP 429 errors in `tg-comment`, respects `retry_after` parameter, and paces message dispatches with a configurable delay.
- **Rotating File & Stream Logging** — Standardized Python logging with `RotatingFileHandler` (5 MB, 3 backups) and `StreamHandler` across all three services:
  - `tg-comment/logs/tg-comment.log`
  - `anisearch/logs/anisearch.log`
  - `mongosync/logs/mongosync.log`
- **Config Templates (`example.config.json`)**:
  - `tg-comment/example.config.json` — multi-feed RSS and API template
  - `anisearch/example.config.json` — bot credentials, channel settings, and forum thread filters
  - `mongosync/example.config.json` — cluster URI, database names, and sync interval
- **Root `.dockerignore`** — Prevents active configs, database files, session data, virtual environments, and logs from being baked into container layers.
- **Pyrogram Dedicated Session Folder** — Configured `anisearch` to store `.session` files in `session/` to enable persistent host mounting without file-vs-directory collision.
- **`uvloop` Integration in `anisearch`** — Set `uvloop.EventLoopPolicy` for high-throughput asynchronous networking.
- **Batched & Flood-Safe Broadcast in `anisearch`** — Replaced instant broadcast loop with batched execution (25 users/batch), automatic `FloodWait` sleep-and-retry, inactive/blocked user pruning, live progress updates, and async task execution.
- **Configurable Branding & Start Buttons in `anisearch`** — Allows customizing bot title, website link, updates channel, community chat, or custom button layouts in `config.json` without editing Python code.
- **Group Mention & Reply Search in `anisearch`** — Enables searching in Telegram groups by mentioning the bot (`@bot keyword`) or replying to bot messages, alongside dedicated forum topic threads and optional global group text search.
- **Bot & Host Uptime Metrics in `/stats`** — Enhanced `/stats` in `anisearch/anidlsearch.py` with human-readable bot uptime (elapsed time since process boot formatted as `Xd Xh Xm Xs`) and host machine uptime (parsed from `/proc/uptime`).
- **Telegram Inline Mode Search** — Added `@app.on_inline_query()` allowing users to type `@bot_username <title>` in any Telegram chat to instantly preview interactive anime cards with posters, synopsis, and direct post links.
- **Search Result Pagination** — Implemented 5-item page navigation (`◀️ Prev`, `1/N`, `Next ▶️`, `❌ Close`) with in-place message updates for multi-result anime queries.
- **Surprise Me / Random Anime** — Added `/random` command and `🎲 Roll Another Anime` callback button with rotating seed pools to instantly roll random anime recommendations.
- **Interactive Admin Dashboard & Live Controls** — Upgraded `/stats` and added `/admin` with `🔄 Refresh Stats` button and `⚙️ Live Settings` control panel to toggle `Force Sub` and `Group Text Search` in-memory on the fly.
- **Configurable User-Agent for HTTP Requests** — Added realistic browser User-Agent headers (defaulting to modern Chrome desktop) across `anisearch/anidlsearch.py` and `tg-comment/anidl.py` (both `feedparser` and `requests`), preventing 403 Forbidden errors or Cloudflare blocks on external APIs and feeds.
- **GitHub Actions CI/CD Image Publishing Workflow** — Added `.github/workflows/docker-build-push.yml` to automatically build, tag, and publish unified multi-service images to GitHub Container Registry (GHCR) with Buildx caching on push to `main` and release tags.
- **Production Deployment Script (`deploy.sh`)** — Added automated update script that checks prerequisites, auto-provisions `tg_net` network, backs up state/database files, pulls updated images from GHCR, restarts services with zero downtime, and prunes unused images.
- **Environment Configuration Template (`.env.example`)** — Added `.env.example` defining `IMAGE_TAG` pointing to GHCR container images.
- **Dozzle Dashboard Container Icons** — Added `dev.dozzle.icon` labels to all services in `docker-compose.yml` (`telegram` for `tg-comment` and `anisearch`, `mongodb` for `mongosync`), displaying branded icons in Dozzle log dashboards.

### Changed
- **Dynamic Image Tagging in `docker-compose.yml`** — Configured services to reference `image: ${IMAGE_TAG:-dockerize:latest}` with fallback to local `build:`, enabling instant image pulling in production while preserving local build capability.
- **Streamlined `/start` Welcome Message** — Removed inline search mention from the initial welcome text in `anisearch/anidlsearch.py` to keep the `/start` greeting clean and focused on direct searching.
- **Redesigned `/start` and `/help` Messages** — Upgraded layout with clean typography, emoji badges, command guides, and dynamic community buttons.
- **`docker-compose.yml` Volume Mounts**:
  - Removed full directory bind mounts (`./tg-comment:/app/tg-comment`, `./anisearch:/app/anisearch`, `./mongosync:/app/mongosync`) since application code is already baked into the image.
  - Mounted `config.json` as read-only (`:ro`) from host for each service.
  - Mounted persistent state (`tg-feed-bot.db`, `session/`, and `logs/`) for each service.
  - Added Docker `json-file` logging driver (10 MB max, 3 files, compressed) to `anisearch` and `mongosync`.
- **Dynamic Multi-Source Database Reloading in `mongosync`** — Re-evaluates `source_databases` on every cycle so adding new source databases in `config.json` takes effect immediately without container restart.
- **`mongosync` Structure** — Encapsulated sync logic in modular functions and `main()`, adding graceful fallback when MongoDB credentials are missing.
- **`anisearch` DB Resilience** — Added safe handling for absent MongoDB connections in local development mode without unhandled exceptions.
- **Migrated to `wzgram[fast]`** — Replaced `pyroblack` and `TgCrypto-pyroblack` with `wzgram[fast]` in `requirements.txt`, providing Rust-based `WarpCrypto` acceleration and active MTProto support.

### Fixed
- **PyMongo Collection Truth Value Testing in `anisearch`** — Fixed `NotImplementedError: Collection objects do not implement truth value testing` by replacing `if not users_collection:` with `if users_collection is None:`.
- **Deprecated `datetime.utcnow()` Warning** — Replaced `datetime.utcnow()` with timezone-aware `datetime.now(timezone.utc)` in `anisearch/anidlsearch.py` for Python 3.12+ compatibility.
- **Force Subscription Prompt when Disabled** — Added `enable_force_sub` toggle (default `false`) and unified middleware check in `start_command`, preventing unwanted channel subscription prompts when force subscription is turned off.
- **Restricted Admin Commands Visibility** — `/stats` and `/broadcast` are now only displayed to authorized IDs in `ADMIN_IDS` in `/start` and `/help`, keeping the interface clean for regular users.
- **Exclude Admins from Broadcast Dispatches** — Updated `get_all_user_ids()` and `broadcast_command` in `anisearch/anidlsearch.py` to filter out `ADMIN_IDS` (using MongoDB `$nin` and type-safe Python set exclusion), preventing bot administrators from receiving redundant broadcast messages and ensuring confirmation prompts reflect the exact non-admin recipient count.
- **Callback Query Collision on Broadcast Buttons** — Bound anime selection handler to `filters.regex(r"^select_")` instead of an unfocused global callback handler that was intercepting `broadcast_confirm` / `broadcast_cancel` callbacks and leaving the inline button in an endless loading state.
- **Deprecated `disable_web_page_preview` Warning** — Replaced deprecated `disable_web_page_preview=False` with modern `link_preview_options=LinkPreviewOptions(is_disabled=False)` in `send_anime_result` and `inline_query_handler` in `anisearch/anidlsearch.py`.
- **Restricted Admin Command Execution to Private Chats** — Ensured `/stats`, `/admin`, and `/broadcast` commands and their interactive callbacks can only be executed in private chat. If invoked in a group or supergroup, the bot prevents exposing server metrics and admin controls, redirecting the admin to private chat.
- **Docker Bind-Mount Directory Collision & 0-Byte DBM Initialization** — Migrated single-file volume mount in `docker-compose.yml` to a dedicated `./tg-comment/data:/app/tg-comment/data` directory mount. Enhanced `FeedBot.__init__` in `tg-comment/anidl.py` to auto-detect 0-byte files and initialize them with flag `'n'`, resolving `dbm.error: db type could not be determined`.
- **Forum Topic Thread ID Retention on Result Postings** — Tracked and propagated `message_thread_id` across search sessions, selection callbacks, and random anime cards in `anisearch/anidlsearch.py`, ensuring results clicked within a forum topic thread post directly into that thread instead of leaking to the General chat.

### Removed
- **Untracked Sensitive Configs** — Removed live `tg-comment/config.json` from git tracking and ignored all `**/config.json` in `.gitignore`.
- **Hardcoded Branding & Channel Defaults** — Replaced all real Telegram IDs, channel URLs, and domain names in `anidlsearch.py` and `example.config.json` with generic dummy fallbacks (`0`, `""`, `"Anime Search Bot"`).

### Estimated Impact
| Metric | Before | After |
|--------|--------|-------|
| Host code mounts | 3 full directories mounted over image | Read-only configs + state/logs only |
| Telegram rate-limit crashes | Unhandled Exception on 429 | Auto-retry with backoff + rate limiting |
| Supported Feed Types | RSS/Atom only | RSS/Atom + REST JSON API with link formatting |
| Secret leakage risk | High (tracked in git & baked in image) | Zero (`.gitignore` + `.dockerignore` + `:ro` mount) |

## [2.0.0] - 2026-11-07

### 🏗️ Docker Consolidation — Single Image, 3 Containers

Merged 3 separate Docker setups into one unified configuration to reduce disk usage and simplify deployment.

### Added
- **Root `Dockerfile`** — Multi-stage build using `python:3.12-slim-bookworm`
  - Stage 1 (builder): compiles C extensions (TgCrypto) with gcc
  - Stage 2 (final): slim runtime image with no compiler bloat
- **Root `docker-compose.yml`** — Single compose file managing all 3 services
  - `tg-comment` — RSS feed → Telegram comment notifier
  - `anisearch` — Telegram anime search bot
  - `mongosync` — MongoDB cross-database sync
- **Root `requirements.txt`** — Merged dependencies from all 3 apps
- **`.gitignore`** — Added coverage for `venv/`, `__pycache__/`, `*.session`, `*.pyc`, `tg-feed-bot.db`, and `logs/`

### Removed
- `tg-comment/Dockerfile` — replaced by root Dockerfile
- `tg-comment/docker-compose.yml` — replaced by root docker-compose.yml
- `tg-comment/requirements.txt` — merged into root requirements.txt
- `anisearch/Dockerfile` — replaced by root Dockerfile
- `anisearch/docker-compose.yml` — replaced by root docker-compose.yml
- `anisearch/requirements.txt` — merged into root requirements.txt
- `mongosync/Dockerfile` — replaced by root Dockerfile
- `mongosync/docker-compose.yml` — replaced by root docker-compose.yml
- `mongosync/requirements.txt` — merged into root requirements.txt
- `dataclasses` dependency — built-in since Python 3.7, unnecessary to install

### Changed
- **Base image standardized** to `python:3.12-slim-bookworm` (~150 MB) for all services
  - Was: `python:3.12.1-alpine3.19` (tg-comment), `python:3.12-bookworm` ~1 GB (anisearch), `python:3.11-slim-bookworm` (mongosync)
- **Python version unified** to 3.12 across all services (was mixed 3.11/3.12)
- **`PYTHONUNBUFFERED=1`** set globally — real-time log output for all containers
- **All services on `tg_net`** network — consistent networking
- **Logging config** added to tg-comment service (json-file driver, 10m max, 3 files, compressed)

### Estimated Impact
| Metric | Before | After |
|--------|--------|-------|
| Base image layers | ~1.8 GB (3 separate) | ~150 MB (1 shared) |
| Total disk | ~2.2 GB | ~350–400 MB |
| Compose files to manage | 3 | 1 |
| Build commands needed | 3 | 1 |

