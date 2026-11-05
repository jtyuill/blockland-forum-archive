#!/usr/bin/env python3
"""Rebuild the findings part of course/blockland-forum-archive.pptx in place.

Slides 1-5 (title, site, crawler, decline chart, status) were designed by hand;
this script only rewrites their stale text and the status donut. Every slide
after slide 5 is deleted and regenerated from the specs below, so running the
script twice gives the same deck.

Every number on a generated slide comes from an analysis report; each slide's
speaker notes name the report it is taken from.

    .venv/bin/python course/build_slides.py [--deck course/blockland-forum-archive.pptx]
"""
from __future__ import annotations

import argparse
import copy
import io
import os

from PIL import Image
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.enum.dml import MSO_THEME_COLOR
from pptx.enum.shapes import MSO_SHAPE, PP_PLACEHOLDER
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Pt

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "analysis", "out")

# Geometry shared with the hand-made slides (EMU).
LEFT = 548640            # title / content left edge
RIGHT = 11640312         # content right edge (548640 + 11091672)
COL_X = 8503920          # right-hand callout column on slide 4
COL_W = RIGHT - COL_X
FOOTER_TOP = 6400800

T = MSO_THEME_COLOR


# --------------------------------------------------------------------------- #
# Low-level helpers
# --------------------------------------------------------------------------- #
def shape(slide, name):
    for sh in slide.shapes:
        if sh.name == name:
            return sh
    raise KeyError(f"no shape {name!r} on slide {slide.slide_id}")


def set_text(sh, text):
    """Replace the text of a one-paragraph shape, keeping its first run's format."""
    tf = sh.text_frame
    p = tf.paragraphs[0]
    runs = p.runs
    runs[0].text = text
    for r in runs[1:]:
        p._p.remove(r._r)
    for extra in tf.paragraphs[1:]:
        tf._txBody.remove(extra._p)


def strip_style(sh):
    """Drop python-pptx's default <p:style> so shapes look like the hand-made ones."""
    st = sh._element.find(qn("p:style"))
    if st is not None:
        sh._element.remove(st)


def rect(slide, name, x, y, w, h, fill, geom=MSO_SHAPE.ROUNDED_RECTANGLE, adj=0.06):
    sh = slide.shapes.add_shape(geom, Emu(x), Emu(y), Emu(w), Emu(h))
    strip_style(sh)
    sh.name = name
    sh.fill.solid()
    sh.fill.fore_color.theme_color = fill
    sh.line.fill.background()
    if geom == MSO_SHAPE.ROUNDED_RECTANGLE:
        sh.adjustments[0] = adj
    return sh


def text(slide, name, x, y, w, h, paras, anchor=MSO_ANCHOR.TOP, align=None, spacing=None):
    """paras: list of paragraphs; each paragraph is a list of
    (text, size_pt, theme_color, bold, font) runs (font None = body font)."""
    tb = slide.shapes.add_textbox(Emu(x), Emu(y), Emu(w), Emu(h))
    tb.name = name
    tf = tb.text_frame
    tf.word_wrap = True
    tf.auto_size = None
    tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = 0
    tf.vertical_anchor = anchor
    for i, runs in enumerate(paras):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        if align is not None:
            p.alignment = align
        if spacing and i > 0:
            p.space_before = Pt(spacing)
        for t, size, color, bold, font in runs:
            r = p.add_run()
            r.text = t
            r.font.size = Pt(size)
            r.font.bold = bold
            r.font.color.theme_color = color
            if font:
                r.font.name = font
    return tb


def numbered_circle(slide, n, x, y, d, fill=T.ACCENT_1, color=T.BACKGROUND_1, size=16):
    rect(slide, f"Takeaway number circle {n}", x, y, d, d, fill, geom=MSO_SHAPE.OVAL)
    text(slide, f"Takeaway number {n}", x, y, d, d,
         [[(str(n), size, color, True, "+mj-lt")]], anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER)


def title_shape(slide):
    """The title placeholder (idx 101 in this template, so `shapes.title` misses it)."""
    for sh in slide.placeholders:
        if sh.placeholder_format.type == PP_PLACEHOLDER.TITLE:
            return sh
    raise KeyError("no title placeholder")


def title(slide, template_title, text_):
    """Give a new slide's title placeholder the exact body of slide 4's title."""
    ph = title_shape(slide)
    body = copy.deepcopy(template_title._element.find(qn("p:txBody")))
    old = ph._element.find(qn("p:txBody"))
    ph._element.replace(old, body)
    ph.name = template_title.name
    set_text(ph, text_)
    # keep the hand-made slides' title box geometry
    ph.left, ph.top, ph.width, ph.height = (template_title.left, template_title.top,
                                            template_title.width, template_title.height)
    return ph


