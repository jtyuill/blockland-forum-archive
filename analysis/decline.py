#!/usr/bin/env python3
"""Decline of the Blockland Forums, 2005-2026: activity curve, eras, board
lifecycles, thread dynamics, daily rhythm and sign-ups vs posters.

    .venv/bin/python analysis/decline.py [--db data/derived/core.db]
                                         [--forum data/forum.db]
                                         [--out analysis/out/decline]

Reads core.db (real posts only, is_ad=0) and ATTACHes forum.db read-only for
boards, topics, members and the forum's own monthly_stats page. Writes
report.md, *.png figures and *.csv tables to --out. Re-runnable end to end.
"""
from __future__ import annotations

import argparse
import os
import sqlite3
import sys
import textwrap
import time

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FIRST_MONTH = "2005-10"
LAST_MONTH = "2026-10"  # last month with archived posts (crawl ended 2026-10-30)
REQUESTED_LAST = "2026-11"
# Phases as stated on the course slide.
SLIDE_PHASES = [
    ("Growth", "2005-10", "2009-12"),
    ("Peak", "2010-01", "2012-12"),
    ("Decline", "2013-01", "2019-12"),
    ("Quiet", "2020-01", "2026-10"),
]
PHASE_COLORS = ["#d9f0d3", "#fde0c5", "#e0e0f0", "#eeeeee"]
DPI = 150


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def connect(core, forum):
    conn = sqlite3.connect(f"file:{core}?mode=ro", uri=True)
    conn.execute("PRAGMA cache_size=-400000")
    conn.execute("ATTACH ? AS f", (f"file:{forum}?mode=ro",))
    return conn


def q(conn, sql, *args, columns=None):
    cur = conn.execute(sql, args)
    cols = columns or [d[0] for d in cur.description]
    return pd.DataFrame(cur.fetchall(), columns=cols)


def month_index(first=FIRST_MONTH, last=LAST_MONTH):
    return pd.period_range(first, last, freq="M").strftime("%Y-%m")


def mts(months):
    """'YYYY-MM' strings -> timestamps at mid-month for plotting."""
    return pd.to_datetime(pd.Series(list(months)) + "-15").values


def phase_of(month):
    for name, a, b in SLIDE_PHASES:
        if a <= month <= b:
            return name
    return None


def shade_phases(ax, label=True):
    for (name, a, b), c in zip(SLIDE_PHASES, PHASE_COLORS):
        x0 = pd.Timestamp(a + "-01")
        x1 = pd.Timestamp(b + "-01") + pd.offsets.MonthEnd(1)
        ax.axvspan(x0, x1, color=c, zorder=0, lw=0)
        if label:
            ax.text(x0 + (x1 - x0) / 2, 1.0, f"slide: {name}", transform=ax.get_xaxis_transform(),
                    ha="center", va="bottom", fontsize=8, color="#555")


def fmt(x, nd=0):
    if x is None or (isinstance(x, float) and np.isnan(x)):
        return "n/a"
    return f"{x:,.{nd}f}"


def pct(x, nd=1):
    return "n/a" if x is None or np.isnan(x) else f"{100 * x:.{nd}f}%"


def md_table(df, floatfmt=None):
    floatfmt = floatfmt or {}
    cols = list(df.columns)
    out = ["| " + " | ".join(str(c) for c in cols) + " |", "|" + "---|" * len(cols)]
    for row in df.astype(object).itertuples(index=False):
        cells = []
        for c, v in zip(cols, row):
            if c in floatfmt and v is not None and not (isinstance(v, float) and np.isnan(v)):
                cells.append(floatfmt[c](v))
            elif isinstance(v, (float, np.floating)):
                cells.append("n/a" if np.isnan(v) else (f"{int(v):,}" if float(v).is_integer() else f"{v:,.2f}"))
            elif isinstance(v, (int, np.integer)):
                cells.append(f"{v:,}")
            elif v is None:
                cells.append("n/a")
            else:
                cells.append(str(v).replace("|", "\\|"))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Segmentation: optimal piecewise-linear fit (dynamic programming)
# --------------------------------------------------------------------------- #
def segment_costs(y):
    """cost[i][j] = OLS residual SS of y[i:j] on t (j exclusive)."""
    n = len(y)
    t = np.arange(n, dtype=float)
    St = np.concatenate([[0], np.cumsum(t)])
    Stt = np.concatenate([[0], np.cumsum(t * t)])
    Sy = np.concatenate([[0], np.cumsum(y)])
    Syy = np.concatenate([[0], np.cumsum(y * y)])
    Sty = np.concatenate([[0], np.cumsum(t * y)])
    cost = np.full((n + 1, n + 1), np.inf)
    for i in range(n):
        j = np.arange(i + 2, n + 1)
        m = j - i
        st, stt = St[j] - St[i], Stt[j] - Stt[i]
        sy, syy, sty = Sy[j] - Sy[i], Syy[j] - Syy[i], Sty[j] - Sty[i]
        sxx = stt - st * st / m
        sxy = sty - st * sy / m
        syy_c = syy - sy * sy / m
        cost[i, j] = np.maximum(syy_c - np.where(sxx > 0, sxy * sxy / np.where(sxx > 0, sxx, 1), 0), 0)
    return cost


def best_segmentation(cost, n, k, min_len):
    """Return (rss, [boundaries]) of the optimal k-segment split; boundaries are
    segment start indices (excluding 0)."""
    INF = np.inf
    D = np.full((k + 1, n + 1), INF)
    B = np.zeros((k + 1, n + 1), dtype=int)
    D[0, 0] = 0.0
    for s in range(1, k + 1):
        for j in range(s * min_len, n + 1):
            i = np.arange((s - 1) * min_len, j - min_len + 1)
            if len(i) == 0:
                continue
            v = D[s - 1, i] + cost[i, j]
            a = int(np.argmin(v))
            D[s, j], B[s, j] = v[a], i[a]
    bounds, j = [], n
    for s in range(k, 0, -1):
        i = B[s, j]
        bounds.append(i)
        j = i
    bounds = sorted(bounds)[1:]
    return D[k, n], bounds


def fit_segments(y, bounds):
    edges = [0] + list(bounds) + [len(y)]
    segs = []
    for a, b in zip(edges[:-1], edges[1:]):
        t = np.arange(a, b, dtype=float)
        slope, icept = np.polyfit(t, y[a:b], 1)
        segs.append((a, b, slope, icept))
    return segs


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #
def load(conn):
    d = {}
    log("monthly posts / posters / threads")
    d["monthly"] = q(conn, """SELECT month, count(*) AS posts,
                                     count(DISTINCT author_id) AS posters,
                                     sum(author_id IS NULL) AS guest_posts,
                                     count(DISTINCT topic_id) AS active_topics
                              FROM posts WHERE month IS NOT NULL GROUP BY month""")
    log("per-topic aggregates")
    d["topic"] = q(conn, """SELECT p.topic_id, p.board_id, p.first_at, p.last_at, p.n_posts,
                                   p.n_authors, t.title, t.views, t.replies AS forum_replies,
                                   t.author_name
                            FROM (SELECT topic_id, min(board_id) AS board_id,
                                         min(posted_at) AS first_at, max(posted_at) AS last_at,
                                         count(*) AS n_posts, count(DISTINCT author_id) AS n_authors
                                  FROM posts WHERE posted_at IS NOT NULL GROUP BY topic_id) p
                            LEFT JOIN f.topics t ON t.id = p.topic_id""")
    d["n_topics_forum"] = conn.execute("SELECT count(*) FROM f.topics").fetchone()[0]
    log("board x month")
    d["board_month"] = q(conn, """SELECT board_id, month, count(*) AS posts FROM posts
                                  WHERE month IS NOT NULL GROUP BY board_id, month""")
    d["boards"] = q(conn, "SELECT id AS board_id, name, category, posts AS forum_posts, last_post_at FROM f.boards")
    log("hour x weekday x year")
    d["rhythm"] = q(conn, """SELECT year, CAST(substr(posted_at, 12, 2) AS INTEGER) AS hour,
                                    CAST(strftime('%w', posted_at) AS INTEGER) AS weekday,
                                    count(*) AS posts
                             FROM posts WHERE posted_at IS NOT NULL GROUP BY 1, 2, 3""")
    log("first post per author")
    d["authors"] = q(conn, """SELECT author_id, min(posted_at) AS first_at, max(posted_at) AS last_at,
                                     count(*) AS n_posts
                              FROM posts WHERE author_id IS NOT NULL AND posted_at IS NOT NULL
                              GROUP BY author_id""")
    d["stats"] = q(conn, """SELECT printf('%04d-%02d', year, month) AS month, new_topics, new_posts,
                                   new_members, most_online, page_views FROM f.monthly_stats""")
    d["members"] = q(conn, "SELECT id AS author_id, joined FROM f.members WHERE joined IS NOT NULL")
    d["totals"] = dict(conn.execute("SELECT key, value FROM f.forum_totals").fetchall())
    d["out_of_range"] = conn.execute(
        "SELECT sum(posted_at IS NULL), sum(month < ?), sum(month > ?) FROM posts",
        (FIRST_MONTH, LAST_MONTH)).fetchone()
    return d


def topics_in_month(conn, month, limit=5):
    return q(conn, """SELECT p.topic_id, count(*) AS posts_in_month, t.title, b.name AS board,
                             t.start_at
                      FROM posts p LEFT JOIN f.topics t ON t.id = p.topic_id
                      LEFT JOIN f.boards b ON b.id = p.board_id
                      WHERE p.month = ? GROUP BY p.topic_id ORDER BY posts_in_month DESC LIMIT ?""",
             month, limit)


