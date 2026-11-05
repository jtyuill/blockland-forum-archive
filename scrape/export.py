#!/usr/bin/env python3
"""Export a crawl database to analysis-friendly files and a summary.

Small tables go to CSV; posts, ads and the quote network go to Parquet
(zstd), because a CSV of 9.5M HTML bodies is neither small nor safe to parse.
Works with either the smoke-test database or the full archive: every table is
optional, so partial crawls export cleanly.

    .venv/bin/python scrape/export.py --db data/forum.db --out data/exports/full
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse

import pyarrow as pa
import pyarrow.parquet as pq

BATCH = 50_000
SQL_TYPES = {"INTEGER": pa.int64(), "REAL": pa.float64()}
# JSON-encoded columns that become typed Parquet lists.
LIST_COLUMNS = {"links": pa.list_(pa.string()), "quote_msg_ids": pa.list_(pa.int64())}


def connect(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def dump_csv(conn, table, path, order="rowid"):
    if not table_exists(conn, table):
        return 0
    cur = conn.execute(f"SELECT * FROM {table} ORDER BY {order}")
    names = [d[0] for d in cur.description]
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(names)
        for row in cur:
            w.writerow(row)
            n += 1
    return n


def json_list(text):
    try:
        v = json.loads(text) if text else []
    except ValueError:
        return []
    return v if isinstance(v, list) else []


def table_schema(conn, table):
    fields = []
    for r in conn.execute(f"PRAGMA table_info({table})"):
        typ = LIST_COLUMNS.get(r["name"]) or SQL_TYPES.get(r["type"].upper(), pa.string())
        fields.append(pa.field(r["name"], typ))
    return pa.schema(fields)


def dump_posts(conn, path, is_ad, on_row=None):
    """Stream posts with the given is_ad flag to Parquet; return row count."""
    schema = table_schema(conn, "posts")
    names = schema.names
    list_idx = {i for i, n in enumerate(names) if n in LIST_COLUMNS}
    n = 0
    with pq.ParquetWriter(path, schema, compression="zstd") as w:
        cols = [[] for _ in names]
        for row in conn.execute("SELECT * FROM posts WHERE is_ad=? ORDER BY id", (is_ad,)):
            for i, v in enumerate(row):
                cols[i].append(json_list(v) if i in list_idx else v)
            if on_row:
                on_row(row)
            n += 1
            if len(cols[0]) >= BATCH:
                w.write_table(pa.table(cols, schema=schema))
                cols = [[] for _ in names]
        if cols[0]:
            w.write_table(pa.table(cols, schema=schema))
    return n


class PostSideTables:
    """Link domains and quote edges, gathered during the single posts pass."""

    EDGE_SCHEMA = pa.schema([("src_post", pa.int64()), ("src_author_id", pa.int64()),
                             ("src_author", pa.string()), ("dst_post", pa.int64()),
                             ("posted_at", pa.string())])

    def __init__(self, edges_path):
        self.domains = Counter()
        self.links = 0
        self.edges = 0
        self.buf = {k: [] for k in self.EDGE_SCHEMA.names}
        self.writer = pq.ParquetWriter(edges_path, self.EDGE_SCHEMA, compression="zstd")

    def __call__(self, row):
        for u in json_list(row["links"]):
            try:
                host = (urlparse(u).hostname or "").lower()
            except ValueError:
                continue
            if host:
                self.domains[host] += 1
                self.links += 1
        for dst in json_list(row["quote_msg_ids"]):
            b = self.buf
            b["src_post"].append(row["id"])
            b["src_author_id"].append(row["author_id"])
            b["src_author"].append(row["author_name"])
            b["dst_post"].append(int(dst))
            b["posted_at"].append(row["posted_at"])
            self.edges += 1
        if len(self.buf["src_post"]) >= BATCH:
            self.flush()

    def flush(self):
        if self.buf["src_post"]:
            self.writer.write_table(pa.table(self.buf, schema=self.EDGE_SCHEMA))
            self.buf = {k: [] for k in self.EDGE_SCHEMA.names}

    def close(self):
        self.flush()
        self.writer.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    conn = connect(args.db)
    out = lambda name: os.path.join(args.out, name)  # noqa: E731
    counts = {}
    for table, order in (("boards", "id"), ("topics", "id"), ("members", "id"),
                         ("monthly_stats", "year,month"), ("forum_totals", "key")):
        counts[table] = dump_csv(conn, table, out(f"{table}.csv"), order=order)

    side = None
    if table_exists(conn, "posts"):
        side = PostSideTables(out("quote_edges.parquet"))
        try:
            counts["posts"] = dump_posts(conn, out("posts.parquet"), 0, on_row=side)
        finally:
            side.close()
        counts["ads"] = dump_posts(conn, out("ads.parquet"), 1)
        counts["quote_edges"] = side.edges
        with open(out("link_domains.csv"), "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["domain", "n"])
            w.writerows(side.domains.most_common())

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "db": os.path.abspath(args.db),
        "db_bytes": os.path.getsize(args.db),
        "counts": counts,
        "total_links": side.links if side else 0,
        "distinct_domains": len(side.domains) if side else 0,
    }
    if table_exists(conn, "topics"):
        summary["topics_with_body"] = conn.execute(
            "SELECT COUNT(*) FROM topics WHERE content_status>0").fetchone()[0]
        summary["topics_complete"] = conn.execute(
            "SELECT COUNT(*) FROM topics WHERE content_status=2").fetchone()[0]
    if table_exists(conn, "posts"):
        row = conn.execute(
            "SELECT MIN(posted_at), MAX(posted_at), COUNT(DISTINCT author_id) "
            "FROM posts WHERE is_ad=0").fetchone()
        summary["post_date_min"], summary["post_date_max"], summary["distinct_posters"] = row
    if table_exists(conn, "members"):
        summary["members_with_profile"] = conn.execute(
            "SELECT COUNT(*) FROM members WHERE fetched_at IS NOT NULL").fetchone()[0]
    if table_exists(conn, "monthly_stats"):
        summary["months_of_history"] = conn.execute(
            "SELECT COUNT(*) FROM monthly_stats").fetchone()[0]
    with open(out("summary.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