def slide_number(slide, template_sldnum):
    el = copy.deepcopy(template_sldnum._element)
    slide.shapes._spTree.append(el)


def figure_stream(spec):
    """Return (stream, aspect) for a figure spec {path, crop?, grid?}.

    grid: rows of crop boxes; boxes in a row are pasted side by side, rows are
    stacked (used to show selected panels of a figure at a larger scale)."""
    im = Image.open(os.path.join(OUT, spec["path"])).convert("RGB")
    if "grid" in spec:
        gap = spec.get("gap", 24)
        rows = [[im.crop(b) for b in row] for row in spec["grid"]]
        widths = [sum(p.width for p in r) + gap * (len(r) - 1) for r in rows]
        heights = [max(p.height for p in r) for r in rows]
        out = Image.new("RGB", (max(widths), sum(heights) + spec.get("row_gap", gap) * (len(rows) - 1)),
                        "white")
        y = 0
        for r, h in zip(rows, heights):
            x = 0
            for p in r:
                out.paste(p, (x, y))
                x += p.width + gap
            y += h + spec.get("row_gap", gap)
        im = out
    elif "crop" in spec:
        im = im.crop(spec["crop"])
    buf = io.BytesIO()
    im.save(buf, "PNG", optimize=True)
    buf.seek(0)
    return buf, im.width / im.height


def place_figure(slide, spec, x, y, w, h, align="left", valign="top"):
    stream, aspect = figure_stream(spec)
    if w / h > aspect:          # box is wider than the figure: height-limited
        fh, fw = h, int(h * aspect)
    else:
        fw, fh = w, int(w / aspect)
    fx = x + (w - fw) // 2 if align == "center" else x
    fy = y + (h - fh) // 2 if valign == "middle" else y
    pic = slide.shapes.add_picture(stream, Emu(fx), Emu(fy), Emu(fw), Emu(fh))
    pic.name = "Figure"
    return pic


def caption(slide, x, y, w, s):
    text(slide, "Figure source", x, y, w, 228600, [[(s, 10, T.ACCENT_4, None, None)]])


def takeaway_runs(head, body):
    return [[(head + " ", 14, T.TEXT_1, True, None), (body, 14, T.TEXT_2, None, None)]]


# --------------------------------------------------------------------------- #
# Slide builders
# --------------------------------------------------------------------------- #
def findings_slide(prs, tpl, spec):
    s = prs.slides.add_slide(tpl["layout_light"])
    title(s, tpl["title"], spec["title"])
    fig = spec["figure"]
    if spec.get("layout", "side") == "side":
        # figure left, three numbered takeaways in the right-hand column
        box_w = COL_X - LEFT - 274320
        pic = place_figure(s, fig, LEFT, 1417320, box_w, 4572000)
        caption(s, LEFT, pic.top + pic.height + 64008, box_w, fig["caption"])
        d = 457200
        y = 1463040
        step = (6217920 - y) // len(spec["takeaways"])
        for i, (head, body) in enumerate(spec["takeaways"], 1):
            numbered_circle(s, i, COL_X, y, d)
            text(s, f"Takeaway {i}", COL_X + d + 155448, y + 18288, COL_W - d - 155448, step - 91440,
                 takeaway_runs(head, body))
            y += step
    else:
        # three takeaway cards along the bottom, the figure centred in the space above
        bottom = 6309360
        top = bottom - spec.get("card_h", 1188720)
        fig_top, fig_bottom = 1371600, top - 320040
        pic = place_figure(s, fig, LEFT, fig_top, RIGHT - LEFT, fig_bottom - fig_top,
                           align="center", valign="middle")
        caption(s, pic.left, pic.top + pic.height + 45720, pic.width, fig["caption"])
        gap = 182880
        n = len(spec["takeaways"])
        cw = (RIGHT - LEFT - gap * (n - 1)) // n
        d = 411480
        for i, (head, body) in enumerate(spec["takeaways"], 1):
            cx = LEFT + (i - 1) * (cw + gap)
            rect(s, f"Takeaway card {i}", cx, top, cw, bottom - top, T.BACKGROUND_2, adj=0.06)
            numbered_circle(s, i, cx + 137160, top + 137160, d)
            text(s, f"Takeaway {i}", cx + 137160 + d + 128016, top + 137160,
                 cw - 2 * 137160 - d - 128016, bottom - top - 228600, takeaway_runs(head, body))
    slide_number(s, tpl["sldnum"])
    s.notes_slide.notes_text_frame.text = spec["notes"]
    return s


