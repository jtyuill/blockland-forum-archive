"""HTML parsers for the Blockland Forums (SMF 2.0.19) archive.

The theme is a lightly customised SMF 2.0 "Blockland2" theme.  These parsers
depend on semantic landmarks (ids, classes, link shapes) rather than exact
whitespace.  lxml's limited ElementPath does not implement ``contains()``, so
all class-based selection goes through real XPath via ``x1``/``xall``.
"""
from __future__ import annotations

import html as html_mod
import re
from datetime import datetime
from typing import Any

from lxml import html as lxml_html

BASE = "https://forum.blockland.us/"
MONTHS = ("January|February|March|April|May|June|July|August|September|"
          "October|November|December")
DATE_RE = re.compile(
    rf"({MONTHS})\s+(\d{{1,2}}),\s+(\d{{4}}),\s+(\d{{1,2}}):(\d{{2}}):(\d{{2}})\s*(AM|PM)",
    re.I,
)
TOPIC_HREF_RE = re.compile(r"topic=(\d+)(?:\.(\d+))?")
BOARD_HREF_RE = re.compile(r"board=(\d+)(?:\.(\d+))?")
PROFILE_HREF_RE = re.compile(r"u=(\d+)")


def clean(text: str | None) -> str:
    if not text:
        return ""
    return re.sub(r"\s+", " ", html_mod.unescape(text)).strip()


def x1(el, path):
    r = el.xpath(path)
    return r[0] if r else None


def xall(el, path):
    return el.xpath(path)


def parse_date(text: str | None) -> str | None:
    """Return 'YYYY-MM-DD HH:MM:SS' in *forum local time* (no TZ conversion)."""
    if not text:
        return None
    m = DATE_RE.search(text)
    if not m:
        return None
    mon, day, year, hh, mm, ss, ampm = m.groups()
    try:
        dt = datetime.strptime(
            f"{mon} {day} {year} {hh}:{mm}:{ss} {ampm.upper()}", "%B %d %Y %I:%M:%S %p"
        )
    except ValueError:
        return None
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _int(text: str | None) -> int | None:
    if not text:
        return None
    m = re.search(r"([\d,]+)", text)
    return int(m.group(1).replace(",", "")) if m else None


def doc(page: str):
    return lxml_html.fromstring(page)


# --------------------------------------------------------------------------- #
# Board index (front page)
# --------------------------------------------------------------------------- #
def parse_board_index(page: str) -> list[dict[str, Any]]:
    tree = doc(page)
    boards: list[dict[str, Any]] = []
    category = None
    for node in tree.xpath("//tbody"):
        cls = node.get("class") or ""
        if "header" in cls:
            h3 = x1(node, ".//h3")
            if h3 is not None:
                category = clean(h3.text_content())
        elif "content" in cls:
            for tr in node.xpath(".//tr"):
                bid = (tr.get("id") or "").replace("board_", "")
                if not bid.isdigit():
                    continue
                subj = x1(tr, ".//a[@class='subject']")
                if subj is None:
                    continue
                desc = x1(tr, ".//td[contains(@class,'info')]/p")
                stats = x1(tr, ".//td[contains(@class,'stats')]")
                last = x1(tr, ".//td[contains(@class,'lastpost')]")
                stext = stats.text_content() if stats is not None else ""
                tm = re.search(r"([\d,]+)\s+Topics", stext)
                pm = re.search(r"([\d,]+)\s+Posts", stext)
                boards.append({
                    "id": int(bid),
                    "name": clean(subj.text_content()),
                    "description": clean(desc.text_content()) if desc is not None else "",
                    "category": category,
                    "topics": int(tm.group(1).replace(",", "")) if tm else None,
                    "posts": int(pm.group(1).replace(",", "")) if pm else None,
                    "last_post_at": parse_date(last.text_content()) if last is not None else None,
                })
    seen, out = set(), []
    for b in boards:
        if b["id"] in seen:
            continue
        seen.add(b["id"])
        out.append(b)
    return out


