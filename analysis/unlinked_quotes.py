#!/usr/bin/env python3
"""Quote headers without a message link, matched to archived posts by author and time.

SMF 2.0 renders every [quote] as
  <div class="quoteheader"><div class="topslice_quote">HEADER</div></div><blockquote ...>
where HEADER is either a link <a href="...topic=T.msgM#msgM">Quote from: NAME on DATE</a>
(these are core.db quote_edges) or plain text without a message link:
  - "Quote from: NAME on DATE"   author + date (also: <a href=profile;u=N> header, author id known)
  - "Quote from: NAME"           author only ([quote author=NAME] / YaBB-era imports)
  - "Quote"                      anonymous

This script streams posts.body_html of every real post (is_ad = 0) that has an unlinked
header (multiprocessing over id ranges), extracts every unlinked header and matches it
to an archived post:
  - author + date: posts whose posted_at equals the header date (headers carry seconds),
    author name equal case-insensitively to the post's author name, the member's current
    name, or a name the member was quoted under in linked headers (renames); tiers
    same topic > same board > anywhere; else a unique same-topic post at that second
    whose author name differs (time_topic).
  - author only: latest earlier post by that author in the same topic (author_prev_topic).
Linked headers are used to (a) learn rename aliases and (b) validate the matcher.

Usage:
  .venv/bin/python analysis/unlinked_quotes.py [--forum data/forum.db] [--core data/derived/core.db]
      [--db data/derived/unlinked_quotes.db] [--out analysis/out/unlinked_quotes] [--workers 6]

Read-only on forum.db and core.db; writes the new SQLite file --db (table unlinked_quote_edges).
"""
from __future__ import annotations

import argparse
import bisect
import collections
import html
import json
import multiprocessing as mp
import os
import re
import sqlite3
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import sparse  # noqa: E402
from scipy.sparse import csgraph  # noqa: E402

SEED = 42
FIRST_DAY = "2005-10-01"      # earlier posted_at values are clock bugs
CHUNK = 250_000               # post-id range per worker job
ALIAS_MIN = 2                 # linked headers needed before a quoted-as name counts as a member's alias
VALIDATION_N = 50_000         # linked headers re-matched as if unlinked
DPI = 150

HEADER_RE = re.compile(r'<div class="quoteheader">\s*<div class="topslice_quote">(.*?)</div>\s*</div>', re.S)
A_RE = re.compile(r'<a\s[^>]*?href="([^"]*)"[^>]*>(.*?)</a>', re.S)
MSG_RE = re.compile(r"(?:msg=|#msg)(\d+)")          # same rule as scrape/parse.py
PROFILE_RE = re.compile(r"action=profile;u=(\d+)")
TAG_RE = re.compile(r"<[^>]+>")
BQ_OPEN_RE = re.compile(r"<blockquote\b")
BQ_CLOSE_RE = re.compile(r"</blockquote>")
DATE_PAT = r"(?:Today|Yesterday) at \d{1,2}:\d{2}(?::\d{2})? [AP]M|[A-Z][a-z]+ \d{1,2}, -?\d+, \d{1,2}:\d{2}(?::\d{2})? [AP]M"
WITH_DATE_RE = re.compile(rf"^Quote from: (.*) on ({DATE_PAT})$", re.S)
AUTHOR_RE = re.compile(r"^Quote from:\s*(.*)$", re.S)
ABS_DATE_RE = re.compile(r"^([A-Z][a-z]+) (\d{1,2}), (-?\d+), (\d{1,2}):(\d{2})(?::(\d{2}))? ([AP]M)$")
REL_DATE_RE = re.compile(r"^(Today|Yesterday) at (\d{1,2}):(\d{2})(?::(\d{2}))? ([AP]M)$")
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                       "September", "October", "November", "December"], 1)}
KIND_LABEL = {"author_date": "author + date", "profile_date": "author id + date (profile link)",
              "author_reldate": "author + relative date", "author_baddate": "author + unparseable date",
              "author_only": "author only", "anonymous": "anonymous", "other": "other text"}
TIER_ORDER = ["exact_topic", "exact_board", "exact_any", "time_topic", "reldate_topic", "author_prev_topic",
              "author_name_only", "unmatched_no_post_at_time", "unmatched_name_mismatch",
              "unmatched_author_ambiguous", "unmatched_author_unknown", "unmatched_anonymous"]
MATCHED_TIERS = TIER_ORDER[:6]   # tiers that identify a quoted post


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def norm(name: str | None) -> str:
    return " ".join((name or "").split()).lower()


def parse_header(text: str) -> tuple[str, str, str | None, str | None, str]:
    """Header text -> (kind, name, date_text, quoted_at, precision)."""
    text = " ".join(text.split())
    m = WITH_DATE_RE.match(text)
    if m:
        name, dtext = m.group(1), m.group(2)
        a = ABS_DATE_RE.match(dtext)
        if a:
            mon, day, yr, hh, mi, ss, ap = a.groups()
            yr, day, hh = int(yr), int(day), int(hh) % 12 + (12 if ap == "PM" else 0)
            if mon in MONTHS and 2000 <= yr <= 2030 and 1 <= day <= 31:
                if ss is None:
                    return "author_date", name, dtext, f"{yr:04d}-{MONTHS[mon]:02d}-{day:02d} {hh:02d}:{mi}", "minute"
                return "author_date", name, dtext, f"{yr:04d}-{MONTHS[mon]:02d}-{day:02d} {hh:02d}:{mi}:{ss}", "second"
            return "author_baddate", name, dtext, None, ""
        r = REL_DATE_RE.match(dtext)
        rel, hh, mi, ss, ap = r.groups()
        hh = int(hh) % 12 + (12 if ap == "PM" else 0)
        return "author_reldate", name, dtext, f"{hh:02d}:{mi}" + (f":{ss}" if ss else ""), rel.lower()
    m = AUTHOR_RE.match(text)
    if m:
        return ("author_only", m.group(1), None, None, "") if m.group(1).strip() else ("anonymous", "", None, None, "")
    if text == "Quote":
        return "anonymous", "", None, None, ""
    return "other", text, None, None, ""