def built_slide(prs, tpl, spec):
    """'What we built': five cards in the style of slide 3's step cards."""
    s = prs.slides.add_slide(tpl["layout_light"])
    title(s, tpl["title"], spec["title"])
    text(s, "Subtitle", LEFT, 1280160, RIGHT - LEFT, 365760,
         [[(spec["subtitle"], 16, T.TEXT_2, None, None)]])
    n = len(spec["cards"])
    gap = 182880
    cw = (RIGHT - LEFT - gap * (n - 1)) // n
    top, h = 2011680, 3566160
    d = 548640
    for i, (head, stat, body) in enumerate(spec["cards"], 1):
        cx = LEFT + (i - 1) * (cw + gap)
        rect(s, f"Card {i}", cx, top, cw, h, T.BACKGROUND_2, adj=0.054)
        numbered_circle(s, i, cx + 182880, top + 228600, d, fill=T.ACCENT_1, size=20)
        text(s, f"Card heading {i}", cx + 182880, top + 960120, cw - 365760, 320040,
             [[(head, 16, T.TEXT_1, True, None)]])
        text(s, f"Card number {i}", cx + 182880, top + 1371600, cw - 365760, 548640,
             [[(stat, 24, T.ACCENT_1, True, "+mj-lt")]])
        text(s, f"Card text {i}", cx + 182880, top + 1965960, cw - 365760, h - 2148840,
             [[(body, 14, T.TEXT_2, None, None)]])
    slide_number(s, tpl["sldnum"])
    s.notes_slide.notes_text_frame.text = spec["notes"]
    return s


def caveats_slide(prs, tpl, spec):
    """Closing slide on the dark layout, two columns of numbered caveats."""
    s = prs.slides.add_slide(tpl["layout_dark"])
    title(s, tpl["dark_title"], spec["title"])
    items = spec["items"]
    colw = (RIGHT - LEFT - 457200) // 2
    rows = (len(items) + 1) // 2
    top, bottom = 1508760, 6217920
    step = (bottom - top) // rows
    d = 548640
    for i, (head, body) in enumerate(items, 1):
        col, row = (i - 1) // rows, (i - 1) % rows
        x = LEFT + col * (colw + 457200)
        y = top + row * step
        numbered_circle(s, i, x, y, d, fill=T.ACCENT_1, size=18)
        text(s, f"Caveat heading {i}", x + d + 228600, y - 27432, colw - d - 228600, 365760,
             [[(head, 20, T.BACKGROUND_1, True, None)]])
        text(s, f"Caveat text {i}", x + d + 228600, y + 384048, colw - d - 228600, step - 457200,
             [[(body, 14, T.BACKGROUND_2, None, None)]])
    slide_number(s, tpl["dark_sldnum"])
    s.notes_slide.notes_text_frame.text = spec["notes"]
    return s


# --------------------------------------------------------------------------- #
# Content
# --------------------------------------------------------------------------- #
SLIDE2_NOTES = (
    "Why this site: it is the surviving record of a modding and building community. SMF 2.0.19 is the "
    "forum software. We keep every fetched page as gzipped raw HTML so we can re-parse later if our parser "
    "improves. The numbers are the final crawl totals from the integrity audit (analysis/out/integrity.md): "
    "274,486 topics and 9,532,581 posts archived (ads injected between posts, 780,399 rows, are stored "
    "separately and excluded), 16,920 member ids that appear as post authors, and 22 boards visible to a "
    "logged-out visitor. The forum itself reports 30 boards and 119,775 registered members; the other "
    "8 boards are hidden from guests, and most registered accounts never posted (slide 9)."
)

SLIDE4_NOTES = (
    "Yearly totals come from the forum's own statistics page, which starts in August 2009, so the chart "
    "shows the full years 2010–2025. Posting peaked at 1,534,818 posts in 2011 and fell to 1,942 in 2025, "
    "a drop of 99.9%. Our archive agrees: 1,499,624 archived posts dated 2011 and 1,937 dated 2025, i.e. "
    "0.13% of the 2011 total (analysis/out/integrity.md, 'By year'; analysis/out/decline/report.md, key finding 1). "
    "Registrations tell a different story: the statistics page counts 23,991 sign-ups in 2025, yet no "
    "account registered after May 2020 has a single archived post. That they are spam bots is the most "
    "plausible reading but cannot be proven from posts alone (decline report, section 5); the newest "
    "member at crawl time is named 'Medicinskii jyrnal_ijMr'. 2009 and 2026 are partial years, so they "
    "are left out of the chart."
)

