#!/usr/bin/env python3
"""Integrity audit of the finished Blockland Forums crawl.

Reconciles the archive against the forum's own counters, checks per-topic,
per-board and per-month coverage, field quality, duplicates, quote
references, re-parses board listings and short topics' raw pages to find
pages the server answered with wrong or missing content, and verifies every
raw page against its recorded SHA-256.

    .venv/bin/python analysis/integrity.py [--db data/forum.db] [--out analysis/out]
                                           [--skip-raw] [--requeue]

Read-only unless --requeue, which marks every page in <out>/refetch_urls.txt
'pending' in the frontier so `scrape/crawl.py run` fetches it again.

Writes <out>/integrity.json (all numbers), <out>/integrity.md (report) and
<out>/refetch_urls.txt (one URL per line, with the reason).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import os
import sqlite3
import sys
import time
from array import array
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from scrape import config, parse  # noqa: E402

PER_PAGE = config.POSTS_PER_PAGE
TOPICS_PER_PAGE = config.TOPICS_PER_PAGE


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def connect(path):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.execute("PRAGMA cache_size=-1000000")
    return conn


def scalar(conn, sql, *args):
    return conn.execute(sql, args).fetchone()[0]


# --------------------------------------------------------------------------- #
# Checks
# --------------------------------------------------------------------------- #
def crawl_state(conn):
    gone = [dict(zip(("url", "kind", "ref_id", "sub"), r)) for r in conn.execute(
        "SELECT url,kind,ref_id,sub FROM frontier WHERE status='gone' ORDER BY ref_id,sub")]
    gone_topics = Counter(g["ref_id"] for g in gone if g["kind"] == "topic")
    ids = sorted(set(gone_topics) | {r[0] for r in conn.execute(
        "SELECT id FROM topics WHERE content_status<2")})
    incomplete = [dict(zip(("id", "board_id", "title", "pages", "content_status",
                            "pages_fetched"), r)) | {"pages_gone": gone_topics[r[0]]}
                  for r in conn.execute(
        f"""SELECT t.id,t.board_id,t.title,t.pages,t.content_status,
                   (SELECT COUNT(*) FROM pages p WHERE p.kind='topic' AND p.ref_id=t.id)
            FROM topics t WHERE t.id IN ({','.join(map(str, ids)) or 'NULL'}) ORDER BY t.id""")]
    return {
        "frontier": dict(conn.execute("SELECT status,COUNT(*) FROM frontier GROUP BY 1")),
        "pages_by_kind": {k: {"pages": n, "non_200": e} for k, n, e in conn.execute(
            "SELECT kind,COUNT(*),SUM(http_status<>200) FROM pages GROUP BY 1")},
        "gone_urls": gone,
        "incomplete_topics": incomplete,
        "content_status_2_but_pages_gone": sum(
            1 for t in incomplete if t["content_status"] == 2),
        "profiles_fetched": scalar(conn, "SELECT COUNT(*) FROM members WHERE fetched_at IS NOT NULL"),
    }


def scan_posts(conn):
    """One sequential pass over posts; everything per-post is derived here."""
    real = ads = ads_synthetic = 0
    null_date = null_author = empty_body = pre_launch = 0
    null_date_ids, pre_launch_ids = [], []
    per_topic = Counter()
    per_board = Counter()
    per_month = Counter()
    posters = set()
    ids = set()
    quoted = array("q")
    quoting_posts = 0
    dup_keys = {}
    dup_candidates = defaultdict(list)
    board_of_topic_posts = Counter()  # (topic_id, board_id)

    cur = conn.execute(
        "SELECT id,topic_id,board_id,author_id,posted_at,is_ad,"
        "       body_text IS NULL OR body_text='', quote_msg_ids FROM posts")
    for n, (pid, tid, bid, aid, at, is_ad, empty, qids) in enumerate(cur, 1):
        if n % 1_000_000 == 0:
            log(f"  posts scanned: {n:,}")
        if is_ad:
            ads += 1
            ads_synthetic += pid < 0
            continue
        real += 1
        ids.add(pid)
        per_topic[tid] += 1
        per_board[bid] += 1
        board_of_topic_posts[(tid, bid)] += 1
        if aid is None:
            null_author += 1
        else:
            posters.add(aid)
        if empty:
            empty_body += 1
        if at is None:
            null_date += 1
            null_date_ids.append(pid)
        else:
            per_month[at[:7]] += 1
            if at < "2005-10-01":
                pre_launch += 1
                pre_launch_ids.append(pid)
            key = hash((tid, aid, at))
            other = dup_keys.setdefault(key, pid)
            if other != pid:
                dup_candidates[key].extend((other, pid))
        if qids and qids != "[]":
            try:
                lst = json.loads(qids)
            except ValueError:
                lst = []
            if lst:
                quoting_posts += 1
                quoted.extend(int(x) for x in lst)
    del dup_keys

    dangling = sum(1 for x in quoted if x not in ids)
    del ids
    by_topic = defaultdict(set)
    for (tid, bid) in board_of_topic_posts:
        by_topic[tid].add(bid)
    split_topics = sum(1 for s in by_topic.values() if len(s) > 1)

    return {
        "real_posts": real, "ad_rows": ads, "ad_rows_synthetic_id": ads_synthetic,
        "null_posted_at": null_date, "null_posted_at_ids": null_date_ids[:50],
        "null_author": null_author, "empty_body_text": empty_body,
        "posted_before_2005_10": pre_launch, "posted_before_2005_10_ids": pre_launch_ids[:50],
        "distinct_posters": len(posters),
        "quoting_posts": quoting_posts, "quote_refs": len(quoted),
        "quote_refs_dangling": dangling,
        "topics_with_posts_in_multiple_boards": split_topics,
        "_dup_candidates": {k: sorted(set(v)) for k, v in dup_candidates.items()},
        "_per_topic": per_topic, "_per_board": per_board, "_per_month": per_month,
    }


def confirm_duplicates(conn, candidates):
    """Same topic/author/timestamp *and* identical body under different ids."""
    groups = []
    for pids in candidates.values():
        rows = conn.execute(
            f"SELECT id,topic_id,author_id,posted_at,body_html FROM posts "
            f"WHERE id IN ({','.join('?' * len(pids))})", pids).fetchall()
        by_body = defaultdict(list)
        for pid, tid, aid, at, body in rows:
            by_body[(tid, aid, at, hashlib.sha1((body or "").encode()).digest())].append(pid)
        groups += [sorted(v) for v in by_body.values() if len(v) > 1]
    return groups


def topic_coverage(conn, per_topic):
    """Archived real posts vs the board listing's replies+1."""
    buckets = Counter()
    missing = surplus = expected_total = no_posts = 0
    worst = []
    topic_ids = set()
    for tid, replies, title in conn.execute("SELECT id,replies,title FROM topics"):
        topic_ids.add(tid)
        expected = (replies or 0) + 1
        got = per_topic.get(tid, 0)
        no_posts += got == 0
        expected_total += expected
        d = got - expected
        if d == 0:
            buckets["exact"] += 1
        elif d < 0:
            buckets["fewer"] += 1
            missing += -d
            worst.append((d, tid, title, expected, got))
        else:
            buckets["more"] += 1
            surplus += d
    worst.sort()
    return {
        "topics": dict(buckets),
        "expected_posts_from_listing": expected_total,
        "posts_missing_vs_listing": missing,
        "posts_surplus_vs_listing": surplus,
        "worst_shortfalls": [dict(zip(("delta", "id", "title", "expected", "archived"), w))
                             for w in worst[:15]],
        "topics_with_no_posts": no_posts,
        "post_topic_ids_not_in_topics": sum(1 for t in per_topic if t not in topic_ids),
        "_expected": {w[1]: w[3] for w in worst},
    }


