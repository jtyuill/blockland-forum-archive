#!/usr/bin/env python3
"""Build the final presentation, course/blockland-forum-archive.pptx, from the analysis outputs.

The deck is styled after the classic "Blockland" SMF theme the forum used from about 2008 to
2018 (logo header, blue catbg bars, #6E94B7 title rows, #AFC6DB post cells, red board-index
cells). The theme's images and stylesheet are in course/theme/, fetched from the Wayback
Machine (see course/theme/README.md).

Every number on the slides is read from analysis/out/ (CSV) or the databases at build time;
slide figures are redrawn here at presentation size into course/slide_figs/.

    .venv/bin/python course/build_slides.py            # -> course/blockland-forum-archive.pptx
    .venv/bin/python course/build_slides.py --out x.pptx
"""
from __future__ import annotations

import argparse
import os
import re
import sqlite3

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.ticker import MaxNLocator  # noqa: E402
from PIL import Image  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.oxml.ns import qn  # noqa: E402
from pptx.util import Emu, Inches, Pt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "analysis", "out")
FIGS = os.path.join(ROOT, "course", "slide_figs")
THEME = os.path.join(ROOT, "course", "theme")
FORUM_DB = os.path.join(ROOT, "data", "forum.db")

# Colours of the classic Blockland theme (Themes/Blockland/style.css, hex without '#').
BORDER = "002C72"     # .tborder
TITLEBG = "6E94B7"    # .titlebg (column header rows)
WINDOWBG = "AFC6DB"   # .windowbg (post cells, stat cells)
QUOTE = "DEE7EF"      # .quote
LINK = "005177"       # a:link
HOVER = "CC3333"      # a:hover
RED = "FF0000"        # board-index icon cells
HR = "6394BD"         # .hrcolor
BLACK = "000000"
GREY = "444444"
WHITE = "FFFFFF"

FONT = "Verdana"
W, H = Inches(13.333), Inches(7.5)
X0, X1 = Inches(0.45), Inches(13.333 - 0.45)   # table left/right edge
TABLE_TOP = Inches(1.2)
TITLE_H = Inches(0.46)
HEAD_H = Inches(0.32)
TABLE_BOTTOM = Inches(6.9)
CRUMB_ROOT = "Blockland Forum"
CRUMB_PROJECT = "Excavating the Blockland Forums"


def c(hex_):
    return RGBColor.from_string(hex_)


def mc(hex_):
    return "#" + hex_


def csv(*parts, **kw):
    return pd.read_csv(os.path.join(OUT, *parts), **kw)


def gvs(*parts):
    return csv("game_vs_social", *parts)


def fmt(n, d=0):
    return f"{n:,.{d}f}"


def pct(x, d=1):
    return f"{100 * x:.{d}f}%"


def theme(name):
    return os.path.join(THEME, name)


# --------------------------------------------------------------------------- #
# Figures
# --------------------------------------------------------------------------- #
plt.rcParams.update({
    "font.family": ["Verdana", "DejaVu Sans"],
    "font.size": 14,
    "axes.titlesize": 15,
    "axes.labelsize": 14,
    "xtick.labelsize": 12,
    "ytick.labelsize": 12,
    "legend.fontsize": 12,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.edgecolor": mc(BORDER),
    "axes.labelcolor": mc(BLACK),
    "xtick.color": mc(BLACK),
    "ytick.color": mc(BLACK),
    "axes.grid": True,
    "grid.color": mc(QUOTE),
    "grid.linewidth": 1.0,
    "legend.frameon": True,
    "legend.edgecolor": mc(BORDER),
    "legend.fancybox": False,
    "savefig.dpi": 200,
    "figure.dpi": 100,
})
GAME, SOCIAL = LINK, HOVER
FUNCTION_WORDS = {"i", "it", "you", "oh", "my", "of", "their", "as", "the", "a", "to", "and", "is", "that",
                  "tho", "topic", "stupid", "god", "your", "me", "we", "they", "he", "she", "this", "was"}
EVENT_SHORT = {"greenlight": "Greenlight\nopens", "greenlit": "Greenlit", "steam_release": "Steam\nrelease",
               "brickadia_a4": "Brickadia\nalpha 4", "steam_required": "Steam\nrequired",
               "brickadia_ea": "Brickadia\nearly access"}