SLIDE5_NOTES = (
    "Final status: all 814,235 pages in the frontier were fetched with HTTP 200 and none failed; 19 more "
    "URLs are 'gone' (the server no longer serves them; 15 topics are affected). That covers 13,746 board "
    "listing pages, 783,567 topic pages, the home page, the statistics page and 16,920 member profiles. "
    "Every one of the 814,235 raw files matched its recorded SHA-256 on re-hashing. The integrity audit "
    "(analysis/out/integrity.md) compares the archive with the forum's own counters: 9,532,581 of "
    "9,651,626 posts (98.77%) and 274,486 of 279,675 topics (98.14%). 274,370 topics have exactly as many "
    "posts as their board listing promises; summed over all topics we are short by 738 posts (and over by "
    "12). The audit's refetch history (integrity.md, 'Refetch history'): 72 pages were fetched a second "
    "time. All 42 short topic pages came back identical (same post ids), so the missing posts are missing "
    "on the server (deleted or hidden), not lost by the crawler. 20 of the 30 refetched board listings "
    "changed, but all 79 topic ids that appeared only in the new copies were already in our topic census. "
    "Lessons that still hold: a hard crash on Oct 20 left 121 zero-length raw files because writes were "
    "renamed without fsync; the DB said they were done. We fixed that and requeued them. Errors and "
    "timeouts pause all workers with generous retries."
)

BUILT = {
    "title": "What we built",
    "subtitle": "An archive you can query, re-parse, search and audit, all from one crawl.",
    "cards": [
        ("Archive database", "9.53M",
         "posts in SQLite, with 22 boards, 274,486 topics, links, quote ids, 16,920 member profiles and monthly stats."),
        ("Raw HTML", "814,235",
         "fetched pages kept gzipped with their SHA-256, so the parser can be rerun at any time."),
        ("Exports", "Parquet",
         "posts (9,532,581 rows), ads and quote edges (4,432,986) in data/exports/full, plus CSV tables incl. members."),
        ("Search & browse", "FTS5",
         "full-text search in a read-only local web app with board, topic and member pages."),
        ("Integrity audit", "98.77%",
         "of the forum's post counter archived; listings re-parsed and every raw file re-hashed."),
    ],
    "notes": (
        "Five things come out of the project. (1) The archive database data/forum.db: 22 boards, 274,486 topics, "
        "9,532,581 real posts with their links and quoted-message ids, all 16,920 member profiles, and the "
        "forum's monthly statistics page. (2) Raw HTML: all 814,235 fetched pages (forum pages plus member "
        "profiles) are kept gzipped with a SHA-256 in the pages table; the integrity audit re-hashed every one "
        "and all match. (3) Exports in data/exports/full, written by scrape/export.py: posts.parquet (9,532,581 "
        "rows, about 1.5 GB), ads.parquet (780,399 ad rows) and quote_edges.parquet (4,432,986 rows), zstd "
        "compressed, plus CSVs of boards, topics, members with their profile fields, the monthly statistics "
        "and link domains, for anyone who does not want SQLite. (4) A search "
        "and browse site (site/README.md): standard-library Python, an FTS5 index over all 9,532,581 posts, "
        "topic and member pages that mirror the forum, and a sanitizer that strips scripts and does not load "
        "remote images unless asked. (5) The integrity audit (analysis/out/integrity.md): 98.77% of the "
        "forum's post counter, 98.14% of its topic counter. Sources: analysis/out/integrity.md, site/README.md, "
        "data/exports/full/summary.json."
    ),
}

