#!/usr/bin/env python3
"""Game or social? Board types and the rise and fall of the Blockland Forums
(proposal Question 1).

    .venv/bin/python analysis/game_vs_social.py [--db data/derived/core.db]
                                                [--forum data/forum.db]
                                                [--out analysis/out/game_vs_social]

Labels each of the 22 public boards as `game` (about Blockland itself), `social`
or `other`, then compares the two types month by month: new topics (complete
topic census, `topics.start_at`), archived posts, replies and active posters;
peak and turn-down timing; year-over-year decline; retention; windows around
game events (Steam Greenlight, Steam release, the 2020 Steam requirement,
Brickadia releases) against the prior-year window, the pre-event trend and a
placebo distribution; and member-level survival and board-type mix. The
proposal's narrow 4-vs-3 board sets and a variant with the Games board counted
as `game` are run as robustness checks.

Reads core.db (real posts only; ad rows are not in it) and ATTACHes forum.db
read-only (boards, topics, forum_totals). Writes report.md, *.png and *.csv to
--out. Re-runnable end to end.
"""
from __future__ import annotations

import argparse
import os
import sys
import time

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cohorts import CENSOR_MONTHS, kaplan_meier, km_at, km_median  # noqa: E402
from decline import (DPI, FIRST_MONTH, LAST_MONTH, ROOT, best_segmentation, connect, fit_segments,  # noqa: E402
                     fmt, log, md_table, month_index, mts, pct, q, segment_costs)

FIRST_DAY = "2005-10-01"          # earlier timestamps are clock bugs
TYPES = ["game", "social"]
TYPE_CODE = {"game": 0, "social": 1, "other": 2}
COLORS = {"game": "#2e75b6", "social": "#c55a11", "other": "#999999", "both": "#7f7f7f"}
PEAK = ("2010-01", "2012-12")     # reference era for retention (same as decline.py)
QUIET = ("2020-01", LAST_MONTH)
WINDOW_DAYS = 182                 # event windows: 26 weeks before vs 26 weeks after
TREND_WEEKS = 104                 # pre-event trend fitted on this many weeks
PLACEBO_SPAN_MONTHS = 48          # placebo dates within +-48 months of the event ...
PLACEBO_EXCLUDE_MONTHS = 12       # ... but at least 12 months away from it

# board_id -> (type, reasoning). The board's own description is added from the boards table.
LABELS = {
    1: ("game", "Blockland Forums category; described as Blockland talk"),
    3: ("game", "installing / playing the game"),
    9: ("game", "in-game clans (Blockland groups that build and play together)"),
    13: ("game", "Age of Time, Badspot's earlier game project; game discussion"),
    16: ("game", "clans for Age of Time; same reasoning as Clan Discussion"),
    20: ("game", "screenshots of Blockland builds"),
    24: ("game", "Blockland Files category: Ogg loops used as in-game music bricks"),
    26: ("game", "Blockland map making (map2dif / mission editor)"),
    28: ("game", "feature suggestions and add-on requests for Blockland"),
    29: ("game", "Blockland/Torque modding and scripting"),
    34: ("game", "Blockland Files category: finished add-ons"),
    35: ("game", "finished Blockland maps"),
    37: ("game", "Blockland Files category: avatar faces, decals, print textures"),
    41: ("game", "Announcements category: Badspot's update posts"),
    43: ("game", "Blockland Files category: game-mode add-ons"),
    44: ("game", "Blockland Files category: sky boxes, water, day cycles"),
    14: ("social", "Off Topic category: anything not about Blockland"),
    19: ("social", "Off Topic category: forum games (word games, 'post above you')"),
    31: ("social", "Off Topic category: interpersonal / internet drama"),
    32: ("social", "Off Topic category: other video games, i.e. not about Blockland"),
    39: ("social", "Off Topic category: non-Blockland art, writing, music (Blockland builds go to Gallery)"),
    45: ("other", "one-day April Fools 2016 anonymous-posting event; threads collected from across "
                  "the forum, original board unknown"),
}
NARROW = {"game": [3, 34, 20, 28], "social": [14, 31, 19]}
VARIANT_NOTES = {
    "main": "all 22 boards: 16 game, 5 social (the forum's own Off Topic category), April Fools 2016 = other",
    "narrow": "proposal's sets only: game = Help, Add-Ons, Gallery, Suggestions & Requests; "
              "social = Off Topic, Drama, Forum Games; the other 15 boards excluded",
    "games_as_game": "main, but the Games board (other video games) counted as game",
}

EVENTS = [
    dict(key="greenlight", date="2012-09-12", label="Steam Greenlight campaign opens",
         sources=["https://forum.blockland.us/index.php?topic=208195.0"],
         evidence="Badspot, Development board, '2012/09/12 - Steam Greenlight' (first post 2012-09-12 19:22)"),
    dict(key="greenlit", date="2013-08-28", label="Blockland greenlit",
         sources=["https://forum.blockland.us/index.php?topic=240482.0"],
         evidence="Rotondo, Development board, '2013/08/28 - Blockland has been greenlit!'"),
    dict(key="steam_release", date="2013-12-16", label="Released on Steam",
         sources=["https://forum.blockland.us/index.php?topic=242718.msg7123592#msg7123592",
                  "https://blockland.us/News-Archive.html",
                  "https://en.wikipedia.org/wiki/Blockland_(video_game)"],
         evidence="Badspot 2013-12-16 12:07 'Blockland is now available on steam.' in '2013/10/03 - Steam "
                  "Status'; blockland.us news 'Blockland on Steam! 2013-12-16'; Wikipedia infobox "
                  "'December 16, 2013 (Steam)'. The Steam store page shows only the 2007 retail date"),
    dict(key="brickadia_a4", date="2019-09-07", label="Brickadia Alpha 4",
         sources=["https://brickadia.com/blog/brickadia-alpha-4"],
         evidence="Brickadia blog post dated Sep 7, 2019 (successor game by former Blockland players)"),
    dict(key="steam_required", date="2020-05-20", label="Steam required (r2023)",
         sources=["https://forum.blockland.us/index.php?topic=325891.0",
                  "https://blockland.us/News-Archive.html"],
         evidence="Badspot 2020-05-20 'Blockland r2023: The Blockland client now requires Steam to join "
                  "internet games'; blockland.us news 'Steam Required 2020-05-29'. Preceded by a stolen-key "
                  "incident and partial key-auth shutdown (r2005, 2020-05-03)"),
    dict(key="brickadia_ea", date="2025-07-11", label="Brickadia Early Access",
         sources=["https://brickadia.com/blog/brickadia-early-access-is-now-available"],
         evidence="Brickadia blog 'BRICKADIA EARLY ACCESS IS NOW AVAILABLE', Jul 11, 2025 (Steam)"),
]


def savefig(fig, path):
    fig.tight_layout()
    fig.savefig(path, dpi=DPI)
    plt.close(fig)


def pp(x, nd=1):
    """signed percentage"""
    return "n/a" if x is None or not np.isfinite(x) else f"{100 * x:+.{nd}f}%"


def event_lines(ax, which=None, label=True, y=0.98):
    for e in EVENTS:
        if which and e["key"] not in which:
            continue
        x = pd.Timestamp(e["date"])
        ax.axvline(x, color="#555", lw=.7, ls=":")
        if label:
            ax.text(x, y, " " + e["label"], transform=ax.get_xaxis_transform(), rotation=90,
                    fontsize=6.5, va="top", ha="right", color="#333")


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
def load(conn):
    d = {}
    d["boards"] = q(conn, "SELECT id AS board_id, name, category, description, topics AS forum_topics, "
                          "posts AS forum_posts FROM f.boards ORDER BY id")
    d["totals"] = dict(conn.execute("SELECT key, value FROM f.forum_totals").fetchall())
    log("topic census")
    t = q(conn, "SELECT id AS topic_id, board_id, title, start_at, replies, first_msg_id FROM f.topics")
    d["titles"] = t.set_index("topic_id")[["board_id", "title", "replies"]]
    # 'MOVED:' stubs left in the origin board; the stub's first post links to the moved topic
    mv = q(conn, "SELECT t.id AS stub_id, t.board_id AS from_board, p.body_text FROM f.topics t "
                 "JOIN f.posts p ON p.id = t.first_msg_id WHERE t.title LIKE 'MOVED:%'")
    mv["to_topic"] = pd.to_numeric(mv.body_text.str.extract(r"topic=(\d+)")[0], errors="coerce")
    d["moved"] = mv.drop(columns="body_text")
    d["n_topics_rows"] = len(t)
    d["topics_no_start"] = int(t.start_at.isna().sum())
    d["topics_early"] = int((t.start_at < FIRST_DAY).sum())
    t = t[t.start_at.notna() & (t.start_at >= FIRST_DAY)].copy()
    t["ts"] = pd.to_datetime(t.start_at, format="%Y-%m-%d %H:%M:%S")
    d["topics"] = t
    log("posts (one scan of core.db)")
    cur = conn.execute("SELECT id, topic_id, board_id, coalesce(author_id, -1), posted_at FROM posts "
                       "WHERE posted_at >= ?", (FIRST_DAY,))
    parts = []
    while True:
        rows = cur.fetchmany(1_000_000)
        if not rows:
            break
        p = pd.DataFrame(rows, columns=["id", "topic_id", "board_id", "author_id", "posted_at"])
        p["ts"] = pd.to_datetime(p.pop("posted_at"), format="%Y-%m-%d %H:%M:%S")
        parts.append(p.astype({"topic_id": "int32", "board_id": "int16", "author_id": "int32"}))
    P = pd.concat(parts, ignore_index=True)
    del parts
    P["is_start"] = np.isin(P.id.to_numpy(), t.first_msg_id.dropna().to_numpy())
    P["mi"] = ((P.ts.dt.year - 2005) * 12 + P.ts.dt.month - 10).astype("int16")
    P["year"] = P.ts.dt.year.astype("int16")
    t["mi"] = ((t.ts.dt.year - 2005) * 12 + t.ts.dt.month - 10).astype("int16")
    d["posts"] = P
    d["n_posts_all"] = conn.execute("SELECT count(*) FROM posts").fetchone()[0]
    d["end"] = P.ts.max()
    log(f"{len(P):,} posts, {len(t):,} dated topics")
    return d


def variant_maps(boards):
    ids = boards.board_id.tolist()
    main = {b: LABELS[b][0] for b in ids}
    narrow = {b: k for k, bs in NARROW.items() for b in bs}
    gag = dict(main)
    gag[32] = "game"
    return {"main": main, "narrow": narrow, "games_as_game": gag}