# --------------------------------------------------------------------------- #
# 1. Decline curve
# --------------------------------------------------------------------------- #
def analyse_curve(conn, d, out, R):
    months = month_index()
    m = d["monthly"].set_index("month").reindex(months).fillna(0).astype(int)
    tp = d["topic"].copy()
    tp["month"] = tp["first_at"].str[:7]
    m["topics_started"] = tp.groupby("month").size().reindex(months).fillna(0).astype(int)
    st = d["stats"].set_index("month")
    m = m.join(st[["new_topics", "new_posts", "new_members"]], how="left")
    m["ratio_posts_archived_stats"] = m["posts"] / m["new_posts"]
    m["ratio_topics_archived_stats"] = m["topics_started"] / m["new_topics"]
    m["phase_slide"] = [phase_of(x) for x in months]
    m["posts_rolling13_median"] = m["posts"].rolling(13, center=True, min_periods=7).median()
    m["excess_vs_median"] = m["posts"] - m["posts_rolling13_median"]
    m["ratio_vs_median"] = m["posts"] / m["posts_rolling13_median"]
    m["mom_change"] = m["posts"].diff()
    m["mom_ratio"] = m["posts"] / m["posts"].shift(1)

    # --- segmentation on log10 posts
    y = np.log10(np.maximum(m["posts"].values, 1).astype(float))
    n = len(y)
    cost = segment_costs(y)
    MIN_LEN = 12
    rows = []
    sols = {}
    for k in range(1, 9):
        rss, b = best_segmentation(cost, n, k, MIN_LEN)
        bic = n * np.log(rss / n) + (3 * k - 1) * np.log(n)
        rows.append({"k": k, "rss": rss, "bic": bic,
                     "breaks": " ".join(months[i] for i in b)})
        sols[k] = b
    seg_sel = pd.DataFrame(rows)
    k_bic = int(seg_sel.loc[seg_sel["bic"].idxmin(), "k"])
    seg_rows = []
    for label, k in (("bic", k_bic), ("k4", 4)):
        for a, b, slope, icept in fit_segments(y, sols[k]):
            seg_rows.append({
                "model": f"{label} (k={k})", "start": months[a], "end": months[b - 1], "months": b - a,
                "mean_posts_per_month": float(m["posts"].iloc[a:b].mean()),
                "fitted_start": 10 ** (icept + slope * a), "fitted_end": 10 ** (icept + slope * (b - 1)),
                "pct_change_per_year": 10 ** (12 * slope) - 1})
    segs = pd.DataFrame(seg_rows)
    seg_sel.to_csv(f"{out}/segmentation_model_selection.csv", index=False)
    segs.to_csv(f"{out}/segments.csv", index=False)

    # slide phases summary
    ph = []
    for name, a, b in SLIDE_PHASES:
        sub = m.loc[a:b]
        t = np.arange(len(sub))
        yy = np.log10(np.maximum(sub["posts"].values, 1))
        slope = np.polyfit(t, yy, 1)[0]
        ph.append({"phase": name, "start": a, "end": b, "months": len(sub), "posts": int(sub["posts"].sum()),
                   "mean_posts_per_month": sub["posts"].mean(), "mean_posters_per_month": sub["posters"].mean(),
                   "topics_started": int(sub["topics_started"].sum()),
                   "pct_change_per_year_ols": 10 ** (12 * slope) - 1})
    phases = pd.DataFrame(ph)
    phases.to_csv(f"{out}/slide_phases.csv", index=False)

    # --- spikes and drops
    def pick(series, k, gap=3):
        chosen = []
        for idx in series.sort_values(ascending=False).index:
            pos = months.get_loc(idx)
            if all(abs(pos - months.get_loc(c)) > gap for c in chosen):
                chosen.append(idx)
            if len(chosen) == k:
                break
        return chosen

    spike_months = pick(m["excess_vs_median"].dropna(), 5)
    quiet = m.loc["2020-01":]
    quiet_spikes = pick(quiet["ratio_vs_median"].dropna(), 5)
    spk_rows = []
    for kind, lst in (("top5_excess_posts", spike_months), ("quiet_era_top5_ratio", quiet_spikes)):
        for rank, mo in enumerate(lst, 1):
            tops = topics_in_month(conn, mo, 5)
            for _, t in tops.iterrows():
                spk_rows.append({
                    "kind": kind, "rank": rank, "month": mo, "month_posts": int(m.at[mo, "posts"]),
                    "rolling13_median": m.at[mo, "posts_rolling13_median"],
                    "excess_posts": m.at[mo, "excess_vs_median"], "ratio_vs_median": m.at[mo, "ratio_vs_median"],
                    "topic_id": int(t["topic_id"]), "title": t["title"], "board": t["board"],
                    "topic_start": t["start_at"], "topic_posts_in_month": int(t["posts_in_month"]),
                    "topic_share_of_month": t["posts_in_month"] / m.at[mo, "posts"]})
    spikes = pd.DataFrame(spk_rows)
    spikes.to_csv(f"{out}/spikes_and_driving_topics.csv", index=False)

    mom = m[["posts", "mom_change", "mom_ratio"]].dropna()
    mom_up = mom.sort_values("mom_change", ascending=False).head(5)
    mom_down = mom.sort_values("mom_change").head(5)
    pd.concat([mom_up.assign(kind="largest_increase"), mom_down.assign(kind="largest_drop")]) \
        .rename_axis("month").reset_index().to_csv(f"{out}/mom_extremes.csv", index=False)

    # seasonality: posts relative to the centred 13-month median, 2008-2018 (busy, stable years)
    sea = m.loc["2008-01":"2018-12", "ratio_vs_median"]
    season = sea.groupby(sea.index.str[5:]).mean()
    season.rename_axis("month_of_year").rename("mean_ratio_to_rolling_median").to_csv(f"{out}/seasonality.csv")

    # events evidenced by the data: Development (announcement) threads and board first/last posts
    dev = d["topic"][d["topic"]["board_id"] == 41].sort_values("n_posts", ascending=False).head(6)
    events = [{"month": r.first_at[:7], "date": r.first_at[:10],
               "event": f"Development thread: {r.title}",
               "evidence": f"{r.n_posts} archived posts, {r.views:,} views"} for r in dev.itertuples()]
    bm = d["board_month"]
    bm = bm[(bm.month >= FIRST_MONTH) & (bm.month <= LAST_MONTH)]
    for b in d["boards"].itertuples():
        s = bm[bm.board_id == b.board_id]
        if s.empty:
            continue
        events.append({"month": s.month.min(), "date": s.month.min(), "event": f"First post in board '{b.name}'",
                       "evidence": f"board {b.board_id}"})
        if s.month.max() < "2026-01":
            events.append({"month": s.month.max(), "date": s.month.max(), "event": f"Last post in board '{b.name}'",
                           "evidence": f"board {b.board_id}"})
    events = pd.DataFrame(events).sort_values("month")
    events.to_csv(f"{out}/events.csv", index=False)

    m.rename_axis("month").to_csv(f"{out}/monthly.csv")

    # --- figures
    x = mts(months)
    short = {mo: textwrap.shorten(spikes[(spikes["kind"] == "top5_excess_posts") & (spikes["month"] == mo)]
                                  .iloc[0]["title"], 48, placeholder="…") for mo in spike_months}
    peak_mo = m["posts"].idxmax()

    fig, ax = plt.subplots(figsize=(14, 7))
    shade_phases(ax)
    ax.plot(x, m["posts"], color="#1f4e79", lw=1.6, label="posts (archived)")
    ax.plot(x, m["new_posts"], color="#c0504d", lw=1, ls="--", label="new posts (forum stats page, from 2009-08)")
    ax.plot(x, m["topics_started"], color="#4f8f3a", lw=1.2, label="topics started (archived)")
    ax.plot(x, m["posters"], color="#8064a2", lw=1.2, label="active posters (distinct authors)")
    for a, b, slope, icept in fit_segments(y, sols[k_bic]):
        tt = np.arange(a, b)
        ax.plot(x[a:b], 10 ** (icept + slope * tt), color="black", lw=1, alpha=.7)
    for n_, mo in enumerate(spike_months, 1):
        i = months.get_loc(mo)
        ax.annotate(str(n_), (x[i], m.at[mo, "posts"]), xytext=(0, 14), textcoords="offset points",
                    fontsize=8, ha="center", fontweight="bold",
                    arrowprops=dict(arrowstyle="-", color="#555", lw=.6))
    ax.text(0.99, 0.80, "Top-5 spikes (excess over 13-month median) and their busiest topic:\n" +
            "\n".join(f"{n_}  {mo}: {short[mo]}" for n_, mo in enumerate(spike_months, 1)),
            transform=ax.transAxes, ha="right", va="top", fontsize=7.5,
            bbox=dict(boxstyle="round", fc="white", ec="#999", alpha=.9))
    used = set()
    for r in events[events.event.str.startswith("Development")].sort_values("date").itertuples():
        i = months.get_loc(r.month)
        ax.axvline(x[i], color="#7f6000", lw=.6, ls=":")
        j = i
        while any(abs(j - u) < 2 for u in used):
            j += 2
        used.add(j)
        lab = r.event.split(": ", 1)[1].split(" - ", 1)[-1]
        ax.text(x[min(j, len(x) - 1)], 12, f"{r.date[:7]} {textwrap.shorten(lab, 28, placeholder='…')}",
                rotation=90, fontsize=6.5, color="#7f6000", va="bottom")
    ax.set_yscale("log")
    ax.set_ylim(10, 1e6)
    ax.set_ylabel("per month (log scale)")
    ax.set_title(f"Blockland Forums activity peaked in {peak_mo} ({m.at[peak_mo, 'posts']:,} posts) and fell "
                 f"to {m.loc['2026-01':, 'posts'].mean():,.0f}/month in 2026 "
                 f"(black: {k_bic}-segment piecewise-linear fit on log posts)", fontsize=11)
    ax.legend(loc="upper right", fontsize=8, ncol=2, bbox_to_anchor=(0.99, 0.97))
    ax.xaxis.set_major_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    ax.grid(alpha=.3, which="major")
    fig.tight_layout()
    fig.savefig(f"{out}/decline_log.png", dpi=DPI)
    plt.close(fig)

    fig, axes = plt.subplots(3, 1, figsize=(14, 10), sharex=True)
    for ax, col, lab, c in ((axes[0], "posts", "posts / month", "#1f4e79"),
                            (axes[1], "topics_started", "topics started / month", "#4f8f3a"),
                            (axes[2], "posters", "active posters / month", "#8064a2")):
        shade_phases(ax, label=ax is axes[0])
        ax.plot(x, m[col], color=c, lw=1.2)
        if col == "posts":
            ax.plot(x, m["new_posts"], color="#c0504d", lw=.9, ls="--", label="forum stats page new posts")
            ax.legend(fontsize=8)
        if col == "topics_started":
            ax.plot(x, m["new_topics"], color="#c0504d", lw=.9, ls="--", label="forum stats page new topics")
            ax.legend(fontsize=8)
        ax.set_ylabel(lab)
        ax.grid(alpha=.3)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, p: f"{v:,.0f}"))
    pm = m["posters"].idxmax()
    p26 = m.loc["2026-01":, "posts"].mean() / m.at[peak_mo, "posts"]
    axes[0].set_title(f"Linear scale: posts peaked {peak_mo}, active posters peaked {pm} "
                      f"({m.at[pm, 'posters']:,}); 2026 averages {100 * p26:.2f}% of the peak month's posts",
                      fontsize=11)
    axes[2].xaxis.set_major_locator(mdates.YearLocator(1))
    axes[2].xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    fig.tight_layout()
    fig.savefig(f"{out}/decline_linear.png", dpi=DPI)
    plt.close(fig)

    cov = m.loc["2009-08":]
    fig, ax = plt.subplots(figsize=(14, 4.5))
    xc = mts(cov.index)
    ax.plot(xc, cov["ratio_posts_archived_stats"], lw=1.2, label="posts: archived / stats page")
    ax.plot(xc, cov["ratio_topics_archived_stats"], lw=1, alpha=.8, label="topics: archived / stats page")
    ax.axhline(1, color="black", lw=.7)
    ax.set_ylabel("ratio")
    med = cov["ratio_posts_archived_stats"].median()
    ax.set_title(f"Coverage check: archived posts per month / forum's own new_posts — median {med:.3f} "
                 f"(2009-08…{LAST_MONTH})", fontsize=11)
    ax.legend(fontsize=8)
    ax.grid(alpha=.3)
    ax.xaxis.set_major_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    fig.tight_layout()
    fig.savefig(f"{out}/coverage_ratio.png", dpi=DPI)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(14, 5.5))
    shade_phases(ax)
    ax.plot(x, y, color="#1f4e79", lw=1, alpha=.7, label="log10 posts/month")
    for k, c, ls in ((k_bic, "black", "-"), (4, "#c0504d", "--")):
        for j, (a, b, slope, icept) in enumerate(fit_segments(y, sols[k])):
            tt = np.arange(a, b)
            ax.plot(x[a:b], icept + slope * tt, color=c, lw=1.8, ls=ls,
                    label=(f"best fit, k={k} (BIC)" if k == k_bic else "best fit, k=4") if j == 0 else None)
        for bnd in sols[k]:
            ax.axvline(x[bnd], color=c, lw=.8, ls=ls, alpha=.6)
    ax.set_ylabel("log10(posts per month)")
    ax.set_title(f"Objective eras: optimal piecewise-linear fits of log posts; BIC picks {k_bic} segments, "
                 f"breaks at {seg_sel.loc[seg_sel.k == k_bic, 'breaks'].iloc[0]}", fontsize=10)
    ax.legend(fontsize=8, loc="lower left")
    ax.grid(alpha=.3)
    ax.xaxis.set_major_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    fig.tight_layout()
    fig.savefig(f"{out}/eras_segmentation.png", dpi=DPI)
    plt.close(fig)

    R.update(m=m, segs=segs, seg_sel=seg_sel, k_bic=k_bic, phases=phases, spikes=spikes,
             spike_months=spike_months, quiet_spikes=quiet_spikes, mom_up=mom_up, mom_down=mom_down,
             events=events, peak_mo=peak_mo, sols=sols, season=season)


