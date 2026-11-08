#!/usr/bin/env python3
"""Read-only local browser for the Blockland Forums archive.

Standard library only (http.server + sqlite3). Opens data/forum.db and
data/derived/search.db read-only (mode=ro). See site/README.md.
"""
import argparse
import html
import json
import math
import mimetypes
import queue
import re
import sqlite3
import sys
import time
import traceback
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import results  # noqa: E402
from sanitize import sanitize, url_label  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
STATIC = Path(__file__).resolve().parent / "static"
FORUM = "https://forum.blockland.us/index.php"
POSTS_PER_PAGE = 15  # the forum's own page size
TOPICS_PER_PAGE = 50
RESULTS_PER_PAGE = 20
MAX_RESULT_OFFSET = 10_000
COUNT_CAP = 100_000

h = html.escape


# ---------------------------------------------------------------- database ---
class Pool:
    """Fixed pool of read-only connections, each with search.db attached as `s`."""

    def __init__(self, forum_db, search_db, size):
        self.q = queue.Queue()
        for _ in range(size):
            c = sqlite3.connect(f"file:{forum_db}?mode=ro", uri=True, check_same_thread=False)
            c.execute("ATTACH DATABASE ? AS s", (f"file:{search_db}?mode=ro",))
            c.execute("PRAGMA query_only=1")
            c.execute("PRAGMA cache_size=-32768")
            # bm25() looks up every matching row's length; memory-mapped reads of the
            # (file-backed, reclaimable) search.db pages make that ~10x faster than pread.
            c.execute("PRAGMA s.mmap_size=4294967296")
            self.q.put(c)

    @contextmanager
    def conn(self):
        c = self.q.get()
        try:
            yield c
        finally:
            self.q.put(c)


class Archive:
    """Data that never changes while the server runs, loaded once."""

    def __init__(self, c):
        self.boards = {}
        for r in c.execute("SELECT id, name, description, category, topics, posts FROM boards ORDER BY id"):
            self.boards[r[0]] = dict(id=r[0], name=r[1], description=r[2], category=r[3],
                                     listed_topics=r[4], listed_posts=r[5], topics=0, posts=0)
        for bid, n in c.execute("SELECT board_id, count(*) FROM s.topic_meta GROUP BY board_id"):
            if bid in self.boards:
                self.boards[bid]["topics"] = n
        self.monthly = {}  # month -> total archived posts
        self.board_monthly = {}  # board -> {month: posts}
        for m, b, n in c.execute("SELECT month, board_id, posts FROM s.monthly"):
            self.monthly[m] = self.monthly.get(m, 0) + n
            self.board_monthly.setdefault(b, {})[m] = n
            if b in self.boards:
                self.boards[b]["posts"] += n
        self.forum_monthly = {f"{y:04d}-{m:02d}": n for y, m, n in
                              c.execute("SELECT year, month, new_posts FROM monthly_stats")}
        self.meta = dict(c.execute("SELECT key, value FROM s.meta"))
        self.members = c.execute("SELECT count(*) FROM members").fetchone()[0]
        months = sorted(m for m in self.monthly if "2005-10" <= m <= "2026-12")
        self.months = months
        self.categories = []
        for b in self.boards.values():
            if b["category"] not in self.categories:
                self.categories.append(b["category"])


POOL: Pool = None
ARCH: Archive = None


# --------------------------------------------------------------- rendering ---
def q_url(path, params, **over):
    p = {k: v for k, v in params.items() if v not in (None, "")}
    for k, v in over.items():
        if v in (None, ""):
            p.pop(k, None)
        else:
            p[k] = v
    return path + ("?" + urlencode(p) if p else "")


def fmt_n(n):
    return f"{n:,}" if n is not None else "–"


def fmt_ts(ts):
    return h(ts[:16]) if ts else "date unknown"


def member_link(mid, name):
    name = name or "Guest"
    if mid:
        return f'<a class="who" href="/member/{int(mid)}">{h(name)}</a>'
    return f'<span class="who guest">{h(name)}</span>'


def board_link(bid):
    b = ARCH.boards.get(bid)
    return f'<a href="/board/{bid}">{h(b["name"])}</a>' if b else f"board {bid}"


def pager(path, params, page, pages):
    if pages <= 1:
        return ""
    items = []
    if page > 1:
        items.append(f'<a href="{h(q_url(path, params, page=page - 1))}" rel="prev">&lsaquo; prev</a>')
    shown = sorted({1, pages, *range(max(1, page - 3), min(pages, page + 3) + 1)})
    last = 0
    for n in shown:
        if n - last > 1:
            items.append('<span class="gap">…</span>')
        if n == page:
            items.append(f'<strong aria-current="page">{n}</strong>')
        else:
            items.append(f'<a href="{h(q_url(path, params, page=n if n > 1 else None))}">{n}</a>')
        last = n
    if page < pages:
        items.append(f'<a href="{h(q_url(path, params, page=page + 1))}" rel="next">next &rsaquo;</a>')
    return f'<nav class="pager" aria-label="pages">Page {" ".join(items)}</nav>'


