import errno
import json
import logging
import os
import shutil
import sqlite3
import tempfile
import requests
import feedparser
import dbm
import re
from dataclasses import dataclass, field
from time import sleep
from html import escape, unescape
from urllib.parse import urljoin
from bs4 import BeautifulSoup
from logging.handlers import RotatingFileHandler
from typing import List, Optional
from dateutil import parser as date_parser

LOG_DIR = "logs"
os.makedirs(LOG_DIR, exist_ok=True)

logger = logging.getLogger("tg-comment")
logger.setLevel(logging.INFO)

# File handler — rotates at 5 MB, keeps 3 backups
fh = RotatingFileHandler(
    os.path.join(LOG_DIR, "tg-comment.log"),
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
)
# Console handler — so docker logs still works
ch = logging.StreamHandler()

fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
fh.setFormatter(fmt)
ch.setFormatter(fmt)
logger.addHandler(fh)
logger.addHandler(ch)

DEFAULT_MESSAGE_PREFIX = "New post:"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
# Delay between each Telegram message to avoid rate limits
MESSAGE_DELAY = 3
# Max retries on rate limit before giving up for this cycle
MAX_RETRIES = 3


@dataclass
class FeedConfig:
    """Configuration for a single feed."""
    feed_url: str
    chat_id: int
    feed_type: str = "rss"              # "rss" or "api"
    base_url: Optional[str] = None      # e.g. "https://anidl.org" — prepended to relative hrefs
    message_prefix: str = DEFAULT_MESSAGE_PREFIX


@dataclass
class Config:
    """Configuration for tg-feed-bot.
    Supports single feed (legacy) or multiple feeds.
    """
    db_path: str
    telegram_token: str
    feeds: List[FeedConfig] = field(default_factory=list)
    user_agent: str = DEFAULT_USER_AGENT

    @staticmethod
    def from_file(filename):
        with open(filename) as f:
            d = json.load(f)

        user_agent = d.get("user_agent", os.getenv("USER_AGENT", DEFAULT_USER_AGENT))

        # Legacy single-feed format (always RSS)
        if 'feed_url' in d:
            feeds = [FeedConfig(
                feed_url=d['feed_url'],
                chat_id=d['chat_id'],
                feed_type="rss",
                base_url=d.get('base_url'),
                message_prefix=d.get('message_prefix') or DEFAULT_MESSAGE_PREFIX,
            )]
        # Multi-feed format
        else:
            feeds = [
                FeedConfig(
                    feed_url=fd['feed_url'],
                    chat_id=fd.get('chat_id', d.get('chat_id')),
                    feed_type=fd.get('feed_type', 'rss'),
                    base_url=fd.get('base_url'),
                    message_prefix=fd.get('message_prefix') or DEFAULT_MESSAGE_PREFIX,
                )
                for fd in d['feeds']
            ]

        return Config(
            db_path=d.get('db_path', 'data/tg-feed-bot.db'),
            telegram_token=d['telegram_token'],
            feeds=feeds,
            user_agent=user_agent,
        )


# ── Unified entry format ────────────────────────────────────────

def format_datetime(date_str: Optional[str]) -> Optional[str]:
    """Parse and format ISO or RFC date strings to a readable format."""
    if not date_str:
        return None
    try:
        dt = date_parser.parse(date_str)
        return dt.strftime("%b %d, %Y • %H:%M UTC")
    except Exception:
        return str(date_str)


@dataclass
class Entry:
    """Normalized entry — works for both RSS and API items."""
    id: str           # unique key for dedup (url or item id)
    title: str        # page/post title
    author: str       # who wrote the comment
    body: str         # comment text (plain text or HTML)
    link: str         # full URL to the comment/page
    is_reply: bool    # whether it's a reply to someone
    reply_to: Optional[str] = None  # who they replied to
    created_at: Optional[str] = None  # formatted creation date/time