FINDINGS = [
    {
        "title": "Posting peaked in Aug 2011, then fell at two speeds",
        "layout": "stack",
        "card_h": 1005840,
        "figure": {"path": "decline/eras_segmentation.png", "crop": (0, 46, 2100, 825),
                   "caption": "analysis/out/decline/eras_segmentation.png · log monthly posts; black = best fit "
                              "(8 segments), red = 4 segments; shading = the title slide's eras"},
        "takeaways": [
            ("Peak:", "176,799 posts in Aug 2011; 1,499,624 in the whole of 2011."),
            ("Two speeds:", "about −20% a year from 2010 to mid-2018, then −49% a year until 2025."),
            ("A small revival:", "1,937 posts in 2025, but 2,994 in Jan–Oct 2026."),
        ],
        "notes": (
            "Source: analysis/out/decline/report.md (section 1). We fitted straight lines to the logarithm of "
            "monthly archived posts and let BIC choose how many segments. The best model has 8 segments with "
            "breaks at 2006-10, 2008-08, 2011-09, 2018-01, 2020-04, 2021-05 and 2025-09. With 4 segments the "
            "story is simpler: +189% a year until 2010-04, −19.5% a year from 2010-05 to 2018-06, −48.7% a year "
            "from 2018-07 to 2025-08, and a flatter −40.8% a year since 2025-09. The peak month was 2011-08 with "
            "176,799 posts and the peak year 2011 with 1,499,624. Compared with the eras on the title slide: "
            "the rise really ends at 2011-09, about 16 months before 2013, and the steep collapse starts in "
            "mid-2018, so 2020 sits in the middle of it. 2025 had 1,937 posts (0.13% of 2011); Jan–Oct 2026 "
            "already has 2,994, the first year-over-year increase since 2011. The archive tracks the forum's "
            "statistics page closely (median monthly ratio 0.995), so this curve is not a crawl artefact."
        ),
    },
    {
        "title": "Every board lost at least 97.7% of its volume",
        "figure": {"path": "decline/board_retention.png", "crop": (0, 82, 1300, 774),
                   "caption": "analysis/out/decline/board_retention.png (cropped; 4 closed boards at 0% omitted) "
                              "· 2020–2026 monthly posts as % of 2010–2012"},
        "takeaways": [
            ("Nothing held up:",
             "even the best of the still-active boards, Add-Ons and Drama, kept only 1.1%."),
            ("Off Topic took over:",
             "its share of all posts rose from 47.4% (2010–2012) to 60.9% (2020–2026)."),
            ("Game boards emptied first:",
             "Games fell from 13.5% of all posts to 4.5% and kept just 0.2% of its volume."),
        ],
        "notes": (
            "Source: analysis/out/decline/report.md (section 2, board lifecycles). Retention is mean monthly "
            "posts in 2020-01…2026-10 divided by mean monthly posts in 2010–2012. Among the 10 boards still "
            "averaging at least 10 posts a month, Add-Ons and Drama kept 1.1%, General Discussion 1.0%, Off Topic "
            "0.9%, and Games only 0.2%; every board lost at least 97.7% of its volume. The tiny boards at the "
            "top of the chart (Game Modes 2.3%, Development 1.6%, Environment Files 1.2%) get 0.3 to 6.4 posts a "
            "month, so their ratios say little. Off Topic's share rose from "
            "47.4% to 60.9% (+13.5 points), Drama from 7.3% to 10.7%, General Discussion from 5.9% to 7.7%; Games "
            "fell from 13.5% to 4.5% (−9.0 points), and Clan Discussion and Forum Games each lost 2.6 points. "
            "Boards in the 'Off Topic' category carry 82.1% of 2020–2026 posts (76.8% in 2010–2012). The big "
            "boards peaked between 2010-03 and 2015-09 (12-month means) with a median half-life of 32 months."
        ),
    },
    {
        "title": "Sign-ups kept coming; posters did not",
        "layout": "stack",
        "figure": {"path": "decline/signups_vs_posters.png",
                   "grid": [[(0, 118, 2100, 640)], [(0, 1146, 2100, 1190)]], "row_gap": 0,
                   "caption": "analysis/out/decline/signups_vs_posters.png (top panel, with the shared year "
                              "axis) · monthly sign-ups (stats page) vs first-time posters, log scale"},
        "takeaways": [
            ("113,690 sign-ups",
             "from Jun 2020 to Oct 2026, and not one of those accounts ever posted."),
            ("New posters per sign-up:", "27.9% in 2010, ≤ 0.01% in every year 2021–2026."),
            ("Only 16,920 accounts posted,",
             "14.1% of the 119,775 members the forum lists. Bots are the likeliest reading."),
        ],
        "notes": (
            "Source: analysis/out/decline/report.md (key finding 8 and section 5). SMF hands out member ids in "
            "registration order. The highest account id that ever posted is 168049 (first post 2020-05-16); every "
            "later account has a larger id and none has an archived post. Over 2020-06…2026-10 the statistics "
            "page counts 113,690 sign-ups (mean 1,476 a month, max 3,741 in 2024-04); in those months only 11 "
            "accounts made their first post, all of them older accounts. First-time posters per sign-up were "
            "27.9% in 2010 and at most 0.01% in 2021–2026. Overall, 16,920 accounts appear as authors, 14.1% of "
            "the 119,775 current members; the stats page alone records 260,731 sign-ups since 2009-08, so at "
            "least 140,956 accounts were later removed. Mass non-posting sign-up is not new: 2013 had 79,559 "
            "sign-ups but only 1,023 new posters. That the sign-ups are bots is the most plausible reading but "
            "cannot be proven from posts."
        ),
    },
    {
        "title": "The reply network shrank but stayed connected",
        "layout": "stack",
        "figure": {"path": "quote_network/yearly_network.png", "crop": (0, 60, 2100, 578),
                   "caption": "analysis/out/quote_network/yearly_network.png (top row) · one quote graph per year"},
        "takeaways": [
            ("Quoting is how people replied:",
             "41.9% of posts quote another post; 99.0% of quotes stay in the thread."),
            ("4,293 members in 2010, 85 in 2026,",
             "yet every year's graph stays one connected piece (≥97.1%)."),
            ("Communities are eras:",
             "the 4 large communities post mainly in 2008–12, 2010–13, 2011–14 and 2013–17."),
        ],
        "notes": (
            "Source: analysis/out/quote_network/report.md. An edge means one member's post quotes another "
            "member's post through SMF's linked quote header. 3,989,910 of 9,532,570 posts (41.9%) quote at least "
            "once; 99.0% of quotes point into the same topic and the median quote answers a post 11 minutes old. "
            "The yearly graph peaked in 2010 at 4,293 members and 217,130 member pairs and had 85 members and 513 "
            "pairs in 2026. Each year the giant weakly connected component holds at least 97.1% of the members; "
            "density rose from 1.18e-02 to 7.18e-02 because the graph got small, while mean out-degree fell from "
            "50.6 to 6.0. Attention is concentrated: the top 1% of members receive 31.9% of all quotes (Gini "
            "0.893). Louvain community detection (resolution 1.0, modularity 0.346) finds 4 communities with at "
            "least 50 members; their posts cluster in 2008–2012 (5,485 members), 2010–2013 (2,834), 2011–2014 "
            "(2,062) and 2013–2017 (4,008): communities are cohorts of an era first and board cultures second."
        ),
    },
    {
        "title": "In the quiet years, the old guard wrote most posts",
        "figure": {"path": "cohorts/core_members.png",
                   "caption": "analysis/out/cohorts/core_members.png · core = posted in at least 10 different years"},
        "takeaways": [
            ("398 core members",
             "(2.4% of posters) wrote 55.0% of 2019–2026 posts and 95.0% of 2025's."),
            ("Half of each year's posts:",
             "142 members in 2011, 8 in 2026."),
            ("No new blood:",
             "only 4 members made their first post after 2020."),
        ],
        "notes": (
            "Source: analysis/out/cohorts/report.md (re-run with all 16,920 member profiles). A cohort is the "
            "calendar year of a member's first archived post; 16,919 "
            "members have a post dated on or after 2005-10-01. Core members posted in at least 10 distinct years: "
            "398 of them, 2.4% of posters, wrote 30.2% of all attributed posts, 55.0% of posts in the quiet years "
            "2019–2026 and 95.0% in 2025. The members who together wrote half of a year's posts numbered 142 in "
            "2011 and 8 in 2026; 43 members wrote half of all 2019–2026 posts. Only 4 members made their first "
            "post after 2020 (cohorts 2021–2026). Most members never stayed long: the Kaplan–Meier survival of "
            "'still posting' is S(1 year) = 0.332 and S(5 years) = 0.095 after the first post. From the "
            "profiles: the median lag from registration to first archived post is 2.7 days (38.0% within a "
            "day), and the archive holds 96.2% of the posts the profile counters report "
            "(9,530,255 of 9,903,254)."
        ),
    },
    {
        "title": "Each era has its own words, filtered at display time",
        "figure": {"path": "text_over_time/distinctive_terms_by_era.png",
                   "grid": [[(3, 100, 654, 524), (679, 100, 1330, 524)],
                            [(1355, 100, 2006, 524), (2031, 100, 2682, 524)]], "gap": 40,
                   "caption": "analysis/out/text_over_time/distinctive_terms_by_era.png (top 8 of 30 words "
                              "per era) · log-odds vs all other eras"},
        "takeaways": [
            ("From clans to Brickadia:",
             "clan, noob, v9 → pony, minecraft → literally, lmao, tbh → brickadia, biden, covid."),
            ("A word filter rewrites swearing:",
             "fuck → “forget”, shit → “stuff”, giving 30,352 “stuffty” and 22,098 “bullstuff”."),
            ("Style changed:",
             "posts with an emoticon fell from 16.7% (2008) to 2.0% (2017); all-lowercase rose from 9.6% to 44.2%."),
        ],
        "notes": (
            "Source: analysis/out/text_over_time/report.md. Words are ranked by a log-odds z-score with an "
            "informative Dirichlet prior (the 'Fightin' Words' method), each era against all others, on the "
            "posters' own text with quotes removed. 2005–2009: clan, noob, v9, retail, badspot; 2010–2012: pony, "
            "minecraft, derp, mlp; 2013–2019: literally, lmao, blf, tbh, discord; 2020–2026: brickadia, biden, "
            "covid, vaccine. The forum's censor is applied when a page is rendered, so the archive holds the "
            "filtered words: fuck becomes 'forget' and shit becomes 'stuff', leaving non-words like 'stuffty' "
            "(30,352), 'bullstuff' (22,098) and 'motherforgeter' (3,049). Literal swearing survives only where "
            "users split the word with BBCode, a trick that disappears after mid-2008. So 'forget', 'stuff' and "
            "'loving' partly count profanity. Style: emoticon posts fell from 16.7% (2008) to 2.0% (2017), "
            "all-lowercase posts rose from 9.6% (2009) to 44.2% (2018), and the median post stayed short, "
            "44–60 characters of own text in every year with at least 10,000 posts."
        ),
    },
]