# --------------------------------------------------------------------------- #
# 2. Board lifecycles
# --------------------------------------------------------------------------- #
def analyse_boards(d, out, R):
    months = month_index()
    boards = d["boards"].set_index("board_id")
    bm = d["board_month"][(d["board_month"].month >= FIRST_MONTH) & (d["board_month"].month <= LAST_MONTH)]
    piv = bm.pivot(index="month", columns="board_id", values="posts").reindex(months).fillna(0)
    order = piv.sum().sort_values(ascending=False).index
    piv = piv[order]
    piv.rename(columns=lambda b: boards.at[b, "name"]).rename_axis("month").to_csv(f"{out}/board_monthly.csv")
    sm = piv.rolling(3, center=True, min_periods=1).mean()
    sm12 = piv.rolling(12, center=True, min_periods=6).mean()

    def half_life(series, active):
        """(peak month, peak value, first month after which series stays < 50% of peak, months)."""
        series = series[active]
        pk = series.idxmax()
        above = series.loc[pk:][series.loc[pk:] >= 0.5 * series.max()]
        pos = months.get_loc(above.index.max())
        end = months[pos + 1] if pos + 1 < len(months) else None
        return pk, series.max(), end, (months.get_loc(end) - months.get_loc(pk)) if end else np.nan

    rows = []
    peak_era = slice("2010-01", "2012-12")
    quiet_era = slice("2020-01", "2026-10")
    tot_peak = piv.loc[peak_era].sum().sum()
    tot_quiet = piv.loc[quiet_era].sum().sum()
    for b in order:
        s, s3 = piv[b], sm[b]
        nz = s[s > 0]
        active = (s.index >= nz.index.min()) & (s.index <= nz.index.max())
        pk3, pk3v, hl_month, hl = half_life(s3, active)
        pk12, pk12v, hl12_month, hl12 = half_life(sm12[b].fillna(0), active)
        mp, mq = s.loc[peak_era].mean(), s.loc[quiet_era].mean()
        rows.append({
            "board_id": b, "board": boards.at[b, "name"], "category": boards.at[b, "category"],
            "posts": int(s.sum()), "first_month": nz.index.min(), "last_month": nz.index.max(),
            "peak_month_raw": s.idxmax(), "peak_posts_raw": int(s.max()),
            "peak_month_3mo": pk3, "peak_posts_3mo": pk3v,
            "half_life_end_month": hl_month, "half_life_months": hl,
            "peak_month_12mo": pk12, "peak_posts_12mo": pk12v,
            "half_life_end_month_12mo": hl12_month, "half_life_months_12mo": hl12,
            "mean_monthly_2010_2012": mp, "mean_monthly_2020_2026": mq,
            "retention_quiet_vs_peak": mq / mp if mp > 0 else np.nan,
            "share_2010_2012": s.loc[peak_era].sum() / tot_peak,
            "share_2020_2026": s.loc[quiet_era].sum() / tot_quiet,
            "posts_2020_2026": int(s.loc[quiet_era].sum()),
        })
    life = pd.DataFrame(rows)
    life.to_csv(f"{out}/board_lifecycle.csv", index=False)

    # small multiples
    nb = len(order)
    ncol = 5
    nrow = int(np.ceil(nb / ncol))
    fig, axes = plt.subplots(nrow, ncol, figsize=(20, 3.0 * nrow), sharex=True)
    x = mts(months)
    for ax, b in zip(axes.flat, order):
        r = life[life.board_id == b].iloc[0]
        shade_phases(ax, label=False)
        ax.plot(x, piv[b], color="#9fb6cd", lw=.6)
        ax.plot(x, sm[b], color="#1f4e79", lw=1.2)
        i = months.get_loc(r.peak_month_3mo)
        ax.plot(x[i], r.peak_posts_3mo, "o", color="#c0504d", ms=4)
        if r.half_life_end_month:
            j = months.get_loc(r.half_life_end_month)
            ax.axvline(x[j], color="#c0504d", lw=.8, ls="--")
        hl = "n/a" if np.isnan(r.half_life_months) else f"{int(r.half_life_months)}"
        hl12 = "n/a" if np.isnan(r.half_life_months_12mo) else f"{int(r.half_life_months_12mo)}"
        ax.set_title(f"{r.board} — peak {r.peak_month_3mo}\nhalf-life {hl} mo (3-mo mean), {hl12} mo (12-mo)",
                     fontsize=8.5)
        ax.tick_params(labelsize=7)
        ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, p: f"{v:,.0f}"))
        ax.xaxis.set_major_locator(mdates.YearLocator(5))
        ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    for ax in list(axes.flat)[nb:]:
        ax.set_visible(False)
    fig.suptitle("Board lifecycles: monthly posts (light) and 3-month mean (dark); red dot = peak, "
                 "dashed = month after which the 3-month mean stays below 50% of peak (own y-scale per board)",
                 fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    fig.savefig(f"{out}/board_small_multiples.png", dpi=DPI)
    plt.close(fig)

    # share stacked area (quarterly)
    q_ = piv.copy()
    q_.index = pd.PeriodIndex(q_.index, freq="M").asfreq("Q")
    q_ = q_.groupby(level=0).sum()
    top = list(order[:9])
    share = q_[top].copy()
    share["Other"] = q_.drop(columns=top).sum(axis=1)
    share = share.div(share.sum(axis=1), axis=0)
    share.columns = [boards.at[c, "name"] if c != "Other" else f"Other ({nb - 9} boards)" for c in share.columns]
    share.index = share.index.astype(str)
    share.rename_axis("quarter").to_csv(f"{out}/board_share_quarterly.csv")
    fig, ax = plt.subplots(figsize=(14, 6.5))
    xq = pd.PeriodIndex(share.index, freq="Q").to_timestamp(how="start") + pd.Timedelta(days=45)
    colors = plt.cm.tab10.colors
    ax.stackplot(xq, share.T.values, labels=share.columns, colors=colors, alpha=.9)
    ot = life.set_index("board").loc["Off Topic"]
    ax.set_title(f"Share of posts by board per quarter — Off Topic held {pct(ot.share_2010_2012)} of 2010–2012 posts "
                 f"and {pct(ot.share_2020_2026)} of 2020–2026 posts", fontsize=11)
    ax.set_ylim(0, 1)
    ax.set_xlim(xq[0], xq[-1])
    ax.set_ylabel("share of archived posts")
    ax.legend(loc="upper left", bbox_to_anchor=(1.0, 1.0), fontsize=8)
    ax.xaxis.set_major_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    fig.tight_layout()
    fig.savefig(f"{out}/board_share_area.png", dpi=DPI)
    plt.close(fig)

    ret = life[(life.mean_monthly_2010_2012 > 0)].sort_values("retention_quiet_vs_peak", ascending=True)
    fig, ax = plt.subplots(figsize=(10, 7))
    ax.barh(ret.board, 100 * ret.retention_quiet_vs_peak, color="#1f4e79")
    for i, r in enumerate(ret.itertuples()):
        ax.text(100 * r.retention_quiet_vs_peak, i, f" {100 * r.retention_quiet_vs_peak:.1f}% "
                f"({r.mean_monthly_2020_2026:,.0f}/mo)", va="center", fontsize=8)
    best = ret.iloc[-1]
    ax.set_xlabel("mean monthly posts 2020–2026 as % of mean monthly posts 2010–2012")
    ax.set_title(f"Which boards held up in the quiet years? {best.board} kept "
                 f"{100 * best.retention_quiet_vs_peak:.1f}% of its 2010–2012 volume", fontsize=11)
    ax.set_xlim(0, 100 * ret.retention_quiet_vs_peak.max() * 1.35)
    fig.tight_layout()
    fig.savefig(f"{out}/board_retention.png", dpi=DPI)
    plt.close(fig)
    R.update(life=life, share=share)


# --------------------------------------------------------------------------- #
# 3. Thread dynamics
# --------------------------------------------------------------------------- #
def analyse_threads(d, out, R):
    t = d["topic"].copy()
    t = t[(t.first_at >= FIRST_MONTH) & (t.first_at < "2026-11")]
    t["year"] = t.first_at.str[:4].astype(int)
    t["replies"] = t.n_posts - 1
    t["life_days"] = (pd.to_datetime(t.last_at) - pd.to_datetime(t.first_at)).dt.total_seconds() / 86400
    rows = []
    for yr, g in t.groupby("year"):
        rho = stats.spearmanr(g.views, g.replies).statistic if len(g) > 2 else np.nan
        rows.append({
            "year": yr, "topics": len(g),
            "replies_mean": g.replies.mean(), "replies_median": g.replies.median(),
            "replies_p90": g.replies.quantile(.9),
            "zero_reply_share": (g.replies == 0).mean(),
            "lifespan_days_median": g.life_days.median(), "lifespan_days_p90": g.life_days.quantile(.9),
            "share_alive_over_30d": (g.life_days > 30).mean(),
            "authors_median": g.n_authors.median(),
            "views_median": g.views.median(), "views_p90": g.views.quantile(.9),
            "views_per_post_median": (g.views / g.n_posts).median(),
            "spearman_views_replies": rho,
            "log_slope_views_on_replies": np.polyfit(np.log10(g.replies + 1), np.log10(g.views), 1)[0],
        })
    ty = pd.DataFrame(rows)
    ty.to_csv(f"{out}/thread_by_year.csv", index=False)

    fig, axes = plt.subplots(2, 2, figsize=(14, 9))
    ax = axes[0, 0]
    ax.plot(ty.year, ty.replies_median, "o-", label="median")
    ax.plot(ty.year, ty.replies_p90, "s-", label="90th percentile")
    ax.set_yscale("log")
    ax.set_title("Replies per topic (archived posts − 1) by start year")
    ax.legend()
    ax = axes[0, 1]
    ax.plot(ty.year, ty.lifespan_days_median, "o-", label="median")
    ax.plot(ty.year, ty.lifespan_days_p90, "s-", label="90th percentile")
    ax.set_yscale("symlog", linthresh=1)
    ax.set_title("Thread lifespan, first to last post (days)")
    ax.legend()
    ax = axes[1, 0]
    ax.plot(ty.year, 100 * ty.zero_reply_share, "o-", color="#c0504d")
    ax.set_ylabel("%")
    ax.set_title("Share of topics with zero replies")
    ax2 = ax.twinx()
    ax2.bar(ty.year, ty.topics, alpha=.2, color="grey")
    ax2.set_ylabel("topics started (bars)")
    ax = axes[1, 1]
    ax.plot(ty.year, ty.spearman_views_replies, "o-", color="#4f8f3a", label="Spearman ρ(views, replies)")
    ax.set_ylim(0, 1)
    ax.set_ylabel("ρ")
    ax2 = ax.twinx()
    ax2.plot(ty.year, ty.views_per_post_median, "s--", color="#8064a2", label="median views per post")
    ax2.set_ylabel("views per post (median)")
    ax.set_title("Views vs replies (topics.views, cumulative to the 2026 crawl)")
    h1, l1 = ax.get_legend_handles_labels()
    h2, l2 = ax2.get_legend_handles_labels()
    ax.legend(h1 + h2, l1 + l2, fontsize=8, loc="lower left")
    for a in axes.flat:
        a.grid(alpha=.3)
    pk = ty.loc[ty.replies_median.idxmax()]
    last = ty[ty.year == 2025].iloc[0]
    fig.suptitle(f"Thread dynamics: median replies peaked at {pk.replies_median:.0f} ({int(pk.year)}); "
                 f"2025 topics: median {last.replies_median:.0f} replies, "
                 f"{pct(last.zero_reply_share)} unanswered", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.96))
    fig.savefig(f"{out}/thread_dynamics.png", dpi=DPI)
    plt.close(fig)

    fig, axes = plt.subplots(1, 4, figsize=(18, 4.8), sharex=True, sharey=True)
    for ax, (name, a, b) in zip(axes, SLIDE_PHASES):
        mo = t.first_at.str[:7]
        g = t[(mo >= a) & (mo <= b)]
        ax.hexbin(np.log10(g.replies + 1), np.log10(g.views), gridsize=40, bins="log", cmap="viridis", mincnt=1)
        rho = stats.spearmanr(g.views, g.replies).statistic
        ax.set_title(f"{name} {a[:4]}–{b[:4]}: n={len(g):,}, ρ={rho:.2f}", fontsize=9)
        ax.set_xlabel("log10(replies + 1)")
    axes[0].set_ylabel("log10(views)")
    fig.suptitle("Views grow with replies in every era (topics by start date; slide phases)", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(f"{out}/views_vs_replies.png", dpi=DPI)
    plt.close(fig)
    R.update(ty=ty, n_topics_used=len(t), topic_all=d["topic"])


# --------------------------------------------------------------------------- #
# 4. Rhythm
# --------------------------------------------------------------------------- #
WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]


