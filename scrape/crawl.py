#!/usr/bin/env python3
"""Blockland Forums archaeological crawler.

A resumable, polite, single-host crawler for forum.blockland.us (SMF 2.0.19).

Phases, expressed as frontier priorities
----------------------------------------
  0    front page + statistics page (site-level metadata)
  10   board listing pages (the complete topic census: 20 topics/page)
  18   whole-thread capture for small/curated boards
  20   opening page of early topics (low IDs == early years)
  22   opening page of heavily-replied Add-Ons threads
  24   opening page of other heavily-replied threads
  28   last page of threads (the "bookend" sample)
  30+  opening page of the remaining topic population (interleaved)
  60+  middle pages of ordinary threads (deep excavation, last resort)
  70   member profiles (authoritative join date / post count)

Every fetched page is gzipped to data/raw/ and indexed in the `pages` table.
Parsed posts land in `posts`; the topic census lands in `topics`.

Usage
-----
    .venv/bin/python scrape/crawl.py init
    .venv/bin/python scrape/crawl.py run --workers 6 --rate 6
    .venv/bin/python scrape/crawl.py status
    .venv/bin/python scrape/crawl.py queue-profiles --top 3000
    .venv/bin/python scrape/crawl.py reparse-profiles   # after a parse.py fix

Use the project venv: the system python3 does not have lxml installed.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import os
import random
import re
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import urlparse

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrape import config, db, parse

log = logging.getLogger("crawl")

STOP = threading.Event()
_started = time.time()
_counters = {"fetched": 0, "ok": 0, "error": 0, "bytes": 0}
_counter_lock = threading.Lock()
MAX_FETCHES = 0
SMOKE_BOARD = None


# --------------------------------------------------------------------------- #
# Politeness: global token-bucket rate limiter with adaptive backoff
# --------------------------------------------------------------------------- #
class RateLimiter:
    def __init__(self, rate: float):
        self.base_rate = rate
        self.rate = rate
        self.next_slot = 0.0
        self.pause_until = 0.0
        self.lock = threading.Lock()

    def wait(self):
        while not STOP.is_set():
            with self.lock:
                now = time.monotonic()
                if now < self.pause_until:
                    delay = self.pause_until - now
                elif self.next_slot <= now:
                    # grant this caller a slot, then reserve the next one
                    self.next_slot = now + 1.0 / self.rate
                    return
                else:
                    delay = self.next_slot - now
            time.sleep(min(max(delay, 0.01), 0.5))

    def penalize(self, seconds: float = 30.0, factor: float = 0.5):
        with self.lock:
            self.pause_until = max(self.pause_until, time.monotonic() + seconds)
            self.rate = max(0.5, self.rate * factor)
            log.warning("server pushback: pausing %.0fs, rate -> %.2f rps",
                        seconds, self.rate)

    def reward(self):
        """Slowly recover toward the configured rate after a quiet period."""
        with self.lock:
            if self.rate < self.base_rate:
                self.rate = min(self.base_rate, self.rate * 1.02)


LIMITER: RateLimiter | None = None


# --------------------------------------------------------------------------- #
# URL / queue helpers
# --------------------------------------------------------------------------- #
def url_home() -> str:
    return config.HOME


def url_stats() -> str:
    return f"{config.BASE}?action=stats"


def url_board(bid: int, offset: int = 0) -> str:
    return f"{config.BASE}?board={bid}.{offset}"


def url_topic(tid: int, offset: int = 0) -> str:
    return f"{config.BASE}?topic={tid}.{offset}"


def url_profile(uid: int) -> str:
    return f"{config.BASE}?action=profile;u={uid}"


def spread(n: int, mod: int = 100_000) -> int:
    """Deterministic hash-like spread so content is not crawled in ID order."""
    return ((n * 2654435761) ^ (n >> 7)) % mod


def enqueue(conn, url, kind, ref_id, sub, priority, sort_key=0):
    conn.execute(
        "INSERT OR IGNORE INTO frontier"
        "(url,kind,ref_id,sub,priority,sort_key,status,next_attempt,updated_at)"
        " VALUES(?,?,?,?,?,?, 'pending', 0, ?)",
        (url, kind, ref_id, sub, priority, sort_key, now_iso()),
    )


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def topic_base_priority(board_id, replies, tid) -> int:
    replies = replies or 0
    if board_id in config.FULL_CAPTURE_BOARDS and replies <= 1500:
        return 18
    if tid < 30_000:
        return 20
    if replies >= 100:
        return 22 if board_id == 34 else 24
    return 30 + (spread(tid) % 10)


def enqueue_topic(conn, t):
    """Queue the opening page, a closing page, and (sometimes) every page."""
    tid, board_id, replies = t["id"], t["board_id"], t["replies"] or 0
    pages = t.get("pages") or max(1, (replies + config.POSTS_PER_PAGE) // config.POSTS_PER_PAGE)
    base = topic_base_priority(board_id, replies, tid)
    key = spread(tid)

    if board_id in config.FULL_CAPTURE_BOARDS and replies <= 1500:
        for p in range(pages):
            enqueue(conn, url_topic(tid, p * config.POSTS_PER_PAGE), "topic",
                    tid, p * config.POSTS_PER_PAGE, base + 1, key + p)
        return

    enqueue(conn, url_topic(tid, 0), "topic", tid, 0, base, key)
    if pages > 1:
        last = (pages - 1) * config.POSTS_PER_PAGE
        enqueue(conn, url_topic(tid, last), "topic", tid, last, base + 6, key + 1)
    if pages > 2:
        for p in range(1, pages - 1):
            enqueue(conn, url_topic(tid, p * config.POSTS_PER_PAGE), "topic",
                    tid, p * config.POSTS_PER_PAGE, base + 40, key + p)


# --------------------------------------------------------------------------- #
# Raw preservation
# --------------------------------------------------------------------------- #
def raw_path(kind, ref_id, sub):
    if kind in ("home", "stats"):
        return os.path.join(config.RAW, "misc", f"{kind}.html.gz")
    shard = f"{ref_id // 1000:05d}"
    return os.path.join(config.RAW, kind, shard, f"{ref_id}_{sub}.html.gz")


def save_raw(kind, ref_id, sub, text: str) -> tuple[str, int, str]:
    path = raw_path(kind, ref_id, sub)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    blob = gzip.compress(text.encode("utf-8", "replace"), compresslevel=6)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(blob)
        f.flush()
        # Without fsync a power cut can leave a zero-length file at `path` (seen Oct 20).
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return path, len(blob), hashlib.sha256(blob).hexdigest()


# --------------------------------------------------------------------------- #
# Parsing / ingestion
# --------------------------------------------------------------------------- #
def upsert_member(conn, mid, name):
    if not mid:
        return
    conn.execute(
        "INSERT INTO members(id,name) VALUES(?,?) "
        "ON CONFLICT(id) DO UPDATE SET name=COALESCE(excluded.name, members.name)",
        (mid, name),
    )


def ingest_home(conn, page):
    boards = parse.parse_board_index(page)
    for b in boards:
        conn.execute(
            """INSERT INTO boards(id,name,description,category,topics,posts,last_post_at,listed_at)
               VALUES(?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 name=excluded.name, description=excluded.description,
                 category=excluded.category, topics=excluded.topics,
                 posts=excluded.posts, last_post_at=excluded.last_post_at,
                 listed_at=excluded.listed_at""",
            (b["id"], b["name"], b["description"], b["category"],
             b["topics"], b["posts"], b["last_post_at"], now_iso()),
        )
        if SMOKE_BOARD is None or b["id"] == SMOKE_BOARD:
            enqueue(conn, url_board(b["id"], 0), "board", b["id"], 0, 10, b["id"] * 100_000)
    log.info("home: %d boards", len(boards))


def ingest_stats(conn, page):
    data = parse.parse_stats(page)
    for r in data["monthly"]:
        if r["month"] is None:
            continue
        conn.execute(
            """INSERT INTO monthly_stats(year,month,new_topics,new_posts,new_members,
                                        most_online,page_views)
               VALUES(?,?,?,?,?,?,?)
               ON CONFLICT(year,month) DO UPDATE SET
                 new_topics=excluded.new_topics, new_posts=excluded.new_posts,
                 new_members=excluded.new_members, most_online=excluded.most_online,
                 page_views=excluded.page_views""",
            (r["year"], r["month"], r["new_topics"], r["new_posts"],
             r["new_members"], r["most_online"], r["page_views"]),
        )
    for k, v in data["totals"].items():
        conn.execute(
            "INSERT INTO forum_totals(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
    log.info("stats: %d months, totals=%s", len(data["monthly"]), data["totals"])


def ingest_board(conn, page, board_id, offset):
    data = parse.parse_board_page(page)
    row = conn.execute("SELECT topics FROM boards WHERE id=?", (board_id,)).fetchone()
    if row and row["topics"]:
        data["pages"] = max(data["pages"],
                            (row["topics"] + config.TOPICS_PER_PAGE - 1) // config.TOPICS_PER_PAGE)
    conn.execute("UPDATE boards SET pages=MAX(COALESCE(pages,0),?) WHERE id=?",
                 (data["pages"], board_id))
    if offset == 0:
        for p in range(1, data["pages"]):
            enqueue(conn, url_board(board_id, p * config.TOPICS_PER_PAGE), "board",
                    board_id, p * config.TOPICS_PER_PAGE, 10,
                    board_id * 100_000 + p)
    for t in data["topics"]:
        t["board_id"] = board_id
        pages = max(1, (t["replies"] + 1 + config.POSTS_PER_PAGE - 1) // config.POSTS_PER_PAGE) \
            if t["replies"] is not None else 1
        t["pages"] = pages
        conn.execute(
            """INSERT INTO topics(id,board_id,title,author_id,author_name,replies,views,
                                  last_post_at,last_poster_id,last_poster_name,last_msg_id,
                                  first_msg_id,sticky,locked,pages,imported_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 board_id=excluded.board_id,
                 title=CASE WHEN excluded.title<>'' THEN excluded.title ELSE topics.title END,
                 author_id=COALESCE(topics.author_id, excluded.author_id),
                 author_name=COALESCE(topics.author_name, excluded.author_name),
                 replies=excluded.replies, views=excluded.views,
                 last_post_at=excluded.last_post_at,
                 last_poster_id=excluded.last_poster_id,
                 last_poster_name=excluded.last_poster_name,
                 last_msg_id=COALESCE(excluded.last_msg_id, topics.last_msg_id),
                 first_msg_id=COALESCE(topics.first_msg_id, excluded.first_msg_id),
                 sticky=excluded.sticky, locked=excluded.locked,
                 pages=MAX(COALESCE(topics.pages,0), excluded.pages)""",
            (t["id"], board_id, t["title"], t["author_id"], t["author_name"],
             t["replies"], t["views"], t["last_post_at"], t["last_poster_id"],
             t["last_poster_name"], t["last_msg_id"], t["first_msg_id"],
             int(t["sticky"]), int(t["locked"]), pages, now_iso()),
        )
        upsert_member(conn, t["author_id"], t["author_name"])
        upsert_member(conn, t["last_poster_id"], t["last_poster_name"])
        enqueue_topic(conn, t)
    log.debug("board %s.%s: %d topics", board_id, offset, len(data["topics"]))


def ingest_topic(conn, page, topic_id, offset):
    data = parse.parse_topic_page(page, topic_id)
    board_id = data["board_id"]
    title = data["title"]

    real_posts = [p for p in data["posts"] if not p["is_ad"]]
    if offset == 0 and data["pages"] and data["pages"] > 1:
        # The listing estimate can undershoot (deleted posts, merged threads).
        base = topic_base_priority(board_id, len(real_posts), topic_id)
        for p in range(1, data["pages"]):
            enqueue(conn, url_topic(topic_id, p * config.POSTS_PER_PAGE), "topic",
                    topic_id, p * config.POSTS_PER_PAGE, base + 40, spread(topic_id) + p)
    if offset == 0 and real_posts:
        first = min(real_posts, key=lambda p: p["posted_at"] or "9999")
        conn.execute(
            """UPDATE topics SET start_at=?, start_msg_id=?, pages=MAX(COALESCE(pages,0),?),
                      views=COALESCE(?, views), title=CASE WHEN ?<>'' THEN ? ELSE title END,
                      board_id=COALESCE(?, board_id)
               WHERE id=?""",
            (first["posted_at"], first["id"], data["pages"], data["views"],
             title, title, board_id, topic_id),
        )
    for i, p in enumerate(data["posts"]):
        pid = p["id"]
        if pid is None:
            pid = -(topic_id * 1000 + offset + i)
        conn.execute(
            """INSERT INTO posts(id,topic_id,board_id,author_id,author_name,posted_at,
                                 body_html,body_text,links,quotes,quote_msg_ids,
                                 attachments,modified,signature,is_ad,fetched_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET
                 body_html=excluded.body_html, body_text=excluded.body_text,
                 author_id=excluded.author_id, author_name=excluded.author_name,
                 posted_at=excluded.posted_at, modified=excluded.modified,
                 links=excluded.links, attachments=excluded.attachments,
                 quotes=excluded.quotes, quote_msg_ids=excluded.quote_msg_ids""",
            (pid, topic_id, board_id, p["author_id"], p["author_name"],
             p["posted_at"], p["body_html"], p["body_text"],
             json.dumps(p["links"]), json.dumps(p["quotes"]),
             json.dumps(p["quote_msg_ids"]), json.dumps(p["attachments"]),
             p["modified"], p["signature"], int(p["is_ad"]), now_iso()),
        )
        if not p["is_ad"]:
            upsert_member(conn, p["author_id"], p["author_name"])

    done = conn.execute(
        "SELECT COUNT(*) c FROM pages WHERE kind='topic' AND ref_id=?", (topic_id,)
    ).fetchone()["c"]
    status = 2 if done >= (data["pages"] or 1) else 1
    conn.execute("UPDATE topics SET content_status=MAX(content_status,?) WHERE id=?",
                 (status, topic_id))


def ingest_profile(conn, page, uid):
    p = parse.parse_profile(page, uid)
    conn.execute(
        """INSERT INTO members(id,name,posts,joined,last_active,personal_text,signature,
                               avatar,position,blockland_id,profile_fields,fetched_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
           ON CONFLICT(id) DO UPDATE SET
             name=COALESCE(excluded.name,members.name),
             posts=excluded.posts,
             joined=excluded.joined,
             last_active=excluded.last_active,
             personal_text=excluded.personal_text,
             signature=excluded.signature,
             avatar=excluded.avatar,
             position=excluded.position,
             blockland_id=excluded.blockland_id,
             profile_fields=excluded.profile_fields,
             fetched_at=excluded.fetched_at""",
        (uid, p.get("name"), p.get("posts"), p.get("joined"), p.get("last_active"),
         p.get("personal_text"), p.get("signature"), p.get("avatar"), p.get("position"),
         p.get("blockland_id"), json.dumps(p["fields"], ensure_ascii=False), now_iso()),
    )


# --------------------------------------------------------------------------- #
# Fetch + worker
# --------------------------------------------------------------------------- #
_thread_local = threading.local()


def session() -> requests.Session:
    s = getattr(_thread_local, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({
            "User-Agent": config.USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "en-US,en;q=0.8",
        })
        adapter = requests.adapters.HTTPAdapter(
            pool_connections=config.DEFAULT_WORKERS * 2,
            pool_maxsize=config.DEFAULT_WORKERS * 2, max_retries=0)
        s.mount("https://", adapter)
        s.mount("http://", adapter)
        _thread_local.s = s
    return s


def fetch(url):
    """Return (status_code, text, elapsed_ms). Raises only on network trouble."""
    LIMITER.wait()
    t0 = time.monotonic()
    try:
        r = session().get(url, timeout=config.TIMEOUT, allow_redirects=True)
    except requests.exceptions.RequestException:
        # Timeouts and resets usually mean the server is struggling: ease off for every worker.
        LIMITER.penalize(60)
        raise
    ms = int((time.monotonic() - t0) * 1000)
    if r.status_code in (403, 429) or r.status_code >= 500:
        log.warning("HTTP %s on %s", r.status_code, url)
        LIMITER.penalize(60 if r.status_code != 429 else 120)
        ra = r.headers.get("Retry-After")
        if ra:
            try:
                pause = min(120.0, float(ra))
            except ValueError:
                pause = 60.0
            LIMITER.pause_until = max(LIMITER.pause_until,
                                      time.monotonic() + pause)
    elif r.status_code == 200:
        LIMITER.reward()
    if "action=login" in r.url and "action=login" not in url:
        return 403, "", ms
    return r.status_code, r.content.decode("utf-8", "replace"), ms


def claim(conn):
    now = time.time()
    with db.tx(conn):
        row = conn.execute(
            """SELECT url,kind,ref_id,sub,priority,attempts FROM frontier
               WHERE status='pending' AND next_attempt<=?
               ORDER BY priority, sort_key LIMIT 1""", (now,)).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE frontier SET status='inflight', attempts=attempts+1, updated_at=? "
            "WHERE url=?", (now_iso(), row["url"]))
    return row


def settle(conn, url, ok, http_status=0, error=None):
    if ok:
        conn.execute("UPDATE frontier SET status='done', error=NULL WHERE url=?", (url,))
        return
    row = conn.execute("SELECT attempts FROM frontier WHERE url=?", (url,)).fetchone()
    attempts = row["attempts"] if row else 0
    if attempts >= config.MAX_ATTEMPTS:
        conn.execute("UPDATE frontier SET status='failed', error=? WHERE url=?",
                     (error, url))
    else:
        # Capped at an hour so a multi-hour forum outage does not exhaust MAX_ATTEMPTS.
        backoff = min(3600, 60 * (2 ** attempts)) + random.random() * 2
        conn.execute(
            "UPDATE frontier SET status='pending', next_attempt=?, error=? WHERE url=?",
            (time.time() + backoff, error, url))


def handle(conn, row):
    url, kind = row["url"], row["kind"]
    ref_id, sub = row["ref_id"], row["sub"]

    code, text, ms = fetch(url)
    if code != 200 or len(text) < 500:
        settle(conn, url, False, code, f"http {code} len {len(text)}")
        with _counter_lock:
            _counters["error"] += 1
        return

    if "The topic or board you are looking for" in text or (
            kind == "profile" and parse.PROFILE_MISSING in text):
        settle(conn, url, False, code, "gone")
        conn.execute("UPDATE frontier SET status='gone' WHERE url=?", (url,))
        return

    path, blob_len, digest = save_raw(kind, ref_id or 0, sub or 0, text)
    conn.execute(
        """INSERT OR REPLACE INTO pages(url,kind,ref_id,sub,http_status,bytes,sha256,path,fetched_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (url, kind, ref_id, sub, code, len(text), digest, path, now_iso()))

    with db.tx(conn):
        if kind == "home":
            ingest_home(conn, text)
            enqueue(conn, url_stats(), "stats", 0, 0, 0, 0)
        elif kind == "stats":
            ingest_stats(conn, text)
        elif kind == "board":
            ingest_board(conn, text, ref_id, sub)
        elif kind == "topic":
            ingest_topic(conn, text, ref_id, sub)
        elif kind == "profile":
            ingest_profile(conn, text, ref_id)
        settle(conn, url, True)

    conn.execute(
        "INSERT INTO fetch_log(url,status,bytes,ms,at) VALUES(?,?,?,?,?)",
        (url, code, len(text), ms, now_iso()))
    with _counter_lock:
        _counters["fetched"] += 1
        _counters["ok"] += 1
        _counters["bytes"] += len(text)
        if MAX_FETCHES and _counters["ok"] >= MAX_FETCHES:
            STOP.set()


def worker(wid):
    conn = db.connect(config.DB_PATH)
    while not STOP.is_set():
        try:
            row = claim(conn)
        except Exception as e:  # DB contention etc.
            log.warning("claim failed: %s", e)
            time.sleep(1)
            continue
        if row is None:
            if STOP.is_set():
                break
            time.sleep(1.0)
            continue
        try:
            handle(conn, row)
        except requests.exceptions.RequestException as e:
            try:
                settle(conn, row["url"], False, 0, f"net: {e.__class__.__name__}")
            except Exception:
                pass
            with _counter_lock:
                _counters["error"] += 1
        except Exception as e:
            log.exception("worker %s failed on %s: %s", wid, row["url"], e)
            try:
                conn.execute("UPDATE frontier SET status='error', error=? WHERE url=?",
                             (str(e)[:300], row["url"]))
            except Exception:
                pass
            with _counter_lock:
                _counters["error"] += 1


# --------------------------------------------------------------------------- #
# Status / reporting
# --------------------------------------------------------------------------- #
def progress(conn):
    q = lambda sql, *a: conn.execute(sql, a).fetchone()[0]
    out = {
        "at": now_iso(),
        "elapsed_s": round(time.time() - _started),
        "frontier": {
            s: q("SELECT COUNT(*) FROM frontier WHERE status=?", s)
            for s in ("pending", "inflight", "done", "failed", "error", "gone")
        },
        "pages": q("SELECT COUNT(*) FROM pages"),
        "topics": q("SELECT COUNT(*) FROM topics"),
        "topics_full": q("SELECT COUNT(*) FROM topics WHERE content_status=2"),
        "posts": q("SELECT COUNT(*) FROM posts WHERE is_ad=0"),
        "boards": q("SELECT COUNT(*) FROM boards"),
        "members": q("SELECT COUNT(*) FROM members"),
        "raw_bytes": q("SELECT COALESCE(SUM(bytes),0) FROM pages"),
        "priority_pending": {
            str(r["priority"]): r["c"] for r in conn.execute(
                "SELECT priority, COUNT(*) c FROM frontier WHERE status='pending' "
                "GROUP BY priority ORDER BY priority LIMIT 40")
        },
        "counters": dict(_counters),
        "rate_now": round(LIMITER.rate, 2) if LIMITER else None,
    }
    with open(os.path.join(config.ROOT, "progress.json"), "w") as f:
        json.dump(out, f, indent=1)
    return out


def cmd_init(args):
    db.init_db(config.DB_PATH)
    conn = db.connect(config.DB_PATH)
    enqueue(conn, url_home(), "home", 0, 0, 0, 0)
    db.set_meta(conn, "created_at", now_iso())
    log.info("initialised %s", config.DB_PATH)
    conn.close()


def cmd_run(args):
    global LIMITER
    os.makedirs(config.LOG_DIR, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(sys.stdout),
                  logging.FileHandler(os.path.join(config.LOG_DIR, "crawl.log"))],
    )
    LIMITER = RateLimiter(args.rate)
    conn = db.connect(config.DB_PATH)
    db.migrate(conn)
    # recover rows left inflight by a crash
    conn.execute("UPDATE frontier SET status='pending' WHERE status='inflight'")

    deadline = time.time() + args.minutes * 60 if args.minutes else None
    stop_at = [None]

    def on_signal(signum, frame):
        log.warning("signal %s: finishing in-flight requests", signum)
        STOP.set()

    signal.signal(signal.SIGINT, on_signal)
    signal.signal(signal.SIGTERM, on_signal)

    from concurrent.futures import ThreadPoolExecutor
    pool = ThreadPoolExecutor(max_workers=args.workers)
    futures = [pool.submit(worker, i) for i in range(args.workers)]
    last = 0
    stop_since = None
    try:
        while any(not f.done() for f in futures):
            time.sleep(1)
            if deadline and time.time() > deadline:
                STOP.set()
            if MAX_FETCHES and _counters["ok"] >= MAX_FETCHES:
                STOP.set()
            if STOP.is_set():
                if stop_since is None:
                    stop_since = time.time()
                elif time.time() - stop_since > 12:
                    log.warning("hard stop (in-flight requests abandoned)")
                    break
            if time.time() - last > 15:
                p = progress(conn)
                f = p["frontier"]
                log.info("pages=%s posts=%s topics=%s | frontier pending=%s done=%s "
                         "failed=%s | raw=%.1fMB | rate=%.2f",
                         p["pages"], p["posts"], p["topics"], f["pending"], f["done"],
                         f["failed"], p["raw_bytes"] / 1e6, p["rate_now"] or 0)
                last = time.time()
    finally:
        STOP.set()
        try:
            # anything still 'inflight' is returned to the frontier for a later run
            conn.execute("UPDATE frontier SET status='pending' WHERE status='inflight'")
        except Exception:
            pass
        progress(conn)
        log.info("stopped")
        logging.shutdown()
        conn.close()
        pool.shutdown(wait=False, cancel_futures=True)
        os._exit(0)


def cmd_status(args):
    if getattr(args, "db", None):
        config.DB_PATH = args.db
    conn = db.connect(config.DB_PATH)
    p = progress(conn)
    print(json.dumps(p, indent=2))
    print("\nTop boards by captured topics:")
    for r in conn.execute(
            """SELECT b.name, COUNT(t.id) n FROM topics t JOIN boards b ON b.id=t.board_id
               GROUP BY t.board_id ORDER BY n DESC LIMIT 15"""):
        print(f"  {r['n']:>7}  {r['name']}")
    print("\nCapture by year (from first post):")
    for r in conn.execute(
            """SELECT substr(start_at,1,4) y, COUNT(*) n, SUM(content_status=2) complete
               FROM topics WHERE start_at IS NOT NULL GROUP BY y ORDER BY y"""):
        print(f"  {r['y']}  topics={r['n']:>6}  complete={r['complete']:>6}")
    conn.close()


def cmd_queue_profiles(args):
    conn = db.connect(config.DB_PATH)
    rows = conn.execute(
        """SELECT author_id, COUNT(*) c FROM posts
           WHERE is_ad=0 AND author_id IS NOT NULL
           GROUP BY author_id ORDER BY c DESC LIMIT ?""", (args.top,)).fetchall()
    n = 0
    for r in rows:
        cur = conn.execute(
            "INSERT OR IGNORE INTO frontier(url,kind,ref_id,sub,priority,sort_key,status,next_attempt,updated_at)"
            " VALUES(?,?,?,?,?,?, 'pending', 0, ?)",
            (url_profile(r["author_id"]), "profile", r["author_id"], 0, 70,
             spread(r["author_id"]), now_iso()))
        n += cur.rowcount
    log.info("queued %d profiles", n)
    print(f"queued {n} profiles")


def cmd_reparse_profiles(args):
    """Re-ingest every stored profile page with the current parser."""
    conn = db.connect(config.DB_PATH)
    db.migrate(conn)
    rows = conn.execute(
        "SELECT ref_id, path FROM pages WHERE kind='profile' ORDER BY ref_id").fetchall()
    with db.tx(conn):
        for r in rows:
            with gzip.open(r["path"], "rt", encoding="utf-8") as f:
                ingest_profile(conn, f.read(), r["ref_id"])
    print(f"re-ingested {len(rows)} profiles")


def cmd_smoke(args):
    global SMOKE_BOARD, MAX_FETCHES
    import shutil
    config.DB_PATH = os.path.join(config.DATA, "smoke.db")
    config.RAW = os.path.join(config.DATA, "raw_smoke")
    for suf in ("", "-wal", "-shm"):
        try:
            os.remove(config.DB_PATH + suf)
        except FileNotFoundError:
            pass
    shutil.rmtree(config.RAW, ignore_errors=True)
    db.init_db(config.DB_PATH)
    conn = db.connect(config.DB_PATH)
    enqueue(conn, url_home(), "home", 0, 0, 0, 0)
    enqueue(conn, url_stats(), "stats", 0, 0, 0, 0)
    db.set_meta(conn, "mode", "smoke")
    db.set_meta(conn, "board", args.board)
    conn.close()
    SMOKE_BOARD = args.board
    MAX_FETCHES = args.max_pages
    cmd_run(args)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("init")

    st = sub.add_parser("status")
    st.add_argument("--db", default=None)

    r = sub.add_parser("run")
    r.add_argument("--workers", type=int, default=config.DEFAULT_WORKERS)
    r.add_argument("--rate", type=float, default=config.DEFAULT_RATE)
    r.add_argument("--minutes", type=float, default=0, help="stop after N minutes")

    sm = sub.add_parser("smoke")
    sm.add_argument("--board", type=int, default=45)
    sm.add_argument("--max-pages", type=int, default=70)
    sm.add_argument("--workers", type=int, default=2)
    sm.add_argument("--rate", type=float, default=3)
    sm.add_argument("--minutes", type=float, default=3)

    q = sub.add_parser("queue-profiles")
    q.add_argument("--top", type=int, default=3000)
    sub.add_parser("reparse-profiles")

    args = ap.parse_args()
    if args.cmd == "init":
        cmd_init(args)
    elif args.cmd == "run":
        cmd_run(args)
    elif args.cmd == "status":
        cmd_status(args)
    elif args.cmd == "smoke":
        cmd_smoke(args)
    elif args.cmd == "queue-profiles":
        cmd_queue_profiles(args)
    elif args.cmd == "reparse-profiles":
        cmd_reparse_profiles(args)


if __name__ == "__main__":
    main()