def save(fig, name):
    for ax in fig.axes:
        lo, hi = ax.get_xlim()
        if 1990 < lo < 2100 and 1990 < hi < 2100:  # year axes: whole years only
            ax.xaxis.set_major_locator(MaxNLocator(integer=True))
    os.makedirs(FIGS, exist_ok=True)
    path = os.path.join(FIGS, name)
    fig.savefig(path, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return path


def month_index(s):
    return pd.to_datetime(pd.Series(s) + "-01")


def fig_decline():
    m = csv("decline", "monthly.csv")
    m = m[m["month"] <= "2026-10"]
    x = month_index(m["month"])
    fig, ax = plt.subplots(figsize=(9, 5.2))
    ax.fill_between(x, m["posts"], color=mc(WINDOWBG), lw=0)
    ax.plot(x, m["posts"], color=mc(BORDER), lw=1.4)
    ax.set_yscale("log")
    ax.set_ylabel("posts per month (log scale)")
    peak = m.loc[m["posts"].idxmax()]
    ax.annotate(f"peak {peak['month']}: {fmt(peak['posts'])}", (month_index([peak["month"]])[0], peak["posts"]),
                xytext=(30, -4), textcoords="offset points", fontsize=13, color=mc(HOVER), fontweight="bold",
                arrowprops=dict(arrowstyle="-", color=mc(HOVER)))
    ax.set_xlim(x.min(), x.max())
    ax.set_ylim(80, 3e5)
    return save(fig, "decline.png")


def fig_coverage():
    m = csv("decline", "monthly.csv")
    m = m[(m["month"] >= "2009-09") & (m["month"] <= "2026-09")]
    fig, ax = plt.subplots(figsize=(9, 5.2))
    ax.plot(month_index(m["month"]), m["ratio_posts_archived_stats"], color=mc(BORDER), lw=1.4)
    ax.axhline(1, color=mc(HOVER), lw=1.2, ls="--")
    ax.set_ylim(0.8, 1.2)
    ax.set_ylabel("archived posts ÷ forum's own count")
    return save(fig, "coverage.png")


def fig_game_social():
    m = gvs("monthly_by_type.csv")
    m = m[(m["variant"] == "main") & m["type"].isin(["game", "social"])]
    tim = gvs("timing.csv")
    tim = tim[(tim["variant"] == "main") & (tim["metric"] == "posts")].set_index("type")
    ev = gvs("events.csv").set_index("key")
    fig, ax = plt.subplots(figsize=(9, 5.2))
    for typ, col in (("social", SOCIAL), ("game", GAME)):
        s = m[m["type"] == typ].set_index("month")["posts"]
        s = s[(s.index >= "2006-01") & (s.index <= "2026-10")]
        sm = s.rolling(12, center=True, min_periods=6).mean()
        ax.plot(month_index(sm.index), sm.values, color=mc(col), lw=2.4, label=f"{typ} boards")
        pk = tim.loc[typ, "peak_month_12mo"]
        ax.plot(month_index([pk]), [sm.loc[pk]], "o", color=mc(col), ms=9)
        ax.annotate(f"peak {pk}", (month_index([pk])[0], sm.loc[pk]), xytext=(8, 8),
                    textcoords="offset points", fontsize=13, color=mc(col), fontweight="bold")
    for key in ("steam_release", "steam_required"):
        x = pd.Timestamp(ev.loc[key, "date"])
        ax.axvline(x, color=mc(GREY), lw=1, ls=":")
        ax.text(x, 12, " " + EVENT_SHORT[key].replace("\n", " "), rotation=90, va="bottom", ha="right",
                fontsize=11, color=mc(GREY))
    ax.set_yscale("log")
    ax.set_ylim(8, 2e5)
    ax.set_ylabel("posts per month (12-month mean, log)")
    ax.legend(loc="upper right")
    return save(fig, "game_social.png")


def fig_events():
    w = gvs("event_windows.csv")
    w = w[w["metric"] == "posts"]
    keys = list(dict.fromkeys(w["event"]))
    fig, ax = plt.subplots(figsize=(9, 5.2))
    xs = np.arange(len(keys))
    for off, typ, col in ((-0.2, "game", GAME), (0.2, "social", SOCIAL)):
        v = [(w[(w["event"] == k) & (w["type"] == typ)]["after_vs_before"].iloc[0] - 1) * 100 for k in keys]
        ax.bar(xs + off, v, width=0.38, color=mc(col), label=f"{typ} boards")
    ax.axhline(0, color=mc(BLACK), lw=1)
    ax.set_xticks(xs, [EVENT_SHORT[k] for k in keys], fontsize=11)
    ax.set_ylabel("posts: 26 weeks after vs before (%)")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left")
    return save(fig, "events.png")


def fig_retention():
    r = csv("cohorts", "retention_matrix.csv").set_index("cohort")
    sizes = csv("cohorts", "cohort_summary.csv").set_index("cohort")["members"]
    r = r.loc[[k for k in r.index if sizes.get(k, 0) >= 100]]
    fig, ax = plt.subplots(figsize=(9, 5.4))
    cmap = matplotlib.colors.LinearSegmentedColormap.from_list("bl", ["#FFFFFF", mc(WINDOWBG), mc(BORDER)])
    im = ax.imshow(r.values * 100, aspect="auto", cmap=cmap, vmin=0, vmax=60)
    ax.set_xticks(range(len(r.columns))[::3], r.columns[::3])
    ax.set_yticks(range(len(r.index)), r.index)
    ax.set_xlabel("year")
    ax.set_ylabel("year of first post")
    ax.grid(False)
    cb = fig.colorbar(im, ax=ax, fraction=0.04, pad=0.02)
    cb.set_label("% of the group posting that year")
    return save(fig, "retention.png")


def fig_cohort_share():
    s = csv("cohorts", "posts_share_by_cohort.csv").set_index("year")
    s = s[s.index >= 2008]
    groups = {
        "2005–2008": [c_ for c_ in s.columns if int(c_) <= 2008],
        "2009–2010": [c_ for c_ in s.columns if 2009 <= int(c_) <= 2010],
        "2011–2012": [c_ for c_ in s.columns if 2011 <= int(c_) <= 2012],
        "2013–2016": [c_ for c_ in s.columns if 2013 <= int(c_) <= 2016],
        "2017 or later": [c_ for c_ in s.columns if int(c_) >= 2017],
    }
    cols = [BORDER, LINK, HR, WINDOWBG, HOVER]
    fig, ax = plt.subplots(figsize=(9, 5.2))
    bottom = np.zeros(len(s))
    for (lab, cs), col in zip(groups.items(), cols):
        v = s[cs].sum(axis=1).values * 100
        ax.bar(s.index, v, bottom=bottom, color=mc(col), label=lab, width=0.8)
        bottom += v
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of the year's posts")
    ax.legend(loc="upper left", bbox_to_anchor=(1, 1), title="first post in")
    ax.grid(axis="x", visible=False)
    return save(fig, "cohort_share.png")


def fig_network():
    y = csv("quote_network", "yearly_network.csv")
    y = y[y["year"] >= 2006]
    fig, ax = plt.subplots(figsize=(9, 5.2))
    ax.plot(y["year"], y["active_members"], "-o", color=mc(BORDER), lw=2, ms=5, label="active posters")
    ax.plot(y["year"], y["nodes"], "-o", color=mc(HR), lw=2, ms=5, label="members in quote network")
    ax.set_yscale("log")
    ax.set_ylabel("members (log scale)")
    ax2 = ax.twinx()
    ax2.plot(y["year"], y["giant_wcc_share"] * 100, "--", color=mc(HOVER), lw=2, label="% in largest connected group")
    ax2.set_ylim(0, 105)
    ax2.set_ylabel("% in largest connected group", color=mc(HOVER))
    ax2.grid(False)
    ax2.spines["right"].set_visible(True)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="lower left")
    return save(fig, "network.png")


def fig_concentration():
    k = csv("cohorts", "concentration_by_year.csv")
    k = k[k["year"] >= 2006]
    fig, ax = plt.subplots(figsize=(9, 5.2))
    ax.bar(k["year"], k["members_for_50pct"], color=mc(LINK), width=0.75)
    for yr, v in zip(k["year"], k["members_for_50pct"]):
        if yr in (2011, 2016, 2021, 2026) or v == k["members_for_50pct"].max():
            ax.text(yr, v, fmt(v), ha="center", va="bottom", fontsize=12, color=mc(BLACK))
    ax.set_ylabel("members who wrote half the year's posts")
    ax.grid(axis="x", visible=False)
    return save(fig, "concentration.png")