LINK_ROT = {
    "title": "Only 60% of the links people shared still work",
    "figure": {"path": "link_domains/link_rot_by_year.png",
               "caption": "analysis/out/link_domains/link_rot_by_year.png · live check of 3,000 sampled links, "
                          "Nov 5, 2026"},
    "takeaways": [
        ("60.0% alive:",
         "of 3,000 sampled outbound links, 22.5% are dead and 11.9% are soft-404s (the page is gone)."),
        ("Older is deader:",
         "18.9% of links first posted in 2006 still work, against 78.3–85.3% of those from 2020–2024."),
        ("Image hosts suffered:",
         "44.3% alive, ImageShack 6.3%. Only 24.9% of dead links have a Wayback copy from near their posting date."),
    ],
    "notes": (
        "Source: analysis/out/link_domains/link_rot_report.md, with context from "
        "analysis/out/link_domains/report.md. Posts contain 684,085 outbound links to 41,408 hosts; YouTube "
        "(youtube.com + youtu.be) alone is 32.3% of them. We drew 143 distinct URLs per year first posted, "
        "2006–2026, 3,000 in all, and checked each live on Nov 5, 2026 (HEAD, then GET where needed; one "
        "request per domain at a time; YouTube and Twitter links also through their oEmbed endpoints). "
        "60.0% are alive (95% CI 58.2%–61.7%), 22.5% dead, 11.9% soft-404 (a 200 response but the content "
        "is gone, e.g. a removed YouTube video or a redirect to a homepage) and 5.6% blocked or indeterminate, "
        "counted as not alive; if the blocked ones behave like the rest the rate is 63.5%. Because every year "
        "has the same sample size, this is an average over link years, not over all links. By year: 18.9% "
        "of 2006 links work, 45.5% of 2010's, 65.0% of 2019's, 85.3% of 2021's and 70.4% of 2026's. Image "
        "hosts fare worst among big categories (44.3%; ImageShack 6.3%, Imgur 93.0%), shopping links worst "
        "overall (18.9%). Of a 500-URL subsample of the dead and soft-404 links (498 answered), the Wayback "
        "Machine has an HTTP-200 snapshot of 207 (41.6%, CI 37.3%–45.9%), but for only 124 (24.9%, CI "
        "21.3%–28.9%) is that snapshot within a year of when the link was posted, i.e. likely the content the "
        "poster meant; without YouTube, whose archived watch pages lack the video, 31.5% and 22.0%. "
        "'Alive' is an upper bound: a live server may now show different content than the one that was linked."
    ),
}