def analyse_rhythm(d, out, R):
    r = d["rhythm"].dropna().copy()
    r = r[(r.year >= 2005) & (r.year <= 2026)]
    r["era"] = None
    for name, a, b in SLIDE_PHASES:
        r.loc[(r.year >= int(a[:4])) & (r.year <= int(b[:4])), "era"] = f"{name} {a[:4]}–{b[:4]}"
    eras = [f"{n} {a[:4]}–{b[:4]}" for n, a, b in SLIDE_PHASES]
    hour = r.pivot_table(index="hour", columns="era", values="posts", aggfunc="sum")[eras]
    hour_share = hour / hour.sum()
    wd = r.pivot_table(index="weekday", columns="era", values="posts", aggfunc="sum")[eras]
    wd_share = wd / wd.sum()
    hour_share.to_csv(f"{out}/rhythm_hour_share.csv")
    wd_share.rename(index=dict(enumerate(WEEKDAYS))).to_csv(f"{out}/rhythm_weekday_share.csv")
    met = []
    for e in eras:
        hs = hour_share[e]
        met.append({"era": e, "posts": int(hour[e].sum()), "peak_hour": int(hs.idxmax()),
                    "peak_hour_share": hs.max(), "trough_hour": int(hs.idxmin()), "trough_hour_share": hs.min(),
                    "peak_to_trough": hs.max() / hs.min(),
                    "share_00_05": hs.loc[0:5].sum(), "share_18_23": hs.loc[18:23].sum(),
                    "weekend_share": wd_share[e].loc[[0, 6]].sum(),
                    "busiest_weekday": WEEKDAYS[int(wd_share[e].idxmax())],
                    "quietest_weekday": WEEKDAYS[int(wd_share[e].idxmin())]})
    met = pd.DataFrame(met)
    met.to_csv(f"{out}/rhythm_metrics.csv", index=False)
    yr = r.pivot_table(index="year", columns="hour", values="posts", aggfunc="sum").fillna(0)
    yr_share = yr.div(yr.sum(axis=1), axis=0)
    yearly = pd.DataFrame({"peak_hour": yr_share.idxmax(axis=1), "trough_hour": yr_share.idxmin(axis=1),
                           "share_00_05": yr_share.loc[:, 0:5].sum(axis=1)})
    yearly.to_csv(f"{out}/rhythm_by_year.csv")

    fig, axes = plt.subplots(1, 2, figsize=(15, 5))
    for e in eras:
        axes[0].plot(hour_share.index, 100 * hour_share[e], "o-", ms=3, label=e)
        axes[1].plot(range(7), 100 * wd_share[e], "o-", ms=4, label=e)
    axes[0].set_xticks(range(0, 24, 2))
    axes[0].set_xlabel("hour of day (forum-local time as shown to a guest; UTC offset unknown)")
    axes[0].set_ylabel("% of era's posts")
    axes[1].set_xticks(range(7))
    axes[1].set_xticklabels(WEEKDAYS)
    axes[1].set_ylabel("% of era's posts")
    for a in axes:
        a.grid(alpha=.3)
        a.legend(fontsize=8)
    m0, m3 = met.iloc[0], met.iloc[3]
    fig.suptitle(f"Daily rhythm: peak hour {m0.peak_hour}:00 in {m0.era} vs {m3.peak_hour}:00 in {m3.era}; "
                 f"peak/trough ratio {m0.peak_to_trough:.1f}× vs {m3.peak_to_trough:.1f}×", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(f"{out}/rhythm_profiles.png", dpi=DPI)
    plt.close(fig)

    fig, axes = plt.subplots(1, 4, figsize=(20, 4), sharey=True)
    for ax, e in zip(axes, eras):
        sub = r[r.era == e].pivot_table(index="weekday", columns="hour", values="posts", aggfunc="sum") \
            .reindex(index=range(7), columns=range(24)).fillna(0)
        im = ax.imshow(100 * sub / sub.values.sum(), aspect="auto", cmap="magma")
        ax.set_yticks(range(7))
        ax.set_yticklabels(WEEKDAYS)
        ax.set_xticks(range(0, 24, 3))
        ax.set_xlabel("hour (forum-local)")
        ax.set_title(e, fontsize=10)
        fig.colorbar(im, ax=ax, fraction=.04, label="% of era posts")
    fig.suptitle("Weekday × hour heat maps by era (share of the era's posts)", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.92))
    fig.savefig(f"{out}/rhythm_heatmaps.png", dpi=DPI)
    plt.close(fig)
    R.update(rh=met, rh_year=yearly, hour_share=hour_share)