# --------------------------------------------------------------------------- #
# Board / message index
# --------------------------------------------------------------------------- #
def _parse_topic_row(tr) -> dict[str, Any] | None:
    span = x1(tr, ".//span[starts-with(@id,'msg_')]")
    link = x1(span, ".//a") if span is not None else None
    if link is None:
        link = x1(tr, ".//td[contains(@class,'subject')]//a")
    if link is None:
        return None
    m = TOPIC_HREF_RE.search(link.get("href") or "")
    if not m:
        return None
    tid = int(m.group(1))

    classes = " ".join(td.get("class") or "" for td in xall(tr, ".//td"))
    sticky = "stickybg" in classes
    locked = "locked" in classes

    first_msg_id = None
    if span is not None:
        mid = span.get("id") or ""
        if mid.startswith("msg_"):
            first_msg_id = int(mid[4:]) if mid[4:].isdigit() else None

    author_id = author_name = None
    started = x1(tr, ".//td[contains(@class,'subject')]//p")
    if started is not None:
        a = x1(started, ".//a[contains(@href,'action=profile')]")
        if a is not None:
            author_name = clean(a.get("title", "").replace("View the profile of", "")) or clean(a.text_content())
            pm = PROFILE_HREF_RE.search(a.get("href") or "")
            author_id = int(pm.group(1)) if pm else None

    stats = x1(tr, ".//td[contains(@class,'stats')]")
    replies = views = None
    if stats is not None:
        st = stats.text_content()
        rm = re.search(r"([\d,]+)\s+Replies", st)
        vm = re.search(r"([\d,]+)\s+Views", st)
        replies = int(rm.group(1).replace(",", "")) if rm else None
        views = int(vm.group(1).replace(",", "")) if vm else None

    last = x1(tr, ".//td[contains(@class,'lastpost')]")
    last_at = last_poster = last_poster_id = last_msg_id = None
    if last is not None:
        last_at = parse_date(last.text_content())
        pa = x1(last, ".//a[contains(@href,'action=profile')]")
        if pa is not None:
            last_poster = clean(pa.text_content())
            pm = PROFILE_HREF_RE.search(pa.get("href") or "")
            last_poster_id = int(pm.group(1)) if pm else None
        for a in xall(last, ".//a"):
            mm = re.search(r"#msg(\d+)", a.get("href") or "")
            if mm:
                last_msg_id = int(mm.group(1))
                break

    return {
        "id": tid,
        "title": clean(link.text_content()),
        "author_id": author_id,
        "author_name": author_name,
        "replies": replies,
        "views": views,
        "last_post_at": last_at,
        "last_poster_id": last_poster_id,
        "last_poster_name": last_poster,
        "last_msg_id": last_msg_id,
        "first_msg_id": first_msg_id,
        "sticky": sticky,
        "locked": locked,
    }


