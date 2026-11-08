#!/usr/bin/env python3
"""Hidden boards: what lies behind "30 boards" on the statistics page when
the public index shows 22?

    .venv/bin/python analysis/hidden_boards.py [--out analysis/out/hidden_boards] [--seed 30]

Steps (all numbers script-derived):
  1. Totals: forum_totals vs the sum of the 22 public boards' listing counts;
     categories on the archived index vs total_categories.
  2. Live probes (analysis/live_probes.py, ≤ 2 req/s, logged out): every board
     id 1..60 that is not public, plus controls; a seeded sample of topic ids
     missing from the census and the most-referenced out-of-census topics;
     a few other guest surfaces (search form, who's online, recent posts, RSS).
  3. The archive itself: forum-internal links in post bodies (board=N, topic=T,
     including the old www.blockland.us/smf address), their anchor texts and
     context; quote links to posts outside the archive (core.db quote_edges);
     topic-id gaps dated by their census neighbours.
forum.db and core.db are opened read-only.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import html as html_mod
import os
import random
import re
import sys
import time
from collections import Counter

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from lxml import html as lxml_html  # noqa: E402
from scipy.stats import beta as beta_dist  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_probes as lp  # noqa: E402
from decline import md_table  # noqa: E402
from scrape import config, crawl, parse  # noqa: E402

PURPOSE = "hidden_boards"
DPI = 150
BOARD_PROBE_MAX = 60
CONTROL_BOARDS = [99, 999, 9999]       # ids that cannot plausibly exist (board=0 is the index)
N_GAP_TOPICS = 200
N_REF_TOPICS = 100
INTERNAL = re.compile(
    r'<a\s[^>]*?href="(https?://(?:forum\.blockland\.us|(?:www\.)?blockland\.us/smf)/(?:index\.php)?\?([^"]*))"'
    r'[^>]*>(.*?)</a>', re.S | re.I)
GUEST_SURFACES = {
    "search form": f"{config.BASE}?action=search",
    "who's online": f"{config.BASE}?action=who",
    "recent posts": f"{config.BASE}?action=recent",
    "RSS feed": f"{config.BASE}?action=.xml;type=rss",
}
OFF_LIMITS = "appears to be either missing or off limits to you"


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def cp_ci(k, n, alpha=0.05):
    """Clopper–Pearson exact binomial interval."""
    lo = 0.0 if k == 0 else beta_dist.ppf(alpha / 2, k, n - k + 1)
    hi = 1.0 if k == n else beta_dist.ppf(1 - alpha / 2, k + 1, n - k)
    return lo, hi


def strip_tags(s):
    return re.sub(r"\s+", " ", html_mod.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def content_text(page):
    """Visible text of the page's content section (scripts dropped)."""
    if not page:
        return ""
    tree = lxml_html.fromstring(page)
    for s in tree.xpath("//script|//style"):
        s.drop_tree()
    c = tree.xpath("//div[@id='content_section']")
    return re.sub(r"\s+", " ", (c[0] if c else tree).text_content()).strip()


def classify(page, status):
    """Classify a board/topic probe response for a guest."""
    if status != 200:
        return f"HTTP {status}"
    if OFF_LIMITS in page:
        return "missing or off limits"
    if "post_wrapper" in page:
        return "topic page (public)"
    if parse.parse_board_page(page)["topics"]:
        return "board listing (public)"
    return "other"


# --------------------------------------------------------------------------- #
# 1. Totals and categories
# --------------------------------------------------------------------------- #
def totals(forum):
    ft = dict(forum.execute("SELECT key, value FROM forum_totals"))
    b = forum.execute("SELECT COUNT(*), SUM(topics), SUM(posts) FROM boards").fetchone()
    census = forum.execute("SELECT COUNT(*), MAX(id) FROM topics").fetchone()
    with gzip.open(os.path.join(lp.ROOT, "data", "raw", "misc", "home.html.gz"), "rt",
                   encoding="utf-8", errors="replace") as f:
        home = f.read()
    cats = []
    for cid, block in re.findall(r'<tbody class="header" id="category_(\w+)">(.*?)</tbody>', home, re.S):
        cats.append((cid, strip_tags(block)))
    boards = pd.read_sql("SELECT id, name, category, topics, posts FROM boards ORDER BY id", forum)
    return {
        "total_boards": int(ft["total_boards"]), "total_topics": int(ft["total_topics"]),
        "total_posts": int(ft["total_posts"]), "total_categories": int(ft["total_categories"]),
        "public_boards": b[0], "public_topics": b[1], "public_posts": b[2],
        "census_topics": census[0], "max_topic_id": census[1],
        "categories": cats, "boards": boards,
    }