def _read_raw(path):
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        return f.read()


def listing_check(conn, workers=8):
    """Re-parse every board listing page.

    The server sometimes answered a listing URL with another page's topics
    (correct page indicator, wrong rows), so topics that belonged on the
    answered page were never seen.  Flag pages that share topics with another
    page of the same board, and non-final pages with fewer than a full page.
    """
    rows = conn.execute(
        "SELECT url,ref_id,sub,path FROM pages WHERE kind='board' ORDER BY ref_id,sub").fetchall()

    def topic_ids(row):
        return [t["id"] for t in parse.parse_board_page(_read_raw(row[3]))["topics"]]

    with ThreadPoolExecutor(workers) as ex:
        lists = list(ex.map(topic_ids, rows, chunksize=64))
    boards = defaultdict(list)
    for (url, bid, sub, _), ids in zip(rows, lists):
        boards[bid].append((sub, url, ids))

    flagged, per_board = {}, []
    for bid, pages in sorted(boards.items()):
        seen = defaultdict(list)
        for sub, url, ids in pages:
            for t in ids:
                seen[t].append(url)
        dup_urls = {u for urls in seen.values() if len(urls) > 1 for u in urls}
        last_sub = max(s for s, _, _ in pages)
        short = [(url, len(ids)) for sub, url, ids in pages
                 if sub != last_sub and len(ids) < TOPICS_PER_PAGE]
        for u in dup_urls:
            flagged[u] = "board listing shares topics with another page"
        for u, n in short:
            flagged.setdefault(u, f"board listing has {n} of {TOPICS_PER_PAGE} topics")
        slots = sum(len(ids) for _, _, ids in pages)
        per_board.append({"board": bid, "pages": len(pages), "listed_rows": slots,
                          "distinct_topics": len(seen), "repeated_topics": slots - len(seen),
                          "pages_sharing_topics": len(dup_urls), "short_pages": len(short)})
    return {"boards": per_board, "_flagged": flagged}