def code_array(vmap):
    a = np.full(64, -1, dtype=np.int8)
    for b, k in vmap.items():
        a[b] = TYPE_CODE[k]
    return a


def monthly_by_type(d, vmap):
    """DataFrame indexed by month with columns (metric, type) incl. type 'all' = every board."""
    months = month_index()
    n = len(months)
    P, T = d["posts"], d["topics"]
    code = code_array(vmap)
    pt = code[P.board_id.to_numpy()]
    tt = code[T.board_id.to_numpy()]
    mi = P.mi.to_numpy()
    out = {}
    first = d["first_post"]  # per author: mi, board_id of first post
    fcode = code[first.board_id.to_numpy()]
    for k in ["game", "social", "other", "all"]:
        sel = np.ones(len(P), bool) if k == "all" else pt == TYPE_CODE[k]
        tsel = np.ones(len(T), bool) if k == "all" else tt == TYPE_CODE[k]
        fsel = np.ones(len(first), bool) if k == "all" else fcode == TYPE_CODE[k]
        out[("posts", k)] = np.bincount(mi[sel], minlength=n)[:n]
        out[("topics_archived", k)] = np.bincount(mi[sel & P.is_start.to_numpy()], minlength=n)[:n]
        out[("topics", k)] = np.bincount(T.mi.to_numpy()[tsel], minlength=n)[:n]
        out[("census_replies_by_start", k)] = np.bincount(T.mi.to_numpy()[tsel], weights=T.replies.to_numpy()[tsel],
                                                          minlength=n)[:n]
        out[("new_posters", k)] = np.bincount(first.mi.to_numpy()[fsel], minlength=n)[:n]
        a = P.loc[sel & (P.author_id.to_numpy() >= 0), ["mi", "author_id"]]
        out[("posters", k)] = a.groupby("mi").author_id.nunique().reindex(range(n), fill_value=0).to_numpy()
    m = pd.DataFrame(out, index=months)
    for k in ["game", "social", "other", "all"]:
        m[("replies", k)] = m[("posts", k)] - m[("topics_archived", k)]
    m.columns = pd.MultiIndex.from_tuples(m.columns, names=["metric", "type"])
    return m.sort_index(axis=1)


# --------------------------------------------------------------------------- #
# 1. Labels and shares
# --------------------------------------------------------------------------- #
def analyse_labels(d, out, R):
    b = d["boards"].copy()
    P, T = d["posts"], d["topics"]
    arch = P.groupby("board_id").size()
    cens = T.groupby("board_id").agg(census_topics=("topic_id", "size"), census_replies=("replies", "sum"))
    b["type"] = b.board_id.map(lambda x: LABELS[x][0])
    b["reasoning"] = b.board_id.map(lambda x: LABELS[x][1])
    b["narrow_set"] = b.board_id.map({x: k for k, bs in NARROW.items() for x in bs}).fillna("")
    b["archived_posts"] = b.board_id.map(arch).fillna(0).astype(int)
    b["census_topics"] = b.board_id.map(cens.census_topics).fillna(0).astype(int)
    b["census_posts"] = b.census_topics + b.board_id.map(cens.census_replies).fillna(0).astype(int)
    b = b.sort_values(["type", "archived_posts"], ascending=[True, False])
    b.to_csv(f"{out}/board_labels.csv", index=False)
    R["labels"] = b

    # which definition gives "about 72%"?
    S3, G4 = NARROW["social"], NARROW["game"]
    soc5 = [x for x, (k, _) in LABELS.items() if k == "social"]
    rows = []
    for src, col in [("forum board counters (boards.posts)", "forum_posts"),
                     ("archived posts", "archived_posts"),
                     ("topic census: topics + replies", "census_posts"),
                     ("topic census: topics", "census_topics")]:
        v = b.set_index("board_id")[col]
        tot = v.sum()
        rows += [
            {"source": src, "numerator": "Off Topic + Drama + Forum Games", "denominator": "all 22 boards",
             "share": v[S3].sum() / tot},
            {"source": src, "numerator": "5 social boards (Off Topic category)", "denominator": "all 22 boards",
             "share": v[soc5].sum() / tot},
            {"source": src, "numerator": "Off Topic + Drama + Forum Games",
             "denominator": "those 3 + Help, Add-Ons, Gallery, Suggestions", "share": v[S3].sum() / v[S3 + G4].sum()},
        ]
    tot_forum = int(d["totals"].get("total_posts", "0").replace(",", "") or 0)
    if tot_forum:
        v = b.set_index("board_id")["forum_posts"]
        rows.append({"source": "forum board counters", "numerator": "Off Topic + Drama + Forum Games",
                     "denominator": f"forum_totals posts ({tot_forum:,}, incl. 8 hidden boards)",
                     "share": v[S3].sum() / tot_forum})
        rows.append({"source": "forum board counters", "numerator": "5 social boards (Off Topic category)",
                     "denominator": f"forum_totals posts ({tot_forum:,}, incl. 8 hidden boards)",
                     "share": v[soc5].sum() / tot_forum})
    sh = pd.DataFrame(rows)
    sh["abs_diff_from_72"] = (sh.share - 0.72).abs()
    sh.to_csv(f"{out}/share_definitions.csv", index=False)
    R["share_defs"] = sh

    # threads moved between boards (visible 'MOVED:' stubs only; most stubs were not kept)
    mv = d["moved"].copy()
    ti = d["titles"]
    mv["to_board"] = mv.to_topic.map(ti.board_id)
    mv["to_posts"] = mv.to_topic.map(ti.replies) + 1
    mv["from_type"] = mv.from_board.map(lambda x: LABELS.get(int(x), ("?",))[0])
    mv["to_type"] = mv.to_board.map(lambda x: LABELS.get(int(x), ("?",))[0] if pd.notna(x) else "unresolved")
    mvm = mv.groupby(["from_type", "to_type"]).agg(stubs=("stub_id", "size"), moved_topic_posts=("to_posts", "sum"))
    mvm = mvm.reset_index()
    mvm.to_csv(f"{out}/moved_stubs_by_type.csv", index=False)
    R["moved"] = mvm


# --------------------------------------------------------------------------- #
# 2. Volume, shares, timing
# --------------------------------------------------------------------------- #
def yearly(m):
    y = m.copy()
    y.index = y.index.str[:4].astype(int)
    agg = {}
    for col in y.columns:
        agg[col] = "mean" if col[0] == "posters" else "sum"
    return y.groupby(level=0).agg(agg)


def first_below(s, frac):
    """First index after the peak from which s stays below frac * peak (NaN-safe)."""
    s = s.dropna()
    pk = s.idxmax()
    after = s.loc[pk:]
    thr = frac * s.max()
    above = after[after >= thr]
    last_above = above.index[-1]
    pos = after.index.get_loc(last_above)
    return after.index[pos + 1] if pos + 1 < len(after) else None


def analyse_timing(d, out, R):
    months = month_index()
    M = R["M"]
    rows, yrows, seg_rows, sup_rows, ret_rows = [], [], [], [], []
    for var, m in M.items():
        Y = yearly(m)
        for k in TYPES + ["all"]:
            if var != "main" and k == "all":
                continue
            for metric in ["posts", "topics", "posters", "replies", "new_posters"]:
                s = m[(metric, k)].astype(float)
                c3 = s.rolling(3, center=True).mean()
                c12 = s.rolling(12, center=True).mean()
                tr12 = s.rolling(12).sum()
                rows.append({
                    "variant": var, "type": k, "metric": metric,
                    "peak_month": s.idxmax(), "peak_value": s.max(),
                    "peak_month_3mo": c3.idxmax(), "peak_month_12mo": c12.idxmax(),
                    "trailing12_peak_end": tr12.idxmax(),
                    "trailing12_below50": first_below(tr12, .5), "trailing12_below10": first_below(tr12, .1),
                    "trailing12_below1": first_below(tr12, .01),
                    "mean_monthly_2010_2012": s.loc[PEAK[0]:PEAK[1]].mean(),
                    "mean_monthly_2020_2026": s.loc[QUIET[0]:QUIET[1]].mean(),
                })
                ret_rows.append({"variant": var, "type": k, "metric": metric,
                                 "mean_monthly_2010_2012": s.loc[PEAK[0]:PEAK[1]].mean(),
                                 "mean_monthly_2020_2026": s.loc[QUIET[0]:QUIET[1]].mean()})
            # yearly with YoY; 2026 compared Jan-Oct vs Jan-Oct 2025
            for metric in ["posts", "topics", "posters", "new_posters"]:
                ys = Y[(metric, k)]
                for yr in ys.index:
                    prev = ys.get(yr - 1, np.nan)
                    if yr == int(LAST_MONTH[:4]):
                        lm = LAST_MONTH[5:]
                        sl = m[(metric, k)]
                        cur_ = sl.loc[f"{yr}-01":f"{yr}-{lm}"]
                        prv_ = sl.loc[f"{yr - 1}-01":f"{yr - 1}-{lm}"]
                        f_ = np.mean if metric == "posters" else np.sum
                        yoy = f_(cur_) / f_(prv_) - 1 if f_(prv_) else np.nan
                    else:
                        yoy = ys[yr] / prev - 1 if prev and np.isfinite(prev) else np.nan
                    yrows.append({"variant": var, "type": k, "metric": metric, "year": yr,
                                  "value": ys[yr], "yoy": yoy})
        # segmentation of log10(posts + 1) for game and social
        for k in TYPES + (["all"] if var == "main" else []):
            y = np.log10(m[("posts", k)].to_numpy(float) + 1)
            n = len(y)
            cost = segment_costs(y)
            best = None
            for kk in range(1, 9):
                rss, bounds = best_segmentation(cost, n, kk, 12)
                bic = n * np.log(rss / n) + (3 * kk - 1) * np.log(n)
                if kk == 3:
                    b3 = bounds
                if best is None or bic < best[0]:
                    best = (bic, kk, bounds)
            for model, kk, bounds in [("bic", best[1], best[2]), ("k3", 3, b3)]:
                for a, bb, slope, icept in fit_segments(y, bounds):
                    seg_rows.append({"variant": var, "type": k, "model": f"{model} (k={kk})",
                                     "start": months[a], "end": months[bb - 1], "months": bb - a,
                                     "mean_posts_per_month": m[("posts", k)].iloc[a:bb].mean(),
                                     "pct_change_per_year": 10 ** (12 * slope) - 1})
            # growth -> decline break: 2-segment fit on 2007-01..2017-12, with a ΔBIC<=2 support set
            lo, hi = months.get_loc("2007-01"), months.get_loc("2017-12") + 1
            yy = y[lo:hi]
            nn = len(yy)
            cw = segment_costs(yy)
            rss_b = np.array([cw[0, j] + cw[j, nn] if 12 <= j <= nn - 12 else np.inf for j in range(nn)])
            jb = int(np.argmin(rss_b))
            sup = np.nonzero(nn * np.log(rss_b / rss_b[jb]) <= 2)[0]
            (a1, b1, s1, _), (a2, b2, s2, _) = fit_segments(yy, [jb])
            sup_rows.append({"variant": var, "type": k, "break_month": months[lo + jb],
                             "support_from": months[lo + sup.min()], "support_to": months[lo + sup.max()],
                             "support_months": len(sup),
                             "pct_per_year_before": 10 ** (12 * s1) - 1, "pct_per_year_after": 10 ** (12 * s2) - 1})
    timing = pd.DataFrame(rows)
    timing.to_csv(f"{out}/timing.csv", index=False)
    yy = pd.DataFrame(yrows)
    yy.to_csv(f"{out}/yearly_by_type.csv", index=False)
    segs = pd.DataFrame(seg_rows)
    segs.to_csv(f"{out}/segments.csv", index=False)
    sup = pd.DataFrame(sup_rows)
    sup.to_csv(f"{out}/turn_down_break.csv", index=False)
    ret = pd.DataFrame(ret_rows)
    ret["retention"] = ret.mean_monthly_2020_2026 / ret.mean_monthly_2010_2012
    ret.to_csv(f"{out}/retention.csv", index=False)
    R.update(timing=timing, yearly=yy, segs=segs, sup=sup, ret=ret)

    # shares / ratios over time (main + variants), yearly
    srows = []
    for var, m in M.items():
        Y = yearly(m)
        for yr in Y.index:
            row = {"variant": var, "year": yr}
            for metric in ["posts", "topics", "posters", "new_posters"]:
                g, s_ = Y.at[yr, (metric, "game")], Y.at[yr, (metric, "social")]
                row[f"social_share_{metric}"] = s_ / (g + s_) if g + s_ else np.nan
                row[f"ratio_social_game_{metric}"] = s_ / g if g else np.nan
            srows.append(row)
    shares = pd.DataFrame(srows)
    shares.to_csv(f"{out}/social_share_by_year.csv", index=False)
    R["shares"] = shares
    # long monthly table
    long = []
    for var, m in M.items():
        x = m.rename_axis("month").stack(level="type").reset_index()
        x.insert(0, "variant", var)
        long.append(x)
    pd.concat(long).to_csv(f"{out}/monthly_by_type.csv", index=False)


