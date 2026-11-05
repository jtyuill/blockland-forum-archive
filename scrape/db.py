"""SQLite schema and helpers for the Blockland Forums archive."""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=30000;
PRAGMA temp_store=MEMORY;

CREATE TABLE IF NOT EXISTS meta (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS boards (
    id INTEGER PRIMARY KEY,
    name TEXT,
    description TEXT,
    category TEXT,
    topics INTEGER,
    posts INTEGER,
    last_post_at TEXT,
    pages INTEGER,
    listed_at TEXT
);

CREATE TABLE IF NOT EXISTS topics (
    id INTEGER PRIMARY KEY,
    board_id INTEGER,
    title TEXT,
    author_id INTEGER,
    author_name TEXT,
    replies INTEGER,
    views INTEGER,
    last_post_at TEXT,
    last_poster_id INTEGER,
    last_poster_name TEXT,
    last_msg_id INTEGER,
    first_msg_id INTEGER,
    sticky INTEGER DEFAULT 0,
    locked INTEGER DEFAULT 0,
    pages INTEGER,
    start_at TEXT,
    start_msg_id INTEGER,
    content_status INTEGER DEFAULT 0,
    imported_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_topics_board ON topics(board_id);
CREATE INDEX IF NOT EXISTS idx_topics_start ON topics(start_at);
CREATE INDEX IF NOT EXISTS idx_topics_author ON topics(author_id);

CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY,
    topic_id INTEGER NOT NULL,
    board_id INTEGER,
    author_id INTEGER,
    author_name TEXT,
    posted_at TEXT,
    subject TEXT,
    body_html TEXT,
    body_text TEXT,
    links TEXT,
    quotes TEXT,
    quote_msg_ids TEXT,
    attachments TEXT,
    modified TEXT,
    signature TEXT,
    is_ad INTEGER DEFAULT 0,
    fetched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_topic ON posts(topic_id);
CREATE INDEX IF NOT EXISTS idx_posts_author ON posts(author_id);
CREATE INDEX IF NOT EXISTS idx_posts_date ON posts(posted_at);

CREATE TABLE IF NOT EXISTS members (
    id INTEGER PRIMARY KEY,
    name TEXT,
    posts INTEGER,
    joined TEXT,
    last_active TEXT,
    personal_text TEXT,
    signature TEXT,
    avatar TEXT,
    position TEXT,
    blockland_id INTEGER,
    profile_fields TEXT,
    fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS monthly_stats (
    year INTEGER,
    month INTEGER,
    new_topics INTEGER,
    new_posts INTEGER,
    new_members INTEGER,
    most_online INTEGER,
    page_views INTEGER,
    PRIMARY KEY (year, month)
);

CREATE TABLE IF NOT EXISTS forum_totals (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS pages (
    url TEXT PRIMARY KEY,
    kind TEXT,
    ref_id INTEGER,
    sub INTEGER,
    http_status INTEGER,
    bytes INTEGER,
    sha256 TEXT,
    path TEXT,
    fetched_at TEXT
);

CREATE TABLE IF NOT EXISTS frontier (
    url TEXT PRIMARY KEY,
    kind TEXT,
    ref_id INTEGER,
    sub INTEGER,
    priority INTEGER,
    sort_key INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending',
    attempts INTEGER DEFAULT 0,
    next_attempt REAL DEFAULT 0,
    error TEXT,
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_pages_ref ON pages(kind, ref_id, sub);
CREATE INDEX IF NOT EXISTS idx_frontier_pick
    ON frontier(status, priority, sort_key);

CREATE TABLE IF NOT EXISTS fetch_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT,
    status INTEGER,
    bytes INTEGER,
    ms INTEGER,
    error TEXT,
    at TEXT
);
"""


def connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


# Columns added after the first full crawl; CREATE TABLE IF NOT EXISTS cannot
# add them to an existing database.
ADDED_COLUMNS = {
    "members": (("position", "TEXT"), ("blockland_id", "INTEGER"),
                ("profile_fields", "TEXT")),
}


def migrate(conn: sqlite3.Connection) -> None:
    for table, columns in ADDED_COLUMNS.items():
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in columns:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")


def init_db(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = connect(path)
    conn.executescript(SCHEMA)
    migrate(conn)
    conn.close()


@contextmanager
def tx(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise


def get_meta(conn, key, default=None):
    row = conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return row["value"] if row else default


def set_meta(conn, key, value):
    conn.execute(
        "INSERT INTO meta(key,value) VALUES(?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, str(value)),
    )