def stats_page_boards():
    with gzip.open(os.path.join(lp.ROOT, "data", "raw", "misc", "stats.html.gz"), "rt",
                   encoding="utf-8", errors="replace") as f:
        page = f.read()
    ids = [int(x) for x in re.findall(r"board=(\d+)\.0", page)]
    return Counter(ids), ("Total Boards" in page), ("Total Categories" in page)


# --------------------------------------------------------------------------- #
# 2. Live probes
# --------------------------------------------------------------------------- #
def probe(url):
    row, page = lp.get(url, PURPOSE)
    norm = re.sub(r"[0-9a-f]{32,}|PHPSESSID=\w+|sesc=\w+|\b\d{1,2}:\d{2}:\d{2}\b", "", content_text(page))
    return {"url": url, "request_id": row["id"], "http_status": row["http_status"],
            "class": classify(page, row["http_status"]), "message": content_text(page)[:160],
            "content_sha1": hashlib.sha1(norm.encode()).hexdigest()[:12]}, page


def probe_boards(public_ids):
    rows = []
    for bid in [b for b in range(1, BOARD_PROBE_MAX + 1) if b not in public_ids] + CONTROL_BOARDS:
        r, _ = probe(crawl.url_board(bid))
        r["board_id"] = bid
        r["role"] = "control (implausible id)" if bid in CONTROL_BOARDS else "non-public id"
        rows.append(r)
    pub = min(public_ids)
    r, _ = probe(crawl.url_board(pub))
    r["board_id"], r["role"] = pub, "control (public board)"
    rows.append(r)
    return pd.DataFrame(rows)


def probe_surfaces(public_ids):
    rows = []
    for name, url in GUEST_SURFACES.items():
        r, page = probe(url)
        ids = sorted({int(x) for x in re.findall(r"board=(\d+)", page)} |
                     {int(x) for x in re.findall(r'name="brd\[(\d+)\]"', page)})
        r["surface"] = name
        r["board_ids_seen"] = " ".join(map(str, ids))
        r["non_public_ids_seen"] = " ".join(str(i) for i in ids if i not in public_ids)
        rows.append(r)
    return pd.DataFrame(rows)


# --------------------------------------------------------------------------- #
# 3. Archive mining
# --------------------------------------------------------------------------- #
def mine_links(forum, census):
    """One pass over every real post whose HTML mentions board= or topic=."""
    boards, topics = [], []
    cur = forum.execute(
        "SELECT id, topic_id, board_id, posted_at, body_html FROM posts WHERE is_ad=0 AND "
        "(instr(body_html, 'board=') > 0 OR instr(body_html, 'topic=') > 0)")
    n = 0
    for pid, tid, bid, at, h in cur:
        n += 1
        if n % 500_000 == 0:
            log(f"  scanned {n:,} posts")
        if "blockland.us" not in h:
            continue
        for m in INTERNAL.finditer(h):
            url, query, anchor = m.group(1), m.group(2), strip_tags(m.group(3))
            bm = re.search(r"(?:^|[;&?])board=(\d+)", html_mod.unescape(query))
            tm = re.search(r"(?:^|[;&?])topic=(\d+)(?:\.msg(\d+))?", html_mod.unescape(query))
            ctx = strip_tags(h[max(0, m.start() - 400):m.start()])[-140:]
            old = "/smf/" in url
            if bm and not tm:
                boards.append((pid, tid, bid, at, int(bm.group(1)), anchor[:120], ctx, old))
            elif tm:
                t = int(tm.group(1))
                if t not in census:
                    is_quote = anchor.startswith("Quote from:")
                    topics.append((pid, tid, bid, at, t, int(tm.group(2)) if tm.group(2) else None,
                                   is_quote, anchor[:120], ctx, old))
    B = pd.DataFrame(boards, columns=["post_id", "src_topic", "src_board", "posted_at", "board_id",
                                      "anchor", "context", "old_smf_url"])
    T = pd.DataFrame(topics, columns=["post_id", "src_topic", "src_board", "posted_at", "topic_id", "msg_id",
                                      "is_quote", "anchor", "context", "old_smf_url"])
    return B, T, n


