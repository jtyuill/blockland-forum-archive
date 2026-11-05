#!/usr/bin/env python3
"""Poster cohorts, retention, concentration, core members and profile metadata.

Reads the slim posts table of data/derived/core.db (real posts only) and, for
profile data, ATTACHes data/forum.db read-only (members table; profile columns are
filled only where fetched_at IS NOT NULL - the profile crawl may still be running,
so every profile-based section reports how many profiles it used).

  1. cohorts by year of first post: sizes, retention matrix, lifespan,
     Kaplan-Meier survival of "still posting" (numpy implementation)
  2. concentration of posting per year: top 1% / 10% share, Gini, members for 50%
  3. core members (posted in >= 10 distinct calendar years)
  4. registration date vs first archived post; profile post counter vs archive
  5. profile metadata aggregates (positions, field fill rates, Last Active)

Usage:
  .venv/bin/python analysis/cohorts.py [--db data/derived/core.db]
      [--forum data/forum.db] [--out analysis/out/cohorts]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LogNorm  # noqa: E402

FIRST_DAY = "2005-10-01"      # earlier posted_at values are clock bugs
CORE_MIN_YEARS = 10           # "long-tenured": posted in >= this many distinct years
CENSOR_MONTHS = 6             # last post within this of archive end -> censored
QUIET_FRACTION = 0.10         # quiet year: < 10% of the peak year's posts
MIN_COHORT_PLOT = 30          # cohorts smaller than this are left out of curves/titles
PLAIN_INT_COLS = {"year", "cohort", "join_year", "author_id"}
TS_FMT = "%Y-%m-%d %H:%M:%S"
KM_MILESTONES = [("1 day", 1), ("30 days", 30), ("1 year", 365.25),
                 ("2 years", 730.5), ("5 years", 1826.25), ("10 years", 3652.5)]
DPI = 150


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def md_table(df: pd.DataFrame, floatfmt: str = "{:.1f}") -> str:
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for row in df.itertuples(index=False):
        cells = []
        for col, v in zip(cols, row):
            if isinstance(v, (float, np.floating)):
                cells.append("" if np.isnan(v) else floatfmt.format(v))
            elif isinstance(v, (int, np.integer)):
                cells.append(str(v) if col in PLAIN_INT_COLS else f"{v:,}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def kaplan_meier(t: np.ndarray, event: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Product-limit estimator. Returns (unique times, S(t) just after t, at-risk n)."""
    order = np.argsort(t, kind="stable")
    t = t[order]
    e = event[order].astype(np.int64)
    times, first_idx = np.unique(t, return_index=True)
    d = np.add.reduceat(e, first_idx)
    n_risk = len(t) - first_idx
    s = np.cumprod(1.0 - d / n_risk)
    return times, s, n_risk


def km_at(times: np.ndarray, s: np.ndarray, x: float) -> float:
    i = np.searchsorted(times, x, side="right") - 1
    return 1.0 if i < 0 else float(s[i])


def km_median(times: np.ndarray, s: np.ndarray) -> float:
    hit = np.nonzero(s <= 0.5)[0]
    return float(times[hit[0]]) if len(hit) else float("nan")


def gini(x: np.ndarray) -> float:
    x = np.sort(x.astype(np.float64))
    n = len(x)
    if n == 0 or x.sum() == 0:
        return float("nan")
    i = np.arange(1, n + 1)
    return float(2.0 * (i * x).sum() / (n * x.sum()) - (n + 1) / n)


def savefig(fig, path: Path) -> None:
    fig.tight_layout()
    fig.savefig(path, dpi=DPI)
    plt.close(fig)


def parse_ts(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, format=TS_FMT, errors="coerce")