SCAN_SQL = """
SELECT id, topic_id, board_id, author_id, posted_at, quotes, quote_msg_ids,
       CASE WHEN instr(body_html, 'topslice_quote">Quote') > 0
              OR json_array_length(quotes) <> json_array_length(quote_msg_ids) THEN body_html END
FROM posts
WHERE id BETWEEN ? AND ? AND is_ad = 0 AND quotes IS NOT NULL AND quotes <> '[]'
"""


def scan_job(args):
    """One id range: unlinked headers (parsed from body_html) and linked (name, date, dst) triples."""
    db, lo, hi = args
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    unlinked, linked = [], []
    st = collections.Counter()
    for pid, tid, bid, aid, at, quotes, qids, body in con.execute(SCAN_SQL, (lo, hi)):
        st["posts_with_header"] += 1
        if body is None:
            # every header carries a message link: quotes[i] belongs to quote_msg_ids[i]
            hs, ds = json.loads(quotes), json.loads(qids)
            st["headers"] += len(hs)
            for h, d in zip(hs, ds):
                kind, name, _, qat, prec = parse_header(h)
                linked.append((norm(name), qat if kind == "author_date" and prec == "second" else None, int(d)))
            continue
        st["posts_parsed"] += 1
        opens = [m.start() for m in BQ_OPEN_RE.finditer(body)]
        closes = [m.start() for m in BQ_CLOSE_RE.finditer(body)]
        n_hdr = 0
        for idx, m in enumerate(HEADER_RE.finditer(body)):
            n_hdr += 1
            inner = m.group(1)
            a = A_RE.search(inner)
            href = html.unescape(a.group(1)) if a else None
            text = html.unescape(TAG_RE.sub("", inner))
            kind, name, dtext, qat, prec = parse_header(text)
            mm = MSG_RE.search(href) if href else None
            if mm:
                linked.append((norm(name), qat if kind == "author_date" and prec == "second" else None,
                               int(mm.group(1))))
                continue
            profile = None
            if href:
                pm = PROFILE_RE.search(href)
                if pm and kind == "author_date":
                    kind, profile = "profile_date", int(pm.group(1))
            depth = bisect.bisect_left(opens, m.start()) - bisect.bisect_left(closes, m.start())
            unlinked.append((pid, aid, tid, bid, at, idx, depth, kind, name, dtext, qat, prec, href, profile))
        st["headers"] += n_hdr
        if n_hdr != len(json.loads(quotes)):
            st["parsed_header_count_mismatch"] += 1
    con.close()
    return unlinked, linked, st


# --------------------------------------------------------------------------- #
# Network comparison helpers
# --------------------------------------------------------------------------- #
def net_stats(sa: np.ndarray, da: np.ndarray) -> dict:
    keys, w = np.unique(sa * 10_000_000 + da, return_counts=True)
    s_, d_ = keys // 10_000_000, keys % 10_000_000
    ids, iv = np.unique(np.concatenate([s_, d_]), return_inverse=True)
    n, m = len(ids), len(keys)
    A = sparse.csr_matrix((w.astype(np.float64), (iv[:m], iv[m:])), shape=(n, n))
    B = (A > 0).astype(np.float64)
    recip = B.multiply(B.T).sum() / m if m else np.nan
    _, wl = csgraph.connected_components(A, directed=True, connection="weak")
    return {"links": int(w.sum()), "members": n, "pairs": m, "mean_degree": m / n if n else np.nan,
            "reciprocity": float(recip), "giant_wcc_share": np.bincount(wl).max() / n if n else np.nan}


