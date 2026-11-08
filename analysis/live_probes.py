#!/usr/bin/env python3
"""Polite, resumable live probes of forum.blockland.us for the follow-up
analyses (signups_2013, hidden_boards, live_check, timezone).

    .venv/bin/python analysis/live_probes.py status
    .venv/bin/python analysis/live_probes.py get URL [--purpose explore]

Fetching reuses the crawler's own politeness machinery: scrape/crawl.py's
session() (honest USER_AGENT from scrape/config.py), fetch() and RateLimiter
(capped here at 2 requests/s, one thread, adaptive pause on 403/429/5xx and
network errors). Requests are logged-out (no cookies are ever sent beyond the
PHPSESSID the server hands a guest).

Every request attempt is a row in data/probes.db `requests` (url, purpose,
status, final url, HTTP Date header, local request/response UTC times, bytes,
sha256 of the stored gzip, path). Every response body is gzipped verbatim to
data/raw_probes/<purpose>/<shard>/<row id>.html.gz. A URL already answered
with a non-transient status under the same purpose is served from disk, so
re-running any analysis costs no further requests.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from scrape import config, crawl  # noqa: E402

PROBES_DB = os.path.join(ROOT, "data", "probes.db")
RAW_DIR = os.path.join(ROOT, "data", "raw_probes")
FORUM_DB = os.path.join(ROOT, "data", "forum.db")
CORE_DB = os.path.join(ROOT, "data", "derived", "core.db")
MAX_RATE = 2.0          # requests / second, hard cap for this module
MAX_ATTEMPTS = 4        # per URL per run, for transient failures only
TRANSIENT = {0, 403, 429} | set(range(500, 600))

SCHEMA = """
CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL,
    purpose TEXT NOT NULL,
    requested_at TEXT,      -- local clock (NTP-synced), UTC, ms, before the request
    responded_at TEXT,      -- local clock, UTC, ms, after the body arrived
    date_header TEXT,       -- server's HTTP Date header, verbatim
    http_status INTEGER,    -- 0 = network error; 403 also = redirected to login
    final_url TEXT,
    elapsed_ms INTEGER,
    bytes INTEGER,          -- gzip size on disk
    sha256 TEXT,            -- of the gzip blob
    path TEXT,              -- relative to repo root
    error TEXT,
    fetched_at TEXT         -- = responded_at to the second (crawl convention)
);
CREATE INDEX IF NOT EXISTS requests_url ON requests(url, purpose);
"""

_last = threading.local()
_conn: sqlite3.Connection | None = None


def utc_ms() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")[:-4] + "Z"


def probes() -> sqlite3.Connection:
    global _conn
    if _conn is None:
        os.makedirs(os.path.dirname(PROBES_DB), exist_ok=True)
        _conn = sqlite3.connect(PROBES_DB)
        _conn.row_factory = sqlite3.Row
        _conn.executescript(SCHEMA)
    return _conn


def ro(path: str) -> sqlite3.Connection:
    """Read-only connection to forum.db / core.db (never written)."""
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.execute("PRAGMA cache_size=-200000")
    return c


def _capture(r, *args, **kwargs):
    _last.response = r
    return r


def _setup():
    if crawl.LIMITER is None:
        crawl.LIMITER = crawl.RateLimiter(MAX_RATE)
    crawl.LIMITER.base_rate = min(crawl.LIMITER.base_rate, MAX_RATE)
    crawl.LIMITER.rate = min(crawl.LIMITER.rate, MAX_RATE)
    s = crawl.session()
    if _capture not in s.hooks["response"]:
        s.hooks["response"].append(_capture)
        s.cookies.clear()


def _save(purpose: str, rid: int, text: str) -> tuple[str, int, str]:
    rel = os.path.join("data", "raw_probes", purpose, f"{rid // 1000:04d}", f"{rid}.html.gz")
    path = os.path.join(ROOT, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    blob = gzip.compress(text.encode("utf-8", "replace"), compresslevel=6)
    tmp = path + ".tmp"
    with open(tmp, "wb") as f:
        f.write(blob)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)
    return rel, len(blob), hashlib.sha256(blob).hexdigest()


def load(row) -> str:
    with gzip.open(os.path.join(ROOT, row["path"]), "rb") as f:
        return f.read().decode("utf-8", "replace")


def cached(url: str, purpose: str):
    return probes().execute(
        "SELECT * FROM requests WHERE url=? AND purpose=? AND path IS NOT NULL "
        "AND http_status NOT IN (0,403,429) AND http_status < 500 ORDER BY id DESC LIMIT 1",
        (url, purpose)).fetchone()


def get(url: str, purpose: str, fresh: bool = False):
    """Return (row, text). Fetches only if no stored non-transient answer
    exists for (url, purpose) or `fresh` is set."""
    if not fresh:
        row = cached(url, purpose)
        if row is not None:
            return row, load(row)
    _setup()
    conn = probes()
    row = text = None
    for attempt in range(MAX_ATTEMPTS):
        rid = conn.execute("INSERT INTO requests(url, purpose, requested_at) VALUES (?,?,?)",
                           (url, purpose, utc_ms())).lastrowid
        conn.commit()
        _last.response = None
        status, err, text, ms = 0, None, "", None
        try:
            status, text, ms = crawl.fetch(url)
        except Exception as e:  # network trouble; crawl.fetch already penalized
            err = f"{type(e).__name__}: {e}"
        responded = utc_ms()
        r = _last.response
        date_h = r.headers.get("Date") if r is not None else None
        final = r.url if r is not None else None
        rel = nbytes = sha = None
        if r is not None:
            rel, nbytes, sha = _save(purpose, rid, text)
        conn.execute(
            "UPDATE requests SET responded_at=?, date_header=?, http_status=?, final_url=?, "
            "elapsed_ms=?, bytes=?, sha256=?, path=?, error=?, fetched_at=? WHERE id=?",
            (responded, date_h, status, final, ms, nbytes, sha, rel, err, responded[:19] + "Z", rid))
        conn.commit()
        row = conn.execute("SELECT * FROM requests WHERE id=?", (rid,)).fetchone()
        if status not in TRANSIENT:
            return row, text
        crawl.log.warning("transient %s on %s (attempt %d)", status or err, url, attempt + 1)
        time.sleep(5 * (attempt + 1))
    return row, text


def request_summary(purposes=None) -> dict:
    """Counts of request rows (all attempts) for a report's provenance line."""
    conn = probes()
    sql = "SELECT purpose, http_status, COUNT(*), MIN(requested_at), MAX(requested_at) FROM requests"
    args: tuple = ()
    if purposes:
        sql += f" WHERE purpose IN ({','.join('?' * len(purposes))})"
        args = tuple(purposes)
    rows = conn.execute(sql + " GROUP BY purpose, http_status", args).fetchall()
    out = {"n": 0, "by_status": {}, "first": None, "last": None}
    for p, st, n, a, b in rows:
        out["n"] += n
        out["by_status"][st] = out["by_status"].get(st, 0) + n
        out["first"] = min(filter(None, [out["first"], a])) if a else out["first"]
        out["last"] = max(filter(None, [out["last"], b])) if b else out["last"]
    return out


def provenance_line(purposes) -> str:
    s = request_summary(purposes)
    st = ", ".join(f"HTTP {k}: {v:,}" for k, v in sorted(s["by_status"].items(), key=lambda kv: (kv[0] is None, kv[0] or 0)))
    return (f"Live requests (purpose {', '.join(purposes)}): {s['n']:,} logged in `data/probes.db` "
            f"({st}), {s['first']} … {s['last']} UTC, at ≤ {MAX_RATE:g} req/s as "
            f"`{config.USER_AGENT}`; bodies in `data/raw_probes/`.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    g = sub.add_parser("get")
    g.add_argument("url")
    g.add_argument("--purpose", default="explore")
    g.add_argument("--fresh", action="store_true")
    args = ap.parse_args()
    if args.cmd == "status":
        for r in probes().execute(
                "SELECT purpose, http_status, COUNT(*), MIN(requested_at), MAX(requested_at) "
                "FROM requests GROUP BY 1,2 ORDER BY 1,2"):
            print(*r, sep="\t")
    else:
        row, text = get(args.url, args.purpose, args.fresh)
        print(dict(row))
        print(text[:3000])


if __name__ == "__main__":
    main()