def fig_terms():
    t = csv("text_over_time", "distinctive_terms_by_era.csv")
    eras = list(dict.fromkeys(t["era"]))
    fig, axes = plt.subplots(1, len(eras), figsize=(12.5, 4.0))
    for ax, era, col in zip(axes, eras, [BORDER, LINK, HR, HOVER]):
        d = t[(t["era"] == era) & (t["rank"] >= 1) & ~t["term"].isin(FUNCTION_WORDS)]
        d = d.sort_values("rank").head(8).iloc[::-1]
        ax.barh(d["term"], d["z"], color=mc(col))
        ax.set_title(era, fontsize=15, fontweight="bold", color=mc(col))
        ax.set_xticks([])
        ax.grid(False)
        ax.spines["bottom"].set_visible(False)
        ax.tick_params(axis="y", labelsize=14, length=0)
    fig.tight_layout(w_pad=2)
    return save(fig, "terms.png")


def fig_signups():
    m = csv("decline", "signups_vs_posters_monthly.csv")
    m = m[(m["month"] >= "2012-01") & (m["month"] <= "2014-12")]
    x = month_index(m["month"])
    fig, ax = plt.subplots(figsize=(9, 5.2))
    ax.bar(x, m["new_members"], width=25, color=mc(HOVER), label="sign-ups (statistics page)")
    ax.plot(x, m["first_time_posters"], "-o", color=mc(BORDER), lw=2, ms=4, label="first-time posters (archive)")
    for date, lab in (("2013-12-16", "Steam release"), ("2014-02-02", "Steam buyers can register")):
        ax.axvline(pd.Timestamp(date), color=mc(GREY), lw=1, ls=":")
        ax.text(pd.Timestamp(date), 11800, lab + " ", rotation=90, va="top", ha="right", fontsize=11,
                color=mc(GREY))
    ax.set_ylabel("accounts per month")
    ax.xaxis.set_major_locator(mdates.MonthLocator(bymonth=(1, 7)))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left")
    return save(fig, "signups.png")


def fig_linkrot():
    r = csv("link_domains", "link_rot_by_year.csv")
    r = r[r["year"] != "ALL"].astype({"year": int})
    fig, ax = plt.subplots(figsize=(9, 5.2))
    ax.bar(r["year"], r["alive_rate"] * 100, color=mc(LINK), width=0.75)
    ax.errorbar(r["year"], r["alive_rate"] * 100,
                yerr=[(r["alive_rate"] - r["ci95_lo"]) * 100, (r["ci95_hi"] - r["alive_rate"]) * 100],
                fmt="none", ecolor=mc(HOVER), capsize=2, lw=1)
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of sampled links that still work")
    ax.set_xlabel("year the link was first posted")
    ax.grid(axis="x", visible=False)
    return save(fig, "linkrot.png")


def catbg_strip():
    """The theme's 144×26 catbg.gif tiled to slide width, so it can be stretched like the forum's bar."""
    path = os.path.join(FIGS, "catbg_wide.png")
    tile = Image.open(theme("catbg.gif")).convert("RGB")
    strip = Image.new("RGB", (tile.width * 20, tile.height))
    for i in range(20):
        strip.paste(tile, (i * tile.width, 0))
    os.makedirs(FIGS, exist_ok=True)
    strip.save(path)
    return path