def parse_board_page(page: str) -> dict[str, Any]:
    tree = doc(page)
    topics = []
    container = tree.get_element_by_id("messageindex", None)
    rows = container.xpath(".//tr") if container is not None else tree.xpath("//tr")
    for tr in rows:
        row = _parse_topic_row(tr)
        if row:
            topics.append(row)
    offsets = [int(m.group(2)) for m in
               (BOARD_HREF_RE.search(a.get("href") or "") for a in tree.xpath("//a"))
               if m and m.group(2)]
    pages = (max(offsets) // 20 + 1) if offsets else 1
    title_el = x1(tree, ".//h1")
    return {
        "topics": topics,
        "pages": pages,
        "title": clean(title_el.text_content()) if title_el is not None else "",
    }


# --------------------------------------------------------------------------- #
# Topic page
# --------------------------------------------------------------------------- #
def _post_body_text(inner) -> str:
    parts: list[str] = []

    def walk(el):
        tag = el.tag if isinstance(el.tag, str) else ""
        if tag == "br":
            parts.append("\n")
        elif tag in ("p", "div", "li", "tr", "blockquote"):
            if parts and not parts[-1].endswith("\n"):
                parts.append("\n")
            if el.text:
                parts.append(el.text)
            for child in el:
                walk(child)
            parts.append("\n")
            if el.tail:
                parts.append(el.tail)
            return
        elif tag in ("script", "style"):
            return
        else:
            if el.text:
                parts.append(el.text)
            for child in el:
                walk(child)
        if el.tail:
            parts.append(el.tail)

    walk(inner)
    txt = "".join(parts)
    txt = re.sub(r"[ \t]+", " ", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)
    return txt.strip()


def _extract_links(inner) -> list[str]:
    out = []
    for a in inner.xpath(".//a"):
        href = (a.get("href") or "").strip()
        if href.startswith("http") and "forum.blockland.us" not in href:
            out.append(href)
    return out


def parse_topic_page(page: str, topic_id: int) -> dict[str, Any]:
    tree = doc(page)
    # Poll topics carry an extra cat_bar whose h3 is just "Poll"; the topic
    # header is the one reading "Author Topic: ... (Read N times)".
    h3s = xall(tree, ".//div[contains(@class,'cat_bar')]//h3")
    h3 = next((e for e in h3s if "Topic:" in e.text_content()), h3s[0] if h3s else None)
    title = ""
    views = None
    if h3 is not None:
        t = clean(h3.text_content())
        t = re.sub(r"^(Author\s+)?Topic:\s*", "", t)
        vm = re.search(r"\(Read ([\d,]+) times\)", t)
        if vm:
            views = int(vm.group(1).replace(",", ""))
            t = re.sub(r"\s*\(Read [\d,]+ times\)", "", t)
        title = t
    if not title:
        tm = re.search(r"<title>(.*?)</title>", page, re.S)
        title = clean(tm.group(1)) if tm else ""

    board_id = board_name = None
    nav = x1(tree, ".//div[contains(@class,'navigate_section')]")
    if nav is not None:
        for a in nav.xpath(".//a"):
            m = BOARD_HREF_RE.search(a.get("href") or "")
            if m:
                board_id = int(m.group(1))
                board_name = clean(a.text_content())
                break

    posts = []
    for wrap in tree.xpath(".//div[contains(@class,'post_wrapper')]"):
        poster = x1(wrap, ".//div[contains(@class,'poster')]")
        author_id = author_name = None
        if poster is not None:
            a = x1(poster, ".//h4//a")
            if a is not None:
                author_name = clean(a.get("title", "").replace("View the profile of", "")) or clean(a.text_content())
                pm = PROFILE_HREF_RE.search(a.get("href") or "")
                author_id = int(pm.group(1)) if pm else None

        inner = x1(wrap, ".//div[contains(@class,'post')]//div[contains(@class,'inner')]")
        if inner is None:
            continue
        mid = inner.get("id") or ""
        mm = re.fullmatch(r"msg_(\d+)", mid)
        is_ad = mid == "msg" or (author_name or "").lower() == "ad bot"
        msg_id = int(mm.group(1)) if mm else None

        keyinfo = x1(wrap, ".//div[contains(@class,'keyinfo')]")
        posted_at = parse_date(keyinfo.text_content()) if keyinfo is not None else None

        modified = None
        mod_el = x1(wrap, ".//div[contains(@class,'modified')]")
        if mod_el is not None:
            modified = clean(mod_el.text_content()) or None

        body_html = "".join(lxml_html.tostring(c, encoding="unicode") for c in inner)
        if inner.text:
            body_html = inner.text + body_html

        quote_headers = [clean(q.text_content()) for q in
                         inner.xpath(".//div[contains(@class,'quoteheader')]")]
        quote_msg_ids = []
        for q in inner.xpath(".//div[contains(@class,'quoteheader')]//a"):
            qm = re.search(r"(?:msg=|#msg)(\d+)", q.get("href") or "")
            if qm:
                quote_msg_ids.append(int(qm.group(1)))

        attachments = []
        for att in inner.xpath(".//div[contains(@class,'attachments')]//a"):
            attachments.append({"href": att.get("href"), "name": clean(att.text_content())})

        signature = None
        sig = x1(wrap, ".//div[contains(@class,'signature')]")
        if sig is not None:
            signature = clean(sig.text_content()) or None

        posts.append({
            "id": msg_id,
            "author_id": author_id,
            "author_name": author_name,
            "posted_at": posted_at,
            "body_html": body_html,
            "body_text": _post_body_text(inner),
            "links": _extract_links(inner),
            "quotes": quote_headers,
            "quote_msg_ids": quote_msg_ids,
            "attachments": attachments,
            "modified": modified,
            "signature": signature,
            "is_ad": is_ad,
        })

    offsets = []
    for a in tree.xpath("//a"):
        m = TOPIC_HREF_RE.search(a.get("href") or "")
        if m and m.group(2) and int(m.group(1)) == topic_id:
            offsets.append(int(m.group(2)))
    pages = (max(offsets) // 15 + 1) if offsets else 1
    return {
        "id": topic_id,
        "title": title,
        "board_id": board_id,
        "board_name": board_name,
        "views": views,
        "pages": pages,
        "posts": posts,
    }


# --------------------------------------------------------------------------- #
# Profile page
# --------------------------------------------------------------------------- #
PROFILE_MISSING = "The user whose profile you are trying to view does not exist"


def parse_profile(page: str, member_id: int) -> dict[str, Any]:
    """Parse an SMF 2.0 profile summary (``action=profile;u=N``).

    Every ``dt``/``dd`` pair in ``#detailedinfo`` is kept verbatim in
    ``fields``; the well-known ones are also lifted into typed keys.
    """
    tree = doc(page)
    out: dict[str, Any] = {"id": member_id}
    h4 = x1(tree, ".//div[@id='basicinfo']//div[contains(@class,'username')]/h4")
    if h4 is not None:
        pos = x1(h4, "./span[contains(@class,'position')]")
        out["position"] = clean(pos.text_content()) if pos is not None else None
        out["name"] = clean(h4.text or "")
    avatar = x1(tree, ".//div[@id='basicinfo']//img[contains(@class,'avatar')]")
    if avatar is not None:
        out["avatar"] = avatar.get("src")

    fields: dict[str, str] = {}
    for dt in xall(tree, ".//div[@id='detailedinfo']//dl/dt"):
        dd = x1(dt, "following-sibling::dd[1]")
        key = clean(dt.text_content()).rstrip(":").strip()
        if key and dd is not None:
            fields[key] = clean(dd.text_content())
    # The theme's summary link list holds only the member's website.
    site = x1(tree, ".//div[@id='basicinfo']//ul[contains(@class,'reset')]/li/a")
    if site is not None:
        fields["Website"] = site.get("href") or ""
        fields["Website Title"] = clean(site.get("title"))
    out["fields"] = fields

    if "Posts" in fields:
        out["posts"] = _int(fields["Posts"])
    # "-1" means the member never linked a game account (Badspot's is 0).
    bl_id = re.fullmatch(r"-?\d+", fields.get("Blockland ID", ""))
    if bl_id and int(bl_id.group()) >= 0:
        out["blockland_id"] = int(bl_id.group())
    for key, col in (("Date Registered", "joined"), ("Last Active", "last_active")):
        if key in fields:
            # "Today at ..." / "Yesterday at ..." are relative; keep the raw text.
            out[col] = parse_date(fields[key]) or fields[key]

    sig = x1(tree, ".//div[@id='detailedinfo']//div[contains(@class,'signature')]")
    if sig is not None:
        for h5 in xall(sig, "./h5"):
            h5.drop_tree()
        out["signature"] = clean(sig.text_content()) or None
    return out


# --------------------------------------------------------------------------- #
# Stats page
# --------------------------------------------------------------------------- #
def parse_stats(page: str) -> dict[str, Any]:
    tree = doc(page)
    rows = []
    for tr in tree.xpath("//tr"):
        cells = [clean(c.text_content()) for c in tr.xpath("./td|./th")]
        if len(cells) < 6:
            continue
        first = cells[0]
        m = re.match(r"^(January|February|March|April|May|June|July|August|September|"
                     r"October|November|December) (\d{4})$", first)
        if m:
            rows.append({
                "year": int(m.group(2)),
                "month": datetime.strptime(m.group(1), "%B").month,
                "new_topics": _int(cells[1]),
                "new_posts": _int(cells[2]),
                "new_members": _int(cells[3]),
                "most_online": _int(cells[4]),
                "page_views": _int(cells[5]),
            })
        elif re.match(r"^\d{4}$", first):
            rows.append({
                "year": int(first), "month": None,
                "new_topics": _int(cells[1]), "new_posts": _int(cells[2]),
                "new_members": _int(cells[3]), "most_online": _int(cells[4]),
                "page_views": _int(cells[5]),
            })

    # Definition lists hold site-wide totals, e.g. <dt>Total Posts:</dt><dd>9651626</dd>
    pairs: dict[str, str] = {}
    for dl in tree.xpath("//dl[contains(@class,'stats')]"):
        dts = dl.xpath("./dt")
        dds = dl.xpath("./dd")
        for dt, dd in zip(dts, dds):
            key = clean(dt.text_content()).rstrip(":")
            if key:
                pairs[key] = clean(dd.text_content())
    mapping = {
        "Total Members": "total_members",
        "Total Posts": "total_posts",
        "Total Topics": "total_topics",
        "Total Boards": "total_boards",
        "Total Categories": "total_categories",
        "Users Online": "users_online",
        "Most Online": "most_online",
        "Online Today": "online_today",
        "Total page views": "page_views",
        "Average registrations per day": "avg_registrations_day",
        "Average posts per day": "avg_posts_day",
        "Average topics per day": "avg_topics_day",
        "Average online per day": "avg_online_day",
        "Latest Member": "latest_member",
    }
    totals = {}
    for k, v in pairs.items():
        totals[mapping.get(k, k.lower().replace(" ", "_"))] = v
    return {"monthly": rows, "totals": totals}
