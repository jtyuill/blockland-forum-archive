#!/usr/bin/env python3
"""Export a crawl database to analysis-friendly CSV / JSONL and a summary.

Works with either the smoke-test database or the full archive: every table is
optional, so partial crawls export cleanly.

    python scrape/export.py --db data/smoke.db --out data/exports/smoke
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sqlite3
import sys
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse


def connect(path):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def table_exists(conn, name):
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def cols(conn, table):
    return [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]


def dump(conn, table, path, where="1=1", order="rowid"):
    if not table_exists(conn, table):
        return 0
    cur = conn.execute(f"SELECT * FROM {table} WHERE {where} ORDER BY {order}")
    names = [d[0] for d in cur.description]
    n = 0
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(names)
        for row in cur:
            w.writerow([row[k] for k in names])
            n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    os.makedirs(args.out, exist_ok=True)
    conn = connect(args.db)
    counts = {}
    counts["boards"] = dump(conn, "boards", f"{args.out}/boards.csv", order="id")
    counts["topics"] = dump(conn, "topics", f"{args.out}/topics.csv", order="id")
    counts["posts"] = dump(conn, "posts", f"{args.out}/posts.csv",
                           where="is_ad=0", order="id")
    counts["ads"] = dump(conn, "posts", f"{args.out}/ads.csv",
                         where="is_ad=1", order="id")
    counts["members"] = dump(conn, "members", f"{args.out}/members.csv", order="id")
    counts["monthly_stats"] = dump(conn, "monthly_stats", f"{args.out}/monthly_stats.csv",
                                   order="year,month")
    counts["forum_totals"] = dump(conn, "forum_totals", f"{args.out}/forum_totals.csv",
                                  where="1=1", order="key")

    # JSONL: one post per line, handier than CSV for text mining
    n = 0
    if table_exists(conn, "posts"):
        with open(f"{args.out}/posts.jsonl", "w", encoding="utf-8") as f:
            for r in conn.execute(
                    "SELECT id,topic_id,board_id,author_id,author_name,posted_at,"
                    "body_text,links,quote_msg_ids,modified FROM posts "
                    "WHERE is_ad=0 ORDER BY posted_at"):
                d = dict(r)
                for k in ("links", "quote_msg_ids"):
                    try:
                        d[k] = json.loads(d[k] or "[]")
                    except Exception:
                        d[k] = []
                f.write(json.dumps(d, ensure_ascii=False) + "\n")
                n += 1
    counts["posts_jsonl"] = n

    # link domains (link-rot analysis)
    domains = Counter()
    links = 0
    if table_exists(conn, "posts"):
        for r in conn.execute("SELECT links FROM posts WHERE is_ad=0 AND links IS NOT NULL"):
            try:
                for u in json.loads(r["links"]):
                    host = (urlparse(u).hostname or "").lower()
                    if host:
                        domains[host] += 1
                        links += 1
            except Exception:
                pass
    with open(f"{args.out}/link_domains.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["domain", "n"])
        for d, c in domains.most_common():
            w.writerow([d, c])

    # quote edges: src post -> quoted post (a citation / reply network)
    edges = 0
    if table_exists(conn, "posts"):
        with open(f"{args.out}/quote_edges.csv", "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["src_post", "src_author", "dst_post", "posted_at"])
            for r in conn.execute(
                    "SELECT id,author_name,posted_at,quote_msg_ids FROM posts "
                    "WHERE is_ad=0 AND quote_msg_ids IS NOT NULL AND quote_msg_ids<>'[]'"):
                try:
                    ids = json.loads(r["quote_msg_ids"])
                except Exception:
                    continue
                for dst in ids:
                    w.writerow([r["id"], r["author_name"], dst, r["posted_at"]])
                    edges += 1
    counts["quote_edges"] = edges

    # summary / coverage
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "db": os.path.abspath(args.db),
        "db_bytes": os.path.getsize(args.db) if os.path.exists(args.db) else None,
        "counts": counts,
        "total_links": links,
        "distinct_domains": len(domains),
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
    if table_exists(conn, "monthly_stats"):
        summary["months_of_history"] = conn.execute(
            "SELECT COUNT(*) FROM monthly_stats").fetchone()[0]
    with open(f"{args.out}/summary.json", "w", encoding="utf-8") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