def md_table(df: pd.DataFrame, floatfmt: dict | None = None) -> str:
    floatfmt = floatfmt or {}
    cols = list(df.columns)
    lines = ["| " + " | ".join(str(c) for c in cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if c in floatfmt:
                cells.append(floatfmt[c].format(v) if pd.notna(v) else "")
            elif isinstance(v, (int, np.integer)):
                cells.append(f"{v:,}")
            elif isinstance(v, (float, np.floating)):
                cells.append(f"{v:,.0f}" if float(v).is_integer() else f"{v:.3f}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forum", default="data/forum.db")
    ap.add_argument("--core", default="data/derived/core.db")
    ap.add_argument("--db", default="data/derived/unlinked_quotes.db")
    ap.add_argument("--out", default="analysis/out/unlinked_quotes")
    ap.add_argument("--workers", type=int, default=6)
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    forum_path = str(Path(args.forum).resolve())
    fcon = sqlite3.connect(f"file:{forum_path}?mode=ro", uri=True)
    ccon = sqlite3.connect(f"file:{Path(args.core).resolve()}?mode=ro", uri=True)

    # ------------------------------------------------------------------ #
    # 1. Stream body_html
    # ------------------------------------------------------------------ #
    lo, hi = fcon.execute("SELECT min(id), max(id) FROM posts WHERE is_ad = 0").fetchone()
    jobs = [(forum_path, a, min(a + CHUNK - 1, hi)) for a in range(lo, hi + 1, CHUNK)]
    log(f"scanning {len(jobs)} id ranges with {args.workers} workers")
    U, LK, st = [], [], collections.Counter()
    with mp.get_context("fork").Pool(args.workers) as pool:
        for u, lk, s in pool.imap_unordered(scan_job, jobs):
            U.extend(u)
            LK.extend(lk)
            st.update(s)
    t_scan = time.time() - t0
    log(f"scan done in {t_scan:.0f}s: {len(U):,} unlinked headers, {len(LK):,} linked headers")
    hdr = pd.DataFrame(U, columns=["src_post", "src_author", "src_topic", "src_board", "src_at", "header_idx",
                                   "depth", "header_kind", "quoted_name", "quoted_at_text", "quoted_at",
                                   "precision", "link_href", "profile_id"])
    del U
    hdr = hdr.sort_values(["src_post", "header_idx"]).reset_index(drop=True)
    hdr["name_l"] = hdr.quoted_name.map(norm)
    lk = pd.DataFrame(LK, columns=["name_l", "quoted_at", "dst_post"])
    del LK

    # ------------------------------------------------------------------ #
    # 2. Names: current member name, posted-as names, quoted-as aliases
    # ------------------------------------------------------------------ #
    log("name tables")
    members = pd.read_sql("SELECT id AS author_id, name FROM members", fcon)
    members["name_l"] = members.name.map(norm)
    posted_as = pd.read_sql("SELECT DISTINCT author_id, author_name FROM posts WHERE author_id IS NOT NULL", ccon)
    posted_as["name_l"] = posted_as.author_name.map(norm)
    dst_info = pd.read_sql("SELECT id AS dst_post, author_id, author_name, posted_at FROM posts", ccon)
    lk = lk.merge(dst_info, on="dst_post", how="left")
    alias = (lk[lk.author_id.notna() & (lk.name_l != "")].groupby(["author_id", "name_l"]).size()
             .rename("n").reset_index())
    alias = alias[alias.n >= ALIAS_MIN]
    official = pd.concat([members[["author_id", "name_l"]], posted_as[["author_id", "name_l"]]]).drop_duplicates()
    official["author_id"] = official.author_id.astype(np.int64)
    alias["author_id"] = alias.author_id.astype(np.int64)
    names_of: dict[int, set[str]] = collections.defaultdict(set)
    for a_, n_ in official.itertuples(index=False):
        names_of[a_].add(n_)
    names_off = {a_: set(s) for a_, s in names_of.items()}
    new_alias = 0
    for a_, n_ in alias[["author_id", "name_l"]].itertuples(index=False):
        if n_ not in names_of[a_]:
            new_alias += 1
            names_of[a_].add(n_)
    authors_by_name: dict[str, set[int]] = collections.defaultdict(set)
    for a_, s in names_of.items():
        for n_ in s:
            authors_by_name[n_].add(a_)
    st["aliases_added"] = new_alias
    st["members_with_alias"] = int(len({a_ for a_, n_ in alias[["author_id", "name_l"]].itertuples(index=False)
                                        if n_ not in names_off.get(a_, ())}))

    # ------------------------------------------------------------------ #
    # 3. Candidate posts at each quoted timestamp (forum.db idx_posts_date)
    # ------------------------------------------------------------------ #
    def name_ok(name_l: str, cand_aid, cand_name: str, profile, names: dict) -> bool:
        if profile is not None and cand_aid == profile:
            return True
        if name_l == norm(cand_name):
            return True
        return cand_aid is not None and name_l in names.get(int(cand_aid), ())

    cand_cache: dict[str, list] = {}

    def candidates(qat: str) -> list:
        c = cand_cache.get(qat)
        if c is None:
            hi_ = qat if len(qat) == 19 else qat + ":59"
            lo_ = qat if len(qat) == 19 else qat + ":00"
            c = fcon.execute("SELECT id, topic_id, board_id, author_id, author_name, posted_at FROM posts "
                             "WHERE posted_at BETWEEN ? AND ? AND is_ad = 0", (lo_, hi_)).fetchall()
            cand_cache[qat] = c
        return c

    def match_dated(src_post, src_topic, src_board, name_l, qat, profile, names) -> tuple:
        """-> (tier, dst row or None, n_candidates in chosen tier)."""
        cs = [c for c in candidates(qat) if c[0] != src_post]
        if not cs:
            return "unmatched_no_post_at_time", None, 0
        nm = [c for c in cs if name_ok(name_l, c[3], c[4], profile, names)]
        for tier, sel in (("exact_topic", lambda c: c[1] == src_topic), ("exact_board", lambda c: c[2] == src_board),
                          ("exact_any", lambda c: True)):
            hit = [c for c in nm if sel(c)]
            if hit:
                return tier, min(hit), len(hit)
        same = [c for c in cs if c[1] == src_topic]
        if same:
            return "time_topic", min(same), len(same)
        return "unmatched_name_mismatch", None, len(cs)

    # ------------------------------------------------------------------ #
    # 4. Validation on linked headers (official names only, no aliases)
    # ------------------------------------------------------------------ #
    log("validation on linked headers")
    lkd = lk[lk.quoted_at.notna() & lk.posted_at.notna()]
    val = {"linked_headers": len(lk), "linked_dst_archived": int(lk.posted_at.notna().sum()),
           "linked_dated_archived": len(lkd),
           "date_equal": int((lkd.quoted_at == lkd.posted_at).sum())}
    lkn = lk[lk.author_id.notna() & (lk.name_l != "")]
    val["named_archived"] = len(lkn)
    val["name_official"] = int(sum(n_ in names_off.get(int(a_), ()) or n_ == norm(an)
                                   for n_, a_, an in lkn[["name_l", "author_id", "author_name"]].itertuples(index=False)))
    samp = lkd[lkd.name_l != ""].sample(min(VALIDATION_N, len(lkd)), random_state=SEED)
    dst_tb = {r[0]: r[1:] for r in ccon.execute(
        f"SELECT id, topic_id, board_id FROM posts WHERE id IN ({','.join(map(str, samp.dst_post.tolist()))})")}
    vt = collections.Counter()
    for name_l, qat, dst in samp[["name_l", "quoted_at", "dst_post"]].itertuples(index=False):
        # pretend the quoting post sits in the quoted post's topic (true for most links); src_post unknown here
        t_, b_ = dst_tb[dst]
        tier, row, n_c = match_dated(-1, t_, b_, name_l, qat, None, names_off)
        vt[(tier, row is not None and row[0] == dst, n_c > 1)] += 1
    val_df = pd.DataFrame([{"tier": k[0], "correct_post": k[1], "ambiguous": k[2], "n": v} for k, v in vt.items()])
    val_df = val_df.sort_values(["tier", "correct_post", "ambiguous"]).reset_index(drop=True)
    val_df.to_csv(out / "validation_linked.csv", index=False)
    val["sample"] = len(samp)
    val["sample_matched"] = int(val_df[val_df.tier.isin(MATCHED_TIERS)].n.sum())
    val["sample_correct"] = int(val_df[val_df.correct_post].n.sum())
    val["sample_wrong"] = int(val_df[val_df.tier.isin(MATCHED_TIERS) & ~val_df.correct_post].n.sum())
    val["sample_ambiguous"] = int(val_df[val_df.ambiguous & val_df.tier.isin(MATCHED_TIERS)].n.sum())
    del lk, lkd, lkn, samp, dst_info

    # ------------------------------------------------------------------ #
    # 5. Match unlinked headers
    # ------------------------------------------------------------------ #
    log("matching unlinked headers")
    res = []   # (tier, dst_post, n_candidates)
    topic_need = set(hdr.loc[hdr.header_kind.isin(["author_only", "author_baddate", "author_reldate", "other"]),
                             "src_topic"].tolist())
    # per topic: author id -> posts and posted-as name -> posts, each post (posted_at, id, author_id, author_name)
    by_aid: dict[int, dict] = collections.defaultdict(lambda: collections.defaultdict(list))
    by_nm: dict[int, dict] = collections.defaultdict(lambda: collections.defaultdict(list))
    tl = sorted(topic_need)
    for i in range(0, len(tl), 900):
        part = tl[i:i + 900]
        for t_, pid, aid, aname, pat in ccon.execute(
                f"SELECT topic_id, id, author_id, author_name, posted_at FROM posts "
                f"WHERE topic_id IN ({','.join('?' * len(part))})", part):
            p = (pat or "", pid, aid, aname)
            if aid is not None:
                by_aid[t_][aid].append(p)
            by_nm[t_][norm(aname)].append(p)
    for r in hdr.itertuples(index=False):
        k = r.header_kind
        profile = None if pd.isna(r.profile_id) else int(r.profile_id)
        if k in ("author_date", "profile_date"):
            res.append(match_dated(r.src_post, r.src_topic, r.src_board, r.name_l, r.quoted_at, profile, names_of))
            continue
        if k == "anonymous" or not r.name_l:
            res.append(("unmatched_anonymous", None, 0))
            continue
        ids = authors_by_name.get(r.name_l, set())
        ta, tn = by_aid.get(r.src_topic, {}), by_nm.get(r.src_topic, {})
        hits = sorted({p for a_ in ids for p in ta.get(a_, ())} | set(tn.get(r.name_l, ())))
        hits = [p for p in hits if p[1] != r.src_post]
        # p = (posted_at, id, author_id, author_name)
        if k == "author_reldate":
            hits = [p for p in hits if p[0][11:11 + len(r.quoted_at)] == r.quoted_at]
            if hits:
                p = hits[-1]
                res.append(("reldate_topic", (p[1], r.src_topic, r.src_board, p[2], p[3], p[0]), len(hits)))
                continue
        else:
            prior = [p for p in hits if p[0] <= (r.src_at or "") and p[1] < r.src_post] or \
                    [p for p in hits if p[1] < r.src_post]
            if prior:
                p = prior[-1]
                res.append(("author_prev_topic", (p[1], r.src_topic, r.src_board, p[2], p[3], p[0]), 1))
                continue
        if len(ids) == 1:
            res.append(("author_name_only", (None, None, None, next(iter(ids)), r.quoted_name, None), 1))
        elif ids:
            res.append(("unmatched_author_ambiguous", None, len(ids)))
        else:
            res.append(("unmatched_author_unknown", None, 0))
    log(f"matched; {len(cand_cache):,} distinct quoted timestamps looked up")
    hdr["match_tier"] = [t for t, _, _ in res]
    hdr["dst_post"] = [d[0] if d else None for _, d, _ in res]
    hdr["dst_topic"] = [d[1] if d else None for _, d, _ in res]
    hdr["dst_board"] = [d[2] if d else None for _, d, _ in res]
    hdr["dst_author"] = [d[3] if d else None for _, d, _ in res]
    hdr["dst_at"] = [d[5] if d else None for _, d, _ in res]
    hdr["n_candidates"] = [n_ for _, _, n_ in res]
    hdr["ambiguous"] = (hdr.n_candidates > 1) & hdr.match_tier.isin(MATCHED_TIERS)
    del res
    # board of quoted post for reldate/prev-topic matches is the source board (same topic)
    for c in ("dst_post", "dst_topic", "dst_board", "dst_author", "profile_id", "src_author"):
        hdr[c] = hdr[c].astype("Int64")

    # ------------------------------------------------------------------ #
    # 6. Write data/derived/unlinked_quotes.db
    # ------------------------------------------------------------------ #
    log(f"writing {args.db}")
    cols = ["src_post", "dst_post", "src_author", "dst_author", "src_topic", "dst_topic", "src_board", "dst_board",
            "src_at", "dst_at", "header_idx", "depth", "header_kind", "quoted_name", "quoted_at_text", "quoted_at",
            "link_href", "profile_id", "match_tier", "n_candidates", "ambiguous"]
    tmp = args.db + ".tmp"
    if os.path.exists(tmp):
        os.remove(tmp)
    for t_ in (np.int64, np.int32, np.int16, np.int8):
        sqlite3.register_adapter(t_, int)
    sqlite3.register_adapter(np.bool_, int)
    w = sqlite3.connect(tmp)
    w.executescript("""
    CREATE TABLE unlinked_quote_edges(src_post INTEGER, dst_post INTEGER, src_author INTEGER, dst_author INTEGER,
      src_topic INTEGER, dst_topic INTEGER, src_board INTEGER, dst_board INTEGER, src_at TEXT, dst_at TEXT,
      header_idx INTEGER, depth INTEGER, header_kind TEXT, quoted_name TEXT, quoted_at_text TEXT, quoted_at TEXT,
      link_href TEXT, profile_id INTEGER, match_tier TEXT, n_candidates INTEGER, ambiguous INTEGER);
    CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
    """)
    recs = hdr[cols].astype(object).where(hdr[cols].notna(), None)
    recs["ambiguous"] = recs.ambiguous.astype(int)
    w.executemany(f"INSERT INTO unlinked_quote_edges VALUES({','.join('?' * len(cols))})",
                  recs.itertuples(index=False, name=None))
    w.executescript("""
    CREATE INDEX uq_src ON unlinked_quote_edges(src_post);
    CREATE INDEX uq_dst ON unlinked_quote_edges(dst_post);
    CREATE INDEX uq_tier ON unlinked_quote_edges(match_tier);
    """)
    meta = {"generated_by": "analysis/unlinked_quotes.py", "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "matched_tiers": json.dumps(MATCHED_TIERS), "alias_min": str(ALIAS_MIN),
            "note": "one row per quote header without a message link; dst_* filled when matched "
                    "(author_name_only: dst_author only); depth = enclosing blockquotes (0 = top level)"}
    w.executemany("INSERT INTO meta VALUES(?,?)", meta.items())
    w.commit()
    w.close()
    os.replace(tmp, args.db)
    del recs

    # ------------------------------------------------------------------ #
    # 7. Tables
    # ------------------------------------------------------------------ #
    log("tables and network comparison")
    hdr["year"] = pd.to_numeric(hdr.src_at.str[:4], errors="coerce").astype("Int64")
    hdr["in_series"] = hdr.src_at.fillna("") >= FIRST_DAY
    hdr["matched"] = hdr.match_tier.isin(MATCHED_TIERS)
    ts = hdr[hdr.in_series]
    by_year = ts.groupby(["year", "header_kind"]).size().unstack(fill_value=0)
    by_year.index = by_year.index.astype(int)
    by_year["unlinked"] = by_year.sum(axis=1)
    by_year["matched"] = ts.groupby("year").matched.sum()
    by_year["matched_share"] = by_year.matched / by_year.unlinked
    by_year["author_date_matched_share"] = ts[ts.header_kind == "author_date"].groupby("year").matched.mean()
    cov = pd.read_sql(
        f"SELECT CAST(substr(posted_at, 1, 4) AS INT) AS year, "
        f"sum(CASE WHEN quotes IS NOT NULL AND quotes <> '[]' THEN json_array_length(quotes) ELSE 0 END) AS quote_headers "
        f"FROM posts WHERE is_ad = 0 AND posted_at >= '{FIRST_DAY}' GROUP BY year", fcon).set_index("year")
    by_year["all_headers"] = cov.quote_headers
    by_year["unlinked_share"] = by_year.unlinked / by_year.all_headers
    by_year = by_year.reset_index()
    by_year.columns.name = None
    by_year.to_csv(out / "unlinked_by_year.csv", index=False)

    tiers = hdr.groupby(["header_kind", "match_tier"]).size().rename("headers").reset_index()
    tiers["ambiguous"] = hdr.groupby(["header_kind", "match_tier"]).ambiguous.sum().values
    tiers["share_of_kind"] = tiers.headers / tiers.groupby("header_kind").headers.transform("sum")
    tiers["tier_rank"] = tiers.match_tier.map({t: i for i, t in enumerate(TIER_ORDER)})
    tiers = tiers.sort_values(["header_kind", "tier_rank"]).drop(columns="tier_rank")
    tiers.to_csv(out / "match_tiers.csv", index=False)
    tier_all = hdr.match_tier.value_counts().reindex(TIER_ORDER).fillna(0).astype(int)
    kinds = hdr.header_kind.value_counts()

    # ------------------------------------------------------------------ #
    # 8. Effect on the yearly member networks (all header depths, no nested filter)
    # ------------------------------------------------------------------ #
    le = pd.read_sql(
        f"SELECT DISTINCT src_post, dst_post, src_author AS sa, dst_author AS da, "
        f"CAST(substr(src_at, 1, 4) AS INT) AS year FROM quote_edges "
        f"WHERE src_post <> dst_post AND src_author IS NOT NULL AND dst_author IS NOT NULL "
        f"AND src_author <> dst_author AND src_at >= '{FIRST_DAY}'", ccon)
    keep = (hdr.matched & hdr.in_series & hdr.src_author.notna() & hdr.dst_author.notna()
            & hdr.dst_post.notna()).to_numpy(dtype=bool)
    me = hdr.loc[keep]
    me = me[(me.src_author != me.dst_author).to_numpy(dtype=bool)]
    me = me[["src_post", "dst_post", "src_author", "dst_author", "year"]].rename(
        columns={"src_author": "sa", "dst_author": "da"}).astype(np.int64).drop_duplicates(["src_post", "dst_post"])
    lkeys = le.src_post.to_numpy() * 16_777_216 + le.dst_post.to_numpy()
    me = me[~np.isin(me.src_post.to_numpy() * 16_777_216 + me.dst_post.to_numpy(), lkeys)]
    rows = []
    for y in sorted(le.year.unique()):
        a = le[le.year == y]
        b = me[me.year == y]
        s0 = net_stats(a.sa.to_numpy(), a.da.to_numpy())
        s1 = net_stats(np.concatenate([a.sa.to_numpy(), b.sa.to_numpy()]),
                       np.concatenate([a.da.to_numpy(), b.da.to_numpy()]))
        r = {"year": int(y)}
        for k in s0:
            r[f"{k}_linked"] = s0[k]
            r[f"{k}_combined"] = s1[k]
        r["added_links"] = len(b)
        r["links_change"] = s1["links"] / s0["links"] - 1
        r["members_change"] = s1["members"] / s0["members"] - 1
        r["pairs_change"] = s1["pairs"] / s0["pairs"] - 1
        r["reciprocity_change_pts"] = s1["reciprocity"] - s0["reciprocity"]
        r["giant_wcc_change_pts"] = s1["giant_wcc_share"] - s0["giant_wcc_share"]
        rows.append(r)
    delta = pd.DataFrame(rows)
    delta.to_csv(out / "network_delta_by_year.csv", index=False)
    s0 = net_stats(le.sa.to_numpy(), le.da.to_numpy())
    s1 = net_stats(np.concatenate([le.sa.to_numpy(), me.sa.to_numpy()]),
                   np.concatenate([le.da.to_numpy(), me.da.to_numpy()]))

    # figure
    yrs = by_year.year
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(13, 4.8))
    for k in ["author_date", "profile_date", "author_reldate", "author_baddate", "author_only", "anonymous", "other"]:
        if k in by_year and by_year[k].sum() >= 10:
            a1.plot(yrs, by_year[k].where(by_year[k] > 0), marker="o", ms=4, label=KIND_LABEL[k])
    a1.plot(yrs, by_year.unlinked, color="black", lw=1, ls="--", label="all unlinked")
    a1.set_yscale("log")
    a1.set_ylabel("unlinked quote headers per year (log)")
    a1.set_xlabel("year of quoting post")
    a1.legend(fontsize=8)
    a1.grid(alpha=0.3, which="both")
    a1.set_title(f"{len(ts):,} unlinked headers = {100 * len(ts) / cov.quote_headers.sum():.1f}% of all headers")
    a2.plot(yrs, 100 * by_year.unlinked_share, marker="o", label="unlinked share of all quote headers")
    a2.plot(yrs, 100 * by_year.matched_share, marker="s", label="unlinked headers matched to a post")
    a2.plot(yrs, 100 * by_year.author_date_matched_share, marker="^",
            label="… of those with author + date (no link at all)")
    a2.set_ylabel("%")
    a2.set_xlabel("year of quoting post")
    a2.legend(fontsize=8)
    a2.grid(alpha=0.3)
    a2.set_title("Match rate of unlinked headers by author and time")
    fig.tight_layout()
    fig.savefig(out / "unlinked_by_year.png", dpi=DPI)
    plt.close(fig)

    runtime = time.time() - t0
    log(f"done in {runtime:.0f}s")
    write_report(out, st, hdr, ts, kinds, tier_all, tiers, by_year, val, val_df, delta, s0, s1, me, cov,
                 runtime, t_scan, args.workers, args.db)


def write_report(out, st, hdr, ts, kinds, tier_all, tiers, by_year, val, val_df, delta, s0, s1, me, cov,
                 runtime, t_scan, workers, db) -> None:
    pct = lambda x: f"{100 * x:.1f}%"  # noqa: E731
    n = len(hdr)
    n_ts = len(ts)
    matched = int(hdr.matched.sum())
    ad = hdr[hdr.header_kind == "author_date"]
    pdt = hdr[hdr.header_kind == "profile_date"]
    ad_m, pd_m = int(ad.matched.sum()), int(pdt.matched.sum())
    ad_t = ad.match_tier.value_counts()
    ao = hdr[hdr.header_kind == "author_only"]
    ao_t = ao.match_tier.value_counts()
    unknown_names = (hdr[hdr.match_tier == "unmatched_author_unknown"].quoted_name.str.strip().str.lower()
                     .value_counts().head(8))
    n_anon = int(kinds.get("anonymous", 0))
    n_dated = int(kinds.get("author_date", 0) + kinds.get("profile_date", 0))
    big = by_year[by_year.all_headers >= 10_000]
    hi_y = by_year.loc[by_year.unlinked_share.idxmax()]
    lo_y = big.loc[big.unlinked_share.idxmin()]
    dmax = delta.loc[delta.links_change.idxmax()]
    big_d = delta[delta.links_linked >= 10_000]
    pre = hdr[~hdr.in_series]
    L = []
    w = L.append
    w("# Unlinked quote headers, matched by author and time\n")
    w("Some quote headers link to the exact post they quote; others give only an author and a date, an author, or "
      "nothing. This report extracts every quote header *without* a message link from `posts.body_html` of real "
      "posts (`data/forum.db`, is_ad = 0, read-only) and matches it to an archived post by author name and "
      f"timestamp. Output: `{db}` table `unlinked_quote_edges` (one row per header, same columns as core.db "
      "`quote_edges` plus header fields and `match_tier`). Generated by `analysis/unlinked_quotes.py`.\n")
    w("## Key findings\n")
    w(f"- **Unlinked headers are rare.** {n:,} of {st['headers']:,} quote headers in real posts "
      f"({pct(n / st['headers'])}) carry no message link; {n_ts:,} of them are in posts dated from {FIRST_DAY} "
      f"({pct(n_ts / cov.quote_headers.sum())} of that period's headers). The share was highest in "
      f"{int(hi_y.year)} ({pct(hi_y.unlinked_share)}) and lowest in {int(lo_y.year)} ({pct(lo_y.unlinked_share)}, "
      f"years with ≥10,000 headers).")
    w(f"- **{pct(n_anon / n)} of unlinked headers are an anonymous `Quote`; {pct(n_dated / n)} carry an author and a "
      f"date.** By type (all years): "
      + "; ".join(f"{KIND_LABEL[k]} {kinds.get(k, 0):,} ({pct(kinds.get(k, 0) / n)})" for k in KIND_LABEL
                  if kinds.get(k, 0)) + ".")
    w(f"- **Author + date pins the post.** {ad_m:,} of {len(ad):,} `Quote from: NAME on DATE` headers without a "
      f"link ({pct(ad_m / len(ad))}) match an archived post: {ad_t.get('exact_topic', 0):,} by name and exact "
      f"second in the same topic, {ad_t.get('exact_board', 0):,} on the same board, {ad_t.get('exact_any', 0):,} "
      f"elsewhere, {ad_t.get('time_topic', 0):,} at that second in the same topic under a different name; "
      f"{ad_t.get('unmatched_no_post_at_time', 0):,} have no archived post at that second. Headers linking to a "
      f"profile instead of a message ({len(pdt):,}) match a post in only {pd_m:,} cases ({pct(pd_m / len(pdt))}): "
      f"their date is not the time of any archived post by that member, consistent with quoted personal "
      f"messages.")
    w(f"- **Author-only headers mostly name no member.** Of {len(ao):,} `Quote from: NAME` headers, "
      f"{ao_t.get('author_prev_topic', 0):,} ({pct(ao_t.get('author_prev_topic', 0) / len(ao))}) are matched to the "
      f"author's latest earlier post in the same topic and {ao_t.get('author_name_only', 0):,} name a unique member "
      f"with no earlier post in that topic; {ao_t.get('unmatched_author_unknown', 0):,} "
      f"({pct(ao_t.get('unmatched_author_unknown', 0) / len(ao))}) match no member or poster name — most common: "
      + ", ".join(f"'{k}' {v:,}" for k, v in unknown_names.items())
      + f". Overall {matched:,} of {n:,} unlinked headers ({pct(matched / n)}) are matched to a post; "
      f"{int(hdr.ambiguous.sum()):,} matches are ambiguous (several candidates in the chosen tier).")
    w(f"- **The matcher is accurate on linked headers.** Re-matching a random sample of {val['sample']:,} linked "
      f"dated headers as if they had no link finds a post for {val['sample_matched']:,} "
      f"({100 * val['sample_matched'] / val['sample']:.2f}%); the found post is the linked one in "
      f"{val['sample_correct']:,} ({val['sample_wrong']:,} wrong). In all linked headers, the header date equals "
      f"the quoted post's `posted_at` to the second in {val['date_equal']:,} of {val['linked_dated_archived']:,} "
      f"cases ({100 * val['date_equal'] / val['linked_dated_archived']:.2f}%).")
    w(f"- **Adding matched edges barely changes the yearly networks.** Matched unlinked quotes add {len(me):,} "
      f"member-to-member links to {s0['links']:,} linked ones ({100 * len(me) / s0['links']:.3f}%); members "
      f"{s0['members']:,} → {s1['members']:,}, member pairs {s0['pairs']:,} → {s1['pairs']:,}, reciprocity "
      f"{s0['reciprocity']:.3f} → {s1['reciprocity']:.3f}. The largest yearly change is in {int(dmax.year)} "
      f"(links +{pct(dmax.links_change)}, members +{pct(dmax.members_change)}); in years with ≥10,000 linked "
      f"links the change is at most +{pct(big_d.links_change.max())} in links, +{pct(big_d.members_change.max())} "
      f"in members and {100 * big_d.reciprocity_change_pts.abs().max():.2f} points in reciprocity.\n")

    w("## Method\n")
    w(f"- Scan: {st['posts_with_header']:,} real posts with at least one quote header; body_html parsed for the "
      f"{st['posts_parsed']:,} posts where SQLite finds a header that does not start with a link "
      "(`topslice_quote\">Quote`) or the number of headers differs from the number of message links. In all "
      "other posts every header carries a message link, and header *i* is paired with link *i* to learn names "
      f"and validate. Headers found by the HTML regex differ from the stored header list in "
      f"{st['parsed_header_count_mismatch']:,} parsed posts. {workers} worker processes over post-id ranges of "
      f"{CHUNK:,}; scan {t_scan:.0f} s.")
    w("- A header is *linked* when its `<a href>` contains a message id (`msg=` / `#msg`, the scraper's rule). "
      "Headers linking to a member profile (`action=profile;u=N`, as SMF writes when a personal message is "
      "quoted) are unlinked; their author id is used directly.")
    w("- Header text forms: `Quote from: NAME on DATE`, `Quote from: NAME`, `Quote`. DATE is always rendered as "
      "`Month DD, YYYY, hh:mm:ss AM` in the same forum-local time as `posted_at`; dates with an impossible year "
      "(user-typed `[quote date=…]`) are *unparseable*. Relative `Today at …` dates: "
      f"{kinds.get('author_reldate', 0):,}.")
    w(f"- Name check, case-insensitive and whitespace-normalised: the candidate post's `author_name`, the member's "
      f"current `members.name`, any `author_name` the member posted under, or an alias — a name the member was "
      f"quoted under in ≥{ALIAS_MIN} linked headers ({st['aliases_added']:,} such aliases for "
      f"{st['members_with_alias']:,} members; these capture renames).")
    w("- Dated headers: candidates are real posts with `posted_at` equal to the header date (forum.db index on "
      "`posted_at`). Tiers: `exact_topic` / `exact_board` / `exact_any` (name matches; same topic, same board, "
      "elsewhere), else `time_topic` (no name match but a post in the same topic at that second — renames, "
      "guests). Several candidates in the chosen tier → lowest id, `ambiguous` = 1.")
    w("- Author-only headers: `author_prev_topic` = latest earlier post in the same topic by a member with that "
      "name (or a guest post under that name). Heuristic; quoted text is not compared. Otherwise "
      "`author_name_only` when the name resolves to exactly one member (dst_author set, no dst_post).")
    w("- `depth` = number of enclosing blockquotes (0 = top-level quote, >0 = quote inside a quote). "
      "`analysis/quote_network.py` uses depth-0 matched rows with a dst_post.")
    w(f"- Network comparison: one directed member graph per year of the quoting post, edges between known "
      f"distinct authors, all header depths, distinct (quoting post, quoted post) pairs; linked = core.db "
      f"`quote_edges`, combined = linked + matched unlinked rows with a dst_post. Posts before {FIRST_DAY} "
      f"({len(pre):,} unlinked headers, the pre-SMF YaBB import) are excluded from yearly tables.\n")

    w("## Unlinked headers by year\n")
    w("![by year](unlinked_by_year.png)\n")
    cols = ["year", "all_headers", "unlinked", "unlinked_share"] + [k for k in KIND_LABEL if k in by_year] + \
           ["matched", "matched_share", "author_date_matched_share"]
    w(md_table(by_year[cols], {"year": "{:.0f}", "unlinked_share": "{:.2%}", "matched_share": "{:.1%}",
                               "author_date_matched_share": "{:.1%}"}))
    w("\nColumns by type are header counts (`author_date` = author + date, `profile_date` = profile link + date, "
      "`author_only`, `anonymous`, …). `unlinked_by_year.csv`.\n")

    w("## Match rate by tier\n")
    ta = pd.DataFrame({"match_tier": tier_all.index, "headers": tier_all.values})
    ta["share"] = ta.headers / n
    w(md_table(ta, {"share": "{:.1%}"}))
    w("\nBy header type (`match_tiers.csv`):\n")
    w(md_table(tiers, {"share_of_kind": "{:.1%}"}))
    w("")
    w(f"Author-only headers: {len(ao):,}, of which {len(ao[ao.in_series]):,} dated from {FIRST_DAY}; "
      f"{int(ao.matched.sum()):,} matched to an earlier post in the same topic.\n")

    w("## Validation on linked headers\n")
    w(f"- {val['linked_headers']:,} linked headers; {val['linked_dst_archived']:,} point to an archived post; "
      f"{val['linked_dated_archived']:,} of those carry a parseable date. Header date = quoted post's "
      f"`posted_at`: {val['date_equal']:,} ({pct(val['date_equal'] / val['linked_dated_archived'])}).")
    w(f"- Header name equals the quoted post's author name or member name (any posted-as name): "
      f"{val['name_official']:,} of {val['named_archived']:,} ({pct(val['name_official'] / val['named_archived'])}); "
      "the rest are renames or hand-edited quote tags.")
    w(f"- Matcher re-run on {val['sample']:,} sampled linked dated headers without aliases, assuming the quoting "
      f"post sits in the quoted post's topic (`validation_linked.csv`):\n")
    w(md_table(val_df))
    w("")

    w("## Effect on the yearly networks\n")
    dc = ["year", "links_linked", "added_links", "links_change", "members_linked", "members_combined",
          "members_change", "pairs_change", "reciprocity_linked", "reciprocity_change_pts",
          "giant_wcc_share_linked", "giant_wcc_change_pts"]
    w(md_table(delta[dc], {"year": "{:.0f}", "links_change": "{:+.2%}", "members_change": "{:+.2%}",
                           "pairs_change": "{:+.2%}", "reciprocity_linked": "{:.3f}",
                           "reciprocity_change_pts": "{:+.4f}", "giant_wcc_share_linked": "{:.1%}",
                           "giant_wcc_change_pts": "{:+.4f}"}))
    w("\n`*_change_pts` are absolute differences of shares. Full table: `network_delta_by_year.csv`.\n")
    w("## Caveats\n")
    w("- A quoted post deleted before the crawl cannot be matched; its header stays `unmatched_no_post_at_time`.")
    w("- Several posts can share one second; the name check resolves nearly all. `time_topic` matches assume a "
      "rename when the name differs; `author_prev_topic` assumes the quote answers the author's latest post in "
      "the thread.")
    w("- Board = the board where the post sits now (after topic moves). Posts before 2005-10-01 are clock bugs "
      "or the YaBB import and are kept in the table but not in the yearly series.\n")
    w(f"## Run\n\nRuntime {runtime:.0f} s (scan {t_scan:.0f} s).\n")
    (out / "report.md").write_text("\n".join(L))


if __name__ == "__main__":
    main()