def board_link_summary(B, public_ids):
    rows = []
    for bid, g in B[~B["board_id"].isin(public_ids)].groupby("board_id"):
        named = [a for a in g["anchor"] if a and not a.lower().startswith("http")]
        top = Counter(a.strip(" .:!") for a in named).most_common(3)
        rows.append({"board_id": bid, "plausible_id": 1 <= bid <= BOARD_PROBE_MAX,
                     "links": len(g), "posts": g["post_id"].nunique(),
                     "moved_notices": int(g["context"].str.contains("has been moved to").sum()),
                     "first": g["posted_at"].min()[:10], "last": g["posted_at"].max()[:10],
                     "old_smf_urls": int(g["old_smf_url"].sum()),
                     "anchor_texts": "; ".join(f"{a} ({c})" for a, c in top) or "(bare URL)",
                     "example_context": g.sort_values("posted_at")["context"].iloc[-1][-110:]})
    return pd.DataFrame(rows).sort_values(["plausible_id", "links"], ascending=False)


def board_name_candidates(bs, public_names):
    """Anchor texts that read like board names: 1–4 capitalised words."""
    out = []
    for a in bs.loc[bs["plausible_id"], "anchor_texts"]:
        for part in a.split("; "):
            nm = re.sub(r"\s*\(\d+\)$", "", part).strip()
            words = nm.split()
            if (1 <= len(words) <= 4 and len(nm) >= 6 and re.fullmatch(r"[A-Z][A-Za-z&' -]+", nm)
                    and all(w[0].isupper() for w in words)
                    and nm.lower() not in public_names and nm.lower() not in {x.lower() for x in out}):
                out.append(nm)
    return out


def name_mentions(forum, names):
    """Posts per year whose text mentions each candidate hidden-board name."""
    if not names:
        return pd.DataFrame()
    cols = ", ".join(f"SUM(instr(lower(body_text), ?) > 0) AS \"{n}\"" for n in names)
    df = pd.read_sql(f"SELECT substr(posted_at, 1, 4) AS year, {cols} FROM posts "
                     f"WHERE is_ad=0 AND posted_at >= '2005-10-01' GROUP BY year ORDER BY year",
                     forum, params=[n.lower() for n in names])
    return df


def quote_outside(core, T):
    """Out-of-archive quote targets: deleted posts in public topics vs posts in
    topics missing from the census."""
    qe = pd.read_sql("SELECT src_post, dst_post, src_at FROM quote_edges "
                     "WHERE dst_post NOT IN (SELECT id FROM posts)", core)
    q = T[T["is_quote"] & T["msg_id"].isin(set(qe["dst_post"]))][["post_id", "topic_id", "msg_id", "anchor"]]
    q = q.drop_duplicates(["post_id", "msg_id"])
    return qe, q


def gap_years(forum, census_ids, max_id):
    """Date each missing topic id by the start date of the preceding census
    topic; ids below the first archived topic form their own row."""
    t = pd.read_sql("SELECT id, start_at FROM topics WHERE start_at IS NOT NULL ORDER BY id", forum)
    ids = t["id"].to_numpy()
    yrs = t["start_at"].str[:4].to_numpy()
    missing = np.setdiff1d(np.arange(1, max_id + 1), np.fromiter(census_ids, int))
    pos = np.searchsorted(ids, missing)
    year = np.where(pos == 0, "pre-archive", yrs[np.clip(pos - 1, 0, len(ids) - 1)])
    m = pd.Series(year).value_counts()
    c = pd.Series(yrs).value_counts()
    df = pd.DataFrame({"census_topics": c, "missing_ids": m}).fillna(0).astype(int)
    df["ids_issued"] = df["census_topics"] + df["missing_ids"]
    df["missing_share"] = df["missing_ids"] / df["ids_issued"]
    df = df.rename_axis("year").reset_index()
    df["_k"] = df["year"].map(lambda y: "0000" if y == "pre-archive" else y)
    return df.sort_values("_k").drop(columns="_k").reset_index(drop=True), missing


