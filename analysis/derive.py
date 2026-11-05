#!/usr/bin/env python3
"""Build data/derived/core.db: slim, body-free tables of real (is_ad=0) posts.

Tables: posts, quote_edges, links, meta (see project context contract).
Reads forum.db read-only in one streaming pass; writes core.db.tmp, then
renames atomically and writes core.db.done last.
"""
import argparse
import json
import os
import sqlite3
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

BATCH = 50_000


def parse_list(s):
    if not s:
        return []
    try:
        v = json.loads(s)
    except (ValueError, TypeError):
        return []
    return v if isinstance(v, list) else []


def host_of(url):
    try:
        h = urlparse(url).hostname
    except ValueError:
        return None
    if not h:
        return None
    h = h.lower()
    return h[4:] if h.startswith("www.") else h


SCHEMA = """
CREATE TABLE posts(id INTEGER PRIMARY KEY, topic_id INTEGER, board_id INTEGER,
  author_id INTEGER, author_name TEXT, posted_at TEXT, month TEXT, year INTEGER,
  body_chars INTEGER, n_links INTEGER, n_quotes INTEGER, edited INTEGER);
CREATE TABLE quote_edges(src_post INTEGER, dst_post INTEGER, src_author INTEGER,
  dst_author INTEGER, src_topic INTEGER, dst_topic INTEGER, src_board INTEGER,
  dst_board INTEGER, src_at TEXT, dst_at TEXT);
CREATE TABLE links(post_id INTEGER, url TEXT, host TEXT, posted_at TEXT,
  month TEXT, board_id INTEGER, author_id INTEGER);
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
"""

INDEXES = """
CREATE INDEX posts_topic ON posts(topic_id);
CREATE INDEX posts_author ON posts(author_id);
CREATE INDEX posts_month ON posts(month);
CREATE INDEX posts_board ON posts(board_id);
CREATE INDEX qe_src ON quote_edges(src_post);
CREATE INDEX qe_dst ON quote_edges(dst_post);
CREATE INDEX qe_src_author ON quote_edges(src_author);
CREATE INDEX qe_dst_author ON quote_edges(dst_author);
CREATE INDEX links_host ON links(host);
CREATE INDEX links_month ON links(month);
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default="data/forum.db")
    ap.add_argument("--out", default="data/derived/core.db")
    a = ap.parse_args()

    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    tmp, done = a.out + ".tmp", a.out + ".done"
    for p in (tmp, done):
        if os.path.exists(p):
            os.remove(p)
    t0 = time.time()

    src = sqlite3.connect(f"file:{os.path.abspath(a.db)}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp, isolation_level=None)
    dst.execute("PRAGMA journal_mode=OFF")
    dst.execute("PRAGMA synchronous=OFF")
    dst.execute("PRAGMA cache_size=-262144")  # 256 MB
    dst.executescript(SCHEMA)
    dst.execute("BEGIN")

    cur = src.execute(
        "SELECT id, topic_id, board_id, author_id, author_name, posted_at,"
        " length(body_text), links, quote_msg_ids, modified"
        " FROM posts WHERE is_ad=0")
    P, Q, L = [], [], []
    n = 0

    def flush():
        dst.executemany("INSERT INTO posts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", P)
        dst.executemany("INSERT INTO quote_edges(src_post,dst_post,src_author,"
                        "src_topic,src_board,src_at) VALUES(?,?,?,?,?,?)", Q)
        dst.executemany("INSERT INTO links VALUES(?,?,?,?,?,?,?)", L)
        P.clear(); Q.clear(); L.clear()

    for (pid, tid, bid, aid, aname, at, blen, links, qids, mod) in cur:
        month = at[:7] if at else None
        year = int(at[:4]) if at else None
        urls = [u for u in parse_list(links) if isinstance(u, str)]
        quotes = []
        for q in parse_list(qids):
            try:
                quotes.append(int(q))
            except (ValueError, TypeError):
                pass
        P.append((pid, tid, bid, aid, aname, at, month, year, blen or 0,
                  len(urls), len(quotes), 1 if mod else 0))
        for q in quotes:
            Q.append((pid, q, aid, tid, bid, at))
        for u in urls:
            h = host_of(u)
            if h:
                L.append((pid, u, h, at, month, bid, aid))
        n += 1
        if len(P) >= BATCH:
            flush()
            if n % 1_000_000 == 0:
                print(f"{n:,} posts  {time.time()-t0:.0f}s", flush=True)
    flush()
    dst.execute("COMMIT")
    src.close()

    dst.executescript(INDEXES)
    dst.execute("BEGIN")
    dst.execute("""UPDATE quote_edges SET (dst_author, dst_topic, dst_board, dst_at) =
        (SELECT author_id, topic_id, board_id, posted_at FROM posts WHERE posts.id = quote_edges.dst_post)""")
    counts = {t: dst.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ("posts", "quote_edges", "links")}
    counts["quote_edges_dst_not_archived"] = dst.execute(
        "SELECT count(*) FROM quote_edges WHERE dst_post NOT IN (SELECT id FROM posts)").fetchone()[0]
    counts["distinct_hosts"] = dst.execute("SELECT count(DISTINCT host) FROM links").fetchone()[0]
    meta = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "source_db": os.path.abspath(a.db),
            **{f"count_{k}": str(v) for k, v in counts.items()}}
    dst.executemany("INSERT INTO meta VALUES(?,?)", meta.items())
    dst.execute("COMMIT")
    dst.execute("ANALYZE")
    dst.close()

    os.replace(tmp, a.out)
    with open(done, "w") as f:
        f.write(meta["built_at"] + "\n")
    for k, v in counts.items():
        print(f"{k}: {v:,}")
    print(f"runtime {time.time()-t0:.0f}s  size {os.path.getsize(a.out)/1e9:.2f} GB  -> {a.out}")


if __name__ == "__main__":
    main()