def parse_rss_entries(feed_url, base_url=None, user_agent=DEFAULT_USER_AGENT):
    """Parse RSS/Atom feed into normalized entries."""
    if feed_url.startswith(("http://", "https://")):
        headers = {"User-Agent": user_agent}
        res = requests.get(feed_url, headers=headers, timeout=30)
        res.raise_for_status()
        d = feedparser.parse(res.content)
    else:
        d = feedparser.parse(feed_url, agent=user_agent)

    entries = []
    for e in d.entries[::-1]:
        links = e.get("links", [])
        link_href = _first(lnk.get("href") for lnk in links if lnk.get("type") == "text/html")
        if not link_href:
            continue

        # Resolve relative link
        if base_url and link_href.startswith("/"):
            link_href = base_url.rstrip("/") + link_href

        # Clean HTML from description
        description = unescape(e.get("description", "") or "")
        soup = BeautifulSoup(description, 'html.parser')
        body = soup.get_text(separator='\n', strip=True)
        body = re.sub(r'\n+', '\n', body)

        author_raw = e.get("author") or ""
        author = re.sub(r"@\w+", "", author_raw).strip() or "Unknown"
        raw_title = e.get("title", "") or ""
        title = raw_title[4:] if raw_title.startswith("Re: ") else raw_title

        published = e.get("published") or e.get("updated") or e.get("created")
        created_at = format_datetime(published) if published else None

        entries.append(Entry(
            id=link_href,
            title=title,
            author=author,
            body=body,
            link=link_href,
            is_reply=raw_title.startswith("Re: "),
            created_at=created_at,
        ))
    return entries


def parse_api_entries(feed_url, base_url=None, user_agent=DEFAULT_USER_AGENT):
    """Parse JSON API feed into normalized entries.
    Expected format: { "data": { "items": [ ... ] } }
    """
    headers = {
        "User-Agent": user_agent,
        "Accept": "application/json, text/plain, */*",
    }
    res = requests.get(feed_url, headers=headers, timeout=30)
    res.raise_for_status()
    data = res.json()

    items = (data.get("data") or {}).get("items") or []
    entries = []
    for item in reversed(items):
        item_id = item.get("id", "")
        author_info = item.get("author") or {}
        author = author_info.get("name", "Unknown")
        target = item.get("target") or {}
        href = target.get("href", "")
        title = target.get("label", "")
        body = item.get("body", "")
        parent = item.get("parent")

        # Build full link from relative href
        if base_url and href.startswith("/"):
            link = base_url.rstrip("/") + href
        else:
            link = href

        # Use item id + href as dedup key (href alone would dedup all comments on same page)
        dedup_key = f"{link}#{item_id}"

        raw_date = item.get("createdAt") or item.get("created_at") or item.get("date")
        created_at = format_datetime(raw_date) if raw_date else None

        entries.append(Entry(
            id=dedup_key,
            title=title,
            author=author,
            body=body,
            link=link,
            is_reply=parent is not None,
            reply_to=parent.get("authorName") if isinstance(parent, dict) else None,
            created_at=created_at,
        ))
    return entries


# ── Database ─────────────────────────────────────────────────────

SQLITE_HEADER = b"SQLite format 3\x00"


def _is_sqlite_file(path: str) -> bool:
    """Return True if path exists and begins with the SQLite 3 file header."""
    if not os.path.isfile(path) or os.path.getsize(path) < len(SQLITE_HEADER):
        return False
    with open(path, "rb") as f:
        return f.read(len(SQLITE_HEADER)) == SQLITE_HEADER


def _is_lock_error(exc: Exception) -> bool:
    """Return True if exception represents EAGAIN / file-lock contention."""
    return (
        getattr(exc, "errno", None) in (errno.EAGAIN, errno.EWOULDBLOCK)
        or "Resource temporarily unavailable" in str(exc)
    )


def _read_dbm_keys(path: str) -> List[str]:
    """Open a legacy dbm database read-only and decode all keys."""
    with dbm.open(path, "r") as old_db:
        return [
            k.decode("utf-8", errors="replace") if isinstance(k, bytes) else str(k)
            for k in old_db.keys()
        ]