def plot(gaps, qyears, out):
    fig, ax = plt.subplots(1, 2, figsize=(13, 4.4))
    a = ax[0]
    g = gaps[gaps["year"] != "pre-archive"]
    a.bar(g["year"].astype(int), g["missing_ids"], color="#c0392b", label="topic ids missing from census")
    a2 = a.twinx()
    a2.plot(g["year"].astype(int), 100 * g["missing_share"], "k.-", label="share of ids issued")
    a.set_ylabel("missing topic ids")
    a2.set_ylabel("% of ids issued that year")
    a.set_title("Topic-id gaps (deleted or hidden topics) by year")
    a = ax[1]
    a.bar(qyears.index.astype(int), qyears.values, color="#2c3e50")
    a.set_title("Quotes of posts in out-of-census topics, by year quoted")
    a.set_ylabel("quote links")
    fig.tight_layout()
    fig.savefig(os.path.join(out, "topic_id_gaps.png"), dpi=DPI)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forum", default=lp.FORUM_DB)
    ap.add_argument("--core", default=lp.CORE_DB)
    ap.add_argument("--out", default=os.path.join(lp.ROOT, "analysis", "out", "hidden_boards"))
    ap.add_argument("--seed", type=int, default=30)
    args = ap.parse_args()
    t0 = time.time()
    os.makedirs(args.out, exist_ok=True)
    forum, core = lp.ro(args.forum), lp.ro(args.core)

    tot = totals(forum)
    public_ids = set(tot["boards"]["id"])
    census = {r[0] for r in forum.execute("SELECT id FROM topics")}
    stats_boards, has_tb, has_tc = stats_page_boards()

    log("probing boards and guest surfaces")
    bp = probe_boards(public_ids)
    bp.to_csv(os.path.join(args.out, "board_probes.csv"), index=False)
    gs = probe_surfaces(public_ids)
    gs.to_csv(os.path.join(args.out, "guest_surfaces.csv"), index=False)

    log("mining internal links")
    B, T, scanned = mine_links(forum, census)
    T = T[T["topic_id"] > 0]  # "topic=0" links are typos/jokes (topic=0 shows the index)
    B.to_csv(os.path.join(args.out, "internal_board_links.csv"), index=False)
    T.to_csv(os.path.join(args.out, "links_to_out_of_census_topics.csv"), index=False)
    bs = board_link_summary(B, public_ids)
    bs.to_csv(os.path.join(args.out, "non_public_board_links_summary.csv"), index=False)

    qe, q = quote_outside(core, T)
    q_out_topics = q["topic_id"].nunique()

    log("topic-id gaps")
    gaps, missing = gap_years(forum, census, tot["max_topic_id"])
    gaps.to_csv(os.path.join(args.out, "topic_id_gaps_by_year.csv"), index=False)

    # Topic probes: seeded random gap ids + the most-referenced out-of-census topics.
    rng = random.Random(args.seed)
    gap_sample = sorted(rng.sample(list(map(int, missing)), N_GAP_TOPICS))
    refs = (T.groupby("topic_id").agg(links=("post_id", "nunique"), quotes=("is_quote", "sum"),
                                      first=("posted_at", "min"), last=("posted_at", "max"))
            .reset_index().sort_values(["links", "topic_id"], ascending=[False, True]))
    named = (T[~T["is_quote"] & ~T["anchor"].str.lower().str.startswith("http")]
             .groupby("topic_id")["anchor"].agg(lambda s: Counter(s).most_common(1)[0][0]))
    refs["anchor_text"] = refs["topic_id"].map(named)
    refs.to_csv(os.path.join(args.out, "out_of_census_topics_referenced.csv"), index=False)
    ref_sample = [int(x) for x in refs["topic_id"].head(N_REF_TOPICS) if int(x) not in set(gap_sample)]
    log(f"probing {len(gap_sample)} gap topics + {len(ref_sample)} referenced topics")
    tp = []
    for kind, ids in (("random gap id", gap_sample), ("referenced out-of-census", ref_sample)):
        for tid in ids:
            r, page = probe(crawl.url_topic(tid))
            r["topic_id"], r["sample"] = tid, kind
            if r["class"] == "topic page (public)":
                pt = parse.parse_topic_page(page, tid)
                r["live_board_id"], r["live_title"] = pt["board_id"], pt["title"]
            tp.append(r)
    tp = pd.DataFrame(tp)
    tp.to_csv(os.path.join(args.out, "topic_probes.csv"), index=False)

    # Candidate hidden-board names from anchor texts of links to non-public board ids.
    cand = board_name_candidates(bs, {n.lower() for n in tot["boards"]["name"]})
    log(f"counting mentions of {cand}")
    mentions = name_mentions(forum, cand)
    mentions.to_csv(os.path.join(args.out, "candidate_name_mentions_by_year.csv"), index=False)

    qyears = T[T["is_quote"]]["posted_at"].str[:4].value_counts().sort_index()
    plot(gaps, qyears, args.out)

    write_report(args, t0, tot, stats_boards, has_tb, has_tc, bp, gs, B, T, bs, qe, q, q_out_topics,
                 gaps, missing, tp, refs, cand, mentions, scanned)