# --------------------------------------------------------------------------- #
# 5. Sign-ups vs posters
# --------------------------------------------------------------------------- #
def analyse_signups(d, out, R):
    a = d["authors"].copy()
    a["first_month"] = a.first_at.str[:7]
    months = month_index()
    first = a.groupby("first_month").size().reindex(months).fillna(0).astype(int)
    st = d["stats"].set_index("month")
    s = pd.DataFrame({"first_time_posters": first}).join(st[["new_members"]], how="left")
    s["new_posters_per_signup"] = s.first_time_posters / s.new_members
    s["signups_minus_new_posters"] = s.new_members - s.first_time_posters
    s.rename_axis("month").to_csv(f"{out}/signups_vs_posters_monthly.csv")
    sy = s.loc["2009-08":].copy()
    sy["year"] = sy.index.str[:4].astype(int)
    yearly = sy.groupby("year")[["new_members", "first_time_posters"]].sum()
    yearly["new_posters_per_signup"] = yearly.first_time_posters / yearly.new_members
    yearly["months_covered"] = sy.groupby("year").size()
    yearly.to_csv(f"{out}/signups_vs_posters_yearly.csv")

    # account ids are assigned sequentially at registration
    max_id = int(a.author_id.max())
    max_row = a[a.author_id == max_id].iloc[0]
    mem = d["members"].set_index("author_id")
    max_joined = mem.joined.get(max_id)
    cutoff_month = (max_joined or max_row.first_at)[:7]
    nxt = (pd.Period(cutoff_month, "M") + 1).strftime("%Y-%m")
    after = s.loc[nxt:LAST_MONTH]
    a["first_year"] = a.first_at.str[:4].astype(int)
    by_year = a.groupby("first_year").agg(new_posters=("author_id", "size"), min_id=("author_id", "min"),
                                          median_id=("author_id", "median"), max_id=("author_id", "max"),
                                          posts_by_them=("n_posts", "sum"))
    by_year.to_csv(f"{out}/new_posters_by_year_account_ids.csv")
    late_new = a[a.first_at >= "2021-01"]
    oldest_late = late_new.author_id.max() if len(late_new) else np.nan

    fig, axes = plt.subplots(2, 1, figsize=(14, 8), sharex=True)
    x = mts(s.loc["2009-08":].index)
    ss = s.loc["2009-08":]
    ax = axes[0]
    ax.plot(x, ss.new_members, color="#c0504d", label="new members (forum stats page)")
    ax.plot(x, ss.first_time_posters, color="#1f4e79", label="first-time posters (first archived post)")
    ax.axvline(pd.Timestamp(nxt + "-01"), color="black", ls="--", lw=.8)
    ax.text(pd.Timestamp(nxt + "-01"), 1.02, f" no account registered after "
            f"{cutoff_month} ever posted", transform=ax.get_xaxis_transform(), fontsize=8)
    ax.set_yscale("log")
    ax.set_ylabel("per month (log)")
    ax.legend(fontsize=8)
    ax.grid(alpha=.3)
    ax = axes[1]
    ax.plot(x, 100 * ss.new_posters_per_signup.clip(upper=2), color="#4f8f3a")
    ax.set_ylabel("first-time posters per 100 sign-ups")
    ax.grid(alpha=.3)
    ax.xaxis.set_major_locator(mdates.YearLocator(1))
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y"))
    fig.suptitle(f"Sign-ups vs posters: {fmt(after.new_members.sum())} sign-ups {nxt}…{LAST_MONTH}, "
                 f"none of whose accounts appears as a post author", fontsize=12)
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(f"{out}/signups_vs_posters.png", dpi=DPI)
    plt.close(fig)
    R.update(sg=s, sg_year=yearly, max_id=max_id, max_row=max_row, max_joined=max_joined,
             cutoff_month=cutoff_month, after_month=nxt, after=after, by_year=by_year,
             oldest_late=oldest_late, n_late_new=len(late_new), n_members_joined=len(mem),
             latest_member=d["totals"].get("latest_member", "n/a"))


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def write_report(d, out, R, runtime):
    m, phases, segs, seg_sel = R["m"], R["phases"], R["segs"], R["seg_sel"]
    tot = d["totals"]
    oor = d["out_of_range"]
    peak = R["peak_mo"]
    yearly_posts = m.groupby(m.index.str[:4])["posts"].sum()
    pyear = yearly_posts.idxmax()
    pm = m["posters"].idxmax()
    pt = m["topics_started"].idxmax()
    cov = m.loc["2009-08":]
    k_bic = R["k_bic"]
    L = []
    w = L.append
    w("# Decline of the Blockland Forums, 2005–2026\n")
    w(f"Generated by `analysis/decline.py` in {runtime:.0f} s. Source: `data/derived/core.db` "
      f"({fmt(int(m['posts'].sum() + sum(x or 0 for x in oor)))} real posts, ad rows excluded) with "
      f"`data/forum.db` attached read-only for boards, topics, members and the forum's statistics page.\n")
    w("## Scope and caveats\n")
    w(f"- Months {FIRST_MONTH}…{LAST_MONTH}: {fmt(int(m['posts'].sum()))} posts. The brief asked for "
      f"…{REQUESTED_LAST}; the archive has no posts after 2026-10-30 (crawl date), so {REQUESTED_LAST} is "
      f"omitted rather than shown as zero; {LAST_MONTH} is essentially complete (to the 30th). Excluded: "
      f"{oor[0]} post with no date, {oor[1]} posts dated before {FIRST_MONTH} (clock bugs), {oor[2] or 0} after.")
    w("- Timestamps are forum-local, i.e. as SMF rendered them to a logged-out crawler. The pages do not "
      "state the UTC offset, so hours are on the forum's clock (whether DST was applied is unknown). "
      "Era comparisons are on the same clock and remain valid.")
    w(f"- The archive holds 98.8% of the forum's own post counter (`analysis/out/integrity.md`). The forum's "
      f"statistics page starts 2009-08: {fmt(int(m.loc[:'2009-07', 'posts'].sum()))} archived posts predate it.")
    w("- \"Active posters\" = distinct non-null author ids in a month "
      f"({fmt(int(m['guest_posts'].sum()))} guest/deleted-author posts are counted as posts but not as posters).")
    w("- \"Topics started\" = topics whose first *archived* post falls in the month; replies = archived posts − 1.")
    w("- Topic titles are as of the 2026 crawl; long-running megathreads were often renamed later (e.g. the "
      "Minecraft megathread's title mentions update 1.12 although its 2010 spike predates it).\n")

    w("## 1. The decline curve\n")
    w("Figures: `decline_log.png`, `decline_linear.png`, `eras_segmentation.png`, `coverage_ratio.png`. "
      "Tables: `monthly.csv`, `segments.csv`, `segmentation_model_selection.csv`, `slide_phases.csv`, "
      "`spikes_and_driving_topics.csv`, `mom_extremes.csv`, `events.csv`.\n")
    w(f"- Peak month by posts: **{peak}** with {fmt(m.at[peak, 'posts'])} posts; peak year **{pyear}** "
      f"({fmt(yearly_posts[pyear])} posts). Peak topics-started month: {pt} ({fmt(m.at[pt, 'topics_started'])}); "
      f"peak active-poster month: {pm} ({fmt(m.at[pm, 'posters'])} distinct authors).")
    y25 = yearly_posts.get("2025", np.nan)
    w(f"- 2025: {fmt(y25)} posts = {pct(y25 / yearly_posts[pyear], 2)} of {pyear}. 2026 (Jan–Oct) averaged "
      f"{fmt(m.loc['2026-01':, 'posts'].mean())} posts, {fmt(m.loc['2026-01':, 'topics_started'].mean(), 1)} topics "
      f"and {fmt(m.loc['2026-01':, 'posters'].mean(), 1)} active posters per month.")
    w(f"- Posts per active poster per month: {m.at[peak, 'posts'] / m.at[peak, 'posters']:.1f} at the peak month "
      f"vs {m.loc['2026-01':, 'posts'].sum() / m.loc['2026-01':, 'posters'].sum():.1f} in 2026.\n")
    w("Yearly totals:\n")
    yt = pd.DataFrame({"year": yearly_posts.index, "posts": yearly_posts.values.astype(int),
                       "change_vs_prev_year": yearly_posts.pct_change().values,
                       "topics_started": m.groupby(m.index.str[:4])["topics_started"].sum().values.astype(int),
                       "mean_monthly_posters": m.groupby(m.index.str[:4])["posters"].mean().values})
    w(md_table(yt, {"year": str, "mean_monthly_posters": lambda v: f"{v:,.0f}",
                    "change_vs_prev_year": lambda v: f"{100 * v:+.1f}%"}) + "\n")
    w("(2005: Oct–Dec only; 2026: Jan–Oct only.)\n")

    w("### Coverage check against the forum's statistics page\n")
    r = cov["ratio_posts_archived_stats"]
    w(f"For {len(cov)} months 2009-08…{LAST_MONTH}: archived posts / stats new_posts has median "
      f"**{r.median():.3f}**, IQR {r.quantile(.25):.3f}–{r.quantile(.75):.3f}, min {r.min():.3f} ({r.idxmin()}), "
      f"max {r.max():.3f} ({r.idxmax()}). Summed: {fmt(int(cov['posts'].sum()))} archived vs "
      f"{fmt(int(cov['new_posts'].sum()))} on the stats page = {pct(cov['posts'].sum() / cov['new_posts'].sum(), 2)}. "
      f"Topics: median ratio {cov['ratio_topics_archived_stats'].median():.3f}. Months with ratio < 0.9: "
      f"{int((r < .9).sum())}; > 1.05: {int((r > 1.05).sum())}.")
    low = r.sort_values().head(5)
    w("Lowest-coverage months: " + ", ".join(f"{k} ({v:.3f})" for k, v in low.items()) + ".")
    high = r.sort_values(ascending=False).head(3)
    w("Highest: " + ", ".join(f"{k} ({v:.3f}: {fmt(int(cov.at[k, 'posts']))} archived vs "
                              f"{fmt(int(cov.at[k, 'new_posts']))} on the stats page)" for k, v in high.items()) +
      ". Ratios well above 1 are stats-page undercounts, not extra archive data: the stats page starts partway "
      "into 2009-08, the 2017-06 figure is far below both neighbouring months "
      f"({fmt(int(cov.at['2017-05', 'new_posts']))} and {fmt(int(cov.at['2017-07', 'new_posts']))}), and the "
      f"stats page was read on 2026-10-20, before {LAST_MONTH} ended. Ratios below 1 reflect posts later deleted "
      f"or posted in boards hidden from guests (the forum reports {tot.get('total_boards')} boards; "
      f"{len(d['boards'])} are visible). Outside these "
      "months the archive tracks the forum's own counter closely, so the curve's shape is not an artefact of "
      "crawl gaps.\n")

    w("### Objective eras vs the slide's phases\n")
    w(f"Method: exact optimal segmentation (dynamic programming) of log10(monthly posts) into k independent "
      f"linear segments, each ≥ 12 months, k = 1…8; k chosen by BIC = n·ln(RSS/n) + (3k−1)·ln n "
      f"(n = {len(m)} months). BIC picks **k = {k_bic}**.\n")
    w(md_table(seg_sel, {"k": str, "rss": lambda v: f"{v:.3f}", "bic": lambda v: f"{v:.1f}"}) + "\n")
    s2 = segs.copy()
    s2["pct_change_per_year"] = s2["pct_change_per_year"].map(lambda v: f"{100 * v:+.1f}%")
    w(md_table(s2[["model", "start", "end", "months", "mean_posts_per_month", "fitted_start", "fitted_end",
                   "pct_change_per_year"]],
               {"months": str, "mean_posts_per_month": lambda v: f"{v:,.0f}", "fitted_start": lambda v: f"{v:,.0f}",
                "fitted_end": lambda v: f"{v:,.0f}"}) + "\n")
    w("The slide's phases measured on the same data (growth rate = OLS slope of log posts within the phase):\n")
    p2 = phases.copy()
    p2["pct_change_per_year_ols"] = p2["pct_change_per_year_ols"].map(lambda v: f"{100 * v:+.1f}%")
    w(md_table(p2, {"months": str, "mean_posts_per_month": lambda v: f"{v:,.0f}",
                    "mean_posters_per_month": lambda v: f"{v:,.0f}"}) + "\n")
    sols = R["sols"]
    months = month_index()
    yp = m.groupby(m.index.str[:4])["posts"].sum()
    yoy = yp.pct_change()
    seg = {k: [months[i] for i in v] for k, v in sols.items()}
    below = m["posts"] < 5000
    stay_below = next(mo for mo in months if below.loc[mo:].all())
    bic_rows = segs[segs.model.str.startswith("bic")]
    w(f"Comparison with the slide (2010-01, 2013-01, 2020-01 boundaries):\n")
    w(f"- **Growth → peak.** The 3- and 4-segment fits end the growth phase at {seg[3][0]}; the slide's 2010-01 is "
      f"within {abs(months.get_loc(seg[3][0]) - months.get_loc('2010-01'))} months. Growth was explosive early "
      f"and slowed steadily (BIC segments: " + ", ".join(
          f"{r.start}…{r.end} {100 * r.pct_change_per_year:+.0f}%/yr" for r in bic_rows.head(3).itertuples()) + ").")
    w(f"- **Peak.** The single strongest break (k = 2) is {seg[2][0]}; with k ≥ 5 the rise ends at {seg[5][1]}, "
      f"right after the all-time peak month {R['peak_mo']}. So the data put the turn ~"
      f"{months.get_loc('2013-01') - months.get_loc(seg[5][1])} months before the slide's 2013-01. The slide's 2013 "
      f"boundary does mark the first large drop in *yearly* totals: 2012→2013 "
      f"{100 * yoy['2013']:+.1f}% after 2011→2012 {100 * yoy['2012']:+.1f}%, followed by 2013→2014 "
      f"{100 * yoy['2014']:+.1f}%, i.e. 2011–2012 is a plateau at the top and 2013 is a step down rather than a "
      "change of trend.")
    w(f"- **Decline → quiet.** The decline is two-speed: about {100 * segs[segs.model == 'k4 (k=4)'].iloc[1].pct_change_per_year:+.0f}%/yr "
      f"until {seg[4][1]} and {100 * segs[segs.model == 'k4 (k=4)'].iloc[2].pct_change_per_year:+.0f}%/yr afterwards "
      f"(BIC: steepest {100 * bic_rows.pct_change_per_year.min():+.0f}%/yr in "
      f"{bic_rows.loc[bic_rows.pct_change_per_year.idxmin(), 'start']}…"
      f"{bic_rows.loc[bic_rows.pct_change_per_year.idxmin(), 'end']}). Yearly changes 2018→2019 "
      f"{100 * yoy['2019']:+.1f}%, 2019→2020 {100 * yoy['2020']:+.1f}%, 2020→2021 {100 * yoy['2021']:+.1f}%. "
      f"Posts stay below 5,000/month from {stay_below} onward. So the slide's 'quiet' phase does not begin with "
      f"a break at 2020: the steep collapse starts at {seg[4][1]} and runs through "
      f"{bic_rows.loc[bic_rows.pct_change_per_year.idxmin(), 'end']}, i.e. the slide's 2020 boundary sits in the "
      "middle of the collapse.")
    ks = [k for k in sorted(seg) if seg[k] and seg[k][-1] == seg[4][2]]
    w(f"- **A last break at {seg[4][2]}.** The fits with k = {', '.join(map(str, ks))} open a final segment at "
      f"{seg[4][2]}: the long "
      f"slide flattens and 2026 (Jan–Oct, {fmt(int(yp['2026']))} posts) already exceeds all of 2025 "
      f"({fmt(int(yp['2025']))}) — the first year-over-year increase since "
      f"{max(y for y in yoy.index if y < '2026' and yoy[y] > 0)}. Its driving threads are listed under the "
      "quiet-era spikes below.\n")

    w("### Spikes, drops and the topics behind them\n")
    w("Spikes = months with the largest excess of posts over the centred 13-month rolling median "
      "(picked greedily, ≥ 4 months apart). The driving topics are the topics with most posts in that month.\n")
    sp = R["spikes"]
    for kind, title in (("top5_excess_posts", "Top 5 spikes by excess posts"),
                        ("quiet_era_top5_ratio", "Top 5 relative spikes in the quiet era (2020+), by ratio to median")):
        w(f"**{title}**\n")
        for mo, g in sp[sp.kind == kind].groupby("month", sort=False):
            g0 = g.iloc[0]
            w(f"- **{mo}**: {fmt(g0.month_posts)} posts vs rolling median {fmt(g0.rolling13_median)} "
              f"(+{fmt(g0.excess_posts)}, ×{g0.ratio_vs_median:.2f}). Top topics: " +
              "; ".join(f"\"{r.title}\" ({r.board}, topic {r.topic_id}, {fmt(r.topic_posts_in_month)} posts = "
                        f"{pct(r.topic_share_of_month)})" for r in g.head(3).itertuples()))
        w("")
    w("Largest month-over-month changes in posts:\n")
    w("- Increases: " + ", ".join(f"{k} ({v.mom_change:+,.0f}, ×{v.mom_ratio:.2f})" for k, v in R["mom_up"].iterrows()))
    w("- Drops: " + ", ".join(f"{k} ({v.mom_change:+,.0f}, ×{v.mom_ratio:.2f})" for k, v in R["mom_down"].iterrows()))
    up_summer = sum(k[5:] in ("06", "07", "08") for k in R["mom_up"].index)
    dn_sept = sum(k[5:] == "09" for k in R["mom_down"].index)
    w(f"{up_summer} of the 5 largest rises fall in June–August and {dn_sept} of the 5 largest drops in September: "
      "the school-holiday cycle. Seasonality, 2008–2018, mean of posts ÷ centred 13-month median by calendar month "
      "(`seasonality.csv`): " + ", ".join(f"{k} ×{v:.2f}" for k, v in R["season"].items()) + ".\n")
    w("Events evidenced in the data (`events.csv`): the most-discussed Development (announcement) threads — " +
      "; ".join(f"{r.date} \"{r.event.split(': ', 1)[1]}\" ({r.evidence})"
                for r in R["events"][R["events"].event.str.startswith("Development")].itertuples()) +
      ". Board closures (last archived post before 2026): " +
      "; ".join(f"{r.event.split(chr(39))[1]} {r.month}" for r in R["events"][R["events"].event.str.startswith("Last")].itertuples()) +
      ".\n")

    w("## 2. Board lifecycles\n")
    w("Figures: `board_small_multiples.png`, `board_share_area.png`, `board_retention.png`. Tables: "
      "`board_monthly.csv`, `board_lifecycle.csv`, `board_share_quarterly.csv`.\n")
    w("Peak = month with the highest centred 3-month mean of posts (within the board's active span); half-life = "
      "months from that peak until the first month after which the 3-month mean never again reaches 50% of the "
      "peak. Because single mega-threads make 3-month peaks spiky, the same is also computed on a centred "
      "12-month mean (`_12mo` columns). Retention = mean monthly posts 2020-01…2026-10 ÷ mean monthly posts "
      "2010–2012.\n")
    life = R["life"].copy()
    lt = life[["board", "category", "posts", "first_month", "last_month", "peak_month_3mo", "peak_posts_3mo",
               "half_life_months", "peak_month_12mo", "half_life_months_12mo", "mean_monthly_2010_2012",
               "mean_monthly_2020_2026", "retention_quiet_vs_peak", "share_2010_2012", "share_2020_2026"]]
    w(md_table(lt, {"peak_posts_3mo": lambda v: f"{v:,.0f}",
                    "half_life_months": lambda v: f"{v:.0f}", "half_life_months_12mo": lambda v: f"{v:.0f}",
                    "mean_monthly_2010_2012": lambda v: f"{v:,.0f}", "mean_monthly_2020_2026": lambda v: f"{v:,.1f}",
                    "retention_quiet_vs_peak": lambda v: pct(v), "share_2010_2012": lambda v: pct(v),
                    "share_2020_2026": lambda v: pct(v)}) + "\n")
    big = life[life.posts >= 100000]
    w(f"- Boards with ≥ 100,000 posts ({len(big)}): median half-life {big.half_life_months.median():.0f} months "
      f"(3-month mean) / {big.half_life_months_12mo.median():.0f} months (12-month mean); 12-month peaks range "
      f"{big.peak_month_12mo.min()}…{big.peak_month_12mo.max()} — "
      + "; ".join(f"{r.board} {r.peak_month_12mo}" for r in big.sort_values("peak_month_12mo").itertuples()) + ".")
    alive = life[(life.mean_monthly_2010_2012 > 0) & (life.posts_2020_2026 > 0)].sort_values(
        "retention_quiet_vs_peak", ascending=False)
    busy = alive[alive.mean_monthly_2020_2026 >= 10]
    w("- Held up best in 2020–2026 (retention), all boards still active: " + "; ".join(
        f"{r.board} {pct(r.retention_quiet_vs_peak)} ({r.mean_monthly_2020_2026:,.1f}/month)"
        for r in alive.head(5).itertuples()) + ".")
    w(f"- Among the {len(busy)} boards averaging ≥ 10 posts/month in 2020–2026: " + "; ".join(
        f"{r.board} {pct(r.retention_quiet_vs_peak)} ({r.mean_monthly_2020_2026:,.1f}/month)"
        for r in busy.itertuples()) + ".")
    w("- Held up worst (still active): " + "; ".join(
        f"{r.board} {pct(r.retention_quiet_vs_peak)}" for r in alive.tail(5).itertuples()) + ".")
    sh = life.sort_values("share_2020_2026", ascending=False)
    w("- Largest shares of 2020–2026 activity: " + "; ".join(
        f"{r.board} {pct(r.share_2020_2026)} (was {pct(r.share_2010_2012)} in 2010–2012)"
        for r in sh.head(5).itertuples()) + ".")
    gain = life.assign(d=life.share_2020_2026 - life.share_2010_2012).sort_values("d", ascending=False)
    w(f"- Share gained 2010–2012 → 2020–2026: " + "; ".join(
        f"{r.board} {100 * r.d:+.1f} pp" for r in gain.head(4).itertuples()) + "; share lost: " + "; ".join(
        f"{r.board} {100 * r.d:+.1f} pp" for r in gain.tail(3).itertuples()) + ".\n")

    w("## 3. Thread dynamics\n")
    w(f"Figures: `thread_dynamics.png`, `views_vs_replies.png`. Table: `thread_by_year.csv`. "
      f"{fmt(R['n_topics_used'])} topics with archived posts (of {fmt(d['n_topics_forum'])} topic rows), grouped "
      f"by the year of their first archived post. Views are the forum's counters at crawl time "
      f"(cumulative through 2026, so older topics had longer to accrue views; they include crawler/bot hits).\n")
    ty = R["ty"]
    w(md_table(ty[["year", "topics", "replies_median", "replies_p90", "replies_mean", "zero_reply_share",
                   "lifespan_days_median", "lifespan_days_p90", "views_median", "views_per_post_median",
                   "spearman_views_replies"]],
               {"year": str, "replies_median": lambda v: f"{v:.0f}", "replies_p90": lambda v: f"{v:.0f}",
                "replies_mean": lambda v: f"{v:.1f}", "zero_reply_share": lambda v: pct(v),
                "lifespan_days_median": lambda v: f"{v:.2f}", "lifespan_days_p90": lambda v: f"{v:.0f}",
                "views_median": lambda v: f"{v:,.0f}", "views_per_post_median": lambda v: f"{v:,.0f}",
                "spearman_views_replies": lambda v: f"{v:.2f}"}) + "\n")
    tall = R["topic_all"]
    rho_all = stats.spearmanr(tall.views, tall.n_posts - 1).statistic
    w(f"- Overall Spearman ρ(views, replies) = {rho_all:.3f} over {fmt(len(tall))} topics.")
    w("- Topics started in 2026 are right-censored (the crawl ended 2026-10-30): their replies and lifespans are "
      "still growing, so their low medians and high zero-reply share are partly an artefact.")
    lo = ty.loc[ty.lifespan_days_median.idxmin()]
    w(f"- Thread tempo: median lifespan fell to {lo.lifespan_days_median:.2f} days for {int(lo.year)} topics "
      f"(conversation happened within hours) and rose again to "
      f"{ty[ty.year == 2024].lifespan_days_median.iloc[0]:.1f} days for 2024 topics — late threads are slow "
      f"trickles among few people. Median views per post rose from "
      f"{ty.views_per_post_median.min():,.0f} ({int(ty.loc[ty.views_per_post_median.idxmin(), 'year'])}) to "
      f"{ty.views_per_post_median.max():,.0f} ({int(ty.loc[ty.views_per_post_median.idxmax(), 'year'])}): late "
      "topics are read (or crawled) far more than they are answered, and the yearly Spearman ρ weakens from "
      f"≥ {ty[(ty.year >= 2007) & (ty.year <= 2018)].spearman_views_replies.min():.2f} in 2007–2018 to "
      f"{ty[ty.year == 2025].spearman_views_replies.iloc[0]:.2f} in 2025.\n")

    w("## 4. Activity rhythm\n")
    w("Figures: `rhythm_profiles.png`, `rhythm_heatmaps.png`. Tables: `rhythm_hour_share.csv`, "
      "`rhythm_weekday_share.csv`, `rhythm_metrics.csv`, `rhythm_by_year.csv`. Hours are forum-local "
      "(see caveats); eras are the slide's phases by calendar year. A 05:00 trough and a 21:00 evening peak in "
      "every busy era suggest the forum clock is close to the local time of a mainly North American audience "
      "(inference; the offset is not recorded).\n")
    rh = R["rh"]
    w(md_table(rh, {"peak_hour_share": lambda v: pct(v), "trough_hour_share": lambda v: pct(v),
                    "peak_to_trough": lambda v: f"{v:.1f}×", "share_00_05": lambda v: pct(v),
                    "share_18_23": lambda v: pct(v), "weekend_share": lambda v: pct(v)}) + "\n")
    ry = R["rh_year"]
    w("Peak hour by year: " + ", ".join(f"{y}: {int(r.peak_hour)}h" for y, r in ry.iterrows()) + ".\n")

    w("## 5. Sign-ups vs posters\n")
    w("Figure: `signups_vs_posters.png`. Tables: `signups_vs_posters_monthly.csv`, "
      "`signups_vs_posters_yearly.csv`, `new_posters_by_year_account_ids.csv`. First-time poster = author id "
      "whose earliest archived post falls in the month; sign-ups = the stats page's new_members (from 2009-08).\n")
    sgy = R["sg_year"]
    w(md_table(sgy.reset_index(), {"year": str, "new_posters_per_signup": lambda v: pct(v),
                                   "months_covered": str}) + "\n")
    after = R["after"]
    mr = R["max_row"]
    by = R["by_year"]
    w(f"- SMF assigns member ids sequentially at registration. The highest account id that ever posted is "
      f"**{R['max_id']}** (first post {mr.first_at}" +
      (f", joined {R['max_joined']}" if R["max_joined"] else "") + "). Every account registered later has a "
      f"larger id, and **none of them has a single archived post** (posts in guest-hidden boards or posts deleted "
      f"before the crawl would not be visible). The id counter tracks registrations: 2013's "
      f"{fmt(int(R['sg_year'].loc[2013, 'new_members']))} sign-ups match the "
      f"{fmt(int(R['by_year'].loc[2013, 'max_id'] - R['by_year'].loc[2012, 'max_id']))}-id jump below.")
    w(f"- The stats page reports **{fmt(int(after.new_members.sum()))} sign-ups in {R['after_month']}…{LAST_MONTH}** "
      f"({len(after)} months, mean {fmt(after.new_members.mean())}/month, max {fmt(int(after.new_members.max()))} in "
      f"{after.new_members.idxmax()}); over the same months {fmt(int(after.first_time_posters.sum()))} accounts made "
      f"their first post — all of them older accounts (largest id among authors whose first post is 2021 or later: "
      f"{fmt(R['oldest_late'])}, n = {fmt(R['n_late_new'])}). Months with < 100 sign-ups in that span: " +
      (", ".join(f"{k} ({int(v)})" for k, v in after.new_members[after.new_members < 100].items()) or "none") +
      " — brief interruptions of an otherwise steady inflow.")
    s = R["sg"].loc["2009-08":]
    n_members = int(tot.get("total_members", 0))
    n_posters = int(R["by_year"].new_posters.sum())
    w(f"- Since 2009-08 overall: {fmt(int(s.new_members.sum()))} sign-ups vs {fmt(int(s.first_time_posters.sum()))} "
      f"first-time posters ({pct(s.first_time_posters.sum() / s.new_members.sum())}). The forum's totals list "
      f"{fmt(n_members)} current members, of which {fmt(n_posters)} accounts ({pct(n_posters / n_members)}) appear "
      f"as post authors. The stats page alone records {fmt(int(s.new_members.sum()))} sign-ups since 2009-08, so at "
      f"least {fmt(int(s.new_members.sum()) - n_members)} registered accounts have since been removed (pruned or "
      f"deleted). Latest registered member at crawl time: \"{tot.get('latest_member', 'n/a')}\".")
    mx = s.new_members.idxmax()
    by_ = R["by_year"]
    w(f"- Earlier sign-up surge: 2013 had {fmt(int(R['sg_year'].loc[2013, 'new_members']))} sign-ups (peak month "
      f"{mx}: {fmt(int(s.at[mx, 'new_members']))}) but only {fmt(int(R['sg_year'].loc[2013, 'first_time_posters']))} "
      f"first-time posters ({pct(R['sg_year'].loc[2013, 'new_posters_per_signup'])}); the largest account id among "
      f"posters jumps from {fmt(int(by_.loc[2012, 'max_id']))} (first posts in 2012) to "
      f"{fmt(int(by_.loc[2013, 'max_id']))} (2013), i.e. ~{fmt(int(by_.loc[2013, 'max_id'] - by_.loc[2012, 'max_id']))} "
      f"ids were consumed in a year that produced {fmt(int(by_.loc[2013, 'new_posters']))} new posters. Mass "
      "non-posting registration is therefore "
      "not only a late phenomenon.")
    w(f"- New posters by first-post year with account-id range (shows that late first-time posters are old "
      f"accounts):\n")
    w(md_table(by.reset_index().rename(columns={"first_year": "year"}),
               {"year": str, "median_id": lambda v: f"{v:,.0f}"}) + "\n")
    w(f"- members.joined was available for {fmt(R['n_members_joined'])} posting members at run time (profile crawl "
      "in progress); the id-based argument does not depend on it.\n")
    return L


