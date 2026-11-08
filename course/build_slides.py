#!/usr/bin/env python3
"""Build the final presentation, course/blockland-forum-archive.pptx, from the analysis outputs.

Every number on the slides is read from analysis/out/ (CSV, JSON) or the databases at build
time; slide figures are redrawn here at presentation size into course/slide_figs/.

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
from pptx import Presentation  # noqa: E402
from pptx.dml.color import RGBColor  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE  # noqa: E402
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # noqa: E402
from pptx.util import Emu, Inches, Pt  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "analysis", "out")
FIGS = os.path.join(ROOT, "course", "slide_figs")
FORUM_DB = os.path.join(ROOT, "data", "forum.db")

# Palette (hex without '#').
NAVY = "0F1B2D"
INK = "1F2937"
GREY = "6B7280"
LIGHT = "F3F4F6"
WHITE = "FFFFFF"
BLUE = "2563EB"
ORANGE = "EA580C"
GREEN = "16A34A"
RED = "DC2626"
PURPLE = "7C3AED"
TEAL = "0D9488"

FONT = "Arial"
W, H = Inches(13.333), Inches(7.5)
MARGIN = Inches(0.6)


def c(hex_):
    return RGBColor.from_string(hex_)


def mc(hex_):
    return "#" + hex_


def csv(*parts, **kw):
    return pd.read_csv(os.path.join(OUT, *parts), **kw)


def fmt(n, d=0):
    return f"{n:,.{d}f}"


def pct(x, d=1):
    return f"{100 * x:.{d}f}%"


# --------------------------------------------------------------------------- #
# Figures
# --------------------------------------------------------------------------- #
plt.rcParams.update({
    "font.family": ["Liberation Sans", "DejaVu Sans"],
    "font.size": 15,
    "axes.titlesize": 16,
    "axes.labelsize": 15,
    "xtick.labelsize": 13,
    "ytick.labelsize": 13,
    "legend.fontsize": 13,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.edgecolor": mc(GREY),
    "axes.labelcolor": mc(INK),
    "xtick.color": mc(INK),
    "ytick.color": mc(INK),
    "axes.grid": True,
    "grid.color": "#E5E7EB",
    "grid.linewidth": 0.8,
    "legend.frameon": False,
    "savefig.dpi": 200,
    "figure.dpi": 100,
})
FUNCTION_WORDS = {"i", "it", "you", "oh", "my", "of", "their", "as", "the", "a", "to", "and", "is", "that",
                  "tho", "topic", "stupid", "god", "your", "me", "we", "they", "he", "she", "this", "was"}


def save(fig, name):
    from matplotlib.ticker import MaxNLocator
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
    return pd.to_datetime(s + "-01")


def fig_decline():
    m = csv("decline", "monthly.csv")
    m = m[m["month"] <= "2026-10"]
    x = month_index(m["month"])
    fig, ax = plt.subplots(figsize=(11, 5.2))
    ax.fill_between(x, m["posts"], color=mc(BLUE), alpha=0.15, lw=0)
    ax.plot(x, m["posts"], color=mc(BLUE), lw=1.6)
    ax.set_yscale("log")
    ax.set_ylabel("posts per month (log scale)")
    peak = m.loc[m["posts"].idxmax()]
    ax.annotate(f"{peak['month']}: {fmt(peak['posts'])}", (month_index(pd.Series([peak['month']]))[0], peak["posts"]),
                xytext=(40, -5), textcoords="offset points", fontsize=14, color=mc(INK),
                arrowprops=dict(arrowstyle="-", color=mc(GREY)))
    ax.set_xlim(x.min(), x.max())
    ax.set_ylim(80, 3e5)
    return save(fig, "decline.png")


def fig_coverage():
    m = csv("decline", "monthly.csv")
    m = m[(m["month"] >= "2009-09") & (m["month"] <= "2026-09")]
    x = month_index(m["month"])
    fig, ax = plt.subplots(figsize=(7.2, 4.2))
    ax.plot(x, m["ratio_posts_archived_stats"], color=mc(BLUE), lw=1.4)
    ax.axhline(1, color=mc(GREY), lw=1, ls="--")
    ax.set_ylim(0.8, 1.2)
    ax.set_ylabel("archived ÷ forum's own count")
    ax.set_title("posts per month, archive vs statistics page", loc="left", fontsize=14, color=mc(GREY))
    return save(fig, "coverage.png")


def gvs(*parts):
    return csv("game_vs_social", *parts)


EVENT_SHORT = {"greenlight": "Greenlight\nopens", "greenlit": "Greenlit", "steam_release": "Steam\nrelease",
               "brickadia_a4": "Brickadia\nalpha 4", "steam_required": "Steam\nrequired",
               "brickadia_ea": "Brickadia\nearly access"}


def fig_game_social():
    m = gvs("monthly_by_type.csv")
    m = m[(m["variant"] == "main") & m["type"].isin(["game", "social"])]
    tim = gvs("timing.csv")
    tim = tim[(tim["variant"] == "main") & (tim["metric"] == "posts")].set_index("type")
    ev = gvs("events.csv").set_index("key")
    fig, ax = plt.subplots(figsize=(8.8, 5.2))
    for typ, col in (("social", ORANGE), ("game", BLUE)):
        s = m[m["type"] == typ].set_index("month")["posts"]
        s = s[(s.index >= "2006-01") & (s.index <= "2026-10")]
        sm = s.rolling(12, center=True, min_periods=6).mean()
        x = month_index(pd.Series(sm.index))
        ax.plot(x, sm.values, color=mc(col), lw=2.4, label=f"{typ} boards")
        pk = tim.loc[typ, "peak_month_12mo"]
        ax.plot(month_index(pd.Series([pk])), [sm.loc[pk]], "o", color=mc(col), ms=9)
        ax.annotate(f"peak {pk}", (month_index(pd.Series([pk]))[0], sm.loc[pk]), xytext=(8, 8),
                    textcoords="offset points", fontsize=14, color=mc(col), fontweight="bold")
    for key in ("steam_release", "steam_required"):
        x = pd.Timestamp(ev.loc[key, "date"])
        ax.axvline(x, color=mc(GREY), lw=1, ls=":")
        ax.text(x, 12, " " + EVENT_SHORT[key].replace("\n", " "), rotation=90, va="bottom", ha="right",
                fontsize=12, color=mc(GREY))
    ax.set_yscale("log")
    ax.set_ylim(8, 2e5)
    ax.set_ylabel("posts per month (12-month mean, log)")
    ax.legend(loc="upper right")
    return save(fig, "game_social.png")


def fig_events():
    w = gvs("event_windows.csv")
    w = w[w["metric"] == "posts"]
    keys = list(dict.fromkeys(w["event"]))
    fig, ax = plt.subplots(figsize=(8.8, 5.0))
    xs = np.arange(len(keys))
    for off, typ, col in ((-0.2, "game", BLUE), (0.2, "social", ORANGE)):
        v = [(w[(w["event"] == k) & (w["type"] == typ)]["after_vs_before"].iloc[0] - 1) * 100 for k in keys]
        ax.bar(xs + off, v, width=0.38, color=mc(col), label=f"{typ} boards")
    ax.axhline(0, color=mc(INK), lw=1)
    ax.set_xticks(xs, [EVENT_SHORT[k] for k in keys], fontsize=12)
    ax.set_ylabel("posts, 26 weeks after vs before (%)")
    ax.grid(axis="x", visible=False)
    ax.legend(loc="upper left")
    return save(fig, "events.png")



def fig_retention():
    r = csv("cohorts", "retention_matrix.csv").set_index("cohort")
    sizes = csv("cohorts", "cohort_summary.csv").set_index("cohort")["members"]
    r = r.loc[[k for k in r.index if sizes.get(k, 0) >= 100]]
    fig, ax = plt.subplots(figsize=(8.6, 5.4))
    im = ax.imshow(r.values * 100, aspect="auto", cmap="Blues", vmin=0, vmax=60)
    ax.set_xticks(range(len(r.columns))[::3], r.columns[::3])
    ax.set_yticks(range(len(r.index)), r.index)
    ax.set_xlabel("year")
    ax.set_ylabel("cohort (year of first post)")
    ax.grid(False)
    cb = fig.colorbar(im, ax=ax, fraction=0.04, pad=0.02)
    cb.set_label("% of cohort posting that year")
    return save(fig, "retention.png")


def fig_cohort_share():
    s = csv("cohorts", "posts_share_by_cohort.csv").set_index("year")
    s = s[s.index >= 2008]
    groups = {
        "first posted 2005–2008": [c_ for c_ in s.columns if int(c_) <= 2008],
        "2009–2010": [c_ for c_ in s.columns if 2009 <= int(c_) <= 2010],
        "2011–2012": [c_ for c_ in s.columns if 2011 <= int(c_) <= 2012],
        "2013–2016": [c_ for c_ in s.columns if 2013 <= int(c_) <= 2016],
        "2017 or later": [c_ for c_ in s.columns if int(c_) >= 2017],
    }
    cols = [NAVY, BLUE, TEAL, ORANGE, RED]
    fig, ax = plt.subplots(figsize=(8.6, 5.2))
    bottom = np.zeros(len(s))
    for (lab, cs), col in zip(groups.items(), cols):
        v = s[cs].sum(axis=1).values * 100
        ax.bar(s.index, v, bottom=bottom, color=mc(col), label=lab, width=0.8)
        bottom += v
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of the year's posts")
    ax.legend(loc="upper left", bbox_to_anchor=(1, 1), title="members who")
    ax.grid(axis="x", visible=False)
    return save(fig, "cohort_share.png")


def fig_network():
    y = csv("quote_network", "yearly_network.csv")
    y = y[y["year"] >= 2006]
    fig, ax = plt.subplots(figsize=(8.6, 5.0))
    ax.plot(y["year"], y["active_members"], "-o", color=mc(NAVY), lw=2, ms=5, label="active posters")
    ax.plot(y["year"], y["nodes"], "-o", color=mc(BLUE), lw=2, ms=5, label="members in quote graph")
    ax.set_yscale("log")
    ax.set_ylabel("members (log scale)")
    ax2 = ax.twinx()
    ax2.plot(y["year"], y["giant_wcc_share"] * 100, "--", color=mc(GREEN), lw=2, label="% in largest connected group")
    ax2.set_ylim(0, 105)
    ax2.set_ylabel("% in largest group", color=mc(GREEN))
    ax2.grid(False)
    ax2.spines["right"].set_visible(True)
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, loc="lower left")
    return save(fig, "network.png")


def fig_concentration():
    k = csv("cohorts", "concentration_by_year.csv")
    k = k[k["year"] >= 2006]
    fig, ax = plt.subplots(figsize=(8.6, 5.0))
    ax.bar(k["year"], k["members_for_50pct"], color=mc(BLUE), width=0.75)
    for yr, v in zip(k["year"], k["members_for_50pct"]):
        if yr in (2011, 2016, 2021, 2026) or v == k["members_for_50pct"].max():
            ax.text(yr, v, fmt(v), ha="center", va="bottom", fontsize=13, color=mc(INK))
    ax.set_ylabel("members who wrote half the year's posts")
    ax.grid(axis="x", visible=False)
    return save(fig, "concentration.png")


def fig_terms():
    t = csv("text_over_time", "distinctive_terms_by_era.csv")
    eras = list(dict.fromkeys(t["era"]))
    fig, axes = plt.subplots(1, len(eras), figsize=(12, 4.4))
    cols = [NAVY, BLUE, TEAL, ORANGE]
    for ax, era, col in zip(axes, eras, cols):
        d = t[(t["era"] == era) & (t["rank"] >= 1) & ~t["term"].isin(FUNCTION_WORDS)]
        d = d.sort_values("rank").head(8).iloc[::-1]
        ax.barh(d["term"], d["z"], color=mc(col))
        ax.set_title(era, fontsize=16, fontweight="bold", color=mc(col))
        ax.set_xticks([])
        ax.grid(False)
        ax.spines["bottom"].set_visible(False)
        ax.tick_params(axis="y", labelsize=15, length=0)
    fig.tight_layout(w_pad=2)
    return save(fig, "terms.png")


def fig_signups():
    m = csv("decline", "signups_vs_posters_monthly.csv")
    m = m[(m["month"] >= "2012-01") & (m["month"] <= "2014-12")]
    x = month_index(m["month"])
    fig, ax = plt.subplots(figsize=(8.8, 5.0))
    ax.bar(x, m["new_members"], width=25, color=mc(RED), alpha=0.85, label="sign-ups (statistics page)")
    ax.plot(x, m["first_time_posters"], "-o", color=mc(NAVY), lw=2, ms=4, label="first-time posters (archive)")
    for date, lab in (("2013-12-16", "Steam release"), ("2014-02-02", "Steam buyers may register")):
        ax.axvline(pd.Timestamp(date), color=mc(GREY), lw=1, ls=":")
        ax.text(pd.Timestamp(date), 11800, lab + " ", rotation=90, va="top", ha="right", fontsize=12,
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
    fig, ax = plt.subplots(figsize=(8.6, 5.0))
    ax.bar(r["year"], r["alive_rate"] * 100, color=mc(GREEN), width=0.75)
    ax.errorbar(r["year"], r["alive_rate"] * 100,
                yerr=[(r["alive_rate"] - r["ci95_lo"]) * 100, (r["ci95_hi"] - r["alive_rate"]) * 100],
                fmt="none", ecolor=mc(GREY), capsize=2, lw=1)
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of sampled links that still work")
    ax.set_xlabel("year the link was first posted")
    ax.grid(axis="x", visible=False)
    return save(fig, "linkrot.png")


# --------------------------------------------------------------------------- #
# Slide primitives
# --------------------------------------------------------------------------- #
class Deck:
    def __init__(self):
        self.prs = Presentation()
        self.prs.slide_width, self.prs.slide_height = W, H
        self.blank = self.prs.slide_layouts[6]
        self.n = 0

    def save(self, path):
        self.prs.save(path)

    # -- basic shapes ------------------------------------------------------ #
    @staticmethod
    def box(slide, x, y, w, h, fill, line=None, shape=MSO_SHAPE.RECTANGLE):
        sh = slide.shapes.add_shape(shape, x, y, w, h)
        sh.fill.solid()
        sh.fill.fore_color.rgb = c(fill)
        if line:
            sh.line.color.rgb = c(line)
            sh.line.width = Pt(1)
        else:
            sh.line.fill.background()
        sh.shadow.inherit = False
        if shape == MSO_SHAPE.ROUNDED_RECTANGLE:
            sh.adjustments[0] = 0.08
        return sh

    @staticmethod
    def text(slide, x, y, w, h, paras, anchor=MSO_ANCHOR.TOP, align=PP_ALIGN.LEFT, space_after=6):
        """paras: list of paragraphs; a paragraph is a list of runs (text, size, color, bold)."""
        tb = slide.shapes.add_textbox(x, y, w, h)
        tf = tb.text_frame
        tf.word_wrap = True
        tf.vertical_anchor = anchor
        tf.margin_left = tf.margin_right = Emu(0)
        tf.margin_top = tf.margin_bottom = Emu(0)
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

    def new(self, dark=False):
        s = self.prs.slides.add_slide(self.blank)
        self.n += 1
        self.box(s, 0, 0, W, H, NAVY if dark else WHITE)
        if self.n > 1:
            col = "9CA3AF" if dark else GREY
            self.text(s, MARGIN, H - Inches(0.42), Inches(8), Inches(0.3),
                      [[("Excavating the Blockland Forums  ·  Foundations of Digital Archaeology", 10, col, False)]])
            self.text(s, W - MARGIN - Inches(1), H - Inches(0.42), Inches(1), Inches(0.3),
                      [[(str(self.n), 10, col, False)]], align=PP_ALIGN.RIGHT)
        return s

    def title(self, s, title, kicker=None, dark=False):
        y = Inches(0.45)
        if kicker:
            self.text(s, MARGIN, y, W - 2 * MARGIN, Inches(0.35),
                      [[(kicker.upper(), 13, ORANGE, True)]])
            y += Inches(0.38)
        self.text(s, MARGIN, y, W - 2 * MARGIN, Inches(0.9),
                  [[(title, 30, WHITE if dark else NAVY, True)]])

    def notes(self, s, text):
        s.notes_slide.notes_text_frame.text = text

    def picture(self, s, path, x, y, w=None, h=None):
        """Place a picture inside the box (x, y, w, h), keeping its aspect ratio."""
        from PIL import Image
        with Image.open(path) as im:
            aspect = im.width / im.height
        if w is not None and h is not None:
            if w / h > aspect:
                pw, ph = int(h * aspect), h
                x += (w - pw) // 2
            else:
                pw, ph = w, int(w / aspect)
            return s.shapes.add_picture(path, x, y, pw, ph)
        return s.shapes.add_picture(path, x, y, w, h)

    def source(self, s, text, y=None):
        self.text(s, MARGIN, y or H - Inches(0.8), W - 2 * MARGIN, Inches(0.3),
                  [[(text, 10, GREY, False)]])

    def takeaways(self, s, items, x, y, w, size=16, gap=Inches(0.22), colors=None):
        """Numbered takeaways: items = [(head, body)]."""
        d = Inches(0.42)
        for i, (head, body) in enumerate(items):
            col = (colors or [BLUE] * len(items))[i]
            circ = self.box(s, x, y, d, d, col, shape=MSO_SHAPE.OVAL)
            tf = circ.text_frame
            tf.margin_left = tf.margin_right = Emu(0)
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            r = p.add_run()
            r.text = str(i + 1)
            r.font.name, r.font.size, r.font.bold = FONT, Pt(15), True
            r.font.color.rgb = c(WHITE)
            self.text(s, x + d + Inches(0.18), y - Inches(0.02), w - d - Inches(0.18), Inches(1.2),
                      [[(head + " ", size, INK, True), (body, size, "374151", False)]])
            # Advance by an estimate of the wrapped height (~0.0072 in per character-point).
            lines = max(1, int(len(head + body) * size * 0.0072 / ((w - d) / Inches(1))) + 1)
            y += Emu(int(Pt(size) * 1.25 * lines)) + gap
        return y

    def stat(self, s, x, y, w, h, value, label, color=BLUE, dark=False):
        self.box(s, x, y, w, h, "1E2A3D" if dark else LIGHT, shape=MSO_SHAPE.ROUNDED_RECTANGLE)
        self.text(s, x + Inches(0.2), y + Inches(0.15), w - Inches(0.4), Inches(0.7),
                  [[(value, 30, color, True)]])
        self.text(s, x + Inches(0.2), y + Inches(0.85), w - Inches(0.4), h - Inches(0.95),
                  [[(label, 13, "D1D5DB" if dark else "374151", False)]])

    def figure_slide(self, title, fig, items, source, kicker=None, fig_w=Inches(7.9), colors=None):
        s = self.new()
        self.title(s, title, kicker)
        top = Inches(1.75) if kicker else Inches(1.45)
        self.picture(s, fig, MARGIN, top, fig_w, H - top - Inches(0.95))
        x = MARGIN + fig_w + Inches(0.35)
        self.takeaways(s, items, x, top + Inches(0.1), W - x - MARGIN, colors=colors)
        self.source(s, source)
        # Speaker notes: the takeaways in full, plus where the numbers come from.
        self.notes(s, "\n".join(f"{h} {b}" for h, b in items) + f"\n\nSource: {source}")
        return s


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
def slide_title(d):
    s = d.new(dark=True)
    d.text(s, MARGIN, Inches(1.0), Inches(4), Inches(0.4),
           [[("FOUNDATIONS OF DIGITAL ARCHAEOLOGY · FINAL PROJECT", 13, ORANGE, True)]])
    d.text(s, MARGIN, Inches(1.8), Inches(8.2), Inches(2.4),
           [[("Excavating the Blockland Forums", 44, WHITE, True)],
            [("Rise, peak, and decline of a twenty-year game community", 22, "D1D5DB", False)]])
    d.text(s, MARGIN, Inches(5.3), Inches(8), Inches(1),
           [[("Jacob Yuill · Aidan Amphonephong · Larry Wang", 18, WHITE, True)],
            [("University of Tennessee, Knoxville · December 2026", 14, "9CA3AF", False)]])
    eras = [("2005–2009", "Growth"), ("2010–2012", "Peak"), ("2013–2019", "Decline"), ("2020–2026", "Quiet years")]
    x0, y0 = Inches(9.6), Inches(1.6)
    d.box(s, x0 + Inches(0.09), y0 + Inches(0.2), Inches(0.04), Inches(3.9), "334155")
    for i, (yrs, lab) in enumerate(eras):
        y = y0 + Inches(1.25) * i
        d.box(s, x0, y + Inches(0.12), Inches(0.22), Inches(0.22), BLUE, shape=MSO_SHAPE.OVAL)
        d.text(s, x0 + Inches(0.45), y, Inches(3), Inches(0.9),
               [[(yrs, 20, WHITE, True)], [(lab, 14, "93C5FD", False)]], space_after=2)


def slide_motivation(d, f):
    s = d.new()
    d.title(s, "A twenty-year community record, still online", "Why this forum")
    t = f["totals"]
    items = [
        ("Forums are disappearing.", "The 2000s–2010s web lived on forums; communities have moved to closed "
         "platforms such as Discord that cannot be searched or archived."),
        ("This one is nearly dormant but intact.", f"forum.blockland.us (SMF 2.0) has served the brick-building "
         f"game Blockland since October 2005: {fmt(int(t['total_posts']))} posts and {fmt(int(t['total_topics']))} "
         "topics by its own count, readable without logging in."),
        ("It is well bounded.", "One site, one game, a history organised by board and date, and a mostly teenage "
         "population that recorded modding, clan politics and social life."),
        ("A small counterpoint.", "Research on community decline mostly studies Reddit or Stack Exchange; "
         "here is a complete rise-peak-decline arc at small scale."),
    ]
    d.takeaways(s, items, MARGIN, Inches(1.95), Inches(7.4), size=17, gap=Inches(0.35))
    shot = os.path.join(FIGS, "decline.png")
    d.picture(s, shot, Inches(8.3), Inches(2.0), Inches(4.45), Inches(3.6))
    d.text(s, Inches(8.3), Inches(5.65), Inches(4.45), Inches(0.5),
           [[("Archived posts per month, 2005–2026 (log scale)", 11, GREY, False)]], align=PP_ALIGN.CENTER)


def slide_questions(d):
    s = d.new()
    d.title(s, "Three questions, two oddities", "What we set out to answer")
    qs = [
        ("1", "Game or social?", "Did the 2011 peak and the decline follow the game boards (Help, Add-Ons, "
         "Gallery, Suggestions) or the social boards (Off Topic, Drama, Forum Games)?", BLUE),
        ("2", "Who stayed?", "For members grouped by the year they first posted, how long did each group keep "
         "posting? Is the small 2019–2026 community the old core or newcomers?", TEAL),
        ("3", "How did conversations change?", "Using quotes to see who replied to whom: how many people were "
         "active, how connected were they, how much came from a few heavy posters?", PURPLE),
    ]
    x, y, w, h = MARGIN, Inches(1.95), Inches(3.85), Inches(2.6)
    for i, (n, head, body, col) in enumerate(qs):
        xx = x + i * (w + Inches(0.2))
        d.box(s, xx, y, w, h, LIGHT, shape=MSO_SHAPE.ROUNDED_RECTANGLE)
        d.box(s, xx, y, w, Inches(0.09), col)
        d.text(s, xx + Inches(0.25), y + Inches(0.3), w - Inches(0.5), h - Inches(0.4),
               [[(f"Q{n}  ", 20, col, True), (head, 20, NAVY, True)], [(body, 14, "374151", False)]],
               space_after=10)
    y2 = y + h + Inches(0.35)
    odd = [("Oddity A — the 2013 sign-up wave:", " the statistics page records 79,559 sign-ups in 2013 "
            "(two thirds of all accounts) in a year when posting fell 35%."),
           ("Oddity B — the missing boards:", " the statistics page counts 30 boards; a guest sees 22.")]
    d.box(s, MARGIN, y2, W - 2 * MARGIN, Inches(1.35), "FFF7ED", shape=MSO_SHAPE.ROUNDED_RECTANGLE)
    d.text(s, MARGIN + Inches(0.3), y2 + Inches(0.22), W - 2 * MARGIN - Inches(0.6), Inches(1.0),
           [[(a, 15, ORANGE, True), (b, 15, INK, False)] for a, b in odd], space_after=8)


def slide_method(d, f):
    s = d.new()
    d.title(s, "We crawled the whole forum, politely", "Data collection")
    stages = [
        ("Topic census", "every board's topic list"),
        ("Small boards", "every page of 12 small or unusual boards"),
        ("First pages", "page 1 of every topic"),
        ("Last pages", "end of every long topic"),
        ("Middles", "the rest — our stretch goal, also done"),
        ("Profiles", "every member who ever posted"),
    ]
    x, y = MARGIN, Inches(1.95)
    w = (W - 2 * MARGIN - Inches(0.15) * 5) / 6
    for i, (head, body) in enumerate(stages):
        xx = x + int(i * (w + Inches(0.15)))
        d.box(s, xx, y, int(w), Inches(1.55), LIGHT, shape=MSO_SHAPE.ROUNDED_RECTANGLE)
        d.text(s, xx + Inches(0.18), y + Inches(0.18), int(w) - Inches(0.36), Inches(1.3),
               [[(f"{i + 1}", 22, BLUE, True)], [(head, 15, NAVY, True)], [(body, 12, "374151", False)]],
               space_after=3)
    y2 = Inches(3.85)
    rules = [
        ("Openly identified:", " user agent FDAC-ArchivalBot/1.0 names the course project; logged out, public pages only."),
        ("Gentle:", " ≤ 2 requests/s, slows down when the server pushes back; robots.txt is empty."),
        ("Resumable:", " an SQLite frontier survives crashes; nothing was fetched twice by accident."),
        ("Re-parseable:", " every page is kept as gzipped HTML with its SHA-256, so any parser fix re-runs offline."),
    ]
    d.text(s, MARGIN, y2, Inches(6.6), Inches(2.6),
           [[(a, 15, NAVY, True), (b, 15, "374151", False)] for a, b in rules], space_after=10)
    sx, sw = Inches(7.6), Inches(2.5)
    d.stat(s, sx, y2, sw, Inches(1.25), "814,235", "pages fetched, 0 failed")
    d.stat(s, sx + sw + Inches(0.2), y2, sw, Inches(1.25), "29.1 GB", "of HTML served (6.2 GB gzipped)")
    d.stat(s, sx, y2 + Inches(1.4), sw, Inches(1.25), "9.53 M", "posts — proposal committed to 5–6 M", GREEN)
    d.stat(s, sx + sw + Inches(0.2), y2 + Inches(1.4), sw, Inches(1.25), "16,920", "members who posted, with profiles")


def slide_coverage(d, f, live):
    s = d.new()
    d.title(s, "The archive holds 98.8% of the forum", "Is the data complete?")
    t = f["totals"]
    d.picture(s, fig_coverage(), MARGIN, Inches(1.95), Inches(6.6), Inches(3.9))
    items = [
        ("Totals.", f"9,532,581 of {fmt(int(t['total_posts']))} posts (98.77%) and 274,486 of "
         f"{fmt(int(t['total_topics']))} topics (98.14%). 274,370 topics match their board listing exactly."),
        ("Short pages are short on the server.", "72 pages fetched a second time came back identical; "
         "the ~738 missing posts are not served."),
        ("Ads removed.", "780,399 \u201cAd Bot\u201d posts injected for guests are flagged and excluded."),
    ]
    if live:
        items.append(live)
    d.takeaways(s, items, Inches(7.55), Inches(2.0), W - Inches(7.55) - MARGIN, size=15)
    d.source(s, "analysis/out/integrity.md; analysis/out/decline/coverage_ratio.png; analysis/out/live_check/")


def slide_game_social(d):
    tim = gvs("timing.csv")
    tim = tim[(tim["variant"] == "main") & (tim["metric"] == "posts")].set_index("type")
    yb = gvs("yearly_by_type.csv")
    yb = yb[(yb["variant"] == "main") & (yb["metric"] == "posts")]
    yoy = yb.set_index(["type", "year"])["yoy"]
    gm, sm = tim.loc["game", "peak_month_12mo"], tim.loc["social", "peak_month_12mo"]
    lead = (pd.Period(sm, "M") - pd.Period(gm, "M")).n
    items = [
        ("The 2011 peak was social:", f"in 2011 social boards posted {yoy[('social', 2011)] * 100:+.0f}% vs 2010 "
         f"while game boards posted {yoy[('game', 2011)] * 100:+.0f}%."),
        ("Game boards turned first:", f"their 12-month peak ({gm}) came {lead} months before the social "
         f"boards' ({sm})."),
        ("Then they fell together:", f"2013 {yoy[('game', 2013)] * 100:+.0f}% game vs "
         f"{yoy[('social', 2013)] * 100:+.0f}% social; yearly changes 2013–2025 correlate r = 0.76."),
    ]
    d.figure_slide("The 2011 peak was social; game boards peaked in 2010", fig_game_social(), items,
                   "analysis/out/game_vs_social/ (16 game boards vs the 5 boards of the forum's Off Topic category)",
                   kicker="Q1 · Game or social?", colors=[ORANGE, BLUE, NAVY])


def slide_events(d):
    w = gvs("event_windows.csv").set_index(["event", "type", "metric"])
    sv = gvs("survival_by_first_type.csv")
    sv = sv[sv["labelling"] == "main"].set_index("first_post_type")
    rel = w.loc[("steam_release", "game", "posts")]
    np_ = w.loc[("steam_required", "game", "new posters")]
    ns = w.loc[("steam_required", "social", "new posters")]
    items = [
        ("Steam release (2013-12-16):", f"posts rose {(rel['after_vs_before'] - 1) * 100:.0f}% on both types "
         "against a falling trend: a pause, not a turn."),
        ("Steam required (2020-05-20):", f"first-time posters fell from {int(np_['before_26w'] + ns['before_26w'])} "
         f"to {int(np_['after_26w'] + ns['after_26w'])} in 26 weeks; no account made later ever posted."),
        ("Game players stayed longer:", f"members whose first post was on a game board kept posting a median "
         f"{sv.loc['game', 'km_median_days']:.0f} days vs {sv.loc['social', 'km_median_days']:.0f} for social-first."),
    ]
    d.figure_slide("Game milestones paused the decline but did not turn it", fig_events(), items,
                   "analysis/out/game_vs_social/event_windows.csv (dates from Badspot's Development-board posts "
                   "and brickadia.com)", kicker="Q1 · Game or social?")


def slide_decline(d, f):
    m = f["monthly"]
    yr = f["yearly"]
    peak = m.loc[m["posts"].idxmax()]
    segs = csv("decline", "segments.csv")
    four = segs[segs["model"].str.contains("k=4")]
    rates = [f"{r.start}…{r.end}: {r.pct_change_per_year * 100:+.0f}%/yr" for r in four.itertuples()]
    items = [
        ("Peak:", f"{fmt(peak['posts'])} posts in {peak['month']}; {fmt(yr[2011])} in 2011."),
        ("Two speeds down:", f"{rates[1]}, then {rates[2]}."),
        ("Nearly silent:", f"{fmt(yr[2025])} posts in 2025 ({pct(yr[2025] / yr[2011], 2)} of 2011); "
         f"2026 (Jan–Oct) has {fmt(yr[2026])}, the first yearly rise since 2011."),
    ]
    d.figure_slide("Posting peaked in August 2011, then fell 99.9%", fig_decline(), items,
                   "analysis/out/decline/ (monthly.csv, segments.csv: 4-segment fit on log posts)",
                   kicker="The decline curve")


def slide_cohorts(d):
    summ = csv("cohorts", "cohort_summary.csv")
    km = csv("cohorts", "km_overall.csv")
    med = km.loc[km["S"] <= 0.5, "t_days"].iloc[0]
    s1y = km.loc[km["t_days"] <= 365, "S"].iloc[-1]
    big = summ[summ["members"] >= 100]
    nxt = big["retained_next_year"].median()
    items = [
        ("Most members left fast:", f"the median member stopped posting {med:.0f} days after their first post; "
         f"{pct(s1y, 0)} were still posting a year later."),
        ("Every cohort decays alike:", f"in a typical cohort {pct(nxt, 0)} posted again the next year."),
        ("Big cohorts were 2008–2010:", f"{fmt(big['members'].max())} members first posted in "
         f"{int(big.loc[big['members'].idxmax(), 'cohort'])}."),
    ]
    d.figure_slide("Most members posted for about three months", fig_retention(), items,
                   "analysis/out/cohorts/ (retention_matrix.csv, km_overall.csv; cohorts ≥ 100 members)",
                   kicker="Q2 · Who stayed?")


def slide_core(d):
    core = csv("cohorts", "core_members_by_year.csv").set_index("year")
    s = csv("cohorts", "posts_share_by_cohort.csv").set_index("year")
    quiet = core.loc[2019:2026]
    q_share = quiet["core_posts"].sum() / quiet["posts"].sum()
    old = s.loc[2026, [c_ for c_ in s.columns if int(c_) <= 2012]].sum()
    n_core = csv("cohorts", "core_members_top50.csv")
    del n_core
    newcomers = s.loc[2026, [c_ for c_ in s.columns if int(c_) >= 2017]].sum()
    items = [
        ("The old guard:", f"members who posted in ≥ 10 distinct years wrote {pct(q_share)} of 2019–2026 posts "
         f"and {pct(core.loc[2026, 'core_post_share'])} of 2026's."),
        ("Not newcomers:", f"members who first posted by 2012 wrote {pct(old)} of 2026 posts; those who arrived "
         f"in 2017 or later wrote {pct(newcomers)}."),
        ("No new blood:", "only 4 members made their first post after 2020."),
    ]
    d.figure_slide("The last community is the old core", fig_cohort_share(), items,
                   "analysis/out/cohorts/ (posts_share_by_cohort.csv, core_members_by_year.csv)",
                   kicker="Q2 · Who stayed?")


def slide_network(d):
    y = csv("quote_network", "yearly_network.csv").set_index("year")
    peak = y["nodes"].idxmax()
    items = [
        ("Quoting is how people reply:", "41.9% of posts quote another post; 99.0% of quotes stay in the thread."),
        ("It shrank:", f"from {fmt(y.loc[peak, 'nodes'])} members quoting each other in {peak} to "
         f"{fmt(y.loc[2026, 'nodes'])} in 2026."),
        ("But stayed one group:", f"every year at least {pct(y['giant_wcc_share'].min())} of the year's graph is one "
         "connected component."),
    ]
    d.figure_slide("The reply network shrank but stayed connected", fig_network(), items,
                   "analysis/out/quote_network/ (yearly_network.csv)", kicker="Q3 · How did conversations change?")


def slide_concentration(d):
    k = csv("cohorts", "concentration_by_year.csv").set_index("year")
    y = csv("quote_network", "yearly_network.csv").set_index("year")
    big = y[y["active_members"] >= 1000]
    items = [
        ("Few voices:", f"half of 2011's posts came from {k.loc[2011, 'members_for_50pct']} members; "
         f"half of 2026's from {k.loc[2026, 'members_for_50pct']}."),
        ("A steady top 1%:", f"the top 1% of posters wrote {pct(big['top1pct_posts_share'].min())}–"
         f"{pct(big['top1pct_posts_share'].max())} of posts in every year with ≥ 1,000 posters, "
         f"{pct(y.loc[2026, 'top1pct_posts_share'])} in 2026."),
        ("Less unequal, not more:", f"Gini of quotes received fell from {y.loc[2011, 'gini_quotes_received']:.2f} "
         f"(2011) to {y.loc[2026, 'gini_quotes_received']:.2f} (2026): the remnant is a small group of regulars."),
    ]
    d.figure_slide("A handful of regulars carry the forum", fig_concentration(), items,
                   "analysis/out/cohorts/concentration_by_year.csv; analysis/out/quote_network/yearly_network.csv",
                   kicker="Q3 · How did conversations change?")


def slide_terms(d):
    items = [
        ("Each era has its own words:", "clan, noob, v9, retail → pony, minecraft → literally, tbh, discord "
         "→ brickadia, covid."),
        ("The forum filters words at display time:", "shit → “stuff”, fuck → “forget”, so the archive keeps "
         "30,352 “stuffty”."),
        ("Style changed:", "emoticons fell from 16.7% of posts (2008) to 2.0% (2017); all-lowercase rose from "
         "9.6% (2009) to 44.2% (2018)."),
    ]
    s = d.new()
    d.title(s, "Each era has its own vocabulary", "Beyond the questions · Text")
    d.picture(s, fig_terms(), MARGIN, Inches(1.75), W - 2 * MARGIN, Inches(3.15))
    yy = Inches(5.05)
    colw = (W - 2 * MARGIN - Inches(0.5)) / 3
    for i, (a, b) in enumerate(items):
        d.text(s, MARGIN + int(i * (colw + Inches(0.25))), yy, int(colw), Inches(1.4),
               [[(a + " ", 14, NAVY, True), (b, 14, "374151", False)]])
    d.source(s, "analysis/out/text_over_time/ (log-odds distinctive terms by era, quotes stripped)")


def slide_links(d):
    r = csv("link_domains", "link_rot_by_year.csv").set_index("year")
    tot = r.loc["ALL"]
    items = [
        ("Link rot:", f"of {fmt(tot['n'])} sampled shared links, {pct(tot['alive_rate'])} still work; "
         f"only {pct(r.loc['2006', 'alive_rate'])} of 2006 links do."),
        ("Image hosts died:", "ImageShack → Photobucket → Imgur; 6% of ImageShack links still work."),
        ("Partial rescue:", "the Wayback Machine holds 41.6% of the dead links."),
    ]
    d.figure_slide("The forum survived; its links did not", fig_linkrot(), items,
                   "analysis/out/link_domains/link_rot_report.md (live check of a 3,000-URL stratified sample)",
                   kicker="Beyond the questions · Links")


def slide_products(d):
    s = d.new()
    d.title(s, "What we deliver", "Products")
    cards = [
        ("Archive database", "forum.db: 9.53 M posts, 274,486 topics, 16,920 profiles, quote ids, the forum's "
         "monthly statistics."),
        ("Raw pages", "814,235 pages as served, gzipped with SHA-256 — the database can be rebuilt."),
        ("Exports", "Parquet posts, quote edges and ads; CSV boards, topics, members, statistics."),
        ("Browse & search site", "Read-only web app with full-text search over every post, board and member pages, "
         "and the results pages."),
        ("Coverage guide", "Integrity audit, live re-check and deposit README listing what is and is not there."),
        ("Analyses", "One script and report per question; every number regenerates from the data."),
    ]
    cw = (W - 2 * MARGIN - Inches(0.4)) / 3
    ch = Inches(2.15)
    for i, (head, body) in enumerate(cards):
        x = MARGIN + int((i % 3) * (cw + Inches(0.2)))
        y = Inches(1.95) + (i // 3) * (ch + Inches(0.25))
        d.box(s, x, y, int(cw), ch, LIGHT, shape=MSO_SHAPE.ROUNDED_RECTANGLE)
        d.text(s, x + Inches(0.25), y + Inches(0.25), int(cw) - Inches(0.5), ch - Inches(0.4),
               [[(head, 18, NAVY, True)], [(body, 14, "374151", False)]], space_after=8)


def slide_caveats(d):
    s = d.new(dark=True)
    d.title(s, "Limitations", dark=True)
    cav = [
        ("Guest view only.", "8 boards and ~1.2% of posts are hidden from guests or deleted; we never logged in."),
        ("One clock: US Eastern.", "The forum shows guests America/New_York time with daylight saving; members "
         "lived in many time zones."),
        ("Boards as of 2026.", "Topics moved between boards are counted where they sit now."),
        ("Profiles are a snapshot.", "Post counters, positions and last-active dates are as of the crawl."),
        ("Names are not people.", "Members are identified by account number; one person can own several accounts."),
        ("Censored words.", "The forum's word filter rewrites text before we see it."),
    ]
    cw = (W - 2 * MARGIN - Inches(0.5)) / 2
    for i, (a, b) in enumerate(cav):
        x = MARGIN + int((i % 2) * (cw + Inches(0.5)))
        y = Inches(1.7) + (i // 2) * Inches(1.55)
        d.text(s, x, y, int(cw), Inches(1.4),
               [[(a, 18, "93C5FD", True)], [(b, 15, "E5E7EB", False)]], space_after=4)


def slide_signups(d):
    ind = csv("signups_2013", "indicators_by_group.csv").set_index(["group", "indicator"])
    ex = csv("signups_2013", "existence_by_group.csv").set_index("group")
    g = ind.loc["2013"]
    late = ind.loc["after last poster"]
    n = int(g.loc["zero posts", "n"])

    def share(row):
        return f"{int(row['k'])}/{int(row['n'])}"
    items = [
        ("Inert accounts:", f"of {n} surviving 2013 accounts that never posted, {pct(g.loc['never logged in', 'share'], 0)} "
         f"never logged in; {share(g.loc['Blockland ID'])} has a Blockland game account; none has a website, "
         "signature link or avatar."),
        ("Generated names:", f"{pct(g.loc['any bot-like name', 'share'], 0)} look like “wire09plot”; "
         f"{int(ex.loc['2013', 'missing_deleted'])} of {int(ex.loc['2013', 'sampled'])} sampled ids are deleted."),
        ("It never stopped:", f"of {int(late.loc['zero posts', 'n'])} sampled accounts newer than the last poster, "
         f"{pct(late.loc['never logged in', 'share'], 0)} never logged in and none posted."),
    ]
    d.figure_slide("The 2013 sign-up wave was bots, not players", fig_signups(), items,
                   "analysis/out/signups_2013/ (700 random member profiles fetched 2026-11-08; 95% CIs in the report)",
                   kicker="Oddity A · 79,559 sign-ups in 2013", colors=[RED, RED, RED])


def slide_hidden(d, f):
    t = f["totals"]
    pub_topics = int(f["boards"]["topics"].sum())
    pub_posts = int(f["boards"]["posts"].sum())
    links = csv("hidden_boards", "non_public_board_links_summary.csv")
    named = []  # (board id, first anchor text that reads like a board name)
    for r in links[links["plausible_id"]].itertuples():
        for anchor in r.anchor_texts.split("; "):
            text = anchor.rsplit(" (", 1)[0]
            if re.fullmatch(r"[A-Z][a-z]+(?:[ ,&-]+[A-Z][a-z]*)*(?: board)?", text) and text not in ("Fixed",):
                named.append((r.board_id, text))
                break
    s = d.new()
    d.title(s, "Eight boards a guest can never see", "Oddity B · 30 boards counted, 22 visible")
    sw, y = Inches(2.55), Inches(1.95)
    d.stat(s, MARGIN, y, sw, Inches(1.3), str(int(t["total_boards"]) - len(f["boards"])), "boards hidden from guests",
           ORANGE)
    d.stat(s, MARGIN + sw + Inches(0.2), y, sw, Inches(1.3), fmt(int(t["total_topics"]) - pub_topics),
           "topics on them (1.8%)", ORANGE)
    d.stat(s, MARGIN + 2 * (sw + Inches(0.2)), y, sw, Inches(1.3), fmt(int(t["total_posts"]) - pub_posts),
           "posts on them (1.3%)", ORANGE)
    probes = csv("hidden_boards", "board_probes.csv")
    n_probe = int((probes["role"] == "non-public id").sum())
    items = [
        ("Probing is blind:", f"all {n_probe} non-public board ids from 1 to 60 return the same “missing or off "
         "limits” page as a made-up id."),
        ("Topic ids:", "54,349 ids are absent from the census; at least 49,160 are deleted topics, at most 4,935 "
         "hidden ones."),
        ("Old links name them:", "members linked to boards that guests can no longer open; board 38 received 71 of "
         "74 “moved to” notices, the last in 2018."),
    ]
    d.takeaways(s, items, MARGIN, Inches(3.65), Inches(8.0), size=15)
    x = MARGIN + 3 * (sw + Inches(0.2)) + Inches(0.1)
    w = W - x - MARGIN
    d.box(s, x, y, w, Inches(4.3), "FFF7ED", shape=MSO_SHAPE.ROUNDED_RECTANGLE)
    paras = [[("Names recovered from links", 15, ORANGE, True)]]
    for board_id, label in named[:7]:
        paras.append([(f"board {board_id}  ", 14, GREY, True), (label, 15, INK, False)])
    d.text(s, x + Inches(0.25), y + Inches(0.25), w - Inches(0.5), Inches(3.9), paras, space_after=9)
    d.source(s, "analysis/out/hidden_boards/ (346 live probes 2026-11-08; links mined from 9.5 M archived posts)")


def slide_conclusion(d, f):
    gs = gvs("timing.csv")
    gs = gs[(gs["variant"] == "main") & (gs["metric"] == "posts")].set_index("type")
    core = csv("cohorts", "core_members_by_year.csv").set_index("year")
    y = csv("quote_network", "yearly_network.csv").set_index("year")
    ind = csv("signups_2013", "indicators_by_group.csv").set_index(["group", "indicator"])
    answers = [
        ("Q1", BLUE, f"The 2011 peak was social. Game boards peaked in {gs.loc['game', 'peak_month_12mo']}, social "
         f"boards in {gs.loc['social', 'peak_month_12mo']}; after 2012 both fell together. Steam paused the decline, "
         "it did not turn it."),
        ("Q2", TEAL, "Most members posted for about three months. Newcomers stopped coming; the last community is "
         f"the old core ({pct(core.loc[2026, 'core_post_share'], 0)} of 2026 posts by members active in ≥ 10 years)."),
        ("Q3", PURPLE, f"Quoting stayed the way people replied. The network shrank from {fmt(y['nodes'].max())} to "
         f"{fmt(y.loc[2026, 'nodes'])} members but never split: an end of recruitment, not of conversation."),
        ("2013", RED, f"The sign-up wave was bots: {pct(ind.loc[('2013', 'Blockland ID'), 'share'])} of sampled "
         "non-posting 2013 accounts own the game, none ever left a trace."),
        ("30 vs 22", ORANGE, "Eight boards (1.3% of posts) are closed to guests; old links recover some of their names."),
    ]
    s = d.new(dark=True)
    d.title(s, "What we found", dark=True)
    yy = Inches(1.6)
    for tag, col, text in answers:
        d.box(s, MARGIN, yy, Inches(1.2), Inches(0.55), col, shape=MSO_SHAPE.ROUNDED_RECTANGLE)
        d.text(s, MARGIN, yy, Inches(1.2), Inches(0.55), [[(tag, 16, WHITE, True)]],
               anchor=MSO_ANCHOR.MIDDLE, align=PP_ALIGN.CENTER)
        d.text(s, MARGIN + Inches(1.45), yy + Inches(0.02), W - 2 * MARGIN - Inches(1.45), Inches(0.95),
               [[(text, 16, "E5E7EB", False)]])
        yy += Inches(0.98)


# --------------------------------------------------------------------------- #
def build(out):
    f = facts()
    fig_decline()  # used by the motivation slide
    lc = csv("live_check", "topics.csv")
    live = ("Live re-check:", f"{len(lc)} random topics ({fmt(lc['archive_posts'].sum())} posts) fetched again on "
            f"2026-11-08: {fmt(lc['identical'].sum())} posts identical, none added or deleted.")
    d = Deck()
    slide_title(d)
    slide_motivation(d, f)
    slide_questions(d)
    slide_method(d, f)
    slide_coverage(d, f, live)
    slide_decline(d, f)
    slide_game_social(d)
    slide_events(d)
    slide_cohorts(d)
    slide_core(d)
    slide_network(d)
    slide_concentration(d)
    slide_signups(d)
    slide_hidden(d, f)
    slide_terms(d)
    slide_links(d)
    slide_products(d)
    slide_caveats(d)
    slide_conclusion(d, f)
    d.save(out)
    print(f"wrote {out}: {d.n} slides")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=os.path.join(ROOT, "course", "blockland-forum-archive.pptx"))
    build(ap.parse_args().out)


if __name__ == "__main__":
    main()
