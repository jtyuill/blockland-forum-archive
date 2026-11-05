#!/usr/bin/env python3
"""Build data/derived/search.db: SQLite FTS5 full-text index of the archive.

Contents (real posts only, is_ad=0):
  post_meta(id PK, topic_id, board_id, author_id, posted_at)   slim metadata, indexed
                                                                by topic_id and author_id
  post_text(id PK, body_text)                                   external content for post_fts
  post_fts  FTS5(body_text)  content=post_text, rowid = post id
  topic_meta(id PK, board_id, title, ..., n_posts)              external content for topic_fts
  topic_fts FTS5(title)      content=topic_meta, rowid = topic id
  monthly(month 'YYYY-MM' or 'unknown', board_id, posts)        archived posts per board-month
  meta(key, value)                                              build provenance

Why the text is copied: an FTS5 external-content table must live in the same
database file as its content table (FTS5 qualifies the content table with the
FTS table's own schema), and snippet()/highlight() need the original text, so a
contentless table pointing at forum.db is not possible. post_text holds body_text
once; the FTS index itself stores no second copy.

Tokenizer: unicode61 remove_diacritics 2, no porter stemming. The corpus is
forum slang, usernames, add-on and map names; stemming conflates those
("Badspot"/"Badspots" is fine, but "gaming" -> "game", "servers" -> "server"
hides exact usage). Prefix queries (term*) remain available for recall.

forum.db is opened read-only and read in short keyset-paginated chunks so no
long-lived read snapshot blocks the concurrent crawler's WAL checkpoints.
The database is built in <out>.tmp and renamed into place on success.
"""
import argparse
import os
import resource
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timezone

TOKENIZE = "unicode61 remove_diacritics 2"

SCHEMA = f"""
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE post_meta(
    id INTEGER PRIMARY KEY,
    topic_id INTEGER NOT NULL,
    board_id INTEGER,
    author_id INTEGER,
    posted_at TEXT
);
CREATE TABLE post_text(id INTEGER PRIMARY KEY, body_text TEXT);
CREATE VIRTUAL TABLE post_fts USING fts5(
    body_text, content='post_text', content_rowid='id', tokenize='{TOKENIZE}'
);
CREATE TABLE topic_meta(
    id INTEGER PRIMARY KEY,
    board_id INTEGER,
    title TEXT,
    author_id INTEGER,
    author_name TEXT,
    replies INTEGER,
    views INTEGER,
    start_at TEXT,
    last_post_at TEXT,
    sticky INTEGER,
    locked INTEGER,
    n_posts INTEGER NOT NULL DEFAULT 0
);
CREATE VIRTUAL TABLE topic_fts USING fts5(
    title, content='topic_meta', content_rowid='id', tokenize='{TOKENIZE}'
);
CREATE TABLE monthly(
    month TEXT NOT NULL,
    board_id INTEGER NOT NULL,
    posts INTEGER NOT NULL,
    PRIMARY KEY(month, board_id)
) WITHOUT ROWID;
"""

POST_SQL = """SELECT id, topic_id, board_id, author_id, posted_at, body_text
FROM posts WHERE id > ? AND is_ad = 0 ORDER BY id LIMIT ?"""


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def build(src_path, out_path, chunk):
    t0 = time.monotonic()
    tmp = out_path + ".tmp"
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    for p in (tmp, tmp + "-journal", tmp + "-wal", tmp + "-shm"):
        if os.path.exists(p):
            os.remove(p)

    src = sqlite3.connect(f"file:{src_path}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp, isolation_level=None)
    dst.executescript(
        "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF; "
        "PRAGMA cache_size=-262144; PRAGMA temp_store=FILE;"
    )
    dst.executescript(SCHEMA)
    # Larger in-memory pending-term buffer => fewer, larger level-0 segments.
    dst.execute("INSERT INTO post_fts(post_fts, rank) VALUES('hashsize', ?)", (128 * 1024 * 1024,))

    monthly = Counter()
    topic_posts = Counter()
    last_id = -(1 << 62)
    n = 0
    next_log = 500_000
    dst.execute("BEGIN")
    while True:
        rows = src.execute(POST_SQL, (last_id, chunk)).fetchall()
        if not rows:
            break
        last_id = rows[-1][0]
        dst.executemany(
            "INSERT INTO post_meta VALUES (?,?,?,?,?)", [r[:5] for r in rows]
        )
        text = [(r[0], r[5] or "") for r in rows]
        dst.executemany("INSERT INTO post_text VALUES (?,?)", text)
        dst.executemany("INSERT INTO post_fts(rowid, body_text) VALUES (?,?)", text)
        for r in rows:
            topic_posts[r[1]] += 1
            monthly[((r[4] or "")[:7] or "unknown", r[2])] += 1
        n += len(rows)
        if n >= next_log:
            dst.execute("COMMIT")
            dst.execute("BEGIN")
            log(f"{n:,} posts indexed (id {last_id}), {time.monotonic() - t0:.0f}s")
            next_log += 500_000
    dst.execute("COMMIT")
    t_posts = time.monotonic() - t0
    log(f"posts done: {n:,} in {t_posts:.0f}s")

    dst.execute("BEGIN")
    dst.executemany("INSERT INTO monthly VALUES (?,?,?)",
                    [(m, b, c) for (m, b), c in sorted(monthly.items())])
    topics = src.execute(
        "SELECT id, board_id, title, author_id, author_name, replies, views, start_at, "
        "last_post_at, sticky, locked FROM topics"
    ).fetchall()
    dst.executemany(
        "INSERT INTO topic_meta VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
        [t + (topic_posts.get(t[0], 0),) for t in topics],
    )
    dst.execute("INSERT INTO topic_fts(topic_fts) VALUES('rebuild')")
    dst.execute("COMMIT")
    log(f"topics: {len(topics):,}")

    log("indexes")
    dst.executescript("""
        CREATE INDEX post_meta_topic ON post_meta(topic_id);
        CREATE INDEX post_meta_author ON post_meta(author_id);
        CREATE INDEX topic_meta_last ON topic_meta(board_id, last_post_at);
        CREATE INDEX topic_meta_start ON topic_meta(board_id, start_at);
        CREATE INDEX topic_meta_replies ON topic_meta(board_id, replies);
        CREATE INDEX topic_meta_views ON topic_meta(board_id, views);
    """)
    log("optimize post_fts")
    dst.execute("INSERT INTO post_fts(post_fts) VALUES('optimize')")
    dst.execute("INSERT INTO topic_fts(topic_fts) VALUES('optimize')")
    dst.execute("ANALYZE")

    elapsed = time.monotonic() - t0
    meta = {
        "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": os.path.abspath(src_path),
        "posts": n,
        "topics": len(topics),
        "tokenize": TOKENIZE,
        "build_seconds": round(elapsed, 1),
        "sqlite_version": sqlite3.sqlite_version,
        "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024,
    }
    dst.executemany("INSERT INTO meta VALUES (?,?)", [(k, str(v)) for k, v in meta.items()])
    dst.close()
    src.close()
    os.replace(tmp, out_path)
    size = os.path.getsize(out_path)
    log(f"done: {out_path} {size / 1e9:.2f} GB, {n:,} posts, {elapsed:.0f}s, "
        f"peak RSS {meta['peak_rss_mb']} MB")
    return elapsed, size


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default="data/forum.db", help="source forum.db (opened read-only)")
    ap.add_argument("--out", default="data/derived/search.db")
    ap.add_argument("--chunk", type=int, default=20_000, help="rows per read query")
    a = ap.parse_args()
    build(a.db, a.out, a.chunk)


if __name__ == "__main__":
    main()