# --------------------------------------------------------------------------- #
# Slide primitives: a forum page
# --------------------------------------------------------------------------- #
class Deck:
    def __init__(self, total):
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = W, H
        self.blank = self.prs.slide_layouts[6]
        self.n = 0
        self.total = total
        self.catbg = catbg_strip()

    def save(self, path):
        self.prs.save(path)

    # -- basic shapes ------------------------------------------------------ #
    @staticmethod
    def box(s, x, y, w, h, fill=None, line=None, width=1.0):
        sh = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, x, y, w, h)
        if fill:
            sh.fill.solid()
            sh.fill.fore_color.rgb = c(fill)
        else:
            sh.fill.background()
        if line:
            sh.line.color.rgb = c(line)
            sh.line.width = Pt(width)
        else:
            sh.line.fill.background()
        sh.shadow.inherit = False
        return sh

    @staticmethod
    def text(s, x, y, w, h, paras, anchor=MSO_ANCHOR.TOP, align=PP_ALIGN.LEFT, space_after=4, margin=0):
        """paras: list of paragraphs; a paragraph is a list of runs (text, size, color, bold)."""
        tb = s.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Emu(margin)
        for i, para in enumerate(paras):
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.alignment = align
            p.space_after = Pt(space_after)
            for txt, size, color, bold in para:
                r = p.add_run()
                r.text = txt
                f = r.font
                f.name = FONT
                f.size = Pt(size)
                f.color.rgb = c(color)
                f.bold = bool(bold)
        return tb

    def bullets(self, s, x, y, w, h, items, size=15, color=BLACK, gap=10):
        """One text box, one real bullet paragraph per item. An item is a string or (bold lead, text)."""
        pad = Inches(0.18)
        tb = s.shapes.add_textbox(x + pad, y + pad, w - 2 * pad, h - 2 * pad)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.margin_left = tf.margin_right = tf.margin_top = tf.margin_bottom = Emu(0)
        for i, item in enumerate(items):
            lead, body = item if isinstance(item, tuple) else ("", item)
            p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
            p.space_after = Pt(gap)
            pPr = p._p.get_or_add_pPr()
            pPr.set("marL", str(Emu(Inches(0.28))))
            pPr.set("indent", str(-Emu(Inches(0.28))))
            bu_font = pPr.makeelement(qn("a:buFont"), {"typeface": "Arial"})
            bu = pPr.makeelement(qn("a:buChar"), {"char": "•"})
            pPr.append(bu_font)
            pPr.append(bu)
            for txt, bold in ((lead + " " if lead else "", True), (body, False)):
                if not txt:
                    continue
                r = p.add_run()
                r.text = txt
                r.font.name, r.font.size, r.font.bold = FONT, Pt(size), bold
                r.font.color.rgb = c(color)
        return tb

    def picture(self, s, path, x, y, w, h):
        """Place a picture centred inside the box (x, y, w, h), keeping its aspect ratio."""
        with Image.open(path) as im:
            aspect = im.width / im.height
        if w / h > aspect:
            pw, ph = int(h * aspect), h
        else:
            pw, ph = w, int(w / aspect)
        return s.shapes.add_picture(path, x + (w - pw) // 2, y + (h - ph) // 2, pw, ph)

    # -- the forum page around every slide -------------------------------- #
    def page(self, crumb, title, notes=None):
        """Header box with the logo, link tree, and the catbg title bar of the main table.

        Returns the slide and the y coordinate where the table body starts.
        """
        s = self.prs.slides.add_slide(self.blank)
        self.n += 1
        # header: logo on the left, "Welcome, Guest" style text on the right, 1px #002C72 border
        hy, hh = Inches(0.18), Inches(0.62)
        self.box(s, X0, hy, X1 - X0, hh, WHITE, BORDER)
        s.shapes.add_picture(theme("smflogo.gif"), X0 + Emu(12700), hy + Emu(12700), height=hh - Emu(25400))
        self.text(s, X1 - Inches(4.6), hy + Inches(0.07), Inches(4.5), hh - Inches(0.1),
                  [[("Welcome, ", 10, BLACK, False), ("Guest", 10, BLACK, True),
                    (". Foundations of Digital Archaeology, UTK.", 10, BLACK, False)],
                   [("Jacob Yuill, Aidan Amphonephong, Larry Wang", 10, LINK, False)],
                   [("December 2026", 10, BLACK, False)]], space_after=0)
        # link tree
        ly = Inches(0.88)
        s.shapes.add_picture(theme("folder_open.gif"), X0, ly + Inches(0.04), height=Inches(0.16))
        crumbs = [CRUMB_ROOT, CRUMB_PROJECT] + ([crumb] if crumb else [])
        runs = []
        for i, part in enumerate(crumbs):
            runs.append((part, 11, BLACK, True))
            if i < len(crumbs) - 1:
                runs.append(("  »  ", 11, GREY, False))
        self.text(s, X0 + Inches(0.26), ly, Inches(12), Inches(0.26), [runs])
        # table frame and catbg title bar
        self.box(s, X0, TABLE_TOP, X1 - X0, TABLE_BOTTOM - TABLE_TOP, WHITE, BORDER)
        s.shapes.add_picture(self.catbg, X0, TABLE_TOP, X1 - X0, TITLE_H)
        self.text(s, X0 + Inches(0.15), TABLE_TOP, X1 - X0 - Inches(0.3), TITLE_H,
                  [[(title, 19, WHITE, True)]], anchor=MSO_ANCHOR.MIDDLE)
        # footer: page numbers the way SMF prints them, and a small credit line
        fy = TABLE_BOTTOM + Inches(0.08)
        self.text(s, X0, fy, Inches(3), Inches(0.3),
                  [[("Pages: ", 10, BLACK, True), (f"[{self.n}]", 10, BLACK, True),
                    (f" of {self.total}", 10, BLACK, False)]])
        self.text(s, X0, fy, X1 - X0, Inches(0.3),
                  [[("Excavating the Blockland Forums  |  data: forum.blockland.us, crawled Oct–Nov 2026",
                     9, GREY, False)]], align=PP_ALIGN.CENTER)
        if notes:
            s.notes_slide.notes_text_frame.text = notes
        return s, TABLE_TOP + TITLE_H

    def head_row(self, s, y, cols):
        """A .titlebg row: cols = [(x, w, label)]."""
        self.box(s, X0, y, X1 - X0, HEAD_H, TITLEBG)
        for x, w, label in cols:
            self.text(s, x + Inches(0.12), y, w - Inches(0.24), HEAD_H, [[(label, 12, WHITE, True)]],
                      anchor=MSO_ANCHOR.MIDDLE)
        return y + HEAD_H

    def figure_slide(self, crumb, title, fig, items, source, fig_label="Figure", size=15):
        """Two cells like a topic view: figure on white, findings in a #AFC6DB post cell."""
        s, y = self.page(crumb, title, "\n".join(i if isinstance(i, str) else f"{i[0]} {i[1]}" for i in items)
                         + f"\n\nSource: {source}")
        split = X0 + Inches(7.9)
        y = self.head_row(s, y, [(X0, split - X0, fig_label), (split, X1 - split, "Findings")])
        body_h = TABLE_BOTTOM - y
        self.box(s, split, y, X1 - split, body_h, WINDOWBG)
        self.box(s, split, y, Emu(12700), body_h, BORDER)
        src_h = Inches(0.32)
        self.picture(s, fig, X0 + Inches(0.12), y + Inches(0.1), split - X0 - Inches(0.24),
                     body_h - src_h - Inches(0.15))
        self.text(s, X0 + Inches(0.12), TABLE_BOTTOM - src_h, split - X0 - Inches(0.24), src_h,
                  [[("Source: ", 9, BLACK, True), (source, 9, GREY, False)]], anchor=MSO_ANCHOR.MIDDLE)
        self.bullets(s, split, y, X1 - split, body_h, items, size=size)
        return s

    def board_rows(self, s, y, rows, stat_label=None, title_size=15, desc_size=12, row_h=None):
        """Rows in the style of the board index: red icon cell, linked title and description,
        an optional stat cell on #AFC6DB. rows = [(title, description, stat or None)]."""
        icon_w = Inches(0.62)
        stat_w = Inches(2.2) if stat_label else 0
        row_h = row_h or (TABLE_BOTTOM - y) / len(rows)
        off = Image.open(theme("off.gif"))
        for i, (title, desc, stat) in enumerate(rows):
            ry = y + int(i * row_h)
            self.box(s, X0, ry, icon_w, int(row_h), RED, BORDER, 0.5)
            ih = Inches(0.3)
            s.shapes.add_picture(theme("off.gif"), X0 + (icon_w - ih) // 2, ry + (int(row_h) - ih) // 2,
                                 ih, int(ih * off.height / off.width))
            self.box(s, X0 + icon_w, ry, X1 - X0 - icon_w - stat_w, int(row_h), WHITE, BORDER, 0.5)
            self.text(s, X0 + icon_w + Inches(0.15), ry, X1 - X0 - icon_w - stat_w - Inches(0.3), int(row_h),
                      [[(title, title_size, LINK, True)], [(desc, desc_size, BLACK, False)]],
                      anchor=MSO_ANCHOR.MIDDLE, space_after=2)
            if stat_label:
                self.box(s, X1 - stat_w, ry, stat_w, int(row_h), WINDOWBG, BORDER, 0.5)
                self.text(s, X1 - stat_w, ry, stat_w, int(row_h), [[(stat, 13, BLACK, False)]],
                          anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER)


# --------------------------------------------------------------------------- #
# Data shared by several slides
# --------------------------------------------------------------------------- #
def facts():
    f = {}
    con = sqlite3.connect(f"file:{FORUM_DB}?mode=ro", uri=True)
    f["totals"] = dict(con.execute("SELECT key, value FROM forum_totals").fetchall())
    f["boards"] = pd.read_sql("SELECT id, name, topics, posts FROM boards", con)
    con.close()
    m = csv("decline", "monthly.csv")
    f["monthly"] = m
    f["yearly"] = m.assign(year=m["month"].str[:4].astype(int)).groupby("year")["posts"].sum()
    return f


# --------------------------------------------------------------------------- #
# Slides
# --------------------------------------------------------------------------- #
def slide_title(d, f):
    s, y = d.page(None, "Excavating the Blockland Forums")
    # the theme's button row
    bx, by, bh = X0, y + Inches(0.18), Inches(0.36)
    btns = ["home.gif", "help.gif", "search.gif", "login.gif", "register.gif"]
    widths = [Image.open(theme(b)).width / Image.open(theme(b)).height * bh for b in btns]
    bx = (W - int(sum(widths)) - Inches(0.1) * (len(btns) - 1)) // 2
    for b, w in zip(btns, widths):
        s.shapes.add_picture(theme(b), int(bx), by, int(w), bh)
        bx += int(w) + Inches(0.1)
    y = by + bh + Inches(0.2)
    d.text(s, X0 + Inches(0.3), y, X1 - X0 - Inches(0.6), Inches(1.2),
           [[("Rise, peak, and decline of a twenty-year game community", 24, BLACK, True)],
            [("Final project, Foundations of Digital Archaeology, University of Tennessee, Knoxville",
              14, GREY, False)]], align=PP_ALIGN.CENTER)
    y += Inches(1.15)
    y = d.head_row(s, y, [(X0, Inches(6), "Era"), (X1 - Inches(2.2), Inches(2.2), "Posts")])
    yr = f["yearly"]
    peak_lo, peak_hi = yr.loc[2010:2012].min() / 1e6, yr.loc[2010:2012].max() / 1e6
    eras = [("2005–2009", "Growth: the forum fills up", (2005, 2009)),
            ("2010–2012", f"Peak: {peak_lo:.2f}–{peak_hi:.2f} million posts a year", (2010, 2012)),
            ("2013–2019", "Decline", (2013, 2019)),
            ("2020–2026", "Quiet years: a few hundred posts a month", (2020, 2026))]
    rows = [(a, b, fmt(yr.loc[lo:hi].sum())) for a, b, (lo, hi) in eras]
    d.board_rows(s, y, rows, stat_label="Posts", title_size=15, desc_size=12)


def slide_about(d, f):
    t = f["totals"]
    items = [
        "Blockland is a brick-building PC game; forum.blockland.us has been its community forum since October 2005.",
        f"The forum's own counters: {fmt(int(t['total_posts']))} posts, {fmt(int(t['total_topics']))} topics, "
        f"{fmt(int(t['total_members']))} accounts.",
        "It is still online and readable without logging in, but almost no one posts any more.",
        "Goal: archive the public forum, then measure how activity grew, peaked and declined.",
    ]
    d.figure_slide("About the project", "About the project", fig_decline(), items,
                   "analysis/out/decline/monthly.csv", fig_label="Archived posts per month, 2005–2026")


def slide_questions(d):
    s, y = d.page("Research questions", "Research questions")
    y = d.head_row(s, y, [(X0, Inches(8), "Question"), (X1 - Inches(2.2), Inches(2.2), "Slides")])
    rows = [
        ("Q1. Game or social?", "Did the 2011 peak and the decline follow the game boards (Help, Add-Ons, "
         "Gallery, Suggestions) or the social boards (Off Topic, Drama, Forum Games)?", "7–8"),
        ("Q2. Who stayed?", "How long did members keep posting, grouped by the year of their first post? "
         "Were the 2019–2026 posters old members or newcomers?", "9–10"),
        ("Q3. How did conversations change?", "Using quotes as replies: how many people were active, how "
         "connected they were, and how much came from the top 1% of posters.", "11–12"),
        ("Oddity A. The 2013 sign-ups", "The statistics page records 79,559 sign-ups in 2013, while posting "
         "fell 35%. Real players or spam?", "13"),
        ("Oddity B. The missing boards", "The statistics page counts 30 boards; a logged-out visitor sees 22.",
         "14"),
    ]
    d.board_rows(s, y, rows, stat_label="Slides", desc_size=12)


def slide_method(d, f):
    s, y = d.page("Data collection", "Data collection")
    split = X0 + Inches(7.0)
    y = d.head_row(s, y, [(X0, split - X0, "How we crawled"), (split, X1 - split, "Totals")])
    items = [
        "Crawled 2026-10-20 to 2026-11-05 as a logged-out visitor: public pages only.",
        "The crawler names the course project in its user agent and makes at most 2 requests per second.",
        "Order: every board's topic list, then every page of every topic, then the profile of every "
        "member who posted.",
        "Every page is stored as served (gzipped HTML with a SHA-256), so the database can be rebuilt "
        "when a parser changes.",
        "780,399 \u201cAd Bot\u201d posts inserted for guests are flagged and excluded from all counts.",
    ]
    d.bullets(s, X0, y, split - X0, TABLE_BOTTOM - y, items, size=15)
    d.box(s, split, y, X1 - split, TABLE_BOTTOM - y, WINDOWBG)
    d.box(s, split, y, Emu(12700), TABLE_BOTTOM - y, BORDER)
    stats = [("Pages fetched", "814,235"), ("Failed fetches", "0"), ("Posts", "9,532,581"),
             ("Topics", "274,486"), ("Members who posted", "16,920"), ("HTML size (gzipped)", "6.2 GB")]
    rh = (TABLE_BOTTOM - y - Inches(0.3)) / len(stats)
    for i, (k, v) in enumerate(stats):
        ry = y + Inches(0.15) + int(i * rh)
        d.text(s, split + Inches(0.3), ry, Inches(2.6), int(rh), [[(k, 14, BLACK, False)]], anchor=MSO_ANCHOR.MIDDLE)
        d.text(s, split + Inches(2.8), ry, X1 - split - Inches(3.1), int(rh), [[(v, 20, LINK, True)]],
               anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.RIGHT)


def slide_coverage(d, f):
    t = f["totals"]
    lc = csv("live_check", "topics.csv")
    items = [
        f"Posts: 9,532,581 of {fmt(int(t['total_posts']))} (98.8%).",
        f"Topics: 274,486 of {fmt(int(t['total_topics']))} (98.1%); 274,370 match their board listing exactly.",
        "Pages that came back short were fetched again and returned the same posts.",
        f"Re-check on 2026-11-08: {len(lc)} random topics, {fmt(lc['archive_posts'].sum())} posts, all identical "
        "to the live site.",
        "The missing 1.2% is mostly on boards hidden from guests (slide 14).",
    ]
    d.figure_slide("Coverage", "How complete is the archive?", fig_coverage(), items,
                   "analysis/out/integrity.md, analysis/out/live_check/",
                   fig_label="Archived posts ÷ forum's own monthly count, 2009–2026", size=14)


def slide_decline(d, f):
    m, yr = f["monthly"], f["yearly"]
    peak = m.loc[m["posts"].idxmax()]
    segs = csv("decline", "segments.csv")
    four = segs[segs["model"].str.contains("k=4")].reset_index(drop=True)
    items = [
        f"Busiest month: {peak['month']} ({fmt(peak['posts'])} posts).",
        f"Busiest year: 2011 ({fmt(yr[2011])} posts).",
        f"Decline: about {four.loc[1, 'pct_change_per_year'] * 100:.0f}% per year until mid-2018, then about "
        f"{four.loc[2, 'pct_change_per_year'] * 100:.0f}% per year.",
        f"2025: {fmt(yr[2025])} posts, {pct(yr[2025] / yr[2011], 2)} of 2011.",
        f"2026 (to October): {fmt(yr[2026])} posts, the first yearly increase since 2011.",
    ]
    d.figure_slide("Overview", "Posts per month, 2005–2026", fig_decline(), items,
                   "analysis/out/decline/ (monthly.csv; segments.csv, 4-segment fit on log posts)",
                   fig_label="Archived posts per month (log scale)")


def slide_game_social(d):
    tim = gvs("timing.csv")
    tim = tim[(tim["variant"] == "main") & (tim["metric"] == "posts")].set_index("type")
    yb = gvs("yearly_by_type.csv")
    yoy = yb[(yb["variant"] == "main") & (yb["metric"] == "posts")].set_index(["type", "year"])["yoy"]
    gm, sm = tim.loc["game", "peak_month_12mo"], tim.loc["social", "peak_month_12mo"]
    items = [
        "Game boards: the 16 boards about Blockland. Social boards: the 5 boards of the forum's Off Topic category.",
        f"Game boards peaked in {gm}; social boards in {sm}.",
        f"2011 vs 2010: game boards {yoy[('game', 2011)] * 100:+.0f}%, social boards {yoy[('social', 2011)] * 100:+.0f}%.",
        "82% of 2011's posts were on social boards.",
        f"From 2013 both fell at about the same rate (2013: game {yoy[('game', 2013)] * 100:+.0f}%, "
        f"social {yoy[('social', 2013)] * 100:+.0f}%).",
    ]
    d.figure_slide("Q1. Game or social?", "Q1. The 2011 peak came from the social boards", fig_game_social(),
                   items, "analysis/out/game_vs_social/ (timing.csv, yearly_by_type.csv)",
                   fig_label="Posts per month by board type (12-month mean, log scale)", size=14)


def slide_events(d):
    w = gvs("event_windows.csv").set_index(["event", "type", "metric"])
    sv = gvs("survival_by_first_type.csv")
    sv = sv[sv["labelling"] == "main"].set_index("first_post_type")
    rel = w.loc[("steam_release", "game", "posts")]
    npg = w.loc[("steam_required", "game", "new posters")]
    nps = w.loc[("steam_required", "social", "new posters")]
    items = [
        "Steam release, 2013-12-16: posts rose "
        f"{(rel['after_vs_before'] - 1) * 100:.0f}% on both board types for six months, then kept falling.",
        f"Steam required to play online, 2020-05-20: first-time posters fell from "
        f"{int(npg['before_26w'] + nps['before_26w'])} to {int(npg['after_26w'] + nps['after_26w'])} in 26 weeks.",
        "No event raised game-board posting more than social-board posting.",
        f"Members whose first post was on a game board kept posting longer: median "
        f"{sv.loc['game', 'km_median_days']:.0f} days vs {sv.loc['social', 'km_median_days']:.0f}.",
    ]
    d.figure_slide("Q1. Game or social?", "Q1. Game events and posting", fig_events(), items,
                   "analysis/out/game_vs_social/event_windows.csv; dates from Development-board posts and brickadia.com",
                   fig_label="Change in posts, 26 weeks after vs 26 weeks before each event", size=14)


def slide_retention(d):
    summ = csv("cohorts", "cohort_summary.csv")
    km = csv("cohorts", "km_overall.csv")
    med = km.loc[km["S"] <= 0.5, "t_days"].iloc[0]
    s1y = km.loc[km["t_days"] <= 365, "S"].iloc[-1]
    big = summ[summ["members"] >= 100]
    items = [
        f"Median time from first to last post: {med:.0f} days.",
        f"{pct(s1y, 0)} of members were still posting one year after their first post.",
        f"In a typical group, {pct(big['retained_next_year'].median(), 0)} posted again the next calendar year.",
        f"Largest group: {fmt(big['members'].max())} members who first posted in "
        f"{int(big.loc[big['members'].idxmax(), 'cohort'])}.",
        "Only 4 members made their first post after 2020.",
    ]
    d.figure_slide("Q2. Who stayed?", "Q2. Most members posted for about three months", fig_retention(), items,
                   "analysis/out/cohorts/ (retention_matrix.csv, km_overall.csv; groups of ≥ 100 members)",
                   fig_label="Share of each group posting in each year")


def slide_core(d):
    core = csv("cohorts", "core_members_by_year.csv").set_index("year")
    s = csv("cohorts", "posts_share_by_cohort.csv").set_index("year")
    quiet = core.loc[2019:2026]
    q_share = quiet["core_posts"].sum() / quiet["posts"].sum()
    old = s.loc[2026, [c_ for c_ in s.columns if int(c_) <= 2012]].sum()
    new = s.loc[2026, [c_ for c_ in s.columns if int(c_) >= 2017]].sum()
    items = [
        "Core members: 398 members who posted in 10 or more different years.",
        f"They wrote {pct(q_share)} of 2019–2026 posts and {pct(core.loc[2026, 'core_post_share'])} of 2026 posts.",
        f"2026 posts by members who first posted by 2012: {pct(old)}.",
        f"2026 posts by members who first posted in 2017 or later: {pct(new)}.",
        "Answer: the last community is the old core, not newcomers.",
    ]
    d.figure_slide("Q2. Who stayed?", "Q2. Who wrote each year's posts", fig_cohort_share(), items,
                   "analysis/out/cohorts/ (posts_share_by_cohort.csv, core_members_by_year.csv)",
                   fig_label="Share of each year's posts, by year of the writer's first post")


def slide_network(d):
    y = csv("quote_network", "yearly_network.csv").set_index("year")
    peak = y["nodes"].idxmax()
    items = [
        "A quote of another post counts as a reply to that post's author.",
        "41.9% of all posts quote another post; 99.0% of quotes stay in the same thread.",
        f"Members in the yearly quote network: {fmt(y.loc[peak, 'nodes'])} in {peak}, "
        f"{fmt(y.loc[2026, 'nodes'])} in 2026.",
        f"Every year, at least {pct(y['giant_wcc_share'].min())} of them form one connected group.",
        "Median time to a quoted reply: 11 minutes overall; 5.4 hours in 2026.",
    ]
    d.figure_slide("Q3. How did conversations change?", "Q3. The reply network shrank but stayed connected",
                   fig_network(), items, "analysis/out/quote_network/ (yearly_network.csv)",
                   fig_label="Yearly quote network", size=14)


def slide_concentration(d):
    k = csv("cohorts", "concentration_by_year.csv").set_index("year")
    y = csv("quote_network", "yearly_network.csv").set_index("year")
    big = y[y["active_members"] >= 1000]
    items = [
        f"Half of 2011's posts came from {k.loc[2011, 'members_for_50pct']} members; half of 2026's from "
        f"{k.loc[2026, 'members_for_50pct']}.",
        f"Top 1% of posters: {pct(big['top1pct_posts_share'].min())}–{pct(big['top1pct_posts_share'].max())} "
        f"of posts in every year with ≥ 1,000 posters; {pct(y.loc[2026, 'top1pct_posts_share'])} in 2026 "
        "(one person).",
        f"Inequality of quotes received (Gini): {y.loc[2011, 'gini_quotes_received']:.2f} in 2011, "
        f"{y.loc[2026, 'gini_quotes_received']:.2f} in 2026.",
        "The late forum is a small group of regulars who all quote each other.",
    ]
    d.figure_slide("Q3. How did conversations change?", "Q3. How much came from a few heavy posters",
                   fig_concentration(), items,
                   "analysis/out/cohorts/concentration_by_year.csv; analysis/out/quote_network/yearly_network.csv",
                   fig_label="Members who wrote half of each year's posts", size=14)


def slide_signups(d):
    ind = csv("signups_2013", "indicators_by_group.csv").set_index(["group", "indicator"])
    ex = csv("signups_2013", "existence_by_group.csv").set_index("group")
    g, late = ind.loc["2013"], ind.loc["after last poster"]
    n = int(g.loc["zero posts", "n"])
    items = [
        f"Sampled {int(ex.loc['2013', 'sampled'])} accounts from 2013; {int(ex.loc['2013', 'missing_deleted'])} "
        f"were deleted; {n} still exist and never posted.",
        f"Of those {n}: {pct(g.loc['never logged in', 'share'], 0)} never logged in; "
        f"{int(g.loc['Blockland ID', 'k'])} has a Blockland game account linked; none has a website, "
        "signature or avatar.",
        f"{pct(g.loc['any bot-like name', 'share'], 0)} have generated-looking names (e.g. \u201cwire09plot\u201d).",
        "The wave started in February 2013, ten months before the Steam release.",
        f"Accounts made after the last poster: {pct(late.loc['never logged in', 'share'], 0)} never logged in, "
        "none posted.",
        "Answer: automated sign-ups, not new players.",
    ]
    d.figure_slide("Oddity A. The 2013 sign-ups", "Oddity A. The 2013 sign-ups were bots",
                   fig_signups(), items,
                   "analysis/out/signups_2013/ (700 random profiles fetched 2026-11-08; 95% CIs in the report)",
                   fig_label="Sign-ups per month and first-time posters, 2012–2014", size=13)


def slide_hidden(d, f):
    t = f["totals"]
    hidden_topics = int(t["total_topics"]) - int(f["boards"]["topics"].sum())
    hidden_posts = int(t["total_posts"]) - int(f["boards"]["posts"].sum())
    links = csv("hidden_boards", "non_public_board_links_summary.csv")
    named = []  # (board id, first link text that reads like a board name)
    for r in links[links["plausible_id"]].itertuples():
        for anchor in r.anchor_texts.split("; "):
            text = anchor.rsplit(" (", 1)[0]
            if re.fullmatch(r"[A-Z][a-z]+(?:[ ,&-]+[A-Z][a-z]*)*(?: board)?", text) and text != "Fixed":
                named.append((r.board_id, text))
                break
    probes = csv("hidden_boards", "board_probes.csv")
    n_probe = int((probes["role"] == "non-public id").sum())
    s, y = d.page("Oddity B. The missing boards", "Oddity B. Eight boards are hidden from logged-out visitors")
    split = X0 + Inches(7.9)
    y = d.head_row(s, y, [(X0, split - X0, "Findings"), (split, X1 - split, "Board names found in old links")])
    items = [
        f"Hidden: {int(t['total_boards']) - len(f['boards'])} boards, {fmt(hidden_topics)} topics, "
        f"{fmt(hidden_posts)} posts (1.3% of all posts).",
        f"All {n_probe} non-public board numbers from 1 to 60 return the same error page as a made-up number, "
        "so hidden and deleted boards look the same.",
        "Topic numbers: at least 49,160 missing ids are deleted topics; at most 4,935 are on hidden boards.",
        "Board 38 (\u201cFail Bin\u201d) received 71 of the 74 \u201cmoved to\u201d notices in the archive, "
        "the last in 2018.",
        "Their contents cannot be archived without logging in.",
    ]
    d.bullets(s, X0, y, split - X0, TABLE_BOTTOM - y, items, size=14)
    d.box(s, split, y, X1 - split, TABLE_BOTTOM - y, QUOTE)
    d.box(s, split, y, Emu(12700), TABLE_BOTTOM - y, BORDER)
    paras = [[(f"board {bid}   ", 13, GREY, True), (label, 15, LINK, True)] for bid, label in named[:7]]
    d.text(s, split + Inches(0.25), y + Inches(0.25), X1 - split - Inches(0.5), TABLE_BOTTOM - y - Inches(0.5),
           paras, space_after=12)
    s.notes_slide.notes_text_frame.text = "\n".join(items) + "\n\nSource: analysis/out/hidden_boards/"


def slide_terms(d):
    s, y = d.page("Other results", "Words used in each era")
    y = d.head_row(s, y, [(X0, X1 - X0, "Most distinctive words per era (log-odds vs all other years)")])
    d.picture(s, fig_terms(), X0 + Inches(0.15), y + Inches(0.1), X1 - X0 - Inches(0.3), Inches(3.05))
    by = y + Inches(3.2)
    d.box(s, X0, by, X1 - X0, TABLE_BOTTOM - by, WINDOWBG)
    items = [
        "Topics move from clans and game versions (v9, retail) to ponies and Minecraft, then to "
        "discord, and finally to the successor game Brickadia.",
        "The forum filters swear words when it displays posts (\u201cshit\u201d \u2192 \u201cstuff\u201d), "
        "so the archive contains 30,352 \u201cstuffty\u201d.",
        "Emoticons fell from 16.7% of posts (2008) to 2.0% (2017); all-lowercase posts rose from 9.6% (2009) "
        "to 44.2% (2018).",
    ]
    d.bullets(s, X0, by, X1 - X0, TABLE_BOTTOM - by, items, size=14, gap=6)
    s.notes_slide.notes_text_frame.text = "\n".join(items) + "\n\nSource: analysis/out/text_over_time/"


def slide_links(d):
    r = csv("link_domains", "link_rot_by_year.csv").set_index("year")
    tot = r.loc["ALL"]
    items = [
        f"Tested {fmt(tot['n'])} links shared in posts, sampled across years.",
        f"{pct(tot['alive_rate'])} still work.",
        f"Links first posted in 2006: {pct(r.loc['2006', 'alive_rate'])} still work.",
        "ImageShack links: 6% still work.",
        "The Wayback Machine has a copy of 41.6% of the dead links.",
    ]
    d.figure_slide("Other results", "Shared links that still work", fig_linkrot(), items,
                   "analysis/out/link_domains/link_rot_report.md (live check, November 2026)",
                   fig_label="% of sampled links that still work, by year first posted")


def slide_products(d):
    s, y = d.page("Products", "What the project produced")
    y = d.head_row(s, y, [(X0, Inches(8), "Product"), (X1 - Inches(2.2), Inches(2.2), "Location")])
    rows = [
        ("Archive database", "9.53 M posts, 274,486 topics, 16,920 member profiles, quotes, the forum's "
         "statistics page.", "data/forum.db"),
        ("Raw pages", "All 814,235 pages as served, gzipped, with SHA-256 checksums.", "data/raw/"),
        ("Exports", "Posts, quotes and ads as Parquet; boards, topics, members and statistics as CSV.",
         "data/exports/"),
        ("Browse, search and results website", "Read-only site: every board, topic and member, full-text search, "
         "and all reports.", "site/app.py"),
        ("Analyses and report", "One script and report per question; the final report with methods and "
         "coverage.", "analysis/, course/"),
    ]
    d.board_rows(s, y, rows, stat_label="Location", desc_size=12)


def slide_limits(d):
    s, y = d.page("Limitations", "Limitations")
    items = [
        "Logged-out view only: hidden boards and deleted posts (about 1.2% of the forum's count) are missing.",
        "Times are shown as the forum displays them: US Eastern time with daylight saving. Members lived "
        "in many time zones.",
        "Topics moved between boards are counted on the board where they are now.",
        "Profiles (post counts, last active dates) are as of the November 2026 crawl.",
        "An account is not a person: one person can have several accounts.",
        "The word filter changed post text before we saw it.",
        "34% of sampled 2013 accounts were deleted and cannot be examined.",
    ]
    d.box(s, X0, y, X1 - X0, TABLE_BOTTOM - y, WINDOWBG)
    d.bullets(s, X0 + Inches(0.15), y + Inches(0.1), X1 - X0 - Inches(0.3), TABLE_BOTTOM - y - Inches(0.2),
              items, size=16, gap=12)
    s.notes_slide.notes_text_frame.text = "\n".join(items)


def slide_summary(d):
    tim = gvs("timing.csv")
    tim = tim[(tim["variant"] == "main") & (tim["metric"] == "posts")].set_index("type")
    core = csv("cohorts", "core_members_by_year.csv").set_index("year")
    y = csv("quote_network", "yearly_network.csv").set_index("year")
    s, top = d.page("Summary", "Summary of findings")
    top = d.head_row(s, top, [(X0, Inches(8), "Question and answer")])
    rows = [
        ("Q1. Game or social?", f"Social. Game boards peaked in {tim.loc['game', 'peak_month_12mo']}, social boards "
         f"in {tim.loc['social', 'peak_month_12mo']}. After 2012 both declined together.", None),
        ("Q2. Who stayed?", "Most members posted for about three months. Members active in 10 or more years "
         f"wrote {pct(core.loc[2026, 'core_post_share'], 0)} of 2026 posts.", None),
        ("Q3. How did conversations change?", f"The quote network went from {fmt(y['nodes'].max())} to "
         f"{fmt(y.loc[2026, 'nodes'])} members but stayed one connected group.", None),
        ("Oddity A. 2013 sign-ups", "Bot registrations: almost none show any sign of a real player.", None),
        ("Oddity B. Missing boards", "8 boards (1.3% of posts) are closed to logged-out visitors.", None),
    ]
    d.board_rows(s, top, rows, desc_size=13)


SLIDES = 19


def build(out):
    f = facts()
    d = Deck(SLIDES)
    slide_title(d, f)
    slide_about(d, f)
    slide_questions(d)
    slide_method(d, f)
    slide_coverage(d, f)
    slide_decline(d, f)
    slide_game_social(d)
    slide_events(d)
    slide_retention(d)
    slide_core(d)
    slide_network(d)
    slide_concentration(d)
    slide_signups(d)
    slide_hidden(d, f)
    slide_terms(d)
    slide_links(d)
    slide_products(d)
    slide_limits(d)
    slide_summary(d)
    assert d.n == SLIDES, f"SLIDES is {SLIDES} but the deck has {d.n} slides"
    d.save(out)
    print(f"wrote {out}: {d.n} slides")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=os.path.join(ROOT, "course", "blockland-forum-archive.pptx"))
    build(ap.parse_args().out)


if __name__ == "__main__":
    main()