def _read_legacy_dbm_keys(db_file: str) -> List[str]:
    """Read all keys from a legacy dbm/gdbm database, retrying briefly if locked."""
    for attempt in range(1, 4):
        try:
            return _read_dbm_keys(db_file)
        except Exception as exc:
            if not _is_lock_error(exc):
                raise
            if attempt < 3:
                logger.warning(
                    "Legacy dbm database '%s' is locked (attempt %d/3); retrying...",
                    db_file, attempt,
                )
                sleep(1)

    # If another stale process/container still holds a gdbm advisory lock on the inode,
    # try reading from a snapshot copy so migration preserves posted history.
    logger.warning(
        "Database '%s' is still locked by another process (check for duplicate containers). "
        "Attempting read-only migration from a temporary snapshot...",
        db_file,
    )
    with tempfile.TemporaryDirectory() as tmpdir:
        base_name = os.path.basename(db_file)
        copy_base = os.path.join(tmpdir, base_name)
        shutil.copy2(db_file, copy_base)
        for ext in (".dir", ".pag", ".dat", ".bak"):
            sibling = f"{db_file}{ext}"
            if os.path.isfile(sibling):
                shutil.copy2(sibling, f"{copy_base}{ext}")
        return _read_dbm_keys(copy_base)


def _ensure_posted_schema(conn: sqlite3.Connection) -> None:
    """Create the posted_entries dedup table if missing."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS posted_entries (
            entry_id TEXT PRIMARY KEY,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )


class PostedDB:
    """SQLite-backed dedup store with automatic migration from legacy dbm/gdbm files."""

    def __init__(self, db_file: str):
        self.db_file = db_file
        self.conn: Optional[sqlite3.Connection] = None

        parent_dir = os.path.dirname(db_file)
        if parent_dir:
            os.makedirs(parent_dir, exist_ok=True)

        if os.path.exists(db_file) and os.path.getsize(db_file) > 0 and not _is_sqlite_file(db_file):
            self._migrate_from_dbm(db_file)

        conn = sqlite3.connect(db_file, timeout=30.0)
        self.conn = conn
        try:
            _ensure_posted_schema(conn)
            self._migrate_from_dbm_sqlite_if_needed(conn)
            conn.commit()
        except Exception:
            self.close()
            raise

    def _migrate_from_dbm(self, db_file: str) -> None:
        """Convert an existing gdbm/ndbm/dumb file into SQLite and keep a backup."""
        keys = _read_legacy_dbm_keys(db_file)
        tmp_sqlite = f"{db_file}.sqlite.tmp"
        if os.path.exists(tmp_sqlite):
            os.remove(tmp_sqlite)

        tmp_conn = sqlite3.connect(tmp_sqlite, timeout=30.0)
        try:
            _ensure_posted_schema(tmp_conn)
            tmp_conn.executemany(
                "INSERT OR IGNORE INTO posted_entries (entry_id) VALUES (?)",
                [(k,) for k in keys],
            )
            tmp_conn.commit()
        except Exception:
            tmp_conn.close()
            if os.path.exists(tmp_sqlite):
                os.remove(tmp_sqlite)
            raise
        tmp_conn.close()

        backup_path = f"{db_file}.dbm.bak"
        os.replace(db_file, backup_path)
        os.replace(tmp_sqlite, db_file)
        logger.info(
            "Migrated %d entries from legacy dbm '%s' to SQLite (backup: '%s').",
            len(keys), db_file, backup_path,
        )

    def _migrate_from_dbm_sqlite_if_needed(self, conn: sqlite3.Connection) -> None:
        """Migrate keys if the file was created by Python 3.13+ dbm.sqlite3 (table 'Dict')."""
        row = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='Dict' LIMIT 1"
        ).fetchone()
        if not row:
            return

        rows = conn.execute("SELECT key FROM Dict").fetchall()
        keys = [
            (k.decode("utf-8", errors="replace") if isinstance(k, bytes) else str(k),)
            for (k,) in rows
        ]
        conn.executemany(
            "INSERT OR IGNORE INTO posted_entries (entry_id) VALUES (?)",
            keys,
        )
        conn.execute("DROP TABLE Dict")
        logger.info("Migrated %d entries from legacy dbm.sqlite3 Dict table.", len(keys))

    def __contains__(self, entry_id: str) -> bool:
        if self.conn is None:
            raise RuntimeError("Database connection is closed")
        row = self.conn.execute(
            "SELECT 1 FROM posted_entries WHERE entry_id = ? LIMIT 1",
            (entry_id,),
        ).fetchone()
        return row is not None

    def mark_posted(self, entry_id: str) -> None:
        if self.conn is None:
            raise RuntimeError("Database connection is closed")
        self.conn.execute(
            "INSERT OR IGNORE INTO posted_entries (entry_id) VALUES (?)",
            (entry_id,),
        )
        self.conn.commit()

    def __setitem__(self, entry_id: str, value: str) -> None:
        self.mark_posted(entry_id)

    def close(self) -> None:
        if self.conn is not None:
            try:
                self.conn.close()
            finally:
                self.conn = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


# ── Bot ──────────────────────────────────────────────────────────

class FeedBot:
    """Telegram Bot to notify a telegram channel for every new entry in RSS/Atom or API feeds."""

    def __init__(self, config: Config):
        self.config = config
        db_file = config.db_path

        # If data/ directory exists and db_file is legacy plain 'tg-feed-bot.db'
        if db_file == "tg-feed-bot.db" and os.path.isdir("data"):
            db_file = os.path.join("data", "tg-feed-bot.db")

        if os.path.isdir(db_file):
            logger.warning(
                "db_path '%s' is a directory. Using '%s/feed.db' inside it.",
                db_file, db_file
            )
            db_file = os.path.join(db_file, "feed.db")

        self.db = PostedDB(db_file)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()

    def close(self):
        if getattr(self, "db", None) is not None:
            self.db.close()

    def run(self):
        for feed in self.config.feeds:
            logger.info("Checking feed [%s]: %s", feed.feed_type, feed.feed_url)
            try:
                if feed.feed_type == "api":
                    entries = parse_api_entries(feed.feed_url, feed.base_url, self.config.user_agent)
                else:
                    entries = parse_rss_entries(feed.feed_url, feed.base_url, self.config.user_agent)

                for entry in entries:
                    self.notify(feed, entry)
            except Exception:
                logger.exception("Error processing feed: %s", feed.feed_url)

    def notify(self, feed: FeedConfig, entry: Entry):
        if entry.id in self.db:
            logger.info("Entry %s already posted. ignoring...", entry.id)
            return

        logger.info("Posting notification for %s...", entry.id)
        message = self.format_message(feed.message_prefix, entry)

        self.send_telegram_message(
            token=self.config.telegram_token,
            chat_id=feed.chat_id,
            message=message)
        self.db[entry.id] = "true"

        # Delay between messages to avoid hitting Telegram rate limits
        sleep(MESSAGE_DELAY)

    def format_message(self, prefix, entry: Entry):
        """Format a normalized entry into a Telegram HTML message."""
        title = escape(entry.title)
        author = escape(entry.author)
        body = escape(entry.body, quote=False)
        link = entry.link

        parts = [f"<i>{prefix}</i> <a href=\"{link}\">{title}</a>"]

        if entry.is_reply and entry.reply_to:
            parts.append(f"<b>{author}</b> replied to <b>{escape(entry.reply_to)}</b>")
        else:
            parts.append(f"<b>{author}</b>")

        parts.append(body)

        if entry.created_at:
            parts.append(f"🕒 <i>{escape(entry.created_at)}</i>")

        return "\n".join(parts)

    def send_telegram_message(self, token, chat_id, message):
        url = f'https://api.telegram.org/bot{token}/sendMessage'
        data = {'chat_id': chat_id, 'text': message, 'parse_mode': 'html'}

        for attempt in range(1, MAX_RETRIES + 1):
            resp = requests.post(url, data=data, timeout=30)
            res = resp.json()

            if res.get("ok"):
                return

            # Rate limited — respect retry_after
            retry_after = res.get("parameters", {}).get("retry_after")
            if res.get("error_code") == 429 and retry_after and attempt < MAX_RETRIES:
                logger.warning("Rate limited. Waiting %s seconds (attempt %d/%d)...",
                               retry_after, attempt, MAX_RETRIES)
                sleep(retry_after + 1)
                continue

            # Other error or final attempt — log and raise
            logger.error("Failed to send message to telegram: %s", res)
            raise Exception(f"Failed to send message to telegram: {res}")


def _first(seq):
    try:
        return next(iter(seq))
    except StopIteration:
        return None


def main():
    config = Config.from_file("config.json")
    with FeedBot(config) as bot:
        bot.run()


if __name__ == "__main__":
    logger.info("tg-comment bot started")
    while True:
        try:
            main()
        except Exception:
            logger.exception("Error in main loop")
        sleep(5 * 60)