def plot_volume(d, out, R):
    M = R["M"]
    m = M["main"]
    months = m.index
    x = mts(months)
    fig, axes = plt.subplots(3, 1, figsize=(13, 12), sharex=True)
    ax = axes[0]
    ax.stackplot(x, m[("posts", "game")], m[("posts", "social")], m[("posts", "other")],
                 labels=["game boards", "social boards", "other (April Fools 2016)"],
                 colors=[COLORS["game"], COLORS["social"], COLORS["other"]], alpha=.85)
    ax.set_ylabel("archived posts per month")
    ax.set_title("Monthly archived posts by board type (stacked, linear)")
    ax.legend(loc="upper left")
    event_lines(ax)
    ax = axes[1]
    ax.stackplot(x, m[("posts", "game")], m[("posts", "social")], m[("posts", "other")],
                 colors=[COLORS["game"], COLORS["social"], COLORS["other"]], alpha=.85)
    ax.set_yscale("log")
    ax.set_ylim(1, None)
    ax.set_ylabel("archived posts per month (log)")
    ax.set_title("Same, stacked, log scale (band heights are not proportional on a log axis; game band at bottom)")
    event_lines(ax, label=False)
    ax = axes[2]
    for k in TYPES:
        ax.plot(x, m[("posts", k)], color=COLORS[k], lw=1.4, label=f"{k} posts")
        ax.plot(x, m[("topics", k)], color=COLORS[k], lw=.9, ls="--", label=f"{k} new topics (census)")
        ax.plot(x, m[("posters", k)], color=COLORS[k], lw=.9, ls=":", label=f"{k} active posters")
    ax.set_yscale("log")
    ax.set_ylim(.8, None)
    ax.set_ylabel("per month (log)")
    ax.set_title("Each type separately: posts, new topics (census), active posters")
    ax.legend(ncol=3, fontsize=7.5, loc="lower left")
    event_lines(ax, label=False)
    savefig(fig, f"{out}/posts_by_type.png")

    # social share + ratio
    fig, axes = plt.subplots(2, 1, figsize=(13, 8.5), sharex=True)
    ax = axes[0]
    for metric, ls in [("posts", "-"), ("topics", "--"), ("posters", ":")]:
        g, s_ = m[(metric, "game")].astype(float), m[(metric, "social")].astype(float)
        share = s_ / (g + s_)
        sm = s_.rolling(12, center=True, min_periods=6).sum() / (g + s_).rolling(12, center=True, min_periods=6).sum()
        ax.plot(x, share, color="#c55a11", lw=.4, alpha=.35, ls=ls)
        ax.plot(x, sm, color="#c55a11", lw=1.6, ls=ls,
                label={"posts": "posts", "topics": "new topics (census)",
                       "posters": "poster-months (posters on social / sum over types)"}[metric])
    ax.axhline(.5, color="#999", lw=.6)
    ax.axhline(.72, color="#444", lw=.6, ls="--")
    ax.text(x[3], .725, "proposal: 72%", fontsize=7, va="bottom")
    ax.set_ylim(0, 1)
    ax.set_ylabel("social share (12-month centred; faint = monthly)")
    ax.set_title("Share of activity on social boards (main labelling)")
    ax.legend(loc="lower right", fontsize=8)
    event_lines(ax)
    ax = axes[1]
    for var, ls in [("main", "-"), ("narrow", "--"), ("games_as_game", ":")]:
        mm = M[var]
        g = mm[("posts", "game")].rolling(12, center=True, min_periods=6).sum()
        s_ = mm[("posts", "social")].rolling(12, center=True, min_periods=6).sum()
        ax.plot(x, s_ / g, color="black", lw=1.3, ls=ls, label=f"{var}")
    ax.set_yscale("log")
    ax.axhline(1, color="#999", lw=.6)
    ax.set_ylabel("social ÷ game posts (12-month centred, log)")
    ax.set_title("Ratio of social to game posts under three labellings")
    ax.legend(fontsize=8)
    event_lines(ax, label=False)
    savefig(fig, f"{out}/social_share.png")

    # indexed decline curves
    fig, axes = plt.subplots(1, 3, figsize=(16, 5.2), sharey=True)
    for ax, metric, title in zip(axes, ["posts", "topics", "posters"],
                                 ["archived posts", "new topics (census)", "active posters"]):
        for var, ls in [("main", "-"), ("narrow", "--")]:
            mm = M[var]
            for k in TYPES:
                s = mm[(metric, k)].astype(float).rolling(12, center=True, min_periods=6).mean()
                ax.plot(x, 100 * s / s.max(), color=COLORS[k], ls=ls, lw=1.5 if var == "main" else 1,
                        label=f"{k} ({var})")
        ax.set_yscale("log")
        ax.set_ylim(.05, 150)
        ax.axhline(50, color="#bbb", lw=.5)
        ax.axhline(10, color="#bbb", lw=.5)
        ax.set_title(f"{title}: 12-month mean, own peak = 100")
        event_lines(ax, which={"steam_release", "steam_required"}, label=(metric == "posts"))
    axes[0].set_ylabel("index (log)")
    axes[0].legend(fontsize=7.5, loc="lower left")
    savefig(fig, f"{out}/indexed_decline.png")

    # YoY bars
    yy = R["yearly"]
    sel = yy[(yy.variant == "main") & (yy.metric == "posts") & yy.type.isin(TYPES) & (yy.year >= 2008)]
    piv = sel.pivot(index="year", columns="type", values="yoy")
    fig, ax = plt.subplots(figsize=(12, 4.5))
    w = .38
    for i, k in enumerate(TYPES):
        ax.bar(piv.index + (i - .5) * w, 100 * piv[k], width=w, color=COLORS[k], label=k)
    ax.axhline(0, color="black", lw=.6)
    ax.set_ylabel("posts, change vs previous year (%)")
    ax.set_title("Year-over-year change in archived posts by board type (2026: Jan–Oct vs Jan–Oct 2025)")
    ax.set_xticks(piv.index)
    ax.legend()
    savefig(fig, f"{out}/yoy_by_type.png")