CAVEATS = {
    "title": "Caveats",
    "items": [
        ("Coverage is 98.8%, not 100%",
         "98.77% of posts and 98.14% of topics; only the 22 boards guests can see. The stats page starts in Aug 2009."),
        ("Clock times are forum-local",
         "Pages show the forum's own clock with no UTC offset; hours compare across eras, not with other sites."),
        ("A word filter shaped the text",
         "Swearing appears as “forget” and “stuff”; word counts inherit the filter."),
        ("Ads are excluded",
         "780,399 ad rows injected between posts are kept apart and never counted as posts."),
        ("Profiles are a Nov 2026 snapshot",
         "Only the 16,920 members who posted; post counters, ages and last-active dates are as of the crawl."),
    ],
    "notes": (
        "Coverage: the archive holds 9,532,581 of the 9,651,626 posts (98.77%) and 274,486 of the 279,675 "
        "topics (98.14%) the forum counts, from the 22 of 30 boards a guest can see; the statistics page only "
        "starts in 2009-08, so 968,069 earlier posts cannot be checked against it (analysis/out/integrity.md). "
        "Timestamps are as SMF rendered them to a logged-out crawler, without a UTC offset, so hour-of-day "
        "results are on the forum's clock (decline report, caveats). The display-time censor turns profanity "
        "into 'forget' and 'stuff' (text_over_time report). The 780,399 ad rows (is_ad=1) are stored but "
        "excluded from every analysis (integrity.md). The member-profile crawl is complete: all 16,920 "
        "profiles of members who posted were fetched with 0 failures (integrity.md, crawl state), not the "
        "rest of the 119,775 registered accounts. Profile fields are what the forum showed in Nov 2026 "
        "(self-reported age, current post counter, last-active date), so they describe members as they are "
        "now, not when they posted; the archive holds 96.2% of the posts those counters report "
        "(cohorts report, section 4). The deck's cohort findings use posting dates only."
    ),
}