def write_report(args, t0, tot, stats_boards, has_tb, has_tc, bp, gs, B, T, bs, qe, q, q_out_topics,
                 gaps, missing, tp, refs, cand, mentions, scanned):
    hid_b = tot["total_boards"] - tot["public_boards"]
    hid_t = tot["total_topics"] - tot["public_topics"]
    hid_p = tot["total_posts"] - tot["public_posts"]
    vis_cats = [c for c in tot["categories"] if c[0].isdigit()]
    non_pub = bp[bp["role"] == "non-public id"]
    cls = non_pub["class"].value_counts()
    ctrl = bp[bp["role"] == "control (implausible id)"]
    same_hash = non_pub["content_sha1"].isin(set(ctrl["content_sha1"])).sum()
    pub_ctrl = bp[bp["role"] == "control (public board)"].iloc[0]
    tp_cls = tp.groupby(["sample", "class"]).size().rename("probes").reset_index()
    tp_public = tp[tp["class"] == "topic page (public)"]
    n_gap_ids = len(missing)
    deleted_min = tot["max_topic_id"] - tot["total_topics"]
    q_in_census = len(qe) - len(q)
    plaus = bs[bs["plausible_id"]]
    tm = plaus.sort_values("moved_notices", ascending=False).iloc[0]
    n_named = int((~plaus["anchor_texts"].eq("(bare URL)")).sum())
    old_share = B["old_smf_url"].mean() if len(B) else np.nan
    non_quote = T[~T["is_quote"]]
    gs = gs.assign(message=gs["message"].str.replace(r"^Blockland Forums\s*", "", regex=True))
    gs_note = "; ".join(f"{s}: {m[:90]}…" for s, m in zip(gs["surface"], gs["message"]))
    rg = tp[tp["sample"] == "random gap id"]
    k_pub = int((rg["class"] == "topic page (public)").sum())
    lo_c, hi_c = cp_ci(k_pub, len(rg))
    listing_short = tot["public_topics"] - tot["census_topics"]
    yrs = gaps[gaps["year"].str.isdigit() & (gaps["year"] >= "2009")].nlargest(3, "missing_share")
    pre = gaps[gaps["year"] == "pre-archive"]
    early = gaps[gaps["year"].isin(["2006", "2007", "2008"])]

    L = []
    w = L.append
    w("# Hidden boards\n")
    w(f"Generated by `analysis/hidden_boards.py` in {time.time() - t0:.0f} s. Sources: `data/forum.db` "
      f"(forum_totals, boards, topics census, {scanned:,} post bodies containing board=/topic= links), "
      f"`data/derived/core.db` quote_edges, the archived index and statistics pages (`data/raw/misc/`), and live "
      f"guest probes.\n")
    w(lp.provenance_line([PURPOSE]) + "\n")
    w("## Key findings\n")
    w(f"1. **Size of the gap.** The statistics page counts {tot['total_boards']} boards, "
      f"{tot['total_topics']:,} topics and {tot['total_posts']:,} posts; the {tot['public_boards']} public boards' "
      f"listings sum to {tot['public_topics']:,} topics and {tot['public_posts']:,} posts. Unaccounted for: "
      f"**{hid_b} boards, {hid_t:,} topics ({hid_t / tot['total_topics']:.2%}), {hid_p:,} posts "
      f"({hid_p / tot['total_posts']:.2%})**, i.e. about {hid_p / max(hid_t, 1):.0f} posts per hidden topic. "
      f"The index shows {len(vis_cats)} categories against total_categories = {tot['total_categories']}, so "
      f"{tot['total_categories'] - len(vis_cats)} whole categories are invisible to guests.")
    w(f"2. **Guests cannot tell hidden from deleted.** All {len(non_pub)} non-public board ids 1–{BOARD_PROBE_MAX} "
      f"return {', '.join(f'{k} ({v})' for k, v in cls.items())}; {same_hash} of them return content identical "
      f"(normalised hash) to implausible control ids {', '.join(map(str, CONTROL_BOARDS))}. Topic probes: "
      + "; ".join(f"{r['sample']}: {r['class']} {r['probes']}" for _, r in tp_cls.iterrows()) +
      f". Other guest surfaces reveal nothing ({gs_note}).")
    w(f"3. **Names from the archive.** Post bodies link to {B['board_id'].nunique()} distinct board ids on the "
      f"forum's own address ({old_share:.0%} via the pre-2008 `www.blockland.us/smf` address); "
      f"{len(plaus)} plausible ids (1–{BOARD_PROBE_MAX}) are not public today, {n_named} of them with "
      f"human-readable anchor text. Most-linked: "
      + "; ".join(f"board {r.board_id}: {r.anchor_texts} ({r.links} links, {r.moved_notices} after "
                  f"\"This topic has been moved to\", {r.first}…{r.last})" for r in plaus.head(5).itertuples())
      + f". Board {tm.board_id} received {tm.moved_notices} of the {int(plaus['moved_notices'].sum())} moved-topic "
      f"notices pointing to non-public ids (last {tm.last}): moderators moved topics there and they vanished from "
      f"guest view, which makes it the clearest candidate for one of today's hidden boards (inference). Which of "
      f"these ids still exist cannot be checked as a guest; candidate-name mentions by year are in §3.")
    w(f"4. **Topic-id gaps.** Topic ids run 1…{tot['max_topic_id']:,}; the census holds {tot['census_topics']:,}, "
      f"so {n_gap_ids:,} ids are absent ({int(pre['missing_ids'].sum()):,} below the first archived topic). The "
      f"forum's own total ({tot['total_topics']:,}) implies at least {deleted_min:,} ids belong to deleted (or "
      f"merged) topics and at most {hid_t:,} ({hid_t / n_gap_ids:.1%} of the gaps) to hidden boards. Gaps were "
      f"heaviest early ({', '.join(f'{r.year}: {r.missing_share:.0%}' for r in early.itertuples())} of ids issued); "
      f"since 2009 the highest shares are {', '.join(f'{r.year} ({r.missing_share:.1%})' for r in yrs.itertuples())}.")
    w(f"5. **Quotes reaching outside the archive.** Of {len(qe):,} quote links whose target post is not "
      f"archived, {len(q):,} name a topic missing from the census ({q_out_topics:,} distinct topics) and "
      f"{q_in_census:,} point into public topics (deleted posts). Forum-internal non-quote links reach "
      f"{non_quote['topic_id'].nunique():,} out-of-census topics. Hidden or deleted, these topics were part of "
      f"public conversation; of the {int((tp['sample'] == 'referenced out-of-census').sum())} most-referenced that "
      f"were probed, {int(((tp['sample'] == 'referenced out-of-census') & (tp['class'] == 'missing or off limits')).sum())} "
      f"are closed to guests.")
    w(f"6. **Census misses.** {k_pub} of {len(rg)} random gap ids are ordinary public topics "
      f"({', '.join(f'{int(r.topic_id)} on board {int(r.live_board_id)}' for r in tp_public[tp_public['sample'] == 'random gap id'].itertuples())}), "
      f"so ≈ {k_pub / len(rg) * n_gap_ids:,.0f} (95% CI {lo_c * n_gap_ids:,.0f}–{hi_c * n_gap_ids:,.0f}) public "
      f"topics are missing from the census — the same order as the {listing_short:,} topics by which the board "
      f"listings' own counts exceed the census (listing pages that repeated rows; see integrity.md). They are not "
      f"hidden-board topics.")
    w("")
    w("## What can and cannot be established as a guest\n")
    w("- **Can:** the size of the hidden part (finding 1, from the forum's own counters), the number of hidden "
      "categories, the board ids that once existed and what members called them (links and anchor text), "
      "and when out-of-census topics were discussed (quote dates).")
    w("- **Cannot:** which ids are hidden today rather than deleted. SMF answers a guest with the same "
      "\"missing or off limits\" warning for both, and no guest page enumerates hidden boards. The hidden "
      "boards' current names, sizes per board and contents need a logged-in account with access, which this "
      "project does not use.")
    w("- Board ids named in posts may have been deleted, merged or renamed later; a link proves the id existed "
      "and was visible to the linking member at that date, nothing more.")
    w("- The stats page lists per-board figures only for its top-10 boards "
      f"(ids {', '.join(map(str, sorted(stats_boards)))}, all public); 'Total Boards' present: {has_tb}; "
      f"'Total Categories' present: {has_tc}.\n")

    w("## 1. Totals\n")
    w(md_table(pd.DataFrame([
        ("boards", tot["total_boards"], tot["public_boards"], hid_b),
        ("topics", tot["total_topics"], tot["public_topics"], hid_t),
        ("posts", tot["total_posts"], tot["public_posts"], hid_p),
        ("categories", tot["total_categories"], len(vis_cats), tot["total_categories"] - len(vis_cats)),
    ], columns=["", "statistics page", "public index", "unaccounted"])))
    w(f"\nArchive census: {tot['census_topics']:,} topics (listing rows); max topic id {tot['max_topic_id']:,}.\n")
    w("Categories on the archived index (`data/raw/misc/home.html.gz`):\n")
    cats = pd.DataFrame(tot["categories"], columns=["category_id", "title"])
    w(md_table(cats))
    w("\nPublic boards by category:\n")
    w(md_table(tot["boards"].groupby("category").agg(boards=("id", "size"),
                                                     ids=("id", lambda s: " ".join(map(str, s)))).reset_index()))
    w("")
    w("## 2. Live probes\n")
    w("Tables: `board_probes.csv`, `topic_probes.csv`, `guest_surfaces.csv` (request ids refer to "
      "`data/probes.db` requests; bodies under `data/raw_probes/hidden_boards/`).\n")
    w(f"Public-board control: board {pub_ctrl['board_id']} → {pub_ctrl['class']}.\n")
    v = bp.groupby(["role", "class", "content_sha1"]).agg(
        ids=("board_id", lambda s: " ".join(map(str, s))), message=("message", "first")).reset_index()
    w(md_table(v))
    w("\nTopic probes:\n")
    w(md_table(tp_cls))
    if len(tp_public):
        w("\nPublicly readable topic ids that are not in the census:\n")
        w(md_table(tp_public[["topic_id", "sample", "live_board_id", "live_title"]]))
    w("\nOther guest surfaces:\n")
    g = gs.assign(message=gs["message"].str[:110])
    w(md_table(g[["surface", "http_status", "class", "non_public_ids_seen", "message"]]))
    rss = gs[gs["surface"] == "RSS feed"].iloc[0]
    if "Announcements" in rss["message"] and not rss["non_public_ids_seen"]:
        w("\n(The RSS URL returns the board index — feeds are off for guests — so its board ids are the public ones.)")
    w("")
    w("## 3. Board ids and names in post bodies\n")
    w("Tables: `internal_board_links.csv` (every forum-internal board link), "
      "`non_public_board_links_summary.csv`, `candidate_name_mentions_by_year.csv`.\n")
    w(md_table(bs.drop(columns=["example_context"])))
    w("\nLatest context before each link (text preceding the anchor):\n")
    for r in bs.itertuples():
        w(f"- board {r.board_id}: “…{r.example_context}”")
    if len(mentions):
        w("\nPosts mentioning each candidate name, by year (case-insensitive substring of body text):\n")
        w(md_table(mentions))
    w("")
    w("## 4. Topic-id gaps and out-of-census topics\n")
    w("Figure: `topic_id_gaps.png`. Tables: `topic_id_gaps_by_year.csv`, "
      "`links_to_out_of_census_topics.csv`, `out_of_census_topics_referenced.csv`.\n")
    w("Missing ids are dated by the start date of the preceding census topic.\n")
    w(md_table(gaps, {"missing_share": lambda v: f"{v:.1%}"}))
    w("\nOut-of-census topics most referenced from the archive (anchor text = link text of non-quote links, "
      "often the topic title):\n")
    w(md_table(refs.head(20)))
    w("")
    w("## Method notes\n")
    w("- Forum-internal links = anchors to forum.blockland.us/index.php? or www.blockland.us/smf/index.php? "
      "(the forum's address before 2008); board links without topic=. Quote links are anchors whose text "
      "starts with \"Quote from:\".")
    w(f"- Topic probes: {N_GAP_TOPICS} ids drawn uniformly (seed {args.seed}) from all {n_gap_ids:,} missing ids, "
      f"plus the {N_REF_TOPICS} out-of-census topics with the most linking posts.")
    w("- Response classes: 'missing or off limits' = SMF's guest warning; content hashes drop session tokens "
      "and clock times before hashing.")
    with open(os.path.join(args.out, "report.md"), "w") as f:
        f.write("\n".join(L) + "\n")
    log(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