def topic_page_check(conn, expected_by_topic, topic_ids, workers=8):
    """For short or incomplete topics, find the exact pages that lack posts.

    Page at offset `sub` should hold min(15, expected - sub) real posts, where
    `expected` is the listing's replies+1.  Pages never stored count as empty.
    """
    flagged = {}
    jobs = []
    for tid in sorted(topic_ids):
        row = conn.execute("SELECT replies,pages FROM topics WHERE id=?", (tid,)).fetchone()
        expected = expected_by_topic.get(tid, (row[0] or 0) + 1)
        pages = max(row[1] or 1, (expected + PER_PAGE - 1) // PER_PAGE)
        stored = dict(conn.execute(
            "SELECT sub,path FROM pages WHERE kind='topic' AND ref_id=?", (tid,)))
        for p in range(pages):
            sub = p * PER_PAGE
            jobs.append((tid, sub, min(PER_PAGE, expected - sub), stored.get(sub)))

    def check(job):
        tid, sub, want, path = job
        if path is None:
            return job, 0, "not stored"
        got = sum(1 for p in parse.parse_topic_page(_read_raw(path), tid)["posts"]
                  if not p["is_ad"])
        return job, got, None

    with ThreadPoolExecutor(workers) as ex:
        for (tid, sub, want, _), got, why in ex.map(check, jobs):
            if why or got < want:
                url = f"{config.BASE}?topic={tid}.{sub}"
                flagged[url] = why or f"topic page has {got} of {want} posts"
    return {"pages_checked": len(jobs), "_flagged": flagged}


def refetch_history(conn, flagged):
    """Compare every superseded raw copy with the page that replaced it.

    A refetch that yields the same post (or topic) ids shows the gap is on
    the server, not in the crawl.
    """
    manifest = os.path.join(ROOT, "data", "raw_superseded", "manifest.json")
    if not os.path.exists(manifest):
        return None
    with open(manifest) as f:
        entries = json.load(f)
    current = dict(conn.execute("SELECT url,path FROM pages"))
    out = {"topic": Counter(), "board": Counter()}
    gained, gained_unknown = set(), set()
    for e in entries:
        url = e["url"]
        kind = "board" if "?board=" in url else "topic"
        old, new = _read_raw(os.path.join(ROOT, e["path"])), _read_raw(current[url])
        if kind == "topic":
            tid = int(re.search(r"topic=(\d+)", url).group(1))
            ids = [{p["id"] for p in parse.parse_topic_page(page, tid)["posts"] if not p["is_ad"]}
                   for page in (old, new)]
        else:
            ids = [{t["id"] for t in parse.parse_board_page(page)["topics"]} for page in (old, new)]
            gained |= ids[1] - ids[0]
        out[kind]["identical" if ids[0] == ids[1] else "changed"] += 1
    if gained:
        known = {r[0] for r in conn.execute(
            f"SELECT id FROM topics WHERE id IN ({','.join(map(str, gained))})")}
        gained_unknown = gained - known
    return {"refetched": len(entries), "topic_pages": dict(out["topic"]),
            "board_pages": dict(out["board"]), "board_topics_gained": len(gained),
            "board_topics_gained_not_in_census": sorted(gained_unknown),
            "still_flagged_already_refetched": len(set(flagged) & {e["url"] for e in entries})}


def board_coverage(conn, per_board):
    out = []
    archived_topics = dict(conn.execute("SELECT board_id,COUNT(*) FROM topics GROUP BY 1"))
    for bid, name, topics, posts in conn.execute(
            "SELECT id,name,topics,posts FROM boards ORDER BY id"):
        got = per_board.get(bid, 0)
        out.append({"id": bid, "name": name,
                    "listed_topics": topics, "archived_topics": archived_topics.get(bid, 0),
                    "listed_posts": posts, "archived_posts": got,
                    "post_ratio": round(got / posts, 4) if posts else None})
    return out


def monthly_coverage(conn, per_month):
    topics_by_month = Counter(dict(conn.execute(
        "SELECT substr(start_at,1,7),COUNT(*) FROM topics WHERE start_at IS NOT NULL GROUP BY 1")))
    rows, years = [], defaultdict(lambda: [0, 0, 0, 0])
    for y, m, nt, np_ in conn.execute(
            "SELECT year,month,new_topics,new_posts FROM monthly_stats ORDER BY year,month"):
        key = f"{y:04d}-{m:02d}"
        a_p, a_t = per_month.get(key, 0), topics_by_month.get(key, 0)
        rows.append({"month": key, "stat_posts": np_, "archived_posts": a_p,
                     "stat_topics": nt, "archived_topics": a_t})
        yy = years[y]
        yy[0] += np_ or 0; yy[1] += a_p; yy[2] += nt or 0; yy[3] += a_t
    stat_months = {r["month"] for r in rows}
    outside = {k: v for k, v in per_month.items() if k not in stat_months}
    return {
        "by_year": [{"year": y, "stat_posts": v[0], "archived_posts": v[1],
                     "post_ratio": round(v[1] / v[0], 4) if v[0] else None,
                     "stat_topics": v[2], "archived_topics": v[3]}
                    for y, v in sorted(years.items())],
        "by_month": rows,
        "archived_posts_in_months_without_stats": outside,
    }


def forum_totals(conn, scan):
    t = dict(conn.execute("SELECT key,value FROM forum_totals"))
    num = lambda k: int(str(t.get(k, "0")).replace(",", ""))
    topics = scalar(conn, "SELECT COUNT(*) FROM topics")
    members = scalar(conn, "SELECT COUNT(*) FROM members")
    return {
        "posts": {"forum": num("total_posts"), "archived": scan["real_posts"],
                  "ratio": round(scan["real_posts"] / num("total_posts"), 4)},
        "topics": {"forum": num("total_topics"), "archived": topics,
                   "ratio": round(topics / num("total_topics"), 4)},
        "boards": {"forum": num("total_boards"),
                   "archived": scalar(conn, "SELECT COUNT(*) FROM boards")},
        "members": {"forum_registered": num("total_members"), "archived_ids": members,
                    "distinct_posters": scan["distinct_posters"]},
    }


def verify_raw(conn, workers=8):
    rows = conn.execute("SELECT url,path,sha256 FROM pages").fetchall()

    def check(row):
        url, path, digest = row
        try:
            with open(path, "rb") as f:
                blob = f.read()
        except FileNotFoundError:
            return "missing", url
        if not blob:
            return "empty", url
        if hashlib.sha256(blob).hexdigest() != digest:
            return "sha_mismatch", url
        return "ok", None

    counts, bad = Counter(), defaultdict(list)
    with ThreadPoolExecutor(workers) as ex:
        for n, (status, url) in enumerate(ex.map(check, rows, chunksize=256), 1):
            counts[status] += 1
            if url:
                bad[status].append(url)
            if n % 100_000 == 0:
                log(f"  raw verified: {n:,}/{len(rows):,}")
    return {"checked": len(rows), "results": dict(counts),
            "bad_urls": {k: v[:100] for k, v in bad.items()}}


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def pct(x):
    return f"{100 * x:.2f}%" if x is not None else "n/a"


def render(r):
    t, s, tc = r["totals"], r["posts"], r["topic_coverage"]
    L = ["# Archive integrity audit", "", f"Database: `{r['db']}`, audited {r['at']}.", ""]
    L += ["## Totals vs the forum's own counters", "",
          "| | Forum says | Archived | Ratio |", "|---|---:|---:|---:|",
          f"| Posts | {t['posts']['forum']:,} | {t['posts']['archived']:,} | {pct(t['posts']['ratio'])} |",
          f"| Topics | {t['topics']['forum']:,} | {t['topics']['archived']:,} | {pct(t['topics']['ratio'])} |",
          f"| Boards | {t['boards']['forum']} | {t['boards']['archived']} | |",
          f"| Members | {t['members']['forum_registered']:,} registered | "
          f"{t['members']['archived_ids']:,} ids seen, {t['members']['distinct_posters']:,} posted | |",
          ""]
    L += ["## Post rows", "",
          f"- Real posts: {s['real_posts']:,}",
          f"- Ad rows (`is_ad=1`): {s['ad_rows']:,} ({s['ad_rows_synthetic_id']:,} with synthetic negative ids)",
          f"- Real + ads = {s['real_posts'] + s['ad_rows']:,} = `COUNT(*) FROM posts`",
          f"- Null `posted_at`: {s['null_posted_at']} {s['null_posted_at_ids']}",
          f"- Posted before 2005-10-01: {s['posted_before_2005_10']} {s['posted_before_2005_10_ids']}",
          f"- Null author: {s['null_author']:,}; empty `body_text`: {s['empty_body_text']:,}",
          f"- Duplicate posts (same topic/author/time/body, different id): {len(r['duplicates'])} groups",
          f"- Quote references: {s['quote_refs']:,} from {s['quoting_posts']:,} posts; "
          f"{s['quote_refs_dangling']:,} ({pct(s['quote_refs_dangling'] / max(1, s['quote_refs']))}) point outside the archive",
          f"- Topics whose posts carry more than one board id: {s['topics_with_posts_in_multiple_boards']}",
          ""]
    L += ["## Topic coverage (archived posts vs listing replies+1)", "",
          f"- Topics: {tc['topics']}",
          f"- Expected from listings: {tc['expected_posts_from_listing']:,}; "
          f"short by {tc['posts_missing_vs_listing']:,}, over by {tc['posts_surplus_vs_listing']:,}",
          f"- Topics with no posts: {tc['topics_with_no_posts']}; "
          f"post topic ids missing from topics: {tc['post_topic_ids_not_in_topics']}",
          "", "| Topic | Title | Expected | Archived |", "|---:|---|---:|---:|"]
    L += [f"| {w['id']} | {w['title']} | {w['expected']:,} | {w['archived']:,} |"
          for w in tc["worst_shortfalls"]]
    c = r["crawl"]
    L += ["", "## Crawl state", "",
          f"- Frontier: {c['frontier']}", f"- Pages: {c['pages_by_kind']}",
          f"- Member profiles fetched: {c['profiles_fetched']:,}",
          f"- Topics with `gone` pages or `content_status<2`: {len(c['incomplete_topics'])} "
          f"({c['content_status_2_but_pages_gone']} marked complete despite a gone page)", "",
          "| Topic | Title | Pages | Stored | Gone | Status |", "|---:|---|---:|---:|---:|---:|"]
    L += [f"| {t_['id']} | {t_['title']} | {t_['pages']} | {t_['pages_fetched']} | "
          f"{t_['pages_gone']} | {t_['content_status']} |" for t_ in c["incomplete_topics"]]
    lc = r["listings"]
    L += ["", "## Board listings re-parsed", "",
          "Rows repeated across pages mean the server answered a page with another page's "
          "topics; the topics that belonged there were never listed.", "",
          "| Board | Pages | Listed rows | Distinct topics | Repeated | Pages sharing topics | Short pages |",
          "|---:|---:|---:|---:|---:|---:|---:|"]
    L += [f"| {b['board']} | {b['pages']:,} | {b['listed_rows']:,} | {b['distinct_topics']:,} | "
          f"{b['repeated_topics']} | {b['pages_sharing_topics']} | {b['short_pages']} |"
          for b in lc["boards"] if b["repeated_topics"] or b["short_pages"]]
    rf = r["refetch"]
    L += ["", "## Pages to refetch", "",
          f"Topic pages re-parsed for short/incomplete topics: {r['topic_pages']['pages_checked']:,}.", "",
          f"{len(rf)} URLs in `refetch_urls.txt`:", ""]
    L += [f"- {n} × {why}" for why, n in Counter(
        re.sub(r"\d+ of \d+", "N of M", w) for w in rf.values()).most_common()]
    h = r.get("refetch_history")
    if h:
        L += ["", "### Refetch history", "",
              f"{h['refetched']} pages were fetched a second time; their first copies are in "
              "`data/raw_superseded/`. Re-parsing both copies:", "",
              f"- Topic pages: {h['topic_pages']} (same real post ids = identical)",
              f"- Board listings: {h['board_pages']}; topic ids that appeared only in the new "
              f"copy: {h['board_topics_gained']}, of which not in the topic census: "
              f"{len(h['board_topics_gained_not_in_census'])}",
              f"- URLs flagged above that were already refetched: "
              f"{h['still_flagged_already_refetched']} of {len(rf)}"]
    L += ["", "## Boards", "", "| Id | Board | Topics listed | archived | Posts listed | archived | Ratio |",
          "|---:|---|---:|---:|---:|---:|---:|"]
    L += [f"| {b['id']} | {b['name']} | {b['listed_topics']:,} | {b['archived_topics']:,} | "
          f"{b['listed_posts']:,} | {b['archived_posts']:,} | {pct(b['post_ratio'])} |"
          for b in r["boards"]]
    L += ["", "## By year (statistics page vs archive, by post date)", "",
          "| Year | Stat posts | Archived | Ratio | Stat topics | Archived topics |",
          "|---:|---:|---:|---:|---:|---:|"]
    L += [f"| {y['year']} | {y['stat_posts']:,} | {y['archived_posts']:,} | {pct(y['post_ratio'])} | "
          f"{y['stat_topics']:,} | {y['archived_topics']:,} |" for y in r["monthly"]["by_year"]]
    pre = r["monthly"]["archived_posts_in_months_without_stats"]
    L += ["", f"Archived posts dated before the statistics page begins (2009-08): "
              f"{sum(pre.values()):,} across {len(pre)} months.", ""]
    if r.get("raw"):
        L += ["## Raw pages", "", f"- Checked {r['raw']['checked']:,}: {r['raw']['results']}"]
        for k, v in r["raw"]["bad_urls"].items():
            L += [f"- {k}: {v[:10]}"]
    return "\n".join(L) + "\n"


def requeue(db_path, urls):
    conn = sqlite3.connect(db_path, timeout=30)
    conn.execute("PRAGMA busy_timeout=30000")
    with conn:
        n = conn.executemany(
            "UPDATE frontier SET status='pending', attempts=0, next_attempt=0, error=NULL, "
            "updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE url=?",
            [(u,) for u in urls]).rowcount
    conn.close()
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=os.path.join(ROOT, "data", "forum.db"))
    ap.add_argument("--out", default=os.path.join(ROOT, "analysis", "out"))
    ap.add_argument("--skip-raw", action="store_true")
    ap.add_argument("--requeue", action="store_true",
                    help="mark every refetch URL 'pending' in the frontier")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)
    conn = connect(args.db)

    r = {"db": os.path.relpath(args.db, ROOT), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    log("crawl state"); r["crawl"] = crawl_state(conn)
    log("scanning posts"); scan = scan_posts(conn)
    log("duplicates"); r["duplicates"] = confirm_duplicates(conn, scan.pop("_dup_candidates"))
    log("topic coverage"); r["topic_coverage"] = topic_coverage(conn, scan["_per_topic"])
    r["boards"] = board_coverage(conn, scan["_per_board"])
    r["monthly"] = monthly_coverage(conn, scan["_per_month"])
    r["totals"] = forum_totals(conn, scan)
    r["posts"] = {k: v for k, v in scan.items() if not k.startswith("_")}
    del scan

    log("re-parsing board listings"); r["listings"] = listing_check(conn)
    expected = r["topic_coverage"].pop("_expected")
    suspect = set(expected) | {t["id"] for t in r["crawl"]["incomplete_topics"]}
    log(f"re-parsing pages of {len(suspect)} topics")
    r["topic_pages"] = topic_page_check(conn, expected, suspect)
    refetch = r["listings"].pop("_flagged") | r["topic_pages"].pop("_flagged")
    log("refetch history"); r["refetch_history"] = refetch_history(conn, refetch)
    if not args.skip_raw:
        log("verifying raw pages"); r["raw"] = verify_raw(conn)
        for status, urls in r["raw"]["bad_urls"].items():
            for u in urls:
                refetch.setdefault(u, f"raw file {status}")
    r["refetch"] = dict(sorted(refetch.items()))

    with open(os.path.join(args.out, "integrity.json"), "w") as f:
        json.dump(r, f, indent=1)
    with open(os.path.join(args.out, "integrity.md"), "w") as f:
        f.write(render(r))
    with open(os.path.join(args.out, "refetch_urls.txt"), "w") as f:
        f.writelines(f"{u}\t{why}\n" for u, why in r["refetch"].items())
    log(f"wrote {args.out}/integrity.{{json,md}} and refetch_urls.txt ({len(refetch)} URLs)")
    conn.close()
    if args.requeue:
        log(f"requeued {requeue(args.db, list(refetch))} frontier rows")


if __name__ == "__main__":
    main()