# --------------------------------------------------------------------------- #
# load
# --------------------------------------------------------------------------- #
def load(db: Path, forum: Path):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.execute(f"ATTACH 'file:{forum}?mode=ro' AS f")
    ay = pd.read_sql_query(
        f"""SELECT author_id, year, posted_at >= '{FIRST_DAY}' AS ok, COUNT(*) AS n,
                   MIN(posted_at) AS first, MAX(posted_at) AS last
            FROM posts WHERE author_id IS NOT NULL
            GROUP BY author_id, year, ok""", con)
    archived_total = ay.groupby("author_id")["n"].sum()  # every real post, incl. clock bugs
    ay = ay[(ay.ok == 1) & ay.year.notna()].drop(columns="ok")
    ay["year"] = ay["year"].astype(int)
    end = pd.Timestamp(con.execute(
        "SELECT MAX(posted_at) FROM posts").fetchone()[0])
    guest = con.execute(
        "SELECT COUNT(*) FROM posts WHERE author_id IS NULL").fetchone()[0]
    names = pd.read_sql_query("SELECT id AS author_id, name FROM f.members", con)
    prof = pd.read_sql_query(
        """SELECT id AS author_id, name, posts AS profile_posts, joined, last_active,
                  position, profile_fields, personal_text, signature, avatar
           FROM f.members WHERE fetched_at IS NOT NULL""", con)
    n_members_total = con.execute("SELECT COUNT(*) FROM f.members").fetchone()[0]
    con.close()
    return ay, archived_total, end, guest, names, prof, n_members_total


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="data/derived/core.db")
    ap.add_argument("--forum", default="data/forum.db")
    ap.add_argument("--out", default="analysis/out/cohorts")
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    R: list[str] = []  # report lines

    ay, archived_total, END, guest_posts, names, prof, n_members_total = load(
        Path(args.db), Path(args.forum))
    print(f"loaded {len(ay):,} author-year rows, {len(prof):,} fetched profiles "
          f"({time.time() - t0:.1f}s)")
    name_of = names.set_index("author_id")["name"]
    CENSOR = END - pd.DateOffset(months=CENSOR_MONTHS)
    years = list(range(int(ay.year.min()), int(ay.year.max()) + 1))
    last_year = years[-1]

    # ---- per-member summary ------------------------------------------------ #
    ay["first"] = parse_ts(ay["first"])
    ay["last"] = parse_ts(ay["last"])
    m = ay.groupby("author_id").agg(first=("first", "min"), last=("last", "max"),
                                    n_posts=("n", "sum"), n_years=("year", "nunique"))
    m["cohort"] = m["first"].dt.year
    m["life_days"] = (m["last"] - m["first"]).dt.total_seconds() / 86400.0
    m["event"] = m["last"] < CENSOR            # stopped posting (not censored)
    m["core"] = m["n_years"] >= CORE_MIN_YEARS
    m["name"] = name_of.reindex(m.index).values
    ay = ay.join(m[["cohort", "core"]], on="author_id")

    year_posts = ay.groupby("year")["n"].sum().reindex(years, fill_value=0)
    year_posters = ay.groupby("year")["author_id"].nunique().reindex(years, fill_value=0)
    peak_year = int(year_posts.idxmax())
    quiet_years = [y for y in years if year_posts[y] < QUIET_FRACTION * year_posts[peak_year]
                   and y > peak_year]
    qlabel = f"{quiet_years[0]}–{quiet_years[-1]}"

    R += ["# Poster cohorts, retention, concentration and profiles", "",
          f"Generated by `analysis/cohorts.py` on {pd.Timestamp.now(tz='UTC'):%Y-%m-%d %H:%M} UTC.", "",
          "## Data and method", "",
          f"- Source: `core.db` posts (real posts only, `is_ad=0`), posted_at >= {FIRST_DAY} "
          f"(earlier dates are clock bugs). {len(m):,} members with at least one attributed post; "
          f"{guest_posts:,} guest/deleted-author posts excluded from all member analyses.",
          f"- Archive end = last archived post {END:%Y-%m-%d %H:%M} (forum-local time). "
          f"{last_year} is a partial year (through {END:%B %d}).",
          f"- Cohort = calendar year of a member's first archived post. Archive coverage is 98.8% of "
          f"the forum's own post counter; the archive starts in Oct 2005 although some accounts "
          f"registered earlier, so the 2005 cohort mixes newcomers with pre-archive members.",
          f"- Peak year = {peak_year} ({year_posts[peak_year]:,} posts). **Quiet years** = post-peak "
          f"years with < {QUIET_FRACTION:.0%} of the peak year's posts: {qlabel}.",
          f"- Survival: duration = first → last archived post. Event = last post before "
          f"{CENSOR:%Y-%m-%d} (more than {CENSOR_MONTHS} months before archive end); members who "
          f"posted after that are right-censored. Kaplan–Meier product-limit estimator "
          f"implemented with numpy. Members with a single post (or a single burst) stop at t≈0.",
          f"- Profile sections use `members` rows with `fetched_at IS NOT NULL`: "
          f"**{len(prof):,} of {n_members_total:,} profiles** at run time.", ""]

    # ---- 1. cohorts --------------------------------------------------------- #
    cohorts = sorted(m["cohort"].unique())
    active = ay.groupby(["cohort", "year"])["author_id"].nunique().unstack(fill_value=0)
    active = active.reindex(index=cohorts, columns=years, fill_value=0)
    size = m.groupby("cohort").size()
    retention = active.div(size, axis=0)
    for c in cohorts:                         # years before the cohort are undefined
        retention.loc[c, [y for y in years if y < c]] = np.nan
    retention.round(5).to_csv(out / "retention_matrix.csv", index_label="cohort")

    # aligned by years since first post
    ay["age"] = ay["year"] - ay["cohort"]
    aligned = (ay.groupby(["cohort", "age"])["author_id"].nunique().unstack()
               .div(size, axis=0))
    aligned.round(5).to_csv(out / "retention_by_years_since_first.csv", index_label="cohort")

    rows = []
    km_curves = {}
    for c in cohorts:
        g = m[m.cohort == c]
        times, s, _ = kaplan_meier(g.life_days.to_numpy(), g.event.to_numpy())
        km_curves[c] = (times, s)
        rows.append({
            "cohort": int(c), "members": len(g), "lifetime_posts": int(g.n_posts.sum()),
            "share_1_post": (g.n_posts == 1).mean(),
            "share_1_year_only": (g.n_years == 1).mean(),
            "median_posts": float(g.n_posts.median()),
            "median_lifespan_days": float(g.life_days.median()),
            "p75_lifespan_days": float(g.life_days.quantile(0.75)),
            "median_lifespan_days_2plus_posts": float(g.life_days[g.n_posts >= 2].median()),
            "censored": int((~g.event).sum()),
            "km_median_days": km_median(times, s),
            **{f"km_S_{lab.replace(' ', '')}": km_at(times, s, x) for lab, x in KM_MILESTONES},
            "retained_next_year": float(aligned.loc[c].get(1, np.nan)),
            "posting_in_last_year": float(retention.loc[c, last_year]),
        })
    coh = pd.DataFrame(rows)
    coh.to_csv(out / "cohort_summary.csv", index=False, float_format="%.5f")

    times_all, s_all, _ = kaplan_meier(m.life_days.to_numpy(), m.event.to_numpy())
    km_overall = pd.DataFrame({"t_days": times_all, "S": s_all})
    km_overall.to_csv(out / "km_overall.csv", index=False, float_format="%.6f")
    km_all_ms = {lab: km_at(times_all, s_all, x) for lab, x in KM_MILESTONES}
    km_all_med = km_median(times_all, s_all)

    # figures: cohort sizes
    big = coh.loc[coh.members.idxmax()]
    fig, ax = plt.subplots(figsize=(11, 5))
    ax.bar(coh.cohort, coh.members, color="#3b6ea5")
    for x, v in zip(coh.cohort, coh.members):
        ax.text(x, v, f"{v:,}", ha="center", va="bottom", fontsize=7)
    ax.set_xlabel("Cohort (year of first archived post)")
    ax.set_ylabel("New posting members")
    ax.set_title(f"New posters peaked in {int(big.cohort)} ({int(big.members):,}); "
                 f"only {int(coh.members.iloc[-1]):,} first posted in {int(coh.cohort.iloc[-1])}")
    ax.set_xticks(coh.cohort)
    ax.tick_params(axis="x", rotation=45)
    savefig(fig, out / "cohort_sizes.png")

    # retention heatmap
    fig, ax = plt.subplots(figsize=(14, 10))
    data = retention.to_numpy() * 100
    im = ax.imshow(np.where(data > 0, data, np.nan), cmap="viridis",
                   norm=LogNorm(vmin=0.1, vmax=100), aspect="auto")
    for i in range(data.shape[0]):
        for j in range(data.shape[1]):
            v = data[i, j]
            if not np.isnan(v):
                txt = f"{v:.0f}" if v >= 10 else (f"{v:.1f}" if v >= 0.05 else "0")
                ax.text(j, i, txt, ha="center", va="center", fontsize=6.5,
                        color="white" if v < 20 else "black")
    ax.set_xticks(range(len(years)), years, rotation=45)
    ax.set_yticks(range(len(cohorts)), [f"{c} (n={size[c]:,})" for c in cohorts])
    ax.set_xlabel("Calendar year")
    ax.set_ylabel("Cohort (year of first post)")
    r1 = coh.retained_next_year[coh.members >= MIN_COHORT_PLOT]
    ax.set_title("Retention: % of each cohort posting in each later year — typically "
                 f"{np.nanmedian(r1) * 100:.0f}% return the following year "
                 f"(range {np.nanmin(r1) * 100:.0f}–{np.nanmax(r1) * 100:.0f}% for cohorts ≥{MIN_COHORT_PLOT})")
    fig.colorbar(im, ax=ax, label="% of cohort posting (log scale)")
    savefig(fig, out / "retention_heatmap.png")

    # lifespan by cohort
    fig, ax = plt.subplots(figsize=(11, 5))
    plotted = m[m.cohort.isin(size.index[size >= MIN_COHORT_PLOT])]
    q = plotted.groupby("cohort")["life_days"].quantile([0.25, 0.5, 0.75]).unstack() / 365.25
    q2 = plotted[plotted.n_posts >= 2].groupby("cohort")["life_days"].median() / 365.25
    ax.fill_between(q.index, q[0.25], q[0.75], alpha=0.25, color="#3b6ea5",
                    label="interquartile range (all members)")
    ax.plot(q.index, q[0.5], "o-", color="#3b6ea5", label="median (all members)")
    ax.plot(q2.index, q2, "s--", color="#c0504d", label="median (members with ≥2 posts)")
    ax.set_xlabel("Cohort")
    ax.set_ylabel("Active lifespan, first → last post (years)")
    best = q2.idxmax()
    ax.set_title(f"Median active lifespan by cohort (cohorts ≥{MIN_COHORT_PLOT} members): longest for {best}\n"
                 f"({q2[best]:.1f} y among ≥2-post members); later cohorts are truncated by the archive end")
    ax.set_xticks(q.index)
    ax.tick_params(axis="x", rotation=45)
    ax.legend()
    savefig(fig, out / "lifespan_by_cohort.png")

    # KM curves
    fig, ax = plt.subplots(figsize=(11, 6.5))
    cmap = plt.get_cmap("viridis")
    plot_cohorts = [c for c in cohorts if size[c] >= MIN_COHORT_PLOT]
    for k, c in enumerate(plot_cohorts):
        times, s = km_curves[c]
        ax.step(np.r_[0, times] / 365.25, np.r_[1, s], where="post", lw=1.2,
                color=cmap(k / max(1, len(plot_cohorts) - 1)), label=str(c))
    ax.step(np.r_[0, times_all] / 365.25, np.r_[1, s_all], where="post", lw=2.5,
            color="black", label="all")
    ax.set_xlabel("Years since first archived post")
    ax.set_ylabel("S(t): share still posting")
    ax.set_ylim(0, 1)
    ax.set_title(f"Kaplan–Meier 'still posting': {1 - km_all_ms['1 day']:.0%} of members stop within "
                 f"a day of their first post; S(1 y) = {km_all_ms['1 year']:.2f}, "
                 f"S(5 y) = {km_all_ms['5 years']:.2f}")
    ax.legend(ncol=2, fontsize=7, title="Cohort", loc="upper right")
    ax.grid(alpha=0.3)
    savefig(fig, out / "km_survival.png")

    R += ["## 1. Cohorts by year of first post", "",
          f"{len(m):,} posting members. Kaplan–Meier over all members: S(1 day) = "
          f"{km_all_ms['1 day']:.3f}, S(30 days) = {km_all_ms['30 days']:.3f}, "
          f"S(1 year) = {km_all_ms['1 year']:.3f}, S(2 years) = {km_all_ms['2 years']:.3f}, "
          f"S(5 years) = {km_all_ms['5 years']:.3f}, S(10 years) = {km_all_ms['10 years']:.3f}; "
          f"KM median 'still posting' time = {km_all_med:.0f} days. "
          f"{int((~m.event).sum()):,} members are censored (posted after {CENSOR:%Y-%m-%d}).", "",
          md_table(pd.DataFrame({
              "cohort": coh.cohort, "members": coh.members,
              "1-post %": coh.share_1_post * 100,
              "1-year-only %": coh.share_1_year_only * 100,
              "back next year %": coh.retained_next_year * 100,
              f"posting in {last_year} %": coh.posting_in_last_year * 100,
              "median lifespan d": coh.median_lifespan_days,
              "median lifespan d (≥2 posts)": coh.median_lifespan_days_2plus_posts,
              "KM median d": coh.km_median_days,
          }), "{:.1f}"), "",
          "Lifespans of recent cohorts are bounded by the archive end (the KM estimator handles this "
          "for members still posting at the end; the plain medians do not). KM median d is blank "
          f"where S(t) never falls to 0.5 within the observed window. Cohorts with fewer than "
          f"{MIN_COHORT_PLOT} members ({', '.join(str(c) for c in cohorts if size[c] < MIN_COHORT_PLOT) or 'none'}) "
          f"are kept in tables but left out of the lifespan/KM figures and figure-title ranges.",
          "", "Figures: `cohort_sizes.png`, `retention_heatmap.png`, `lifespan_by_cohort.png`, "
          "`km_survival.png`. Tables: `cohort_summary.csv`, `retention_matrix.csv`, "
          "`retention_by_years_since_first.csv`, `km_overall.csv`.", ""]
    # KM table needs more precision than one decimal: emit separately
    R += ["KM survival by cohort (proportion still posting):", "",
          md_table(coh[["cohort"] + [f"km_S_{lab.replace(' ', '')}" for lab, _ in KM_MILESTONES]]
                   .rename(columns={f"km_S_{lab.replace(' ', '')}": f"S({lab})"
                                    for lab, _ in KM_MILESTONES}), "{:.3f}"), ""]

    # ---- 2. concentration -------------------------------------------------- #
    rows = []
    for y in years:
        x = np.sort(ay.loc[ay.year == y, "n"].to_numpy())[::-1]
        tot = x.sum()
        n = len(x)
        cs = np.cumsum(x)
        k50 = int(np.searchsorted(cs, 0.5 * tot) + 1)
        rows.append({"year": y, "posts": int(tot), "posters": n,
                     "top1pct_n": int(np.ceil(0.01 * n)), "top1pct_share": cs[int(np.ceil(0.01 * n)) - 1] / tot,
                     "top10pct_n": int(np.ceil(0.10 * n)), "top10pct_share": cs[int(np.ceil(0.10 * n)) - 1] / tot,
                     "gini": gini(x), "members_for_50pct": k50, "share_members_for_50pct": k50 / n,
                     "top_poster_share": x[0] / tot, "quiet": y in quiet_years})
    conc = pd.DataFrame(rows)
    conc.to_csv(out / "concentration_by_year.csv", index=False, float_format="%.5f")

    # top posters in quiet years (public usernames)
    qy = ay[ay.year.isin(quiet_years)]
    qtop = (qy.groupby("author_id")["n"].sum().sort_values(ascending=False))
    qtot = qtop.sum()
    qk50 = int(np.searchsorted(np.cumsum(qtop.to_numpy()), 0.5 * qtot) + 1)
    qtop_df = pd.DataFrame({"author_id": qtop.index[:25], "name": name_of.reindex(qtop.index[:25]).values,
                            "posts_quiet_years": qtop.values[:25],
                            "share": qtop.values[:25] / qtot,
                            "cohort": m.cohort.reindex(qtop.index[:25]).values,
                            "distinct_years": m.n_years.reindex(qtop.index[:25]).values})
    qtop_df.to_csv(out / "top_posters_quiet_years.csv", index=False, float_format="%.5f")

    fig, (a1, a2) = plt.subplots(2, 1, figsize=(11, 8), sharex=True)
    a1.plot(conc.year, conc.top1pct_share * 100, "o-", label="top 1% of posters")
    a1.plot(conc.year, conc.top10pct_share * 100, "s-", label="top 10% of posters")
    a1.plot(conc.year, conc.gini * 100, "^--", label="Gini × 100")
    a1.set_ylabel("% of the year's posts")
    a1.legend()
    a1.grid(alpha=0.3)
    for a in (a1, a2):
        a.axvspan(quiet_years[0] - 0.5, quiet_years[-1] + 0.5, color="grey", alpha=0.1, lw=0)
    a2.plot(conc.year, conc.members_for_50pct, "o-", color="#c0504d",
            label="members writing 50% of posts")
    a2.plot(conc.year, conc.posters, "s-", color="#3b6ea5", label="all posting members")
    a2.set_yscale("log")
    a2.set_ylabel("Members (log scale)")
    a2.set_xlabel("Year (shaded = quiet years)")
    a2.legend()
    a2.grid(alpha=0.3, which="both")
    a2.set_xticks(years)
    a2.tick_params(axis="x", rotation=45)
    pk = conc.set_index("year")
    a1.set_title(f"Posting concentration: half of {peak_year}'s posts came from "
                 f"{pk.loc[peak_year, 'members_for_50pct']:,} members; in {qlabel} combined, "
                 f"from just {qk50}")
    savefig(fig, out / "concentration.png")

    R += ["## 2. Concentration of posting", "",
          f"Across the quiet years {qlabel} combined ({qtot:,} attributed posts by {len(qtop):,} "
          f"members), **{qk50} members wrote 50% of the posts**; the top 25 are listed in "
          f"`top_posters_quiet_years.csv` (public usernames).", "",
          md_table(pd.DataFrame({
              "year": conc.year, "posts": conc.posts, "posters": conc.posters,
              "top 1% share %": conc.top1pct_share * 100, "top 10% share %": conc.top10pct_share * 100,
              "Gini": conc.gini, "members for 50%": conc.members_for_50pct,
              "as % of posters": conc.share_members_for_50pct * 100,
              "quiet": conc.quiet.map({True: "yes", False: ""})}), "{:.2f}"), "",
          "Top 1%/10% = the ceil(1%/10% × posters) most prolific members of that year. "
          "Figure: `concentration.png`; table: `concentration_by_year.csv`.", ""]

    # ---- 3. core members & cohort composition ------------------------------ #
    core_ids = m.index[m.core]
    cy = ay[ay.core].groupby("year").agg(core_posts=("n", "sum"), core_posters=("author_id", "nunique"))
    cy = cy.reindex(years, fill_value=0)
    core = pd.DataFrame({"year": years, "posts": year_posts.values, "posters": year_posters.values,
                         "core_posts": cy.core_posts.values, "core_posters": cy.core_posters.values})
    core["core_post_share"] = core.core_posts / core.posts
    core["core_poster_share"] = core.core_posters / core.posters
    # "old guard" by tenure: members whose first post was >= 5 years before that year
    ay["veteran"] = ay["age"] >= 5
    vet = ay[ay.veteran].groupby("year")["n"].sum().reindex(years, fill_value=0)
    core["veteran5y_post_share"] = vet.values / core.posts
    core.to_csv(out / "core_members_by_year.csv", index=False, float_format="%.5f")
    core_list = m[m.core].sort_values("n_posts", ascending=False)
    core_list[["name", "cohort", "n_years", "n_posts", "first", "last"]].head(50).to_csv(
        out / "core_members_top50.csv", index_label="author_id")
    q_core = core[core.year.isin(quiet_years)]
    q_core_share = q_core.core_posts.sum() / q_core.posts.sum()
    q_vet_share = (core.veteran5y_post_share * core.posts)[core.year.isin(quiet_years)].sum() / q_core.posts.sum()

    comp = ay.groupby(["year", "cohort"])["n"].sum().unstack(fill_value=0).reindex(index=years, fill_value=0)
    comp_share = comp.div(comp.sum(axis=1), axis=0)
    comp_share.round(5).to_csv(out / "posts_share_by_cohort.csv", index_label="year")

    fig, ax = plt.subplots(figsize=(11, 5))
    ax.plot(core.year, core.core_post_share * 100, "o-", label=f"share of posts by core (≥{CORE_MIN_YEARS} years)")
    ax.plot(core.year, core.core_poster_share * 100, "s-", label="share of posting members who are core")
    ax.plot(core.year, core.veteran5y_post_share * 100, "^--", label="share of posts by members ≥5 y after first post")
    ax.axvspan(quiet_years[0] - 0.5, quiet_years[-1] + 0.5, color="grey", alpha=0.1, lw=0)
    ax.set_ylim(0, 100)
    ax.set_ylabel("%")
    ax.set_xlabel("Year (shaded = quiet years)")
    ax.set_xticks(years)
    ax.tick_params(axis="x", rotation=45)
    ax.grid(alpha=0.3)
    ax.legend()
    ax.set_title(f"{len(core_ids):,} core members (posted in ≥{CORE_MIN_YEARS} distinct years) wrote "
                 f"{q_core_share:.0%} of posts in {qlabel}")
    savefig(fig, out / "core_members.png")

    fig, ax = plt.subplots(figsize=(12, 6))
    cm = plt.get_cmap("viridis")
    ax.stackplot(comp_share.index, (comp_share.T.to_numpy() * 100),
                 colors=[cm(k / max(1, len(comp_share.columns) - 1)) for k in range(len(comp_share.columns))],
                 labels=[str(c) for c in comp_share.columns])
    ax.set_xlim(years[0], years[-1])
    ax.set_xticks(years)
    ax.tick_params(axis="x", rotation=45)
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of the year's posts")
    ax.set_xlabel("Year")
    ax.legend(ncol=2, fontsize=7, title="Cohort", loc="center left", bbox_to_anchor=(1.0, 0.5))
    old = comp_share.loc[quiet_years, [c for c in comp_share.columns if c <= peak_year + 1]]
    old_share = (old.sum(axis=1) * comp.loc[quiet_years].sum(axis=1)).sum() / comp.loc[quiet_years].sum().sum()
    ax.set_title(f"Who wrote each year's posts: cohorts up to {peak_year + 1} wrote "
                 f"{old_share:.0%} of posts in {qlabel}")
    savefig(fig, out / "posts_share_by_cohort.png")
    q_by_cohort = comp.loc[quiet_years].sum() / comp.loc[quiet_years].sum().sum()

    R += ["## 3. Core members (posted in ≥ %d distinct years)" % CORE_MIN_YEARS, "",
          f"{len(core_ids):,} members ({len(core_ids) / len(m):.1%} of posting members) posted in at "
          f"least {CORE_MIN_YEARS} distinct calendar years; together they wrote "
          f"{core_list.n_posts.sum():,} posts ({core_list.n_posts.sum() / m.n_posts.sum():.1%} of attributed posts). "
          f"In the quiet years {qlabel} they wrote **{q_core_share:.1%}** of posts; members at least 5 years past "
          f"their first post wrote {q_vet_share:.1%}; cohorts up to {peak_year + 1} wrote {old_share:.1%}.", "",
          md_table(pd.DataFrame({
              "year": core.year, "posts": core.posts, "core posts %": core.core_post_share * 100,
              "posters": core.posters, "core posters": core.core_posters,
              "core posters %": core.core_poster_share * 100,
              "posts by ≥5y veterans %": core.veteran5y_post_share * 100})), "",
          "Note the definition is partly circular for the early years (a member active in 2008 and in "
          "≥9 other years is counted as core in 2008 too). Figures: `core_members.png`, "
          "`posts_share_by_cohort.png`; tables: `core_members_by_year.csv`, `core_members_top50.csv`, "
          "`posts_share_by_cohort.csv`.", "",
          f"Share of all {qlabel} posts by cohort (year of first post): "
          + ", ".join(f"{c}: {v:.1%}" for c, v in q_by_cohort.items() if v >= 0.001) + ".", ""]

    # ---- 4. registration vs first post ------------------------------------- #
    pf = prof.copy()
    pf["joined_ts"] = parse_ts(pf.joined)
    pf["last_active_ts"] = parse_ts(pf.last_active)
    bad_joined = int((pf.joined.notna() & pf.joined_ts.isna()).sum())
    null_joined = int(pf.joined.isna().sum())
    bad_la = int((pf.last_active.notna() & pf.last_active_ts.isna()).sum())
    null_la = int(pf.last_active.isna().sum())
    bad_la_examples = pf.last_active[pf.last_active.notna() & pf.last_active_ts.isna()].str.split(" at ").str[0].value_counts()
    pf = pf.join(m[["first", "last", "n_posts", "cohort", "n_years"]], on="author_id")
    pf["archived_posts"] = archived_total.reindex(pf.author_id).fillna(0).astype(int).values
    no_archived = int(pf["first"].isna().sum())

    j = pf[pf.joined_ts.notna() & pf["first"].notna()].copy()
    j["lag_days"] = (j["first"] - j.joined_ts).dt.total_seconds() / 86400.0
    j["join_year"] = j.joined_ts.dt.year
    pre_archive = j.joined_ts < pd.Timestamp(FIRST_DAY)
    jl = j[~pre_archive]
    neg = int((j.lag_days < 0).sum())
    lag_q = jl.lag_days.quantile([0.1, 0.25, 0.5, 0.75, 0.9])
    thresholds = [("≤1 hour", 1 / 24), ("≤1 day", 1), ("≤7 days", 7), ("≤30 days", 30),
                  ("≤1 year", 365.25), (">1 year", np.inf)]
    lag_rows = []
    for lab, th in thresholds:
        if lab.startswith(">"):
            k = int((jl.lag_days > 365.25).sum())
        else:
            k = int((jl.lag_days <= th).sum())
        lag_rows.append({"bucket": lab, "members": k, "share": k / max(1, len(jl))})
    lagdf = pd.DataFrame(lag_rows)
    lagdf.to_csv(out / "join_lag_buckets.csv", index=False, float_format="%.5f")
    j[["author_id", "join_year", "cohort", "lag_days"]].to_csv(out / "join_lag_members.csv", index=False,
                                                               float_format="%.3f")
    jy = pd.crosstab(j.join_year, j.cohort)
    jy.to_csv(out / "join_year_vs_first_post_year.csv")
    same_year = int(sum(jy.loc[y, y] for y in jy.index if y in jy.columns))

    lagyear = jl.groupby("join_year")["lag_days"].agg(["count", "median"]).reset_index()
    lagyear.to_csv(out / "join_lag_by_join_year.csv", index=False, float_format="%.3f")

    fig, (a1, a2) = plt.subplots(1, 2, figsize=(15, 6), gridspec_kw={"width_ratios": [1, 1.2]})
    lv = np.clip(jl.lag_days.to_numpy(), 1 / 1440, None)  # floor at 1 minute for log axis
    a1.hist(lv, bins=np.logspace(np.log10(1 / 1440), np.log10(max(lv.max(), 2)), 60), color="#3b6ea5")
    a1.set_xscale("log")
    for xv, lab in [(1 / 24, "1 h"), (1, "1 d"), (30, "30 d"), (365.25, "1 y")]:
        a1.axvline(xv, color="grey", ls=":")
        a1.text(xv, a1.get_ylim()[1] * 0.95, lab, fontsize=8)
    a1.set_xlabel("Days from registration to first archived post (log; <1 min floored)")
    a1.set_ylabel("Members")
    a1.set_title(f"Median lag {lag_q[0.5]:.1f} days; {lagdf.share[1]:.0%} post within a day\n"
                 f"(n = {len(jl):,} profiles registered from Oct 2005)")
    im = a2.imshow(np.where(jy.to_numpy() > 0, jy.to_numpy(), np.nan), cmap="magma_r", norm=LogNorm(),
                   aspect="auto")
    for i in range(jy.shape[0]):
        for k in range(jy.shape[1]):
            v = jy.iat[i, k]
            if v:
                a2.text(k, i, str(v), ha="center", va="center", fontsize=6,
                        color="white" if v >= np.sqrt(jy.to_numpy().max()) else "black")
    a2.set_xticks(range(jy.shape[1]), jy.columns, rotation=45)
    a2.set_yticks(range(jy.shape[0]), jy.index)
    a2.set_xlabel("Year of first archived post (cohort)")
    a2.set_ylabel("Registration year")
    a2.set_title(f"{same_year / max(1, jy.to_numpy().sum()):.0%} first post in their registration year")
    fig.colorbar(im, ax=a2, label="members (log)")
    fig.suptitle(f"Registration vs first post — based on {len(prof):,} fetched profiles")
    savefig(fig, out / "join_vs_first_post.png")

    # profile post counter vs archive
    pc = pf[pf.profile_posts.notna()].copy()
    pc["deficit"] = pc.profile_posts - pc.archived_posts
    pp, ar = pc.profile_posts, pc.archived_posts
    pc["class"] = np.select(
        [(pp == 0) & (ar > 0),
         (pp >= 20) & (ar < 0.5 * pp),
         ar > 1.1 * pp + 5,
         pc.deficit.abs() <= np.maximum(5, 0.1 * pp)],
        ["profile 0, archived >0",
         "archived < 50% of profile (≥20 profile posts)",
         "archived > profile +10% +5",
         "consistent (±10% or ±5)"],
        default="moderate difference")
    cls = pc["class"].value_counts().rename_axis("class").reset_index(name="members")
    cls["share"] = cls.members / len(pc)
    cls.to_csv(out / "profile_vs_archived_classes.csv", index=False, float_format="%.5f")
    cmp_cols = ["author_id", "name", "profile_posts", "archived_posts", "deficit"]
    deficit = pc.sort_values("deficit", ascending=False).head(25)[cmp_cols]
    deficit.to_csv(out / "profile_vs_archived_top_deficit.csv", index=False)
    surplus = pc.sort_values("deficit").head(25)[cmp_cols]
    surplus.to_csv(out / "profile_vs_archived_top_surplus.csv", index=False)
    sum_prof, sum_arch = int(pc.profile_posts.sum()), int(pc.archived_posts.sum())

    fig, ax = plt.subplots(figsize=(8, 7))
    ax.scatter(pc.profile_posts + 1, pc.archived_posts + 1, s=5, alpha=0.4)
    lim = max(pc.profile_posts.max(), pc.archived_posts.max()) + 2
    ax.plot([1, lim], [1, lim], color="grey", ls=":", label="equal")
    xs = np.logspace(0, np.log10(lim), 50)
    ax.plot(xs, 0.5 * (xs - 1) + 1, color="#c0504d", ls="--", lw=0.8, label="archived = 50% of profile")
    ax.set_xscale("log")
    ax.set_yscale("log")
    ax.set_xlabel("Profile post counter + 1")
    ax.set_ylabel("Archived posts + 1")
    ax.legend()
    ax.set_title(f"Profile post counters vs archive ({len(pc):,} profiles): archive holds "
                 f"{sum_arch / max(1, sum_prof):.0%} of counted posts")
    savefig(fig, out / "profile_vs_archived.png")

    R += ["## 4. Registration vs first post", "",
          f"Profiles used: **{len(prof):,}** (fetched_at not null) of {n_members_total:,} members. "
          f"`joined`: {null_joined} null, {bad_joined} unparseable (dropped). "
          f"{no_archived} fetched members have no attributed archived post on/after {FIRST_DAY}. "
          f"{int(pre_archive.sum()):,} registered before the archive starts ({FIRST_DAY}); their lag is "
          f"inflated and excluded from lag statistics (kept in the year matrix). "
          f"{neg} members have a first archived post before their registration timestamp.", "",
          f"Lag from registration to first archived post (n = {len(jl):,}): "
          f"10th pct {lag_q[0.1]:.2f} d, quartiles {lag_q[0.25]:.2f} / {lag_q[0.5]:.2f} / {lag_q[0.75]:.1f} d, "
          f"90th pct {lag_q[0.9]:.0f} d.", "",
          md_table(lagdf.assign(share=lagdf.share * 100).rename(columns={"share": "share % (cumulative except >1 year)"})), "",
          f"{same_year:,} of {int(jy.to_numpy().sum()):,} ({same_year / max(1, jy.to_numpy().sum()):.1%}) made their "
          f"first archived post in their registration year (`join_year_vs_first_post_year.csv`).", "",
          "### Profile post counter vs archived posts", "",
          f"Sum over {len(pc):,} profiles: profile counters {sum_prof:,}, archived posts {sum_arch:,} "
          f"({sum_arch / max(1, sum_prof):.1%}). Differences arise from deleted posts/pruned topics (archive < counter) "
          f"and boards that do not increment the counter or counter resets (archive > counter) [INFERENCE: causes "
          f"not verified per member].", "",
          md_table(cls.assign(share=cls.share * 100).rename(columns={"share": "share %"})), "",
          "Largest deficits (profile − archived; public usernames):", "",
          md_table(deficit.head(10).drop(columns="author_id")), "",
          "Figures: `join_vs_first_post.png`, `profile_vs_archived.png`; tables: `join_lag_buckets.csv`, "
          "`join_lag_by_join_year.csv`, `join_lag_members.csv` (ids only), `join_year_vs_first_post_year.csv`, "
          "`profile_vs_archived_classes.csv`, `profile_vs_archived_top_deficit.csv`, "
          "`profile_vs_archived_top_surplus.csv`.", ""]

    # ---- 5. profile metadata ----------------------------------------------- #
    fields = pf.profile_fields.map(lambda s: json.loads(s) if s else {})
    keys = sorted({k for d in fields for k in d})
    na_vals = {"", "N/A", "-1", "None"}
    fill = []
    for k in keys:
        present = fields.map(lambda d: k in d)
        filled = fields.map(lambda d: k in d and str(d[k]).strip() not in na_vals)
        fill.append({"field": f"profile_fields.{k}", "present": int(present.sum()), "filled": int(filled.sum()),
                     "fill_rate": filled.mean()})
    for col in ["personal_text", "signature", "avatar", "position"]:
        filled = pf[col].fillna("").astype(str).str.strip() != ""
        fill.append({"field": col, "present": int(pf[col].notna().sum()), "filled": int(filled.sum()),
                     "fill_rate": filled.mean()})
    fill = pd.DataFrame(fill)
    fill.to_csv(out / "profile_field_fill.csv", index=False, float_format="%.5f")
    positions = pf.position.fillna("(none)").value_counts().rename_axis("position").reset_index(name="members")
    positions["share"] = positions.members / len(pf)
    positions.to_csv(out / "profile_positions.csv", index=False, float_format="%.5f")
    gender = fields.map(lambda d: d.get("Gender", "(not shown)")).value_counts().rename_axis("gender").reset_index(name="members")
    gender.to_csv(out / "profile_gender.csv", index=False)
    ages = pd.to_numeric(fields.map(lambda d: d.get("Age")), errors="coerce").where(lambda a: a > 0)
    age_bins = pd.cut(ages, [0, 17, 20, 25, 30, 35, 40, 50, 200],
                      labels=["<18", "18–20", "21–25", "26–30", "31–35", "36–40", "41–50", ">50"])
    agedist = age_bins.value_counts().sort_index().rename_axis("age_band").reset_index(name="members")
    agedist.to_csv(out / "profile_age_bands.csv", index=False)

    la = pf[pf.last_active_ts.notna() & pf["last"].notna()].copy()
    la["gap_days"] = (la.last_active_ts - la["last"]).dt.total_seconds() / 86400.0
    la["la_year"] = la.last_active_ts.dt.year
    la["lp_year"] = la["last"].dt.year
    recent = la.last_active_ts >= CENSOR
    lurk = la[recent & (la["last"] < CENSOR)]
    gap_rows = [
        ("last active within 1 day of last post", int((la.gap_days.abs() <= 1).sum())),
        ("last active 1 day–1 year after last post", int(((la.gap_days > 1) & (la.gap_days <= 365.25)).sum())),
        ("last active 1–5 years after last post", int(((la.gap_days > 365.25) & (la.gap_days <= 5 * 365.25)).sum())),
        ("last active >5 years after last post", int((la.gap_days > 5 * 365.25).sum())),
        ("last active >1 day before last post", int((la.gap_days < -1).sum())),
        (f"logged in since {CENSOR:%Y-%m-%d} but no post since", len(lurk)),
        (f"logged in since {CENSOR:%Y-%m-%d} (all)", int(recent.sum())),
    ]
    gapdf = pd.DataFrame(gap_rows, columns=["category", "members"])
    gapdf["share"] = gapdf.members / max(1, len(la))
    gapdf.to_csv(out / "last_active_vs_last_post.csv", index=False, float_format="%.5f")
    lurk_years = lurk.lp_year.value_counts().sort_index()
    lmx = pd.crosstab(la.lp_year, la.la_year)
    lmx.to_csv(out / "last_post_year_vs_last_active_year.csv")

    fig, ax = plt.subplots(figsize=(12, 9))
    im = ax.imshow(np.where(lmx.to_numpy() > 0, lmx.to_numpy(), np.nan), cmap="magma_r", norm=LogNorm(),
                   aspect="auto")
    for i in range(lmx.shape[0]):
        for k in range(lmx.shape[1]):
            v = lmx.iat[i, k]
            if v:
                ax.text(k, i, str(v), ha="center", va="center", fontsize=6,
                        color="white" if v >= np.sqrt(lmx.to_numpy().max()) else "black")
    ax.set_xticks(range(lmx.shape[1]), lmx.columns, rotation=45)
    ax.set_yticks(range(lmx.shape[0]), lmx.index)
    ax.set_xlabel("Year of profile 'Last Active'")
    ax.set_ylabel("Year of last archived post")
    fig.colorbar(im, ax=ax, label="members (log)")
    ax.set_title(f"{len(lurk):,} of {len(la):,} profiles logged in after {CENSOR:%Y-%m-%d} without posting since\n"
                 f"(cells right of the diagonal = still logging in after the last post)")
    savefig(fig, out / "last_active_vs_last_post.png")

    fetched_by_cohort = m.cohort.reindex(prof.author_id).value_counts()
    cov = (fetched_by_cohort.reindex(size.index, fill_value=0) / size)[size >= MIN_COHORT_PLOT]
    cov.rename("share_fetched").to_csv(out / "profile_coverage_by_cohort.csv", index_label="cohort",
                                       float_format="%.5f")
    R += ["## 5. Profile metadata (aggregates only)", "",
          f"Profiles used: **{len(prof):,}**. While the crawl is incomplete the fetched profiles may not be "
          f"representative; share of each cohort (≥{MIN_COHORT_PLOT} members) with a fetched profile at run "
          f"time ranges {cov.min():.1%}–{cov.max():.1%}. "
          f"`last_active`: {null_la} null, {bad_la} unparseable relative values dropped "
          f"({', '.join(f'{k}: {v}' for k, v in bad_la_examples.items()) or 'none'}; these denote activity "
          f"on/just before the crawl day).", "",
          "Positions / member groups:", "", md_table(positions.assign(share=positions.share * 100)
                                                     .rename(columns={"share": "share %"})), "",
          "Field fill rates (filled = present and not empty/'N/A'/'-1'):", "",
          md_table(fill.assign(fill_rate=fill.fill_rate * 100).rename(columns={"fill_rate": "fill %"})), "",
          "Gender field (shown only when set):", "", md_table(gender), "",
          f"Age (numeric for {int(ages.notna().sum()):,} profiles; median {ages.median():.0f} at crawl time):", "",
          md_table(agedist), "",
          f"Last Active vs last archived post (n = {len(la):,} with both):", "",
          md_table(gapdf.assign(share=gapdf.share * 100).rename(columns={"share": "share %"})), "",
          "Last archived post year of members who logged in during the final "
          f"{CENSOR_MONTHS} months without posting: "
          + (", ".join(f"{int(y)}: {v}" for y, v in lurk_years.items()) or "none") + ".", "",
          "Figures: `last_active_vs_last_post.png`; tables: `profile_positions.csv`, `profile_field_fill.csv`, "
          "`profile_gender.csv`, `profile_age_bands.csv`, `last_active_vs_last_post.csv`, "
          "`last_post_year_vs_last_active_year.csv`, `profile_coverage_by_cohort.csv`.", ""]

    # ---- key findings ------------------------------------------------------ #
    pk_c = conc.set_index("year")
    q_conc = conc[conc.quiet]
    kf = ["## Key findings", "",
          f"- {len(m):,} posting members; the largest cohort is {int(big.cohort)} ({int(big.members):,}). "
          f"{(m.n_posts == 1).mean():.1%} of all posting members wrote exactly one archived post; "
          f"KM S(1 year) = {km_all_ms['1 year']:.3f}, S(5 years) = {km_all_ms['5 years']:.3f}.",
          f"- Median share of a cohort (≥{MIN_COHORT_PLOT} members) posting again the next calendar year: "
          f"{np.nanmedian(r1) * 100:.1f}%. Only {int((m.cohort > 2020).sum())} members made their first "
          f"archived post after 2020 (cohorts 2021–{last_year}).",
          f"- Absolute concentration: the members writing half of each year's posts fell from "
          f"{pk_c.loc[peak_year, 'members_for_50pct']:,} in {peak_year} to {pk_c.loc[last_year, 'members_for_50pct']:,} "
          f"in {last_year}; {qk50} members wrote half of all {qlabel} posts. Relative inequality "
          f"{'fell' if q_conc.gini.mean() < pk_c.loc[peak_year, 'gini'] else 'rose'}: Gini "
          f"{pk_c.loc[peak_year, 'gini']:.3f} in {peak_year} vs {q_conc.gini.min():.3f}–{q_conc.gini.max():.3f} "
          f"in {qlabel}; top 10% of posters wrote {pk_c.loc[peak_year, 'top10pct_share']:.1%} in {peak_year} and "
          f"{q_conc.top10pct_share.min():.1%}–{q_conc.top10pct_share.max():.1%} in the quiet years.",
          f"- {len(core_ids):,} core members (≥{CORE_MIN_YEARS} distinct years) wrote {q_core_share:.1%} of the "
          f"quiet-year posts; cohorts up to {peak_year + 1} wrote {old_share:.1%}.",
          f"- Profiles used: {len(prof):,}. Median registration→first-post lag {lag_q[0.5]:.1f} days "
          f"({lagdf.share[1]:.1%} within a day); archive holds {sum_arch / max(1, sum_prof):.1%} of the "
          f"profile post counters; {len(lurk):,} profiles logged in during the last {CENSOR_MONTHS} months "
          f"without posting since.", ""]
    rt = time.time() - t0
    R[R.index("## Data and method"):R.index("## Data and method")] = kf
    R += ["## Runtime", "", f"{rt:.1f} s end to end.", ""]
    (out / "report.md").write_text("\n".join(R))
    print(f"profiles used: {len(prof):,} of {n_members_total:,}")
    print(f"wrote {out} in {rt:.1f}s")


if __name__ == "__main__":
    main()