def findings(R):
    """Interpretive summary placed at the top of the report; numbers from R."""
    m, life, ty, rh, sgy = R["m"], R["life"], R["ty"], R["rh"], R["sg_year"]
    peak = R["peak_mo"]
    yp = m.groupby(m.index.str[:4])["posts"].sum()
    segs = R["segs"]
    bic = segs[segs.model.str.startswith("bic")]
    k4 = segs[segs.model == "k4 (k=4)"]
    alive = life[(life.mean_monthly_2010_2012 > 0) & (life.posts_2020_2026 > 0)].sort_values(
        "retention_quiet_vs_peak", ascending=False)
    sp = R["spikes"]
    top5 = sp[sp.kind == "top5_excess_posts"].groupby("month", sort=False).first()
    after = R["after"]
    F = ["## Key findings\n"]
    F.append(f"1. **Peak and fall.** Archived posts peaked in {peak} ({fmt(m.at[peak, 'posts'])}) and in "
             f"{yp.idxmax()} ({fmt(yp.max())} for the year). 2025 had {fmt(yp.get('2025'))} posts "
             f"({pct(yp.get('2025') / yp.max(), 2)} of the peak year); 2026 runs at "
             f"{fmt(m.loc['2026-01':, 'posts'].mean())} posts and {fmt(m.loc['2026-01':, 'posters'].mean(), 1)} "
             f"active posters per month.")
    F.append(f"2. **Eras (objective).** BIC-optimal segmentation of log posts gives {len(bic)} segments: " +
             "; ".join(f"{r.start}…{r.end} ({100 * r.pct_change_per_year:+.0f}%/yr)" for r in bic.itertuples()) +
             ". Forced to 4 segments: " +
             "; ".join(f"{r.start}…{r.end} ({100 * r.pct_change_per_year:+.0f}%/yr)" for r in k4.itertuples()) + ".")
    seas = R["season"]
    aug = sum(mo.endswith("-08") for mo in top5.index)
    single = [f"{mo} ({r.board}, top topic = {pct(r.topic_posts_in_month / r.excess_posts, 0)} of the excess)"
              for mo, r in top5.iterrows() if r.topic_posts_in_month >= 0.2 * r.excess_posts]
    F.append("3. **Spikes** (largest excess over the 13-month rolling median) and their main topic: " +
             "; ".join(f"{mo} \"{r.title}\" ({r.board}, {pct(r.topic_share_of_month)} of the month's posts)"
                       for mo, r in top5.iterrows()) +
             f". {aug} of the 5 are Augusts — summer is the forum's season (2008–2018 mean ratio of posts to the "
             f"rolling median: month {seas.idxmax()} ×{seas.max():.2f}, month {seas.idxmin()} ×{seas.min():.2f}). "
             f"Spikes where a single topic supplies ≥ 20% of the excess: {', '.join(single) or 'none'}; the others "
             "are broad seasonal surges.")
    F.append(f"4. **Coverage.** Archived/stats-page posts per month: median "
             f"{m.loc['2009-08':, 'ratio_posts_archived_stats'].median():.3f}; the decline is not a crawl artefact.")
    busy = alive[alive.mean_monthly_2020_2026 >= 10]
    F.append("5. **Boards.** Retention 2020–2026 vs 2010–2012 among boards still averaging ≥ 10 posts/month: " +
             "; ".join(f"{r.board} {pct(r.retention_quiet_vs_peak)}" for r in busy.head(4).itertuples()) +
             f" (worst: {busy.iloc[-1].board} {pct(busy.iloc[-1].retention_quiet_vs_peak)}). Every board lost "
             f"≥ {pct(1 - alive.retention_quiet_vs_peak.max())} of its volume. Largest share of quiet-era posts: " +
             "; ".join(f"{r.board} {pct(r.share_2020_2026)}"
                       for r in life.sort_values('share_2020_2026', ascending=False).head(3).itertuples()) +
             f". The 'Off Topic' category's boards carry "
             f"{pct(life[life.category == 'Off Topic'].share_2020_2026.sum())} of 2020–2026 posts (vs "
             f"{pct(life[life.category == 'Off Topic'].share_2010_2012.sum())} in 2010–2012).")
    t0 = ty.loc[ty.replies_median.idxmax()]
    t25 = ty[ty.year == 2025].iloc[0]
    lo = ty.loc[ty.lifespan_days_median.idxmin()]
    F.append(f"6. **Threads.** Median replies per topic peaked at {t0.replies_median:.0f} ({int(t0.year)}); "
             f"2025 topics: median {t25.replies_median:.0f}, p90 {t25.replies_p90:.0f}, zero-reply share "
             f"{pct(t25.zero_reply_share)} (range {pct(ty.zero_reply_share.min())} in "
             f"{int(ty.loc[ty.zero_reply_share.idxmin(), 'year'])} to {pct(ty[ty.year < 2026].zero_reply_share.max())} "
             f"in {int(ty.loc[ty[ty.year < 2026].zero_reply_share.idxmax(), 'year'])}). Median thread lifespan went from "
             f"{lo.lifespan_days_median:.2f} days ({int(lo.year)}) to {t25.lifespan_days_median:.1f} days (2025): "
             f"threads did not die unanswered, they slowed down. Views track replies (Spearman ρ "
             f"{ty.spearman_views_replies.min():.2f}–{ty.spearman_views_replies.max():.2f} by year; weaker late).")
    F.append(f"7. **Rhythm** (forum-local clock): peak hour {rh.iloc[0].peak_hour}h → {rh.iloc[3].peak_hour}h, "
             f"trough {rh.iloc[0].trough_hour}h → {rh.iloc[3].trough_hour}h, peak/trough "
             f"{rh.iloc[0].peak_to_trough:.1f}× → {rh.iloc[3].peak_to_trough:.1f}×, evening (18–23h) share "
             f"{pct(rh.iloc[0].share_18_23)} → {pct(rh.iloc[3].share_18_23)}, weekend share "
             f"{pct(rh.iloc[0].weekend_share)} → {pct(rh.iloc[3].weekend_share)}, busiest day "
             f"{rh.iloc[0].busiest_weekday} → {rh.iloc[3].busiest_weekday} (Growth → Quiet era). The evening- and "
             "weekend-heavy rhythm flattened into a daytime, weekday one — consistent with a school-age audience "
             "giving way to a small adult one (interpretation).")
    late = sgy.loc[sgy.index > int(R["after_month"][:4])]
    F.append(f"8. **Sign-ups are not posters.** No account registered after {R['cutoff_month']} ever posted, yet the "
             f"stats page counts {fmt(int(after.new_members.sum()))} sign-ups {R['after_month']}…{LAST_MONTH}. "
             f"First-time posters per sign-up fell from {pct(sgy.new_posters_per_signup.max())} "
             f"({sgy.new_posters_per_signup.idxmax()}) to ≤ {pct(late.new_posters_per_signup.max(), 2)} in "
             f"{late.index.min()}–{late.index.max()}, and those few first-time posters were old accounts. This confirms "
             "the measurable half of the slide's claim (late sign-ups never post). That they are *bots* is not "
             "provable from posts alone, but it is the most plausible reading: registrations rose to "
             f"{fmt(int(late.new_members.max()))}/year ({late.new_members.idxmax()}) while the forum itself was dying, "
             f"and the newest member at crawl time is named \"{R['latest_member']}\".\n")
    return F


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.path.join(ROOT, "data/derived/core.db"))
    ap.add_argument("--forum", default=os.path.join(ROOT, "data/forum.db"))
    ap.add_argument("--out", default=os.path.join(ROOT, "analysis/out/decline"))
    args = ap.parse_args()
    t0 = time.time()
    if not os.path.exists(args.db + ".done"):
        sys.exit(f"{args.db}.done missing — run analysis/derive.py first")
    os.makedirs(args.out, exist_ok=True)
    plt.rcParams.update({"font.size": 9})
    conn = connect(args.db, args.forum)
    d = load(conn)
    R = {}
    log("curve")
    analyse_curve(conn, d, args.out, R)
    log("boards")
    analyse_boards(d, args.out, R)
    log("threads")
    analyse_threads(d, args.out, R)
    log("rhythm")
    analyse_rhythm(d, args.out, R)
    log("signups")
    analyse_signups(d, args.out, R)
    runtime = time.time() - t0
    body = write_report(d, args.out, R, runtime)
    F = findings(R)
    lines = body[:2] + F + body[2:]
    with open(os.path.join(args.out, "report.md"), "w") as fh:
        fh.write("\n".join(lines) + "\n")
    log(f"done in {runtime:.0f} s -> {args.out}")


if __name__ == "__main__":
    main()