# --------------------------------------------------------------------------- #
# 3. Events
# --------------------------------------------------------------------------- #
def analyse_events(d, out, R):
    P, T = d["posts"], d["topics"]
    code = code_array(R["vmaps"]["main"])
    day0 = pd.Timestamp(FIRST_DAY)
    end = d["end"].normalize()
    ndays = (end - day0).days + 1
    pday = ((P.ts - day0).dt.days).to_numpy()
    tday = ((T.ts - day0).dt.days).to_numpy()
    first = d["first_post"]
    fday = ((first.ts - day0).dt.days).to_numpy()
    pt, tt, ft = code[P.board_id.to_numpy()], code[T.board_id.to_numpy()], code[first.board_id.to_numpy()]
    daily = {}
    for k in TYPES:
        c = TYPE_CODE[k]
        daily[("posts", k)] = np.bincount(pday[pt == c], minlength=ndays)[:ndays]
        daily[("new topics", k)] = np.bincount(tday[tt == c], minlength=ndays)[:ndays]
        daily[("new posters", k)] = np.bincount(fday[ft == c], minlength=ndays)[:ndays]
    cums = {key: np.concatenate([[0], np.cumsum(v)]) for key, v in daily.items()}

    def wsum(key, a, b):  # day indices [a, b)
        a, b = max(a, 0), min(b, ndays)
        return cums[key][b] - cums[key][a] if b > a else np.nan

    def stats_at(key, e):
        W = WINDOW_DAYS
        bef, aft = wsum(key, e - W, e), wsum(key, e, e + W)
        pb, pa = wsum(key, e - 365 - W, e - 365), wsum(key, e - 365, e - 365 + W)
        return bef, aft, pb, pa

    def ldid(key, e):
        bef, aft, pb, pa = stats_at(key, e)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.log((aft + .5) / (bef + .5)) - np.log((pa + .5) / (pb + .5))

    def trend_ratio(key, e):
        v = daily[key]
        wk = np.array([v[e - 7 * (i + 1):e - 7 * i].sum() for i in range(TREND_WEEKS)][::-1], float)
        t = np.arange(TREND_WEEKS)
        b, a = np.polyfit(t, np.log(wk + 1), 1)
        tf = np.arange(TREND_WEEKS, TREND_WEEKS + WINDOW_DAYS // 7)
        exp_ = np.clip(np.exp(a + b * tf) - 1, 0, None).sum()
        aft = wsum(key, e, e + 7 * (WINDOW_DAYS // 7))
        return aft, exp_, b

    Ps = P[["ts", "board_id", "author_id"]]
    Ps = Ps[Ps.author_id >= 0]
    ps_day = ((Ps.ts - day0).dt.days).to_numpy()
    order = np.argsort(ps_day, kind="stable")
    ps_day, ps_auth, ps_type = ps_day[order], Ps.author_id.to_numpy()[order], code[Ps.board_id.to_numpy()][order]

    def distinct(k, a, b):
        i, j = np.searchsorted(ps_day, [a, b])
        s = ps_type[i:j] == TYPE_CODE[k]
        return len(np.unique(ps_auth[i:j][s]))

    rows, prow, curves, top_rows = [], [], {}, []
    bname = d["boards"].set_index("board_id").name.to_dict()
    for ev in EVENTS:
        e = (pd.Timestamp(ev["date"]) - day0).days
        ev_month = pd.Timestamp(ev["date"]).to_period("M")
        placebo = []
        for off in range(-PLACEBO_SPAN_MONTHS, PLACEBO_SPAN_MONTHS + 1):
            if abs(off) < PLACEBO_EXCLUDE_MONTHS:
                continue
            dd = (ev_month + off).to_timestamp()
            pe = (dd - day0).days
            if pe - 365 - WINDOW_DAYS < 0 or pe + WINDOW_DAYS > ndays:
                continue
            placebo.append(pe)
        for metric in ["posts", "new topics", "new posters", "active posters"]:
            per = {}
            for k in TYPES:
                if metric == "active posters":
                    W = WINDOW_DAYS
                    bef, aft = distinct(k, e - W, e), distinct(k, e, e + W)
                    pb, pa = distinct(k, e - 365 - W, e - 365), distinct(k, e - 365, e - 365 + W)
                    tr = (np.nan, np.nan, np.nan)
                    did = np.log((aft + .5) / (bef + .5)) - np.log((pa + .5) / (pb + .5))
                    pl = np.array([])
                else:
                    key = (metric, k)
                    bef, aft, pb, pa = stats_at(key, e)
                    tr = trend_ratio(key, e)
                    did = ldid(key, e)
                    pl = np.array([ldid(key, x) for x in placebo])
                per[k] = (did, pl)
                rows.append({
                    "event": ev["key"], "date": ev["date"], "type": k, "metric": metric,
                    "before_26w": bef, "after_26w": aft, "after_vs_before": aft / bef if bef else np.nan,
                    "prior_year_before": pb, "prior_year_after": pa,
                    "prior_year_ratio": pa / pb if pb else np.nan,
                    "excess_vs_prior_year": np.exp(did) - 1,
                    "trend_expected_after": tr[1], "after_vs_trend": tr[0] / tr[1] if tr[1] else np.nan,
                    "pretrend_pct_per_year": np.exp(52 * tr[2]) - 1 if np.isfinite(tr[2]) else np.nan,
                    "placebo_n": len(pl),
                    "placebo_pct_rank": (pl < did).mean() if len(pl) else np.nan,
                    "placebo_p05": np.quantile(np.exp(pl) - 1, .05) if len(pl) else np.nan,
                    "placebo_p95": np.quantile(np.exp(pl) - 1, .95) if len(pl) else np.nan,
                })
            gap = per["game"][0] - per["social"][0]
            gpl = per["game"][1] - per["social"][1] if len(per["game"][1]) else np.array([])
            prow.append({"event": ev["key"], "date": ev["date"], "metric": metric,
                         "game_minus_social_excess": np.exp(gap) - 1,
                         "placebo_n": len(gpl), "placebo_pct_rank": (gpl < gap).mean() if len(gpl) else np.nan,
                         "placebo_p05": np.quantile(np.exp(gpl) - 1, .05) if len(gpl) else np.nan,
                         "placebo_p95": np.quantile(np.exp(gpl) - 1, .95) if len(gpl) else np.nan})
        # topics driving each type's posts in the after window
        t0_ = pd.Timestamp(ev["date"])
        win = P.loc[(P.ts >= t0_) & (P.ts < t0_ + pd.Timedelta(days=WINDOW_DAYS)), ["topic_id", "board_id"]]
        wt = code[win.board_id.to_numpy()]
        for k in TYPES:
            sel = wt == TYPE_CODE[k]
            for tid, n in win.topic_id[sel].value_counts().head(3).items():
                top_rows.append({"event": ev["key"], "type": k, "topic_id": int(tid),
                                 "title": d["titles"].title.get(tid), "board": bname.get(d["titles"].board_id.get(tid)),
                                 "posts_in_after_window": int(n), "share_of_type_after": n / sel.sum()})
        # weekly curves for the figure (4-week centred mean)
        cv = {}
        for k in TYPES:
            v = daily[("posts", k)]
            for lag, tag in [(0, "event"), (365, "prior")]:
                s = e - lag
                wk = np.array([v[max(s + 7 * i, 0):max(s + 7 * (i + 1), 0)].sum() if s + 7 * (i + 1) <= ndays
                               else np.nan for i in range(-52, 52)], float)
                base = np.nanmean(wk[52 - 26:52])
                wk = pd.Series(wk).rolling(4, center=True, min_periods=2).mean().to_numpy()
                cv[(k, tag)] = 100 * wk / base if base else wk * np.nan
        curves[ev["key"]] = cv
    top = pd.DataFrame(top_rows)
    top.to_csv(f"{out}/event_top_topics.csv", index=False)
    R["ev_top"] = top
    ev = pd.DataFrame(rows)
    ev.to_csv(f"{out}/event_windows.csv", index=False)
    gp = pd.DataFrame(prow)
    gp.to_csv(f"{out}/event_game_minus_social.csv", index=False)
    pd.DataFrame([{k: (";".join(v) if isinstance(v, list) else v) for k, v in e_.items()} for e_ in EVENTS]) \
        .to_csv(f"{out}/events.csv", index=False)
    R.update(ev=ev, ev_gap=gp)

    fig, axes = plt.subplots(2, 3, figsize=(16, 8.5), sharey=True)
    wks = np.arange(-52, 52)
    for ax, e_ in zip(axes.flat, EVENTS):
        cv = curves[e_["key"]]
        for k in TYPES:
            ax.plot(wks, cv[(k, "event")], color=COLORS[k], lw=1.4, label=f"{k}")
            ax.plot(wks, cv[(k, "prior")], color=COLORS[k], lw=.8, ls="--", alpha=.7, label=f"{k}, year before")
        ax.axvline(0, color="black", lw=.8)
        ax.axvspan(-26, 0, color="#eee", zorder=0)
        ax.axhline(100, color="#999", lw=.5)
        ax.set_yscale("log")
        ax.set_title(f"{e_['date']}  {e_['label']}", fontsize=9)
        ax.set_xlabel("weeks from event")
    axes[0, 0].set_ylabel("weekly posts, mean of 26 weeks before = 100")
    axes[1, 0].set_ylabel("weekly posts, mean of 26 weeks before = 100")
    axes[0, 0].legend(fontsize=7)
    savefig(fig, f"{out}/event_windows.png")


# --------------------------------------------------------------------------- #
# 4. Members
# --------------------------------------------------------------------------- #
def analyse_members(d, out, R):
    P = d["posts"]
    code = code_array(R["vmaps"]["main"])
    ncode = code_array(R["vmaps"]["narrow"])
    A = P.loc[P.author_id >= 0, ["author_id", "ts", "board_id", "year"]].copy()
    A["t"] = code[A.board_id.to_numpy()]
    first, last = d["first_post"], d["last_post"]
    end = d["end"]
    censor = end - pd.DateOffset(months=CENSOR_MONTHS)
    mem = pd.DataFrame({"first": first.ts, "first_t": code[first.board_id.to_numpy()],
                        "first_narrow": ncode[first.board_id.to_numpy()],
                        "last": last.ts.reindex(first.index), "last_t": code[last.board_id.reindex(first.index).to_numpy()]})
    cnt = A.groupby(["author_id", "t"]).size().unstack(fill_value=0)
    mem["n"] = cnt.sum(axis=1).reindex(mem.index)
    mem["n_game"] = cnt.get(0, 0).reindex(mem.index).fillna(0) if 0 in cnt else 0
    mem["n_social"] = cnt.get(1, 0).reindex(mem.index).fillna(0) if 1 in cnt else 0
    lt = A[A.t.isin([0, 1])].groupby(["author_id", "t"]).ts.max().unstack()
    mem["last_game"] = lt[0].reindex(mem.index)
    mem["last_social"] = lt[1].reindex(mem.index)
    mem["life_days"] = (mem["last"] - mem["first"]).dt.total_seconds() / 86400
    mem["event"] = mem["last"] < censor
    mem["cohort"] = mem["first"].dt.year
    R["n_members"] = len(mem)

    # survival by first-post type
    km_rows, curves = [], {}
    tname = {0: "game", 1: "social"}
    for lab, col in [("main", "first_t"), ("narrow", "first_narrow")]:
        for c, k in tname.items():
            g = mem[mem[col] == c]
            times, s, _ = kaplan_meier(g.life_days.to_numpy(), g.event.to_numpy())
            curves[(lab, k)] = (times, s)
            km_rows.append({"labelling": lab, "first_post_type": k, "members": len(g),
                            "one_post_share": (g.n == 1).mean(), "median_posts": g.n.median(),
                            "km_median_days": km_median(times, s), "S_30d": km_at(times, s, 30),
                            "S_1y": km_at(times, s, 365.25), "S_5y": km_at(times, s, 1826.25),
                            "censored": int((~g.event).sum())})
    km = pd.DataFrame(km_rows)
    km.to_csv(f"{out}/survival_by_first_type.csv", index=False)
    coh_rows = []
    for cy, g0 in mem[mem.first_t.isin([0, 1])].groupby("cohort"):
        row = {"cohort": int(cy)}
        for c, k in tname.items():
            g = g0[g0.first_t == c]
            if len(g) == 0:
                continue
            times, s, _ = kaplan_meier(g.life_days.to_numpy(), g.event.to_numpy())
            row.update({f"{k}_members": len(g), f"{k}_one_post": (g.n == 1).mean(),
                        f"{k}_S_1y": km_at(times, s, 365.25), f"{k}_km_median_days": km_median(times, s)})
        coh_rows.append(row)
    coh = pd.DataFrame(coh_rows)
    coh.to_csv(f"{out}/survival_by_cohort_and_first_type.csv", index=False)
    # transitions first type -> last type
    tr = pd.crosstab(mem.first_t.map({0: "game", 1: "social", 2: "other"}),
                     mem.last_t.map({0: "game", 1: "social", 2: "other"}))
    tr.to_csv(f"{out}/first_to_last_type.csv")

    # per year: game-only / social-only / both
    ay = A[A.t.isin([0, 1, 2])].groupby(["year", "author_id", "t"]).size().unstack(fill_value=0)
    has_g = ay.get(0, pd.Series(0, index=ay.index)) > 0
    has_s = ay.get(1, pd.Series(0, index=ay.index)) > 0
    cat = np.select([has_g & has_s, has_g, has_s], ["both", "game_only", "social_only"], "other_only")
    mix = pd.crosstab(ay.index.get_level_values("year"), cat)
    mix.index.name = "year"
    for col in ["game_only", "social_only", "both", "other_only"]:
        if col not in mix:
            mix[col] = 0
    mix = mix[["game_only", "social_only", "both", "other_only"]]
    mix["active_posters"] = mix.sum(axis=1)
    for col in ["game_only", "social_only", "both"]:
        mix[f"{col}_share"] = mix[col] / mix.active_posters
    # game share of each member's posts, averaged over members (both types)
    gs = (ay.get(0, 0) / (ay.get(0, 0) + ay.get(1, 0)).replace(0, np.nan))
    mix["mean_member_game_share"] = gs.groupby(level="year").mean()
    mix = mix.reset_index()
    mix.to_csv(f"{out}/poster_type_mix_by_year.csv", index=False)

    # last post year x type
    lp = mem[mem.last_t.isin([0, 1])].copy()
    lp["last_year"] = lp["last"].dt.year
    lpy = lp.groupby("last_year").agg(members=("last_t", "size"), last_on_game=("last_t", lambda s: (s == 0).sum()))
    lpy["last_on_game_share"] = lpy.last_on_game / lpy.members
    fp = mem[mem.first_t.isin([0, 1])].groupby("cohort").agg(members=("first_t", "size"),
                                                           first_on_game=("first_t", lambda s: (s == 0).sum()))
    lpy["first_on_game_share_same_year_cohort"] = (fp.first_on_game / fp.members).reindex(lpy.index)
    lpy["cohort_members"] = fp.members.reindex(lpy.index)
    lpy = lpy.reset_index()
    lpy.to_csv(f"{out}/last_post_type_by_year.csv", index=False)

    # members who used both types: which did they stop first?
    both = mem[mem.last_game.notna() & mem.last_social.notna()].copy()
    both["gap_days"] = (both.last_social - both.last_game).dt.total_seconds() / 86400
    both["left_game_first"] = both.gap_days > 1
    both["left_social_first"] = both.gap_days < -1
    both["last_year"] = both["last"].dt.year
    bsum = both.groupby("last_year").agg(members=("gap_days", "size"),
                                         left_game_first=("left_game_first", "mean"),
                                         left_social_first=("left_social_first", "mean"),
                                         median_gap_days=("gap_days", "median")).reset_index()
    bsum.to_csv(f"{out}/both_types_which_stopped_first.csv", index=False)
    # drift: game share in first active year vs last active year (members active >= 2 distinct years)
    yshare = ay.reset_index()
    yshare["g"] = yshare.get(0, 0)
    yshare["s"] = yshare.get(1, 0)
    yshare = yshare.groupby(["author_id", "year"])[["g", "s"]].sum().reset_index()
    yshare = yshare[(yshare.g + yshare.s) > 0]
    fy = yshare.sort_values("year").groupby("author_id").first()
    ly = yshare.sort_values("year").groupby("author_id").last()
    nyear = yshare.groupby("author_id").year.nunique()
    keep = nyear[nyear >= 2].index
    # baseline: mean game share of all members active in a year (same unweighted member mean)
    forum_g = mix.set_index("year").mean_member_game_share
    drift = pd.DataFrame({"first_year": fy.year.reindex(keep), "last_year": ly.year.reindex(keep),
                          "first_share": (fy.g / (fy.g + fy.s)).reindex(keep),
                          "last_share": (ly.g / (ly.g + ly.s)).reindex(keep)})
    drift["forum_first_share"] = drift.first_year.map(forum_g)
    drift["forum_last_share"] = drift.last_year.map(forum_g)
    R.update(km=km, coh=coh, trans=tr, mix=mix, lpy=lpy, both=both, bsum=bsum, drift=drift,
             km_curves=curves, censor=censor)

    fig, axes = plt.subplots(1, 3, figsize=(17, 5))
    ax = axes[0]
    mx = mix.set_index("year")
    ax.stackplot(mx.index, 100 * mx.game_only_share, 100 * mx.both_share, 100 * mx.social_only_share,
                 colors=[COLORS["game"], COLORS["both"], COLORS["social"]], alpha=.85,
                 labels=["game boards only", "both", "social boards only"])
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of the year's active posters")
    ax.set_title("Where each year's posters posted")
    ax.legend(fontsize=7.5, loc="lower left")
    ax = axes[1]
    ok = lpy.members >= 20
    ax.plot(lpy.last_year[ok], 100 * lpy.last_on_game_share[ok], color=COLORS["game"], marker="o", ms=3,
            label="last post was on a game board (by year of last post)")
    okc = lpy.cohort_members.fillna(0) >= 20
    ax.plot(lpy.last_year[okc], 100 * lpy.first_on_game_share_same_year_cohort[okc], color=COLORS["game"], ls="--",
            marker="s", ms=3, label="first post was on a game board (by year of first post)")
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of members")
    ax.set_title("First and last posts on game boards (years with ≥ 20 members)")
    ax.legend(fontsize=7.5)
    ax = axes[2]
    for (lab, k), (times, s) in curves.items():
        ax.step(times / 365.25, s, where="post", color=COLORS[k], ls="-" if lab == "main" else "--",
                label=f"first post on {k} board ({lab})")
    ax.set_xscale("symlog", linthresh=.1)
    ax.set_xlabel("years from first to last post (symlog)")
    ax.set_ylabel("Kaplan–Meier S(t), still posting")
    ax.set_title("Survival by type of first post")
    ax.legend(fontsize=7.5)
    savefig(fig, f"{out}/members.png")


# --------------------------------------------------------------------------- #
# Report
# --------------------------------------------------------------------------- #
def tval(R, var, k, metric, col):
    t = R["timing"]
    return t[(t.variant == var) & (t.type == k) & (t.metric == metric)].iloc[0][col]


def retv(R, var, k, metric):
    r = R["ret"]
    return r[(r.variant == var) & (r.type == k) & (r.metric == metric)].iloc[0]["retention"]


def yoy(R, var, k, metric, yr):
    y = R["yearly"]
    s = y[(y.variant == var) & (y.type == k) & (y.metric == metric) & (y.year == yr)]
    return s.iloc[0]["yoy"] if len(s) else np.nan


def yval(R, var, k, metric, yr):
    y = R["yearly"]
    return y[(y.variant == var) & (y.type == k) & (y.metric == metric) & (y.year == yr)].iloc[0]["value"]


def mdiff(a, b):
    """months from a to b ('YYYY-MM')"""
    if a is None or b is None:
        return np.nan
    return (int(b[:4]) - int(a[:4])) * 12 + int(b[5:7]) - int(a[5:7])


def evrow(R, key, k, metric):
    e = R["ev"]
    return e[(e.event == key) & (e.type == k) & (e.metric == metric)].iloc[0]


def gaprow(R, key, metric):
    g = R["ev_gap"]
    return g[(g.event == key) & (g.metric == metric)].iloc[0]


def verdict(rank):
    if not np.isfinite(rank):
        return "n/a"
    if rank >= .95:
        return "unusually high"
    if rank <= .05:
        return "unusually low"
    return "within placebo range"


def write_report(d, out, R, runtime):
    L = []
    lab = R["labels"]
    sh = R["shares"]
    M = R["M"]
    m = M["main"]
    tot_g, tot_s = m[("posts", "game")].sum(), m[("posts", "social")].sum()
    tot_o = m[("posts", "other")].sum()

    def share(var, yr0, yr1, metric="posts"):
        mm = M[var].loc[f"{yr0}-01":f"{yr1}-12"]
        g, s_ = mm[(metric, "game")].sum(), mm[(metric, "social")].sum()
        return s_ / (g + s_)

    sd = R["share_defs"]
    best72 = sd.sort_values("abs_diff_from_72").iloc[0]
    s3_cnt = sd[(sd.source.str.startswith("forum board counters (")) &
                (sd.numerator == "Off Topic + Drama + Forum Games") & (sd.denominator == "all 22 boards")].iloc[0].share
    s5_cnt = sd[(sd.source.str.startswith("forum board counters (")) &
                (sd.numerator.str.startswith("5 social")) & (sd.denominator == "all 22 boards")].iloc[0].share
    s3_arch = sd[(sd.source == "archived posts") & (sd.numerator == "Off Topic + Drama + Forum Games") &
                 (sd.denominator == "all 22 boards")].iloc[0].share

    pk = {k: tval(R, "main", k, "posts", "peak_month") for k in TYPES}
    pk3 = {k: tval(R, "main", k, "posts", "peak_month_3mo") for k in TYPES}
    pk12 = {k: tval(R, "main", k, "posts", "peak_month_12mo") for k in TYPES}
    tr_pk = {k: tval(R, "main", k, "posts", "trailing12_peak_end") for k in TYPES}
    b50 = {k: tval(R, "main", k, "posts", "trailing12_below50") for k in TYPES}
    b10 = {k: tval(R, "main", k, "posts", "trailing12_below10") for k in TYPES}
    b1 = {k: tval(R, "main", k, "posts", "trailing12_below1") for k in TYPES}
    tpk12 = {k: tval(R, "main", k, "topics", "peak_month_12mo") for k in TYPES}
    ppk12 = {k: tval(R, "main", k, "posters", "peak_month_12mo") for k in TYPES}
    sup = R["sup"].set_index(["variant", "type"])
    ret = {k: retv(R, "main", k, "posts") for k in TYPES}
    rett = {k: retv(R, "main", k, "topics") for k in TYPES}
    retp = {k: retv(R, "main", k, "posters") for k in TYPES}
    sh_main = sh[sh.variant == "main"].set_index("year")
    s08 = sh_main.loc[2008:]
    peak_share_year = int(s08.social_share_posts.idxmax())
    min_share_year = int(s08.social_share_posts.idxmin())
    s_2011 = sh_main.at[2011, "social_share_posts"]
    s_2025 = sh_main.at[2025, "social_share_posts"]
    y11 = {k: yval(R, "main", k, "posts", 2011) for k in TYPES}
    y25 = {k: yval(R, "main", k, "posts", 2025) for k in TYPES}
    yrs = list(range(2013, 2026))
    gy = np.array([yoy(R, "main", "game", "posts", y_) for y_ in yrs])
    sy = np.array([yoy(R, "main", "social", "posts", y_) for y_ in yrs])
    r_yoy = np.corrcoef(np.log1p(gy), np.log1p(sy))[0, 1]
    worse_g = int((gy < sy).sum())
    segs = R["segs"]
    segs = segs[(segs.variant == "main") & segs.model.str.startswith("bic")]
    neg = {k: segs[(segs.type == k) & (segs.pct_change_per_year < 0)].iloc[0] for k in TYPES}

    L += ["# Game or social? Board types and the rise and fall of the Blockland Forums", "",
          f"Generated by `analysis/game_vs_social.py` in {runtime:.0f} s. Source: `data/derived/core.db` "
          f"({len(d['posts']):,} real posts dated {FIRST_DAY}…{d['end']:%Y-%m-%d}; ad rows are not in core.db) and "
          f"the topic census in `data/forum.db` ({len(d['topics']):,} dated topics), both opened read-only. "
          f"Answers proposal Question 1 and approach step 3.", ""]

    # ---------------- key findings ----------------
    F = ["## Key findings", ""]
    lead = mdiff(pk12["game"], pk12["social"])
    g11, s11 = yoy(R, "main", "game", "posts", 2011), yoy(R, "main", "social", "posts", 2011)
    if lead > 0 and g11 < 0 < s11:
        head = (f"**Answer: the 2011 peak was social; game boards had peaked {lead} months earlier, and after "
                f"2012 both types fell together.**")
    else:
        head = f"**Answer: game boards peaked {pk12['game']}, social boards {pk12['social']} (12-month means).**"
    F.append(
        f"1. {head} Game boards (16 boards, {pct(tot_g / (tot_g + tot_s))} of game+social posts) peaked {pk12['game']} "
        f"(12-month mean; busiest month {pk['game']}) and posted {pp(g11)} in 2011 vs 2010, while social boards "
        f"(5 boards) posted {pp(s11)} and peaked at {pk12['social']} (busiest month {pk['social']}); {pct(s_2011)} of "
        f"2011's posts were social. New topics and active posters show the same order (12-month peaks: topics "
        f"{tpk12['game']} vs {tpk12['social']}, posters {ppk12['game']} vs {ppk12['social']}). From 2013 the two "
        f"types moved in step: yearly changes in posts correlate r = {r_yoy:.2f} (2013–2025; 2013 "
        f"{pp(gy[0])} vs {pp(sy[0])}, 2019 {pp(gy[6])} vs {pp(sy[6])}, 2021 {pp(gy[8])} vs {pp(sy[8])}). Game boards "
        f"ended lower: 2011→2025 posts {fmt(y11['game'])}→{fmt(y25['game'])} vs {fmt(y11['social'])}→"
        f"{fmt(y25['social'])}; retention 2020–26 vs 2010–12 {pct(ret['game'], 2)} vs {pct(ret['social'], 2)} (posts), "
        f"{pct(rett['game'], 2)} vs {pct(rett['social'], 2)} (new topics), {pct(retp['game'], 1)} vs "
        f"{pct(retp['social'], 1)} (active posters).")
    F.append(
        f"2. **The '72%' figure is not reproduced.** Off Topic + Drama + Forum Games hold {pct(s3_cnt)} of the 22 "
        f"public boards' posts by the forum's own board counters ({pct(s3_arch)} of archived posts); the five social "
        f"boards (the forum's Off Topic category, adding Games and Creativity) hold {pct(s5_cnt)}. Closest of the "
        f"{len(sd)} definitions tried (`share_definitions.csv`): {best72.numerator} ÷ {best72.denominator} "
        f"({best72.source}) = {pct(best72.share)}. Corrected statement: the three named social boards hold about "
        f"{100 * s3_cnt:.0f}% of visible posts, all social boards about {100 * s5_cnt:.0f}%.")
    F.append(
        f"3. **Social share over time.** Social boards' share of game+social posts: {pct(share('main', 2005, 2009))} "
        f"in 2005–09, {pct(share('main', 2010, 2012))} in 2010–12, {pct(share('main', 2013, 2019))} in 2013–19, "
        f"{pct(share('main', 2020, 2026))} in 2020–26 (since 2008: min {min_share_year} "
        f"{pct(s08.at[min_share_year, 'social_share_posts'])}, max {peak_share_year} "
        f"{pct(s08.at[peak_share_year, 'social_share_posts'])}). New topics: "
        f"{pct(share('main', 2010, 2012, 'topics'))} (2010–12) → {pct(share('main', 2020, 2026, 'topics'))} (2020–26). "
        f"The forum turned social while it grew, held about four social posts to one game post through the decline, "
        f"and was most social at the very end.")
    sg, ss_ = sup.loc[("main", "game")], sup.loc[("main", "social")]
    F.append(
        f"4. **When each type turned down.** BIC-optimal segmentation of log posts: the first declining segment "
        f"starts {neg['game'].start} for game boards ({pp(neg['game'].pct_change_per_year)}/yr) and "
        f"{neg['social'].start} for social boards ({pp(neg['social'].pct_change_per_year)}/yr). Trailing-12-month "
        f"posts peaked {tr_pk['game']} vs {tr_pk['social']}, fell for good below 50% of peak at {b50['game']} vs "
        f"{b50['social']}, below 10% at {b10['game']} vs {b10['social']}, below 1% at {b1['game']} vs {b1['social']}: "
        f"game boards lead by {-mdiff(b50['social'], b50['game']):.0f}, {-mdiff(b10['social'], b10['game']):.0f} and "
        f"{-mdiff(b1['social'], b1['game']):.0f} months, a lead that shrinks as both collapse. The end of explosive "
        f"growth was simultaneous: a two-segment fit on 2007–2017 breaks at {sg.break_month} (game; support "
        f"{sg.support_from}…{sg.support_to}) and {ss_.break_month} (social; {ss_.support_from}…{ss_.support_to}).")
    F.append(
        f"5. **Year-over-year.** In {worse_g} of the {len(yrs)} years 2013–2025 game boards lost a larger share of "
        f"posts than social boards. Steepest years: game {yrs[int(np.nanargmin(gy))]} ({pp(np.nanmin(gy))}), social "
        f"{yrs[int(np.nanargmin(sy))]} ({pp(np.nanmin(sy))}). 2013 (Steam release year): game {pp(gy[0])}, social "
        f"{pp(sy[0])}; 2020 (Steam required): game {pp(gy[7])}, social {pp(sy[7])}.")
    ev_txt, specific, n_quiet, game_up = [], [], 0, []
    for e_ in EVENTS:
        rg, rs_ = evrow(R, e_["key"], "game", "posts"), evrow(R, e_["key"], "social", "posts")
        gp = gaprow(R, e_["key"], "posts")
        ev_txt.append(f"{e_['label']} {e_['date']}: ×{rg.after_vs_before:.2f} game / ×{rs_.after_vs_before:.2f} social "
                      f"(excess {pp(rg.excess_vs_prior_year, 0)} / {pp(rs_.excess_vs_prior_year, 0)}, ranks "
                      f"{rg.placebo_pct_rank:.2f} / {rs_.placebo_pct_rank:.2f}; game−social rank "
                      f"{gp.placebo_pct_rank:.2f})")
        if all(verdict(r_.placebo_pct_rank) == "within placebo range" for r_ in (rg, rs_)):
            n_quiet += 1
        if gp.placebo_pct_rank >= .95:
            game_up.append(e_["label"])
        if verdict(gp.placebo_pct_rank) != "within placebo range":
            hi = "social" if gp.game_minus_social_excess < 0 else "game"
            tt_ = R["ev_top"]
            tt_ = tt_[(tt_.event == e_["key"]) & (tt_.type == hi)].iloc[0]
            specific.append(f"{e_['label']} (game−social {pp(gp.game_minus_social_excess, 0)}, {verdict(gp.placebo_pct_rank)}; "
                            f"top {hi} thread after it: \"{tt_.title}\" ({tt_.board}, {pct(tt_.share_of_type_after)} "
                            f"of {hi} posts))")
    npg = evrow(R, "steam_release", "game", "new posters")
    nps = evrow(R, "steam_release", "social", "new posters")
    nrq = [evrow(R, "steam_required", k, "new posters") for k in TYPES]
    srg, srs = evrow(R, "steam_release", "game", "posts"), evrow(R, "steam_release", "social", "posts")
    srq_g, srq_s = evrow(R, "steam_required", "game", "posts"), evrow(R, "steam_required", "social", "posts")
    F.append(
        f"6. **Events: {n_quiet} of {len(EVENTS)} leave both types within ordinary variation; "
        + ("none lifted game boards more than social boards.** " if not game_up else
           f"game boards rose more than social boards only after {', '.join(game_up)}.** ")
        + "Posts 26 weeks after vs 26 weeks "
        "before; excess = beyond the same windows a year earlier; rank = position among monthly placebo dates "
        "±4 years away (≥ 0.95 or ≤ 0.05 = unusual). " + "; ".join(ev_txt) + ". Game-vs-social differences outside "
        "the placebo band: " + ("; ".join(specific) if specific else "none") + ". "
        + (("The Steam release coincided with an unusual rise on both types at once (forum-wide, not game-specific); "
            if min(srg.placebo_pct_rank, srs.placebo_pct_rank) >= .95 else
            "Around the Steam release, ") +
           f"first-time posters starting on game boards went {fmt(npg.before_26w)} → {fmt(npg.after_26w)} "
           f"(rank {npg.placebo_pct_rank:.2f}) vs social {fmt(nps.before_26w)} → {fmt(nps.after_26w)} "
           f"(rank {nps.placebo_pct_rank:.2f}). After the 2020 Steam requirement first-time posters fell from "
           f"{fmt(nrq[0].before_26w + nrq[1].before_26w)} to {fmt(nrq[0].after_26w + nrq[1].after_26w)} in 26 weeks "
           f"(`decline.py`: no account registered after 2020-05 ever posted)"
           + (", while posts on both types rose in the same COVID-19 spring." if
              min(srq_g.after_vs_before, srq_s.after_vs_before) > 1 else ".")))
    km = R["km"].set_index(["labelling", "first_post_type"])
    kg, ks = km.loc[("main", "game")], km.loc[("main", "social")]
    mix = R["mix"].set_index("year")
    lpy = R["lpy"].set_index("last_year")
    both = R["both"]
    drift = R["drift"]
    coh = R["coh"]
    cc = coh[(coh.get("game_members", 0) >= 30) & (coh.get("social_members", 0) >= 30)]
    n_g_better = int((cc.game_S_1y > cc.social_S_1y).sum())
    lp_ok = lpy[(lpy.members >= 20) & (lpy.cohort_members.fillna(0) >= 20)]
    n_lower = int((lp_ok.last_on_game_share < lp_ok.first_on_game_share_same_year_cohort).sum())
    gap_g = both.loc[both.left_game_first, "gap_days"].median()
    longer = "game" if kg.km_median_days > ks.km_median_days else "social"
    F.append(
        f"7. **Members.** {fmt(kg.members)} members made their first post on a game board, {fmt(ks.members)} on a "
        f"social board. {longer.capitalize()}-first members stayed longer: KM median first→last post "
        f"{fmt(kg.km_median_days)} vs {fmt(ks.km_median_days)} days, S(1 yr) {kg.S_1y:.3f} vs {ks.S_1y:.3f}, "
        f"S(5 yr) {kg.S_5y:.3f} vs {ks.S_5y:.3f} (game vs social; higher S(1 yr) for game-first members in "
        f"{n_g_better} of {len(cc)} first-post-year cohorts with ≥ 30 of each). Game-only posters were "
        f"{pct(mix.at[2008, 'game_only_share'])} of 2008's posters, {pct(mix.at[2011, 'game_only_share'])} of 2011's, "
        f"{pct(mix.at[2019, 'game_only_share'])} of 2019's, {pct(mix.at[2025, 'game_only_share'])} of 2025's "
        f"(social-only {pct(mix.at[2008, 'social_only_share'])} → {pct(mix.at[2011, 'social_only_share'])} → "
        f"{pct(mix.at[2025, 'social_only_share'])}). Members' last posts were on game boards less often than their "
        f"first posts in {n_lower} of {len(lp_ok)} years with ≥ 20 members (e.g. last post in 2015: "
        f"{pct(lpy.at[2015, 'last_on_game_share'])} on a game board; first post in 2015: "
        f"{pct(lpy.at[2015, 'first_on_game_share_same_year_cohort'])}). Of {fmt(len(both))} members who used both "
        f"types, {pct(both.left_game_first.mean())} stopped posting on game boards first (median "
        f"{fmt(gap_g)} days before their last social post) and {pct(both.left_social_first.mean())} the reverse. "
        f"Game share of a member's posts fell from {pct(drift.first_share.mean())} in their first active year to "
        f"{pct(drift.last_share.mean())} in their last (n = {len(drift):,} members active ≥ 2 years); for all members "
        f"active in those same years the mean was {pct(drift.forum_first_share.mean())} and "
        f"{pct(drift.forum_last_share.mean())}. "
        + (f"So members' own game share fell more than the era alone explains "
           f"({100 * (drift.last_share.mean() - drift.first_share.mean()):+.1f} vs "
           f"{100 * (drift.forum_last_share.mean() - drift.forum_first_share.mean()):+.1f} points): game-board "
           f"activity died earlier inside individual careers too."
           if (drift.first_share.mean() - drift.last_share.mean()) >
              (drift.forum_first_share.mean() - drift.forum_last_share.mean())
           else "The individual drift is no larger than the forum-wide shift over the same years, so it mostly "
                "reflects the era each member was active in rather than members abandoning game boards."))
    rn = {k: retv(R, "narrow", k, "posts") for k in TYPES}
    pkn = {k: tval(R, "narrow", k, "posts", "peak_month_12mo") for k in TYPES}
    pkg = {k: tval(R, "games_as_game", k, "posts", "peak_month_12mo") for k in TYPES}
    sn = sup.loc[("narrow", "game")], sup.loc[("narrow", "social")]
    holds = pkn["game"] < pkn["social"] and pkg["game"] < pkg["social"]
    F.append(
        f"8. **Robustness.** Proposal's narrow sets (Help, Add-Ons, Gallery, Suggestions vs Off Topic, Drama, "
        f"Forum Games): 12-month peaks {pkn['game']} vs {pkn['social']}; 2007–17 break {sn[0].break_month} vs "
        f"{sn[1].break_month}; retention {pct(rn['game'], 2)} vs {pct(rn['social'], 2)}; social share 2010–12 "
        f"{pct(share('narrow', 2010, 2012))}, 2020–26 {pct(share('narrow', 2020, 2026))}. Games board counted as "
        f"game: peaks {pkg['game']} vs {pkg['social']}; social share 2010–12 {pct(share('games_as_game', 2010, 2012))}, "
        f"2020–26 {pct(share('games_as_game', 2020, 2026))}. Game boards peak first under "
        f"{'all three labellings' if holds else 'not every labelling'}.")
    L += F + [""]

    # ---------------- events table ----------------
    L += ["## Event dates (verified)", "",
          "| date | event | evidence | sources |", "|---|---|---|---|"]
    for e_ in EVENTS:
        L.append(f"| {e_['date']} | {e_['label']} | {e_['evidence']} | " + " ".join(f"<{u}>" for u in e_["sources"]) + " |")
    L += ["", "The proposal's 'December 2013 Steam release' is confirmed: 2013-12-16. The '2020 change that "
              "required Steam to play' is Blockland r2023, announced 2020-05-20 (blockland.us news item dated "
              "2020-05-29); it requires Steam for internet games, LAN and single player stay open. The Steam "
              "store page (<https://store.steampowered.com/app/250340/Blockland/>) lists only the original "
              "2007-02-28 release date, so it cannot date the Steam launch.", ""]

    # ---------------- labels ----------------
    L += ["## Board labels", "",
          "Rule: `game` = the board is about Blockland itself (playing, building, modding, clans, its files and "
          "announcements); `social` = talk not about Blockland, which is exactly the forum's own 'Off Topic' "
          "category (Off Topic, Drama, Forum Games, Games, Creativity). Games (other video games) is game talk but "
          "not *Blockland* talk, so it is social here; the `games_as_game` variant moves it. April Fools 2016 is "
          "`other`: a one-day anonymous-posting event whose threads were gathered from across the forum, so their "
          "original board is unknown; it is left out of game/social comparisons (it is in 'all'). Table: "
          "`board_labels.csv`.", "",
          md_table(lab[["board_id", "name", "category", "description", "type", "narrow_set", "reasoning",
                        "archived_posts", "census_topics", "forum_posts"]]), "",
          f"Totals (archived posts): game {fmt(tot_g)}, social {fmt(tot_s)}, other {fmt(tot_o)}.", ""]

    # ---------------- method ----------------
    L += ["## Method", "",
          "- **Series.** Per month and type: new topics from the topic census (`topics.start_at`, every listed topic "
          "whether or not its posts were archived), archived posts, replies (archived posts that are not a topic's "
          "first post), active posters (distinct author ids) and first-time posters (members whose first archived "
          "post falls in the month, typed by that post's board). `census_replies_by_start` (topics' reply counters "
          "summed by start month) is in `monthly_by_type.csv` for reference; it assigns all of a thread's replies to "
          "its start month, so post timing uses archived posts.",
          f"- **Peaks.** Raw month, centred 3- and 12-month means. **Turn-down.** (a) Trailing 12-month sums: month "
          f"of the maximum and the first month after which the sum stays below 50% / 10% / 1% of that maximum; "
          f"(b) a two-segment least-squares fit of log10(posts+1) over 2007-01…2017-12 with the break chosen by "
          f"minimum RSS (each side ≥ 12 months); the support set lists all break months whose BIC is within 2 "
          f"(n·ln(RSS/RSSmin) ≤ 2) — residuals are autocorrelated, so treat it as a lower bound on uncertainty; "
          f"(c) BIC-optimal piecewise-linear segmentation (k ≤ 8, segments ≥ 12 months) per type, the method of "
          f"`decline.py`.",
          f"- **Retention** = mean monthly value {QUIET[0]}…{QUIET[1]} ÷ {PEAK[0]}…{PEAK[1]}. Year-over-year for 2026 "
          f"compares Jan–Oct with Jan–Oct 2025.",
          f"- **Events.** For event day E: counts in [E−{WINDOW_DAYS} d, E) vs [E, E+{WINDOW_DAYS} d). Benchmarks: (i) the "
          f"same two windows 365 days earlier (controls for seasonality, e.g. the summer peak and the September "
          f"drop); excess = (after/before) ÷ (prior-year after/before) − 1; (ii) a log-linear trend fitted to the "
          f"{TREND_WEEKS} weeks before E and extrapolated 26 weeks; (iii) a placebo distribution: the excess "
          f"computed at the first of every month within ±{PLACEBO_SPAN_MONTHS} months of the event but at least "
          f"{PLACEBO_EXCLUDE_MONTHS} months away. Placebo rank = share of placebo dates with a smaller excess; ranks "
          f"≥ 0.95 or ≤ 0.05 are called unusual. The same is done for game-minus-social (difference of log excesses). "
          f"Active posters per window have no placebo (distinct counts are expensive).",
          f"- **Members.** First-post type = board type of the member's earliest archived post. Survival: first → last "
          f"archived post, Kaplan–Meier with members whose last post is after {R['censor']:%Y-%m-%d} "
          f"({CENSOR_MONTHS} months before archive end) censored, as in `cohorts.py`. Yearly mix: a poster active in "
          f"a year is game-only, social-only or both by the boards they posted on that year.", ""]
    mvm = R["moved"]
    cross = mvm[(mvm.from_type != mvm.to_type) & mvm.to_type.isin(["game", "social"])]
    mv_txt = "; ".join(f"{r.from_type}→{r.to_type} {r.stubs} ({fmt(r.moved_topic_posts)} posts)"
                       for r in mvm.itertuples())
    L += ["## Caveats", "",
          "- Topics moved between boards are counted on their *current* board (the archive records only where a "
          f"topic is now). Only {fmt(mvm.stubs.sum())} 'MOVED:' stubs survive in the census (SMF stubs are usually "
          f"removed, so this is a lower bound on moves); resolved by the topic link in the stub, from-type→to-type: "
          f"{mv_txt} (`moved_stubs_by_type.csv`). Cross-type moves among them carry {fmt(cross.moved_topic_posts.sum())} "
          f"posts, {pct(cross.moved_topic_posts.sum() / (tot_g + tot_s), 2)} of game+social posts.",
          f"- The archive holds 98.8% of the forum's post counter and 98.1% of its topic counter "
          f"(`analysis/out/integrity.md`); 8 boards are hidden from guests (30 vs 22). The topic census has "
          f"{d['n_topics_rows']:,} rows; {d['topics_no_start']} have no start date and {d['topics_early']} are "
          f"dated before {FIRST_DAY} (clock bugs) — excluded.",
          "- Posts dated before 2005-10-01 are clock bugs and excluded; 2026 runs to the crawl (2026-10-30). "
          "Timestamps are forum-local.",
          "- Labels are a judgement. General Discussion is the largest game board and Games the largest ambiguous "
          "social board; the two variants bound the effect of the main ambiguous boards.",
          "- Events after 2019 fall in a forum with a few hundred posts a month, so window counts are small and "
          "noisy; the placebo ranks account for that variability but cannot separate overlapping causes (the 2020 "
          "Steam requirement came in the same spring as COVID-19 lockdowns and a stolen-key incident).", ""]

    # ---------------- 1. volume & shares ----------------
    L += ["## 1. Volume and shares", "",
          "Figures: `posts_by_type.png`, `social_share.png`. Tables: `monthly_by_type.csv` (all variants, every "
          "metric), `social_share_by_year.csv`, `share_definitions.csv`.", "",
          md_table(sd.drop(columns="abs_diff_from_72"), {"share": lambda v: pct(v)}), ""]
    Y = yearly(m)
    yt = pd.DataFrame({"year": Y.index})
    for k in TYPES:
        yt[f"{k}_posts"] = Y[("posts", k)].astype(int).values
    for k in TYPES:
        yt[f"{k}_topics"] = Y[("topics", k)].astype(int).values
    for k in TYPES:
        yt[f"{k}_posters_mo"] = Y[("posters", k)].round(0).values
    yt["social_share_posts"] = sh_main.social_share_posts.reindex(Y.index).values
    yt["social_share_topics"] = sh_main.social_share_topics.reindex(Y.index).values
    yt["social_per_game_post"] = sh_main.ratio_social_game_posts.reindex(Y.index).values
    for k in TYPES:
        yt[f"{k}_posts_yoy"] = [yoy(R, "main", k, "posts", y_) for y_ in Y.index]
    L += ["Yearly by type (main labelling; posters = mean monthly distinct posters; topics from the census):", "",
          md_table(yt, {"year": str, "social_share_posts": pct, "social_share_topics": pct,
                        "social_per_game_post": lambda v: f"{v:.2f}",
                        "game_posts_yoy": pp, "social_posts_yoy": pp}), "",
          "(2005: Oct–Dec; 2026: Jan–Oct.)", ""]

    # ---------------- 2. timing ----------------
    t = R["timing"]
    tt = t[t.metric.isin(["posts", "topics", "posters"])][[
        "variant", "type", "metric", "peak_month", "peak_value", "peak_month_3mo", "peak_month_12mo",
        "trailing12_peak_end", "trailing12_below50", "trailing12_below10", "trailing12_below1"]]
    L += ["## 2. Timing: peaks, turn-down, retention", "",
          "Figures: `indexed_decline.png`, `yoy_by_type.png`. Tables: `timing.csv`, `turn_down_break.csv`, "
          "`segments.csv`, `retention.csv`, `yearly_by_type.csv`.", "",
          md_table(tt), "",
          "Two-segment break of log posts, 2007–2017:", "",
          md_table(R["sup"], {"pct_per_year_before": pp, "pct_per_year_after": pp}), ""]
    sg_ = R["segs"]
    sg_ = sg_[(sg_.variant == "main") & sg_.model.str.startswith("bic")]
    L += ["BIC-optimal segments of log posts (main labelling):", "",
          md_table(sg_.drop(columns="variant"), {"pct_change_per_year": pp}), ""]
    rr = R["ret"]
    rr = rr[rr.metric.isin(["posts", "topics", "posters", "new_posters"])]
    L += ["Retention (mean monthly 2020–26 ÷ 2010–12):", "",
          md_table(rr, {"retention": lambda v: pct(v, 2)}), ""]
    piv = R["yearly"]
    piv = piv[(piv.metric == "posts") & (piv.year >= 2010)].pivot_table(index="year", columns=["variant", "type"],
                                                                         values="yoy")
    piv.columns = [f"{a}:{b}" for a, b in piv.columns]
    piv = piv.reset_index()
    L += ["Year-over-year change in posts, all variants:", "",
          md_table(piv, {c: pp for c in piv.columns if c != "year"} | {"year": str}), ""]

    # ---------------- 3. events ----------------
    ev = R["ev"]
    L += ["## 3. Event windows", "",
          "Figure: `event_windows.png` (weekly posts indexed to the 26 weeks before; dashed = same weeks a year "
          "earlier). Tables: `event_windows.csv`, `event_game_minus_social.csv`, `events.csv`.", ""]
    for e_ in EVENTS:
        x = ev[ev.event == e_["key"]][["type", "metric", "before_26w", "after_26w", "after_vs_before",
                                         "prior_year_ratio", "excess_vs_prior_year", "after_vs_trend",
                                         "placebo_pct_rank", "placebo_p05", "placebo_p95"]]
        g = R["ev_gap"]
        g = g[g.event == e_["key"]]
        L += [f"**{e_['date']} — {e_['label']}**", "",
              md_table(x, {"after_vs_before": lambda v: f"×{v:.2f}", "prior_year_ratio": lambda v: f"×{v:.2f}",
                           "excess_vs_prior_year": pp, "after_vs_trend": lambda v: f"×{v:.2f}",
                           "placebo_pct_rank": lambda v: f"{v:.2f}", "placebo_p05": pp, "placebo_p95": pp}), "",
              "Game minus social: " + "; ".join(
                  f"{r.metric} {pp(r.game_minus_social_excess)} (rank {r.placebo_pct_rank:.2f}, "
                  f"{verdict(r.placebo_pct_rank)})" for r in g.itertuples() if r.metric != "active posters") + ".", "",
              "Busiest threads in the 26 weeks after: " + "; ".join(
                  f"{r.type}: \"{r.title}\" ({r.board}, {fmt(r.posts_in_after_window)} posts, "
                  f"{pct(r.share_of_type_after)})"
                  for r in R["ev_top"][R["ev_top"].event == e_["key"]].itertuples()) + ".", ""]

    # ---------------- 4. members ----------------
    L += ["## 4. Members", "",
          "Figure: `members.png`. Tables: `survival_by_first_type.csv`, `survival_by_cohort_and_first_type.csv`, "
          "`poster_type_mix_by_year.csv`, `last_post_type_by_year.csv`, `both_types_which_stopped_first.csv`, "
          "`first_to_last_type.csv`.", "",
          md_table(R["km"], {"one_post_share": pct, "S_30d": lambda v: f"{v:.3f}", "S_1y": lambda v: f"{v:.3f}",
                             "S_5y": lambda v: f"{v:.3f}"}), ""]
    coh = R["coh"]
    L += ["By year of first post (controls for era; KM median in days):", "",
          md_table(coh, {"cohort": str} | {c: pct for c in coh.columns if c.endswith("one_post")} |
                   {c: (lambda v: f"{v:.3f}") for c in coh.columns if c.endswith("S_1y")}), ""]
    better = sum(1 for r in coh.itertuples() if getattr(r, "game_members", 0) >= 30 and getattr(r, "social_members", 0) >= 30
                 and r.game_S_1y > r.social_S_1y)
    ncomp = sum(1 for r in coh.itertuples() if getattr(r, "game_members", 0) >= 30 and getattr(r, "social_members", 0) >= 30)
    L += [f"In {better} of {ncomp} cohorts with ≥ 30 members of each type, game-first members had the higher "
          f"S(1 yr).", "",
          "First-post type × last-post type (members):", "", md_table(R["trans"].reset_index().rename(
              columns={"first_t": "first \\ last"})), "",
          "Active posters by board-type mix:", "",
          md_table(R["mix"], {"year": str, "game_only_share": pct, "social_only_share": pct, "both_share": pct,
                              "mean_member_game_share": pct}), "",
          "Last post on a game board, by year of last post (and first post on a game board, by cohort year):", "",
          md_table(R["lpy"], {"last_year": str, "last_on_game_share": pct,
                              "first_on_game_share_same_year_cohort": pct}), "",
          "Members who posted on both types — which did they stop first (by year of last post):", "",
          md_table(R["bsum"], {"last_year": str, "left_game_first": pct, "left_social_first": pct}), ""]
    return L


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=os.path.join(ROOT, "data/derived/core.db"))
    ap.add_argument("--forum", default=os.path.join(ROOT, "data/forum.db"))
    ap.add_argument("--out", default=os.path.join(ROOT, "analysis/out/game_vs_social"))
    args = ap.parse_args()
    t0 = time.time()
    os.makedirs(args.out, exist_ok=True)
    plt.rcParams.update({"font.size": 9})
    conn = connect(args.db, args.forum)
    d = load(conn)
    P = d["posts"]
    Pa = P[P.author_id >= 0].sort_values("ts", kind="stable")
    d["first_post"] = Pa.drop_duplicates("author_id", keep="first").set_index("author_id")[["ts", "board_id", "mi"]]
    d["last_post"] = Pa.drop_duplicates("author_id", keep="last").set_index("author_id")[["ts", "board_id", "mi"]]
    del Pa
    R = {"vmaps": variant_maps(d["boards"])}
    log("monthly series per variant")
    R["M"] = {v: monthly_by_type(d, vm) for v, vm in R["vmaps"].items()}
    log("labels / shares")
    analyse_labels(d, args.out, R)
    log("timing")
    analyse_timing(d, args.out, R)
    plot_volume(d, args.out, R)
    log("events")
    analyse_events(d, args.out, R)
    log("members")
    analyse_members(d, args.out, R)
    runtime = time.time() - t0
    L = write_report(d, args.out, R, runtime)
    with open(os.path.join(args.out, "report.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")
    log(f"done in {runtime:.0f} s -> {args.out}")


if __name__ == "__main__":
    main()