def spark(values, w=120, h_=22):
    if not values or max(values) == 0:
        return ""
    top = max(values)
    step = w / max(1, len(values) - 1)
    pts = " ".join(f"{i * step:.1f},{h_ - 1 - (v / top) * (h_ - 2):.1f}" for i, v in enumerate(values))
    return (f'<svg class="spark" viewBox="0 0 {w} {h_}" width="{w}" height="{h_}" aria-hidden="true">'
            f'<polyline points="{pts}"/></svg>')


def timeline_svg():
    months = ARCH.months
    vals = [ARCH.monthly.get(m, 0) for m in months]
    forum = [ARCH.forum_monthly.get(m) for m in months]
    W, H, pad_b, pad_l = 1000, 150, 18, 44
    top = max(max(vals), max(v for v in forum if v is not None) if any(forum) else 0)
    top = math.ceil(top / 10_000) * 10_000
    bw = (W - pad_l) / len(months)
    y = lambda v: (H - pad_b) - v / top * (H - pad_b - 6)  # noqa: E731
    out = [f'<svg class="timeline" viewBox="0 0 {W} {H}" role="img" '
           f'aria-label="Archived posts per month, {months[0]} to {months[-1]}">']
    for g in (top // 2, top):
        out.append(f'<line class="grid" x1="{pad_l}" x2="{W}" y1="{y(g):.1f}" y2="{y(g):.1f}"/>'
                   f'<text class="ylab" x="{pad_l - 4}" y="{y(g) + 4:.1f}">{g // 1000}k</text>')
    for i, (m, v) in enumerate(zip(months, vals)):
        x = pad_l + i * bw
        out.append(f'<rect x="{x:.1f}" y="{y(v):.1f}" width="{max(bw - 0.6, 0.6):.2f}" '
                   f'height="{(H - pad_b) - y(v):.1f}"><title>{m}: {v:,} archived posts</title></rect>')
        if m.endswith("-01") and int(m[:4]) % 2 == 0:
            out.append(f'<text class="xlab" x="{x:.1f}" y="{H - 4}">{m[:4]}</text>')
    pts = [f"{pad_l + (i + 0.5) * bw:.1f},{y(v):.1f}" for i, v in enumerate(forum) if v is not None]
    if pts:
        out.append(f'<polyline class="forumline" points="{" ".join(pts)}"/>')
    out.append("</svg>")
    return "".join(out)


def page(title, body, *, q="", elapsed=None, images=False):
    note = f" Rendered in {elapsed * 1000:.0f} ms." if elapsed is not None else ""
    img = "Remote images are shown on this page." if images else "Remote images are not loaded unless you choose to show them."
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>{h(title)} · Blockland Forums archive</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body>
<header class="top">
 <div class="wrap">
  <a class="brand" href="/">Blockland Forums <span>archive</span></a>
  <nav class="topnav"><a href="/">Boards</a><a href="/results/">Results</a></nav>
  <form class="qs" action="/search" method="get" role="search">
   <input type="search" name="q" value="{h(q)}" placeholder="Search posts" aria-label="Search posts">
   <button>Search</button>
  </form>
 </div>
</header>
<main class="wrap">
{body}
</main>
<footer class="wrap"><p>
 Read-only copy of forum.blockland.us (SMF 2.0.19), crawled October–November 2026. Times are forum-local.
 {img}{note}
</p></footer>
</body>
</html>"""


class NotFound(Exception):
    pass


class Redirect(Exception):
    def __init__(self, location):
        self.location = location


def int_param(params, key, default=None, lo=None, hi=None):
    try:
        v = int(params.get(key, ""))
    except ValueError:
        return default
    if lo is not None and v < lo:
        v = lo
    if hi is not None and v > hi:
        v = hi
    return v


def images_toggle(path, params, images):
    if images:
        return f'<a class="toggle" href="{h(q_url(path, params, images=None))}">Hide remote images</a>'
    return (f'<a class="toggle" href="{h(q_url(path, params, images=1))}" '
            f'title="Loads images from their original hosts">Show remote images</a>')


# ------------------------------------------------------------------ routes ---
def route_home(c, params):
    rows = []
    for cat in ARCH.categories:
        rows.append(f'<tr class="cat"><th colspan="5">{h(cat)}</th></tr>')
        for b in ARCH.boards.values():
            if b["category"] != cat:
                continue
            bm = ARCH.board_monthly.get(b["id"], {})
            pct = f'{b["posts"] / b["listed_posts"] * 100:.2f}%' if b["listed_posts"] else ""
            rows.append(
                f'<tr><td class="bname"><a href="/board/{b["id"]}">{h(b["name"])}</a>'
                f'<div class="desc">{h(b["description"] or "")}</div></td>'
                f'<td class="num">{fmt_n(b["topics"])}</td>'
                f'<td class="num">{fmt_n(b["posts"])}</td>'
                f'<td class="num dim" title="share of the forum\'s own post counter">{pct}</td>'
                f'<td class="sp">{spark([bm.get(m, 0) for m in ARCH.months])}</td></tr>')
    total_posts = int(ARCH.meta.get("posts", 0))
    total_topics = sum(b["topics"] for b in ARCH.boards.values())
    body = f"""
<section class="intro">
 <h1>Blockland Forums, October 2005 – November 2026</h1>
 <p class="stats"><b>{fmt_n(total_posts)}</b> posts in <b>{fmt_n(total_topics)}</b> topics by
 <b>{fmt_n(ARCH.members)}</b> members across {len(ARCH.boards)} boards.
 Search index built {h(ARCH.meta.get("built_at", "?"))}.</p>
</section>
<section class="tl">
 <h2>Posts per month</h2>
 <p class="legend"><span class="key bar"></span> archived posts
 <span class="key line"></span> the forum's own monthly count (published from August 2009)</p>
 {timeline_svg()}
</section>
<section>
 <h2>Boards</h2>
 <table class="boards">
  <thead><tr><th>Board</th><th class="num">Topics</th><th class="num">Posts</th>
  <th class="num" title="archived posts / forum post counter">Coverage</th><th>2005–2026</th></tr></thead>
  <tbody>{"".join(rows)}</tbody>
 </table>
</section>"""
    return "Boards", body, {}


SORTS = {
    "last": ("last_post_at", "Last post"),
    "start": ("start_at", "Started"),
    "replies": ("replies", "Replies"),
    "views": ("views", "Views"),
}


def route_board(c, params, bid):
    b = ARCH.boards.get(bid)
    if not b:
        raise NotFound()
    sort = params.get("sort") if params.get("sort") in SORTS else "last"
    asc = params.get("dir") == "asc"
    col = SORTS[sort][0]
    pages = max(1, math.ceil(b["topics"] / TOPICS_PER_PAGE))
    pg = int_param(params, "page", 1, 1, pages)
    rows = c.execute(
        f"SELECT id, title, author_id, author_name, replies, views, start_at, last_post_at, "
        f"sticky, locked, n_posts FROM s.topic_meta WHERE board_id=? "
        f"ORDER BY {col} {'ASC' if asc else 'DESC'}, id {'ASC' if asc else 'DESC'} LIMIT ? OFFSET ?",
        (bid, TOPICS_PER_PAGE, (pg - 1) * TOPICS_PER_PAGE)).fetchall()
    last = {}
    if rows:
        ids = [r[0] for r in rows]
        for tid, lid, lname in c.execute(
                f"SELECT id, last_poster_id, last_poster_name FROM topics WHERE id IN ({','.join('?' * len(ids))})", ids):
            last[tid] = (lid, lname)
    trs = []
    for (tid, title, aid, aname, replies, views, start, lastp, sticky, locked, n_posts) in rows:
        flags = "".join(f'<span class="flag">{f}</span>' for f, on in (("sticky", sticky), ("locked", locked)) if on)
        tpages = math.ceil(n_posts / POSTS_PER_PAGE)
        tp = f' <span class="tpages">({tpages} pages)</span>' if tpages > 1 else ""
        lid, lname = last.get(tid, (None, None))
        trs.append(
            f'<tr><td>{flags}<a class="ttl" href="/topic/{tid}">{h(title or f"Topic {tid}")}</a>{tp}'
            f'<div class="by">started by {member_link(aid, aname)} · {fmt_ts(start)}</div></td>'
            f'<td class="num">{fmt_n(replies)}</td><td class="num">{fmt_n(views)}</td>'
            f'<td class="last">{fmt_ts(lastp)}<div class="by">by {member_link(lid, lname)}</div></td></tr>')
    heads = []
    for key, (_, label) in SORTS.items():
        if key == sort:
            nd = None if asc else "asc"
            arrow = "▲" if asc else "▼"
            heads.append(f'<a class="on" href="{h(q_url(f"/board/{bid}", {"sort": key}, dir=nd))}">{label} {arrow}</a>')
        else:
            heads.append(f'<a href="{h(q_url(f"/board/{bid}", {"sort": key}))}">{label}</a>')
    pp = {"sort": sort if sort != "last" else None, "dir": "asc" if asc else None}
    nav = pager(f"/board/{bid}", pp, pg, pages)
    body = f"""
<nav class="crumbs"><a href="/">Boards</a> › {h(b["category"])}</nav>
<h1>{h(b["name"])}</h1>
<p class="desc">{h(b["description"] or "")} <span class="dim">{fmt_n(b["topics"])} topics, {fmt_n(b["posts"])} archived posts.
<a href="{FORUM}?board={bid}.0">Original board</a></span></p>
<div class="bar"><span class="sortby">Sort: {" ".join(heads)}</span>{nav}</div>
<table class="topics">
 <thead><tr><th>Topic</th><th class="num">Replies</th><th class="num">Views</th><th>Last post</th></tr></thead>
 <tbody>{"".join(trs)}</tbody>
</table>
{nav}"""
    return b["name"], body, {}


def render_post(r, n, images):
    pid, aid, aname, posted, body_html, modified, signature = r
    sig = sanitize(signature, images) if signature and "adsbygoogle" not in signature else ""
    mod = f'<div class="mod">{h(modified.strip(" «»"))}</div>' if modified else ""
    return f"""
<article class="post" id="msg{pid}">
 <header>
  <span class="author">{member_link(aid, aname)}</span>
  <span class="meta"><a href="#msg{pid}" title="link to this post">#{n}</a> · <time>{fmt_ts(posted)}</time>
  · <a class="orig" href="{FORUM}?msg={pid}" title="original post on forum.blockland.us">msg {pid}</a></span>
 </header>
 <div class="body">{sanitize(body_html, images)}</div>
 {mod}{f'<div class="sig">{sig}</div>' if sig else ""}
</article>"""


def route_topic(c, params, tid, images):
    t = c.execute("SELECT board_id, title, author_id, author_name, replies, views, start_at, n_posts, locked "
                  "FROM s.topic_meta WHERE id=?", (tid,)).fetchone()
    if t is None:
        n_posts = c.execute("SELECT count(*) FROM s.post_meta WHERE topic_id=?", (tid,)).fetchone()[0]
        if not n_posts:
            raise NotFound()
        bid = c.execute("SELECT board_id FROM s.post_meta WHERE topic_id=? LIMIT 1", (tid,)).fetchone()[0]
        t = (bid, f"Topic {tid}", None, None, None, None, None, n_posts, 0)
    bid, title, aid, aname, replies, views, start, n_posts, locked = t
    pages = max(1, math.ceil(n_posts / POSTS_PER_PAGE))
    pg = int_param(params, "page", 1, 1, pages)
    off = (pg - 1) * POSTS_PER_PAGE
    ids = [r[0] for r in c.execute("SELECT id FROM s.post_meta WHERE topic_id=? ORDER BY id LIMIT ? OFFSET ?",
                                   (tid, POSTS_PER_PAGE, off))]
    posts = []
    if ids:
        posts = c.execute(
            "SELECT id, author_id, author_name, posted_at, body_html, modified, signature FROM posts "
            f"WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id", ids).fetchall()
    path = f"/topic/{tid}"
    pp = {"images": "1" if images else None}
    nav = pager(path, pp, pg, pages)
    listed = f"{fmt_n(replies + 1)} posts listed by the forum, " if replies is not None else ""
    b = ARCH.boards.get(bid, {"category": "", "name": f"board {bid}"})
    arts = "".join(render_post(r, off + i + 1, images) for i, r in enumerate(posts))
    if not arts:
        arts = '<p class="empty">No archived posts for this topic.</p>'
    body = f"""
<nav class="crumbs"><a href="/">Boards</a> › {h(b["category"])} › {board_link(bid)}</nav>
<h1>{h(title or f"Topic {tid}")}</h1>
<p class="desc">Started by {member_link(aid, aname)} · {fmt_ts(start)} · {listed}{fmt_n(n_posts)} archived
{"· locked " if locked else ""}· <a href="{FORUM}?topic={tid}.{off}">original page</a></p>
<div class="bar">{images_toggle(path, {**pp, "page": pg if pg > 1 else None}, images)}{nav}</div>
{arts}
<div class="bar">{nav}</div>"""
    return title or f"Topic {tid}", body, {}


def route_msg(c, params, pid):
    r = c.execute("SELECT topic_id FROM s.post_meta WHERE id=?", (pid,)).fetchone()
    if not r:
        raise NotFound(f'Post {pid} is not in the archive. <a href="{FORUM}?msg={pid}">Try the original forum</a>.')
    tid = r[0]
    pos = c.execute("SELECT count(*) FROM s.post_meta WHERE topic_id=? AND id<?", (tid, pid)).fetchone()[0]
    pg = pos // POSTS_PER_PAGE + 1
    raise Redirect(q_url(f"/topic/{tid}", {}, page=pg if pg > 1 else None,
                         images=params.get("images") if params.get("images") == "1" else None) + f"#msg{pid}")


def route_member(c, params, mid, images):
    m = c.execute("SELECT name, posts, joined, last_active, personal_text, signature, avatar, fetched_at, "
                  "position, blockland_id, profile_fields FROM members WHERE id=?", (mid,)).fetchone()
    agg = c.execute("SELECT count(*), min(id), max(id) FROM s.post_meta WHERE author_id=?", (mid,)).fetchone()
    if m is None and not agg[0]:
        raise NotFound()
    n, first, last = agg
    if m:
        name, fposts, joined, last_active, ptext, sig, avatar, fetched, position, blid, pf = m
    else:
        name = c.execute("SELECT author_name FROM posts WHERE id=?", (last,)).fetchone()[0]
        fposts = joined = last_active = ptext = sig = avatar = fetched = position = blid = pf = None
    dl = []

    def field(k, v):
        if v not in (None, ""):
            dl.append(f"<dt>{h(k)}</dt><dd>{v}</dd>")

    field("Position", h(position or ""))
    field("Posts (forum counter)", fmt_n(fposts) if fposts is not None else None)
    field("Joined", h(joined or ""))
    field("Last active", h(last_active or ""))
    field("Blockland ID", h(str(blid)) if blid not in (None, -1) else None)
    if pf:
        try:
            extra = json.loads(pf)
        except ValueError:
            extra = {}
        for k, v in extra.items():
            if k in ("Posts", "Date Registered", "Last Active", "Local Time", "Blockland ID", "Position"):
                continue
            if v and v != "N/A":
                field(k, h(str(v)))
    field("Personal text", h(ptext or ""))
    if avatar:
        field("Avatar", f'<img class="avatar" src="{h(avatar)}" alt="avatar" referrerpolicy="no-referrer">' if images
              else f'<a class="img-ph" href="{h(avatar)}" rel="noreferrer">[image: {h(url_label(avatar))}]</a>')
    if sig and "adsbygoogle" not in sig:
        field("Signature", f'<div class="sig">{sanitize(sig, images)}</div>')
    if not fetched:
        dl.append('<dt>Profile</dt><dd class="dim">Profile page not fetched yet; only name and posts are known.</dd>')

    ends = []
    for label, pid in (("First archived post", first), ("Latest archived post", last)):
        if pid:
            ts = c.execute("SELECT posted_at FROM s.post_meta WHERE id=?", (pid,)).fetchone()[0]
            ends.append(f'<dt>{label}</dt><dd><a href="/msg/{pid}">{fmt_ts(ts)}</a></dd>')
    topics = c.execute("SELECT count(*) FROM s.topic_meta WHERE author_id=?", (mid,)).fetchone()[0]
    pages = max(1, math.ceil(n / RESULTS_PER_PAGE))
    pg = int_param(params, "page", 1, 1, pages)
    rows = c.execute(
        "SELECT p.id, p.topic_id, p.board_id, p.posted_at, substr(x.body_text, 1, 320), t.title "
        "FROM s.post_meta p JOIN s.post_text x ON x.id = p.id LEFT JOIN s.topic_meta t ON t.id = p.topic_id "
        "WHERE p.author_id=? ORDER BY p.id DESC LIMIT ? OFFSET ?",
        (mid, RESULTS_PER_PAGE, (pg - 1) * RESULTS_PER_PAGE)).fetchall()
    items = "".join(
        f'<li><a class="ttl" href="/msg/{pid}">{h(title or f"Topic {tid}")}</a> '
        f'<span class="dim">in {board_link(bid)} · {fmt_ts(ts)}</span>'
        f'<p class="snip">{h(txt or "")}{"…" if txt and len(txt) >= 320 else ""}</p></li>'
        for pid, tid, bid, ts, txt, title in rows)
    path = f"/member/{mid}"
    pp = {"images": "1" if images else None}
    nav = pager(path, pp, pg, pages)
    body = f"""
<nav class="crumbs"><a href="/">Boards</a> › Members</nav>
<h1>{h(name)}</h1>
<div class="member">
 <dl class="fields">{"".join(dl)}</dl>
 <dl class="fields">
  <dt>Archived posts</dt><dd>{fmt_n(n)} · <a href="{h(q_url("/search", {"author": name, "sort": "new"}))}">search within</a></dd>
  <dt>Topics started</dt><dd>{fmt_n(topics)}</dd>
  {"".join(ends)}
  <dt>Original profile</dt><dd><a href="{FORUM}?action=profile;u={mid}">forum.blockland.us</a></dd>
 </dl>
</div>
<div class="bar"><h2>Posts, newest first</h2>{images_toggle(path, pp, images) if avatar or sig else ""}{nav}</div>
<ol class="results">{items}</ol>
{nav}"""
    return name, body, {}


SAFE_TOKEN = re.compile(r'"')


def fallback_query(q):
    """Turn arbitrary input into a valid FTS5 query: each chunk becomes a quoted string."""
    chunks = [w for w in q.split() if re.search(r"\w", w)]
    return " ".join('"' + SAFE_TOKEN.sub('""', w) + '"' for w in chunks)


def route_search(c, params):
    q = params.get("q", "").strip()
    board = int_param(params, "board")
    y_from = int_param(params, "from", None, 2005, 2026)
    y_to = int_param(params, "to", None, 2005, 2026)
    author = params.get("author", "").strip()
    sort = params.get("sort") if params.get("sort") in ("rank", "new", "old") else "rank"
    pg = int_param(params, "page", 1, 1, MAX_RESULT_OFFSET // RESULTS_PER_PAGE)

    opts = ['<option value="">All boards</option>']
    for cat in ARCH.categories:
        opts.append(f'<optgroup label="{h(cat)}">')
        for b in ARCH.boards.values():
            if b["category"] == cat:
                sel = " selected" if b["id"] == board else ""
                opts.append(f'<option value="{b["id"]}"{sel}>{h(b["name"])}</option>')
        opts.append("</optgroup>")
    sorts = "".join(f'<option value="{k}"{" selected" if k == sort else ""}>{v}</option>'
                    for k, v in (("rank", "Best match"), ("new", "Newest first"), ("old", "Oldest first")))
    form = f"""
<form class="search" action="/search" method="get">
 <div class="row"><input type="search" name="q" value="{h(q)}" placeholder='Badspot, "return to blockland", brick*' aria-label="query" autofocus>
 <button>Search</button></div>
 <div class="row filters">
  <label>Board <select name="board">{"".join(opts)}</select></label>
  <label>Years <input type="number" name="from" min="2005" max="2026" value="{y_from or ""}" placeholder="2005">
  – <input type="number" name="to" min="2005" max="2026" value="{y_to or ""}" placeholder="2026"></label>
  <label>Author <input type="text" name="author" value="{h(author)}" size="14"></label>
  <label>Order <select name="sort">{sorts}</select></label>
 </div>
</form>"""
    help_ = """<p class="help">Words are matched exactly (case and accents ignored). <code>"two words"</code> matches a phrase,
<code>brick*</code> a prefix, <code>A OR B</code>, <code>A NOT B</code>, <code>NEAR(a b, 5)</code> also work.</p>"""
    if not q:
        return "Search", f"<h1>Search</h1>{form}{help_}", {}

    where, args = [], []
    notes = []
    if board:
        where.append("m.board_id = ?")
        args.append(board)
    if y_from:
        where.append("m.posted_at >= ?")
        args.append(f"{y_from:04d}")
    if y_to:
        where.append("m.posted_at < ?")
        args.append(f"{y_to + 1:04d}")
    author_ids = []
    if author:
        if author.isdigit():
            author_ids = [int(author)]
        else:
            author_ids = [r[0] for r in c.execute("SELECT id FROM members WHERE name = ? COLLATE NOCASE", (author,))]
        if not author_ids:
            notes.append(f"No member named <b>{h(author)}</b>; author filter ignored.")
        else:
            where.append(f"m.author_id IN ({','.join('?' * len(author_ids))})")
            args.extend(author_ids)
    join = " JOIN s.post_meta m ON m.id = post_fts.rowid" if where else ""
    cond = "".join(" AND " + w for w in where)
    order = {"rank": "bm25(post_fts)", "new": "post_fts.rowid DESC", "old": "post_fts.rowid"}[sort]

    def run(fq):
        t0 = time.monotonic()
        # Rank first, then snippet only the page's rows: with a filter join SQLite sorts in a
        # temp b-tree and would otherwise evaluate snippet() for every matching row.
        ids = [r[0] for r in c.execute(
            f"SELECT post_fts.rowid FROM s.post_fts{join} WHERE post_fts MATCH ?{cond} "
            f"ORDER BY {order} LIMIT ? OFFSET ?",
            [fq, *args, RESULTS_PER_PAGE, (pg - 1) * RESULTS_PER_PAGE])]
        snips = dict(c.execute(
            "SELECT rowid, snippet(post_fts, 0, char(2), char(3), '…', 40) FROM s.post_fts "
            f"WHERE post_fts MATCH ? AND rowid IN ({','.join('?' * len(ids))})", [fq, *ids])) if ids else {}
        rows = [(i, snips.get(i, "")) for i in ids]
        total = c.execute(
            f"SELECT count(*) FROM (SELECT 1 FROM s.post_fts{join} WHERE post_fts MATCH ?{cond} LIMIT ?)",
            [fq, *args, COUNT_CAP + 1]).fetchone()[0]
        return rows, total, time.monotonic() - t0

    fq = q
    try:
        rows, total, dt = run(fq)
    except sqlite3.OperationalError as e:  # FTS5 syntax error, unknown column filter, unterminated string...
        fq = fallback_query(q)
        if not fq:
            return "Search", f"<h1>Search</h1>{form}<p class=\"empty\">Nothing searchable in that query.</p>{help_}", {}
        notes.append(f"Query syntax not understood ({h(str(e))}); searched for <code>{h(fq)}</code> instead.")
        rows, total, dt = run(fq)

    # topic title matches (first page only)
    topics_html = ""
    if pg == 1:
        tw, ta = [], []
        if board:
            tw.append("t.board_id = ?")
            ta.append(board)
        if y_from:
            tw.append("t.start_at >= ?")
            ta.append(f"{y_from:04d}")
        if y_to:
            tw.append("t.start_at < ?")
            ta.append(f"{y_to + 1:04d}")
        if author_ids:
            tw.append(f"t.author_id IN ({','.join('?' * len(author_ids))})")
            ta.extend(author_ids)
        try:
            trows = c.execute(
                "SELECT t.id, highlight(topic_fts, 0, char(2), char(3)), t.board_id, t.replies, t.start_at "
                "FROM s.topic_fts JOIN s.topic_meta t ON t.id = topic_fts.rowid WHERE topic_fts MATCH ?"
                + "".join(" AND " + w for w in tw) + " ORDER BY bm25(topic_fts) LIMIT 8", [fq, *ta]).fetchall()
        except sqlite3.OperationalError:
            trows = []
        if trows:
            lis = "".join(
                f'<li><a href="/topic/{tid}">{mark(title)}</a> <span class="dim">in {board_link(bid)} · '
                f'{fmt_n(rep)} replies · {fmt_ts(st)[:10]}</span></li>' for tid, title, bid, rep, st in trows)
            topics_html = f'<section class="tmatch"><h2>Topics with matching titles</h2><ul>{lis}</ul></section>'

    meta = {}
    if rows:
        ids = [r[0] for r in rows]
        ph = ",".join("?" * len(ids))
        for pid, tid, bid, aid, ts, title in c.execute(
                "SELECT m.id, m.topic_id, m.board_id, m.author_id, m.posted_at, t.title FROM s.post_meta m "
                f"LEFT JOIN s.topic_meta t ON t.id = m.topic_id WHERE m.id IN ({ph})", ids):
            meta[pid] = [tid, bid, aid, ts, title, None]
        for pid, aname in c.execute(f"SELECT id, author_name FROM posts WHERE id IN ({ph})", ids):
            meta[pid][5] = aname
    items = []
    for pid, snip in rows:
        tid, bid, aid, ts, title, aname = meta[pid]
        items.append(
            f'<li><a class="ttl" href="/msg/{pid}">{h(title or f"Topic {tid}")}</a> '
            f'<span class="dim">{member_link(aid, aname)} in {board_link(bid)} · {fmt_ts(ts)}</span>'
            f'<p class="snip">{mark(snip)}</p></li>')
    capped = total > COUNT_CAP
    shown_total = f"{COUNT_CAP:,}+" if capped else f"{total:,}"
    pages = max(1, min(math.ceil(min(total, MAX_RESULT_OFFSET) / RESULTS_PER_PAGE), MAX_RESULT_OFFSET // RESULTS_PER_PAGE))
    pp = {"q": q, "board": board, "from": y_from, "to": y_to, "author": author,
          "sort": sort if sort != "rank" else None}
    nav = pager("/search", pp, pg, pages)
    order_note = {"rank": "ranked by bm25", "new": "newest first", "old": "oldest first"}[sort]
    deep = (f' Only the first {MAX_RESULT_OFFSET:,} results can be paged through; narrow the query or add filters.'
            if total > MAX_RESULT_OFFSET else "")
    notes_html = "".join(f'<p class="note">{n}</p>' for n in notes)
    results = f'<ol class="results" start="{(pg - 1) * RESULTS_PER_PAGE + 1}">{"".join(items)}</ol>' if items \
        else '<p class="empty">No posts match.</p>'
    body = f"""<h1>Search</h1>{form}{notes_html}
<p class="count"><b>{shown_total}</b> posts, {order_note}. Query took {dt * 1000:.0f} ms.{deep}</p>
{topics_html}
{results}
{nav}"""
    return f"Search: {q}", body, {"q": q, "query_ms": dt * 1000}


def mark(s):
    return h(s or "").replace("\x02", "<mark>").replace("\x03", "</mark>")


ROUTES = [
    (re.compile(r"^/$"), "home"),
    (re.compile(r"^/board/(\d+)$"), "board"),
    (re.compile(r"^/topic/(\d+)$"), "topic"),
    (re.compile(r"^/msg/(-?\d+)$"), "msg"),
    (re.compile(r"^/member/(\d+)$"), "member"),
    (re.compile(r"^/search$"), "search"),
]


# ------------------------------------------------------------------ server ---
class Handler(BaseHTTPRequestHandler):
    server_version = "BLArchive/1"

    def log_message(self, fmt, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {fmt % args}\n")

    def send(self, status, body, ctype="text/html; charset=utf-8", headers=(), images=False):
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        if ctype.startswith("text/html"):  # a CSP on a PDF would stop the browser's viewer
            img_src = "'self' data: http: https:" if images else "'self' data:"
            self.send_header("Content-Security-Policy",
                             f"default-src 'none'; style-src 'self' 'unsafe-inline'; img-src {img_src}; "
                             "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        for k, v in headers:
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        t0 = time.monotonic()
        u = urlsplit(self.path)
        params = {k: v[0] for k, v in parse_qs(u.query).items()}
        images = params.get("images") == "1"
        if u.path.startswith("/static/"):
            return self.static(u.path[len("/static/"):])
        if u.path == "/results" or u.path.startswith("/results/"):
            return self.results(u.path)
        for rx, name in ROUTES:
            m = rx.match(u.path)
            if m:
                break
        else:
            return self.send(404, page("Not found", "<h1>Not found</h1>"))
        try:
            with POOL.conn() as c:
                if name == "home":
                    title, body, extra = route_home(c, params)
                elif name == "board":
                    title, body, extra = route_board(c, params, int(m.group(1)))
                elif name == "topic":
                    title, body, extra = route_topic(c, params, int(m.group(1)), images)
                elif name == "msg":
                    route_msg(c, params, int(m.group(1)))
                elif name == "member":
                    title, body, extra = route_member(c, params, int(m.group(1)), images)
                else:
                    title, body, extra = route_search(c, params)
        except Redirect as r:
            return self.send(302, "", headers=[("Location", r.location)])
        except NotFound as e:
            msg = str(e) or "Nothing in the archive at this address."
            return self.send(404, page("Not found", f"<h1>Not found</h1><p>{msg}</p>"))
        except Exception:
            traceback.print_exc()
            return self.send(500, page("Error", f"<h1>Server error</h1><pre>{h(traceback.format_exc())}</pre>"))
        dt = time.monotonic() - t0
        self.send(200, page(title, body, q=extra.get("q", ""), elapsed=dt, images=images), images=images,
                  headers=[("Server-Timing", f"app;dur={dt * 1000:.1f}")])

    def static(self, name):
        p = (STATIC / name).resolve()
        if STATIC not in p.parents or not p.is_file():
            return self.send(404, "not found", "text/plain")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        self.send(200, p.read_bytes(), ctype, headers=[("Cache-Control", "max-age=300")])

    def results(self, path):
        """Final report, analysis reports and their figures/tables (no database access)."""
        parts = path.split("/")[2:]  # "/results/<name>/<file>" -> [<name>, <file>]
        if path == "/results":
            return self.send(301, "", headers=[("Location", "/results/")])
        if len(parts) == 1 and parts[0] == "":
            name = ""
        elif parts == ["report.pdf"]:
            got = results.report_pdf()
            if not got:
                return self.send(404, page("Not found", "<h1>Not found</h1>"))
            return self.send(200, got[0], got[1])
        elif len(parts) == 1:
            return self.send(301, "", headers=[("Location", path + "/")])
        elif len(parts) == 2 and parts[1] == "":
            name = parts[0]
        elif len(parts) == 2:
            got = results.asset(parts[0], parts[1])
            if not got:
                return self.send(404, page("Not found", "<h1>Not found</h1>"))
            return self.send(200, got[0], got[1], headers=[("Cache-Control", "max-age=300")])
        else:
            name = None
        got = results.report_page(name) if name is not None else None
        if not got:
            return self.send(404, page("Not found", "<h1>Not found</h1><p>No such report.</p>"))
        self.send(200, page(got[0], got[1]))


def main():
    global POOL, ARCH
    ap = argparse.ArgumentParser(description="Browse the Blockland Forums archive (read-only).")
    ap.add_argument("--forum-db", default=str(ROOT / "data/forum.db"))
    ap.add_argument("--search-db", default=str(ROOT / "data/derived/search.db"))
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8077)
    ap.add_argument("--connections", type=int, default=6, help="size of the read-only connection pool")
    a = ap.parse_args()
    for p in (a.forum_db, a.search_db):
        if not Path(p).is_file():
            sys.exit(f"missing database: {p} (build search.db with analysis/build_search.py)")
    POOL = Pool(a.forum_db, a.search_db, a.connections)
    with POOL.conn() as c:
        ARCH = Archive(c)
    srv = ThreadingHTTPServer((a.host, a.port), Handler)
    srv.daemon_threads = True
    print(f"serving http://{a.host}:{a.port}/  (forum.db + search.db, read-only)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