# --------------------------------------------------------------------------- #
def update_hand_made(prs):
    s2, s4, s5 = prs.slides[1], prs.slides[3], prs.slides[4]

    set_text(shape(s2, "Label topics catalogued"), "topics archived")
    set_text(shape(s2, "Number posts parsed so far"), "9.53M")
    set_text(shape(s2, "Label posts parsed so far"), "posts archived")
    set_text(shape(s2, "Number members identified"), "16,920")
    set_text(shape(s2, "Label members identified"), "members who posted")
    set_text(shape(s2, "Tile caption"), "Final crawl, Nov 2026")
    s2.notes_slide.notes_text_frame.text = SLIDE2_NOTES

    set_text(shape(s4, "Callout label 1"), "posts in 2011, the peak year")
    set_text(shape(s4, "Callout label 2"), "posts in 2025 (the archive holds 1,937)")
    set_text(shape(s4, "Spam note"),
             "Sign-ups did not follow the posts: 23,991 in 2025, and no account created after May 2020 "
             "ever posted. Probably spam bots.")
    s4.notes_slide.notes_text_frame.text = SLIDE4_NOTES

    set_text(title_shape(s5), "Status: complete, no failures")
    chart = shape(s5, "Chart 0").chart
    cd = CategoryChartData()
    cd.categories = ["Fetched", "Remaining"]
    cd.add_series("Pages", (814235, 0))
    chart.replace_data(cd)
    # a complete ring: drop the slice borders so no seam shows at 12 o'clock
    for ln in chart._chartSpace.xpath(".//c:dPt/c:spPr/a:ln"):
        for child in list(ln):
            ln.remove(child)
        ln.append(ln.makeelement(qn("a:noFill"), {}))
    set_text(shape(s5, "Progress percent"), "100%")
    set_text(shape(s5, "Progress label"), "of pages fetched")
    set_text(shape(s5, "Progress caption"),
             "814,235 pages incl. 16,920 profiles; 0 failed, 19 gone. "
             "Archived: 98.77% of posts, 98.14% of topics.")
    set_text(shape(s5, "Lesson heading 3"), "The gaps are on the server")
    set_text(shape(s5, "Lesson text 3"),
             "274,370 topics match their listing exactly. Refetched short pages came back identical, "
             "so the ~738 missing posts are missing upstream.")
    s5.notes_slide.notes_text_frame.text = SLIDE5_NOTES


def drop_slides_after(prs, keep):
    sld_ids = prs.slides._sldIdLst
    for sld in list(sld_ids)[keep:]:
        prs.part.drop_rel(sld.get(qn("r:id")))
        sld_ids.remove(sld)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--deck", default=os.path.join(ROOT, "course", "blockland-forum-archive.pptx"))
    ap.add_argument("--out", help="write here instead of overwriting --deck")
    args = ap.parse_args()

    prs = Presentation(args.deck)
    drop_slides_after(prs, 5)
    update_hand_made(prs)
    tpl = {
        "layout_light": prs.slides[3].slide_layout,
        "layout_dark": prs.slides[4].slide_layout,
        "title": title_shape(prs.slides[3]),
        "dark_title": title_shape(prs.slides[4]),
        "sldnum": shape(prs.slides[3], "Slide Number Placeholder 0"),
        "dark_sldnum": shape(prs.slides[4], "Slide Number Placeholder 0"),
    }
    built_slide(prs, tpl, BUILT)
    for spec in FINDINGS:
        findings_slide(prs, tpl, spec)
    findings_slide(prs, tpl, LINK_ROT)
    caveats_slide(prs, tpl, CAVEATS)
    prs.save(args.out or args.deck)
    print(f"wrote {args.out or args.deck}: {len(prs.slides)} slides")


if __name__ == "__main__":
    main()
