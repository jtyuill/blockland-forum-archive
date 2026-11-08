#!/usr/bin/env python3
"""Compare 20 random archived topics against the live site.

    .venv/bin/python analysis/live_check.py [--out analysis/out/live_check] [--seed 20]

Draws a seeded, era-stratified sample of 20 topics from the census (5 per era,
distinct boards where possible, at least one multi-page topic per era, at
most ~150 pages in total), refetches every page live through
analysis/live_probes.py (≤ 2 req/s, logged out, raw pages kept), parses them
with scrape/parse.py parse_topic_page and compares post by post with
data/forum.db (read-only): post ids, authors, timestamps, normalised body
text, edit markers, topic title, page count and ad rows.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import random
import re
import sys
import time

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_probes as lp  # noqa: E402
from decline import md_table  # noqa: E402
from scrape import config, crawl, parse  # noqa: E402

PURPOSE = "live_check"
ERAS = [("2005–2009", "2005-10-01", "2010-01-01"), ("2010–2012", "2010-01-01", "2013-01-01"),
        ("2013–2019", "2013-01-01", "2020-01-01"), ("2020–2026", "2020-01-01", "2027-01-01")]
PER_ERA = 5
MULTI_MIN_PAGES = 5      # one guaranteed multi-page topic per era ...
MULTI_MAX_PAGES = 25
OTHER_MAX_PAGES = 3      # keeps the total ≤ 4 × (25 + 4 × 3) = 148 pages


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def s(x):
    """None/NaN-safe string for comparisons."""
    return "" if x is None or (isinstance(x, float) and np.isnan(x)) else str(x)


def norm_hash(text):
    return hashlib.sha1(re.sub(r"\s+", " ", text or "").strip().encode()).hexdigest()[:12]


def choose(forum, seed):
    t = pd.read_sql("SELECT t.id, t.board_id, b.name AS board, t.title, t.pages, t.start_at "
                    "FROM topics t JOIN boards b ON b.id=t.board_id "
                    "WHERE t.content_status=2 AND t.start_at IS NOT NULL ORDER BY t.id", forum)
    rng = random.Random(seed)
    picked = []
    for era, a, b in ERAS:
        c = t[(t["start_at"] >= a) & (t["start_at"] < b)].to_dict("records")
        rng.shuffle(c)
        chosen, boards = [], set()
        multi = next(r for r in c if MULTI_MIN_PAGES <= (r["pages"] or 1) <= MULTI_MAX_PAGES)
        chosen.append(multi)
        boards.add(multi["board_id"])
        for r in c:
            if len(chosen) == PER_ERA:
                break
            if r["id"] == multi["id"] or (r["pages"] or 1) > OTHER_MAX_PAGES or r["board_id"] in boards:
                continue
            chosen.append(r)
            boards.add(r["board_id"])
        for r in c:  # fewer distinct boards than PER_ERA in this era
            if len(chosen) == PER_ERA:
                break
            if r not in chosen and (r["pages"] or 1) <= OTHER_MAX_PAGES:
                chosen.append(r)
        for r in chosen:
            r["era"] = era
        picked += chosen
    return pd.DataFrame(picked)


def fetch_topic(tid):
    """Fetch page 0, then every further page the live page count reports."""
    row, page = lp.get(crawl.url_topic(tid, 0), PURPOSE)
    first = parse.parse_topic_page(page, tid)
    pages = [(row, first)]
    for p in range(1, first["pages"]):
        r, pg = lp.get(crawl.url_topic(tid, p * config.POSTS_PER_PAGE), PURPOSE)
        pages.append((r, parse.parse_topic_page(pg, tid)))
    return pages


def compare(forum, topic, pages):
    tid = topic["id"]
    arch = pd.read_sql("SELECT id, author_id, author_name, posted_at, body_text, modified, is_ad, fetched_at "
                       "FROM posts WHERE topic_id=? ORDER BY id", forum, params=(tid,))
    a_real = arch[arch["is_ad"] == 0].set_index("id")
    live = []
    for row, pt in pages:
        for p in pt["posts"]:
            live.append({"id": p["id"], "author_id": p["author_id"], "author_name": p["author_name"],
                         "posted_at": p["posted_at"], "body_text": p["body_text"], "modified": p["modified"],
                         "is_ad": p["is_ad"], "live_fetched_at": row["fetched_at"]})
    live = pd.DataFrame(live)
    l_real = live[~live["is_ad"]].set_index("id")
    common = a_real.index.intersection(l_real.index)
    only_a = a_real.index.difference(l_real.index)
    only_l = l_real.index.difference(a_real.index)
    crawl_at = arch["fetched_at"].max()[:19].replace("T", " ")
    diffs = []
    for pid in common:
        a, b = a_real.loc[pid], l_real.loc[pid]
        kinds = []
        if a["author_id"] != b["author_id"] and not (pd.isna(a["author_id"]) and pd.isna(b["author_id"])):
            kinds.append("author_id")
        elif s(a["author_name"]) != s(b["author_name"]):
            kinds.append("author_name")
        if a["posted_at"] != b["posted_at"]:
            kinds.append("posted_at")
        if norm_hash(a["body_text"]) != norm_hash(b["body_text"]):
            kinds.append("body_text")
        if s(a["modified"]) != s(b["modified"]):
            kinds.append("edit_marker")
        if kinds:
            diffs.append({"topic_id": tid, "post_id": int(pid), "differs_in": "+".join(kinds),
                          "archive_posted_at": a["posted_at"], "live_posted_at": b["posted_at"],
                          "archive_modified": a["modified"], "live_modified": b["modified"],
                          "archive_author": a["author_name"], "live_author": b["author_name"]})
    added = l_real.loc[only_l]
    new_after = int((added["posted_at"] > crawl_at).sum()) if len(added) else 0
    title_live = pages[0][1]["title"]
    summary = {
        "topic_id": tid, "era": topic["era"], "board_id": topic["board_id"], "board": topic["board"],
        "title": topic["title"][:60],
        "archive_pages": int(topic["pages"]), "live_pages": len(pages),
        "archive_posts": len(a_real), "live_posts": len(l_real), "matched": len(common),
        "identical": len(common) - len(diffs), "differing": len(diffs),
        "only_archive": len(only_a), "only_live": len(only_l), "only_live_after_crawl": new_after,
        "archive_ads": int((arch["is_ad"] == 1).sum()), "live_ads": int(live["is_ad"].sum()),
        "title_same": title_live == topic["title"], "live_title": title_live[:60],
        "live_board_id": pages[0][1]["board_id"], "archive_fetched": arch["fetched_at"].max()[:10],
    }
    extra = [{"topic_id": tid, "post_id": int(p), "side": "archive only", "posted_at": a_real.loc[p, "posted_at"],
              "author": a_real.loc[p, "author_name"]} for p in only_a]
    extra += [{"topic_id": tid, "post_id": int(p), "side": "live only", "posted_at": l_real.loc[p, "posted_at"],
               "author": l_real.loc[p, "author_name"]} for p in only_l]
    return summary, diffs, extra


def wilson(k, n, z=1.96):
    if n == 0:
        return (np.nan, np.nan)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * np.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forum", default=lp.FORUM_DB)
    ap.add_argument("--out", default=os.path.join(lp.ROOT, "analysis", "out", "live_check"))
    ap.add_argument("--seed", type=int, default=20)
    args = ap.parse_args()
    t0 = time.time()
    os.makedirs(args.out, exist_ok=True)
    forum = lp.ro(args.forum)
    sample = choose(forum, args.seed)
    log(f"{len(sample)} topics, {int(sample['pages'].sum())} archived pages")
    S, D, E = [], [], []
    for topic in sample.to_dict("records"):
        pages = fetch_topic(topic["id"])
        s, d, e = compare(forum, topic, pages)
        S.append(s)
        D += d
        E += e
    S = pd.DataFrame(S)
    D = pd.DataFrame(D, columns=["topic_id", "post_id", "differs_in", "archive_posted_at", "live_posted_at",
                                 "archive_modified", "live_modified", "archive_author", "live_author"])
    E = pd.DataFrame(E, columns=["topic_id", "post_id", "side", "posted_at", "author"])
    S.to_csv(os.path.join(args.out, "topics.csv"), index=False)
    D.to_csv(os.path.join(args.out, "post_differences.csv"), index=False)
    E.to_csv(os.path.join(args.out, "unmatched_posts.csv"), index=False)
    write_report(args, t0, S, D, E)


def write_report(args, t0, S, D, E):
    n_a, n_m, n_id = S["archive_posts"].sum(), S["matched"].sum(), S["identical"].sum()
    lo, hi = wilson(n_id, n_a)
    t_exact = int(((S["differing"] == 0) & (S["only_archive"] == 0) & (S["only_live"] == 0)
                   & S["title_same"]).sum())
    kinds = D["differs_in"].value_counts() if len(D) else pd.Series(dtype=int)
    L = []
    w = L.append
    w("# Live check: 20 random topics vs the live site\n")
    w(f"Generated by `analysis/live_check.py` in {time.time() - t0:.0f} s. Archive: `data/forum.db` "
      f"(read-only). Sample: seed {args.seed}, {PER_ERA} topics per era, distinct boards where possible.\n")
    urls = [r[0] for r in lp.probes().execute("SELECT url FROM requests WHERE purpose=?", (PURPOSE,))]
    ids = set(S["topic_id"])
    other = sum(int(re.search(r"topic=(\d+)", u).group(1)) not in ids for u in urls)
    w(lp.provenance_line([PURPOSE]) + (f" Of these, {other} were pages of an earlier draft of the sample "
                                       f"(same seed, narrower page limits); they are kept but not compared."
                                       if other else "") + "\n")
    w("## Key findings\n")
    w(f"1. **Agreement.** {n_id:,} of {n_a:,} archived real posts in the 20 topics are identical live "
      f"(author, timestamp, normalised body text, edit marker): {n_id / n_a:.2%} (95% Wilson CI "
      f"{lo:.2%}–{hi:.2%}). {t_exact} of 20 topics match completely (same post set, no differences, same title).")
    w(f"2. **Coverage.** Live pages {S['live_pages'].sum()} vs archived pages {S['archive_pages'].sum()}; live real "
      f"posts {S['live_posts'].sum():,} vs archived {n_a:,}; matched by message id {n_m:,}. Posts only in the "
      f"archive (deleted since the crawl): {S['only_archive'].sum()}; posts only live: {S['only_live'].sum()} "
      f"({S['only_live_after_crawl'].sum()} dated after the topic was crawled).")
    w(f"3. **Differences in matched posts:** {len(D)}" +
      (" — " + ", ".join(f"{k} {v}" for k, v in kinds.items()) if len(D) else " (none)") +
      f". Titles changed: {int((~S['title_same']).sum())}. Topics now on a different board: "
      f"{int((S['live_board_id'] != S['board_id']).sum())}.")
    w(f"4. **Ad rows:** archived {S['archive_ads'].sum()} vs live {S['live_ads'].sum()} over "
      f"{S['archive_pages'].sum()} archived / {S['live_pages'].sum()} live pages — the guest 'Ad Bot' row SMF "
      f"inserts into each page; excluded from every comparison above.")
    w("")
    w("## Method and caveats\n")
    w("- Sample: topics with every page archived (`content_status=2`), stratified by the era of the first post "
      f"(5 each for {', '.join(e[0] for e in ERAS)}), one topic of {MULTI_MIN_PAGES}–{MULTI_MAX_PAGES} pages "
      f"per era and the "
      f"rest ≤ {OTHER_MAX_PAGES} pages, boards distinct within an era where possible.")
    w("- Every live page is fetched (page 0 first, then all pages the live page count reports), parsed with the "
      "crawler's own parser and compared by message id. Body text is compared after whitespace normalisation "
      "(SHA-1 of the collapsed text). 'edit_marker' = SMF's \"Last Edit\" line differs.")
    w("- 20 topics is a spot check, not a survey: the CI above is for posts within these topics, which are "
      "clustered; a topic-level estimate is the 20-topic count.\n")
    w("## Per-topic results\n")
    w("Tables: `topics.csv`, `post_differences.csv`, `unmatched_posts.csv`.\n")
    cols = ["topic_id", "era", "board", "title", "archive_pages", "live_pages", "archive_posts", "live_posts",
            "identical", "differing", "only_archive", "only_live", "archive_ads", "live_ads", "title_same",
            "archive_fetched"]
    w(md_table(S[cols]))
    if len(D):
        w("\nDiffering posts:\n")
        w(md_table(D))
    if len(E):
        w("\nPosts present on one side only:\n")
        w(md_table(E))
    with open(os.path.join(args.out, "report.md"), "w") as f:
        f.write("\n".join(L) + "\n")
    log(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
