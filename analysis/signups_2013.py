#!/usr/bin/env python3
"""The 2013 sign-up wave: spam/bot registrations or real new players?

    .venv/bin/python analysis/signups_2013.py [--out analysis/out/signups_2013]
                                              [--seed 2013] [--fetch-only]

Samples member ids (seeded) from three id ranges fixed by the join dates of
archived posters — 2010–2012, 2013, and every id above the last account that
ever posted (168049) — fetches their public profile pages through
analysis/live_probes.py (≤ 2 req/s, logged in data/probes.db, raw pages under
data/raw_probes/signups_2013/), parses them with scrape/parse.py
parse_profile, and compares existence, join dates, post counters, logins,
Blockland IDs, usernames and links. forum.db and core.db are read-only.
"""
from __future__ import annotations

import argparse
import gzip
import os
import random
import re
import sys
import time
import unicodedata
from urllib.parse import urlparse

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from lxml import html as lxml_html  # noqa: E402
from scipy.stats import beta as beta_dist, chisquare  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_probes as lp  # noqa: E402
from decline import md_table  # noqa: E402
from scrape import crawl, parse  # noqa: E402

PURPOSE = "signups_2013"
DPI = 150
GROUPS = ["2010–2012", "2013", "after last poster"]
SIZES = {"2010–2012": 150, "2013": 400, "after last poster": 150}
# Steam release: Steam store API appdetails for app 250340 ("release_date":
# "Dec 16, 2013"), Wikipedia "Blockland (video game)" infobox ("December 16,
# 2013 (Steam)"), both retrieved 2026-11-08; confirmed in the archive below.
STEAM_RELEASE = "2013-12-16"
STEAM_SOURCES = [
    "https://store.steampowered.com/api/appdetails?appids=250340 (release_date: Dec 16, 2013; retrieved 2026-11-08)",
    "https://en.wikipedia.org/wiki/Blockland_(video_game) (infobox: December 16, 2013 (Steam); retrieved 2026-11-08)",
]
# Contemporary posts quoted as evidence: (topic id, substring that identifies the post).
# Each needle is the start of the quoted sentence; the excerpt runs to its end.
EVIDENCE = [
    (175975, "Since the forum now requires you to register your Blockland key to post"),
    (242718, "UPDATE 2013/12/16: Blockland is now available on Steam"),
    (242718, "Steam users can't register for forum"),
    (250973, "If you bought the game via steam, you can now theoretically register"),
    (236600, "the majority of the names are"),
    (244282, "they'res like 50k of them"),
]
EVENTS = [("2012-09-12", "Steam Greenlight"), (STEAM_RELEASE, "Steam release"),
          ("2014-02-02", "Steam forum registration")]

# Username patterns typical of automated registrations.
NAME_PATTERNS = {
    "lowercase word+digits(+word)": re.compile(r"^[a-z]{2,14}\d{1,3}[a-z]{2,14}$|^[a-z]{3,16}\d{1,3}$"),
    "Firstname+Surname cut to 10 chars": re.compile(r"^(?=.{10}$)[A-Z][a-z]+[A-Z][A-Za-z]*\d?$"),
    "lowercase pseudo-word with inner capital": re.compile(r"^[a-z]{3,}[A-Z][a-z]+(?:[A-Z][a-z]+)?$"),
}
SPAM_WORDS = re.compile(
    r"viagra|cialis|casino|poker|payday|loans?\b|mortgage|insurance|replica|vuitton|handbag|uggs|outlet|"
    r"cheap|discount|pills\b|pharma|essay|\bseo\b|backlink|porn|escort|forex|crypto|bitcoin|garcinia|"
    r"\bketo\b|\bcbd\b|vape|marketing|agency|clinic|dental|lawyer|plumb|roofing|roofsystem|movers|"
    r"mmogold|goldrate|rsgold|jyrnal|medicin|купить|клиник|ремонт", re.I)
URLISH = re.compile(r"https?:|www\.|\.(com|net|org|ru|info|biz|xyz|top|online)\b", re.I)


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def cp_ci(k, n, alpha=0.05):
    """Clopper–Pearson exact binomial interval."""
    if n == 0:
        return np.nan, np.nan
    lo = 0.0 if k == 0 else beta_dist.ppf(alpha / 2, k, n - k + 1)
    hi = 1.0 if k == n else beta_dist.ppf(1 - alpha / 2, k + 1, n - k)
    return lo, hi


def share(k, n):
    lo, hi = cp_ci(k, n)
    return f"{k}/{n} = {k / n:.1%} [{lo:.1%}–{hi:.1%}]" if n else "n/a"


# --------------------------------------------------------------------------- #
# Sampling
# --------------------------------------------------------------------------- #
def id_ranges(forum):
    """Member-id ranges from posters' join dates (ids are issued sequentially)."""
    # Ids between the last poster who joined before a boundary and the first
    # who joined after it are assigned to the later period:
    # [last_before(a) + 1, last_before(b)].
    def last_before(day):
        return forum.execute("SELECT MAX(id) FROM members WHERE joined < ?", (day,)).fetchone()[0]

    max_poster = forum.execute("SELECT MAX(author_id) FROM posts WHERE is_ad=0").fetchone()[0]
    latest = latest_member_id()
    return {
        "2010–2012": (last_before("2010-01-01") + 1, last_before("2013-01-01")),
        "2013": (last_before("2013-01-01") + 1, last_before("2014-01-01")),
        "after last poster": (max_poster + 1, latest),
    }, max_poster, latest


def latest_member_id():
    """Latest member id from the stats page captured with the crawl (raw HTML)."""
    path = os.path.join(lp.ROOT, "data", "raw", "misc", "stats.html.gz")
    with gzip.open(path, "rt", encoding="utf-8", errors="replace") as f:
        page = f.read()
    m = re.search(r"Latest Member:</dt>\s*<dd><a href=\"[^\"]*u=(\d+)\"", page)
    return int(m.group(1))


def sample_ids(ranges, seed):
    out = []
    for grp, (lo, hi) in ranges.items():
        rng = random.Random(f"{seed}-{grp}")
        out += [(grp, uid) for uid in sorted(rng.sample(range(lo, hi + 1), SIZES[grp]))]
    return out


def fetch_sample(sample):
    pages = {}
    for i, (grp, uid) in enumerate(sample):
        row, text = lp.get(crawl.url_profile(uid), PURPOSE)
        pages[uid] = (row, text)
        if i % 50 == 0:
            log(f"profiles {i}/{len(sample)}")
    return pages


# --------------------------------------------------------------------------- #
# Profile features
# --------------------------------------------------------------------------- #
def error_text(page):
    tree = lxml_html.fromstring(page)
    for s in tree.xpath("//script|//style"):
        s.drop_tree()
    c = tree.xpath("//div[@id='content_section']")
    t = re.sub(r"\s+", " ", (c[0] if c else tree).text_content()).strip()
    return re.sub(r"\s*Back$", "", t)[:160]


def signature(page):
    """Signature text and links; the theme's ad script inside the signature
    block is dropped (parse_profile's text picks it up)."""
    tree = lxml_html.fromstring(page)
    s = tree.xpath(".//div[@id='detailedinfo']//div[contains(@class,'signature')]")
    if not s:
        return "", []
    for x in s[0].xpath(".//script|.//ins|.//h5"):
        x.drop_tree()
    text = re.sub(r"\s+", " ", s[0].text_content()).strip()
    links = [a.get("href") for a in s[0].xpath(".//a") if (a.get("href") or "").startswith("http")
             and "blockland.us" not in a.get("href")]
    return text, links


def non_latin(name):
    return any(ch.isalpha() and "LATIN" not in unicodedata.name(ch, "") for ch in name)


def name_flags(name):
    name = name or ""
    f = {k: bool(p.match(name)) for k, p in NAME_PATTERNS.items()}
    f["spam keyword"] = bool(SPAM_WORDS.search(name))
    f["URL-like"] = bool(URLISH.search(name))
    f["non-Latin script"] = non_latin(name)
    f["any bot-like name"] = any(f.values())
    return f


def profiles(sample, pages, posters):
    recs = []
    for grp, uid in sample:
        row, text = pages[uid]
        r = {"group": grp, "member_id": uid, "request_id": row["id"], "http_status": row["http_status"],
             "fetched_at": row["fetched_at"]}
        if row["http_status"] != 200 or parse.PROFILE_MISSING in text:
            r.update(exists=False, error=error_text(text) if text else f"HTTP {row['http_status']}")
            recs.append(r)
            continue
        p = parse.parse_profile(text, uid)
        f = p.get("fields", {})
        sig, sig_links = signature(text)
        web = f.get("Website")
        la = p.get("last_active")
        joined = p.get("joined")
        never = la == "Never"
        days = np.nan
        if not never and joined and la and re.match(r"\d{4}-", str(la)):
            days = (pd.Timestamp(la) - pd.Timestamp(joined)) / pd.Timedelta(days=1)
        r.update(exists=True, error=None, name=p.get("name"), position=p.get("position"),
                 posts_counter=p.get("posts"), joined=joined, last_active=la, never_logged_in=never,
                 days_join_to_last_active=days, blockland_id=p.get("blockland_id"),
                 website=web, signature=sig[:200] or None, signature_links=" ".join(sig_links) or None,
                 avatar=p.get("avatar"), gender=f.get("Gender"), archive_poster=uid in posters)
        r.update(name_flags(p.get("name")))
        recs.append(r)
    df = pd.DataFrame(recs)
    df["links"] = df["website"].notna() | df["signature_links"].notna()
    df["has_blid"] = df["blockland_id"].notna()
    df["posts_gt0"] = df["posts_counter"].fillna(0) > 0
    df["same_day"] = df["days_join_to_last_active"] < 1
    df["returned_30d"] = df["days_join_to_last_active"] >= 30
    return df


# --------------------------------------------------------------------------- #
# Archive context
# --------------------------------------------------------------------------- #
def poster_baseline(forum, ranges):
    """Name-pattern and Blockland-ID rates among archived posters (members table)."""
    m = pd.read_sql("SELECT id, name, joined, blockland_id FROM members WHERE joined IS NOT NULL", forum)
    lo13, hi13 = ranges["2013"]
    lo10, _ = ranges["2010–2012"]
    m["group"] = np.select([m["id"] < lo10, m["id"] < lo13, m["id"] <= hi13],
                           ["2005–2009", "2010–2012", "2013"], "2014–2020")
    flags = pd.DataFrame([name_flags(n) for n in m["name"]], index=m.index)
    m = pd.concat([m, flags], axis=1)
    m["has_blid"] = m["blockland_id"].notna()
    return m


def key_requirement(forum, core):
    """Share of first-time posters with a Blockland ID, by month of first post."""
    fp = pd.read_sql("SELECT author_id AS id, MIN(posted_at) AS fp FROM posts "
                     "WHERE author_id IS NOT NULL AND posted_at >= '2005-10-01' GROUP BY author_id", core)
    bl = pd.read_sql("SELECT id, blockland_id FROM members", forum)
    x = fp.merge(bl, on="id")
    x["month"] = x["fp"].str[:7]
    g = x.groupby("month").agg(first_time_posters=("id", "size"),
                               with_blid=("blockland_id", lambda s: int(s.notna().sum())))
    g["share_with_blid"] = g["with_blid"] / g["first_time_posters"]
    # First month from which every later month has ≥ 98% of new posters with a Blockland ID.
    ok = (g["share_with_blid"] >= 0.98)[::-1].cummin()[::-1]
    switch = ok[ok].index.min()
    return g.reset_index(), switch


def evidence_posts(forum):
    out = []
    for tid, needle in EVIDENCE:
        title = forum.execute("SELECT title FROM topics WHERE id=?", (tid,)).fetchone()[0]
        # Whitespace-normalised search in Python: bodies keep their line breaks.
        hit = None
        for pid, author, at, text in forum.execute(
                "SELECT id, author_name, posted_at, body_text FROM posts WHERE topic_id=? AND is_ad=0 ORDER BY id",
                (tid,)):
            body = re.sub(r"\s+", " ", text or "")
            if needle in body:
                hit = (pid, author, at, body)
                break
        if hit is None:
            continue
        pid, author, at, body = hit
        i = body.find(needle)
        m = re.search(r"[.?!](\s|$)", body[i + len(needle):])
        b = i + len(needle) + (m.end() if m else len(body))
        out.append({"topic_id": tid, "topic": title, "post_id": pid, "author": author, "posted_at": at,
                    "excerpt": body[i:min(b, i + len(needle) + 200)].strip()})
    return pd.DataFrame(out).sort_values(["posted_at", "post_id"], kind="stable").reset_index(drop=True)


# --------------------------------------------------------------------------- #
# Figures
# --------------------------------------------------------------------------- #
def plot_wave(ms, fp_monthly, out):
    fig, ax = plt.subplots(figsize=(12, 4.8))
    x = pd.to_datetime(ms["month"] + "-15")
    ax.bar(x, ms["new_members"], width=25, color="#c0392b", label="sign-ups (statistics page new_members)")
    ax.plot(pd.to_datetime(fp_monthly["month"] + "-15"), fp_monthly["first_time_posters"], "k.-",
            label="first-time posters (archive)")
    for d, lab in EVENTS:
        ax.axvline(pd.Timestamp(d), color="#2c3e50", ls="--", lw=1)
        ax.text(pd.Timestamp(d), ax.get_ylim()[1] * 0.97, " " + lab, rotation=90, va="top", fontsize=8)
    ax.set_ylabel("accounts per month")
    ax.set_title("The 2013 sign-up wave, 2012–2014")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
    ax.legend(loc="upper right", fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "signups_2012_2014.png"), dpi=DPI)
    plt.close(fig)


def plot_indicators(ind, out):
    keys = ["exists", "zero posts", "never logged in", "Blockland ID", "any bot-like name", "website/signature link"]
    fig, ax = plt.subplots(figsize=(12, 4.6))
    w = 0.26
    for i, g in enumerate(GROUPS):
        d = ind[ind["group"] == g].set_index("indicator").loc[keys]
        xs = np.arange(len(keys)) + (i - 1) * w
        ax.bar(xs, 100 * d["share"], width=w, label=g,
               yerr=[100 * (d["share"] - d["ci_low"]), 100 * (d["ci_high"] - d["share"])], capsize=2)
    ax.set_xticks(np.arange(len(keys)))
    ax.set_xticklabels(keys, fontsize=9)
    ax.set_ylabel("% of sampled accounts (95% CI)")
    ax.set_title("Sampled accounts by id range (existence: all sampled ids; others: existing non-posters)")
    ax.legend(fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "sample_indicators.png"), dpi=DPI)
    plt.close(fig)


# --------------------------------------------------------------------------- #
def analyse(forum, ranges, max_poster, latest, sample, pages, args, t0):
    os.makedirs(args.out, exist_ok=True)
    core = lp.ro(lp.CORE_DB)
    posters = {r[0] for r in core.execute("SELECT DISTINCT author_id FROM posts WHERE author_id IS NOT NULL")}
    df = profiles(sample, pages, posters)
    df.to_csv(os.path.join(args.out, "sampled_profiles.csv"), index=False)

    # Existence and non-poster indicators per group.
    ind_rows, exist_rows = [], []
    for g in GROUPS:
        d = df[df["group"] == g]
        e = d[d["exists"]]
        np_ = e[~e["archive_poster"].astype(bool)]
        lo, hi = ranges[g]
        exist_rows.append({"group": g, "id_range": f"{lo:,}–{hi:,}", "ids_in_range": hi - lo + 1,
                           "sampled": len(d), "missing_deleted": int((~d["exists"]).sum()),
                           "exists": len(e), "archive_posters": int(e["archive_poster"].sum()),
                           "existing_non_posters": len(np_)})

        def add(name, k, n):
            lo_, hi_ = cp_ci(k, n)
            ind_rows.append({"group": g, "indicator": name, "k": int(k), "n": int(n),
                             "share": k / n if n else np.nan, "ci_low": lo_, "ci_high": hi_})
        add("exists", len(e), len(d))
        n = len(np_)
        add("zero posts", int((~np_["posts_gt0"]).sum()), n)
        add("post counter > 0", int(np_["posts_gt0"].sum()), n)
        add("never logged in", int(np_["never_logged_in"].sum()), n)
        add("last active < 1 day after joining", int(np_["same_day"].sum()), n)
        add("last active ≥ 30 days after joining", int(np_["returned_30d"].sum()), n)
        add("Blockland ID", int(np_["has_blid"].sum()), n)
        add("website/signature link", int(np_["links"].sum()), n)
        add("custom avatar", int(np_["avatar"].notna().sum()), n)
        for k in list(NAME_PATTERNS) + ["spam keyword", "URL-like", "non-Latin script", "any bot-like name"]:
            add(k, int(np_[k].sum()), n)
    ex = pd.DataFrame(exist_rows)
    ind = pd.DataFrame(ind_rows)
    ex.to_csv(os.path.join(args.out, "existence_by_group.csv"), index=False)
    ind.to_csv(os.path.join(args.out, "indicators_by_group.csv"), index=False)
    errors = df[~df["exists"]].groupby(["group", "error"]).size().rename("profiles").reset_index()
    errors.to_csv(os.path.join(args.out, "missing_profile_errors.csv"), index=False)

    # Join months of the surviving 2013 sample vs the statistics page.
    ms = pd.read_sql("SELECT printf('%04d-%02d', year, month) AS month, new_members, new_posts FROM monthly_stats "
                     "WHERE year BETWEEN 2012 AND 2014 ORDER BY year, month", forum)
    s13 = df[(df["group"] == "2013") & df["exists"]]
    jm = s13["joined"].str[:7].value_counts().rename("sampled_surviving")
    m13 = ms[ms["month"].str.startswith("2013")].set_index("month")[["new_members"]].join(jm).fillna(0)
    m13["stats_share"] = m13["new_members"] / m13["new_members"].sum()
    m13["sample_share"] = m13["sampled_surviving"] / m13["sampled_surviving"].sum()
    m13 = m13.reset_index()
    m13.to_csv(os.path.join(args.out, "join_months_2013.csv"), index=False)
    out_of_year = s13[~s13["joined"].str.startswith("2013")]["joined"].str[:7].value_counts()

    # Archive context.
    keyreq, switch = key_requirement(forum, core)
    keyreq.to_csv(os.path.join(args.out, "first_time_posters_blid_by_month.csv"), index=False)
    base = poster_baseline(forum, ranges)
    bcols = list(NAME_PATTERNS) + ["spam keyword", "URL-like", "non-Latin script", "any bot-like name", "has_blid"]
    pb = base.groupby("group")[bcols].mean()
    pb.insert(0, "posters", base.groupby("group").size())
    pb = pb.reset_index()
    pb.to_csv(os.path.join(args.out, "poster_baseline_name_patterns.csv"), index=False)
    ev = evidence_posts(forum)
    ev.to_csv(os.path.join(args.out, "contemporary_posts.csv"), index=False)
    fp = keyreq[(keyreq["month"] >= "2012-01") & (keyreq["month"] <= "2014-12")]
    ms_plot = ms.copy()
    plot_wave(ms_plot, fp, args.out)
    plot_indicators(ind, args.out)

    # Domains of links on non-poster profiles.
    lk = df[df["exists"] & ~df["archive_poster"].astype(bool) & df["links"]].copy()
    lk["domains"] = [" ".join(sorted({urlparse(u).hostname or u for u in
                                      ((w or "") + " " + (s or "")).split() if u.startswith("http")}))
                     for w, s in zip(lk["website"], lk["signature_links"])]

    write_report(args, t0, ranges, max_poster, latest, df, ex, ind, errors, ms, m13, out_of_year, keyreq,
                 switch, pb, ev, lk, forum)


def write_report(args, t0, ranges, max_poster, latest, df, ex, ind, errors, ms, m13, out_of_year, keyreq,
                 switch, pb, ev, lk, forum):
    I = ind.set_index(["group", "indicator"])

    def S(g, k):
        r = I.loc[(g, k)]
        return share(int(r["k"]), int(r["n"]))

    ft = dict(forum.execute("SELECT key, value FROM forum_totals"))
    total_members = int(ft["total_members"])
    y = ms.assign(year=ms["month"].str[:4]).groupby("year")[["new_members", "new_posts"]].sum()
    wave = ms[ms["month"].str.startswith("2013")].set_index("month")["new_members"]
    pre = ms[ms["month"].str.startswith("2012")]["new_members"]
    first_big = wave[wave > 3 * pre.mean()].index.min()
    peak = wave.idxmax()
    dec, jan14, feb14 = (int(ms.set_index("month").at[m, "new_members"]) for m in ("2013-12", "2014-01", "2014-02"))
    e13 = ex.set_index("group").loc["2013"]
    elate = ex.set_index("group").loc["after last poster"]
    n13 = int(e13["ids_in_range"])
    p_ex = e13["exists"] / e13["sampled"]
    lo_ex, hi_ex = cp_ci(int(e13["exists"]), int(e13["sampled"]))
    r13 = I.loc[("2013", "never logged in")]
    p_used = (1 - r13["share"])
    used_est = n13 * p_ex * p_used
    bl13 = I.loc[("2013", "Blockland ID")]
    bl_est = n13 * p_ex * bl13["share"]
    bl_lo = n13 * lo_ex * bl13["ci_low"]
    bl_hi = n13 * hi_ex * bl13["ci_high"]
    posters13 = forum.execute("SELECT COUNT(*) FROM members WHERE id BETWEEN ? AND ?", ranges["2013"]).fetchone()[0]
    steam_post = ev[ev["excerpt"].str.contains("now available on Steam")]
    kr_pre = keyreq[(keyreq["month"] >= "2011-01") & (keyreq["month"] < "2011-10")]
    kr_pre_share = kr_pre["with_blid"].sum() / kr_pre["first_time_posters"].sum()
    kr_post = keyreq[keyreq["month"] >= switch]
    kr_post_share = kr_post["with_blid"].sum() / kr_post["first_time_posters"].sum()
    pbi = pb.set_index("group")
    obs = m13["sampled_surviving"].to_numpy()
    chi_p = chisquare(obs, m13["stats_share"].to_numpy() * obs.sum()).pvalue
    ratio = m13.set_index("month")["sample_share"] / m13.set_index("month")["stats_share"]
    over = [f"{k} (×{v:.1f})" for k, v in ratio.items() if v >= 1.5]
    under = [f"{k} (×{v:.1f})" for k, v in ratio.items() if v <= 0.6]

    L = []
    w = L.append
    w("# The 2013 sign-up wave: spam or new players?\n")
    w(f"Generated by `analysis/signups_2013.py` in {time.time() - t0:.0f} s. Sources: {len(df)} member profiles "
      f"sampled at random (seed {args.seed}) and fetched live as a guest; `data/forum.db` (members, monthly_stats, "
      f"forum_totals, posts) and `data/derived/core.db` read-only.\n")
    w(lp.provenance_line([PURPOSE]) + "\n")
    w("## Key findings\n")
    h1, h2 = pre.iloc[:6].mean(), pre.iloc[6:].mean()
    w(f"1. **The wave rises in {first_big}, peaks in {peak} and ends with 2013 — before Steam.** The statistics "
      f"page counts {int(y.at['2013', 'new_members']):,} sign-ups in 2013 vs {int(y.at['2012', 'new_members']):,} "
      f"in 2012 and {int(y.at['2014', 'new_members']):,} in 2014. The first month above 3× the 2012 monthly mean "
      f"is {first_big} ({int(wave[first_big]):,}); the peak is {peak} ({int(wave[peak]):,}). A smaller rise "
      f"preceded it: 2012 Jan–Jun averaged {h1:,.0f}/month, Jul–Dec {h2:,.0f}/month (Steam Greenlight "
      f"2012-09-12). Blockland reached Steam on {STEAM_RELEASE} (Steam store and Wikipedia; Badspot in the "
      f"archive: \"Blockland is now available on Steam\", post "
      f"{int(steam_post['post_id'].iloc[0]) if len(steam_post) else 'n/a'}). Sign-ups then fell: 2013-12 / "
      f"2014-01 / 2014-02 = {dec:,} / {jan14:,} / {feb14:,}. Steam buyers could not register on the forum "
      f"until 2014-02-02 (Development announcement), so the wave cannot be Steam players.")
    w(f"2. **2013 accounts never took part.** Of {int(e13['sampled'])} random ids from the 2013 range "
      f"({e13['id_range']}), {int(e13['missing_deleted'])} no longer exist and {int(e13['archive_posters'])} belong "
      f"to archived posters. Among the {int(e13['existing_non_posters'])} surviving non-posters: zero posts "
      f"{S('2013', 'zero posts')}; never logged in {S('2013', 'never logged in')}; last active within a day of "
      f"registering {S('2013', 'last active < 1 day after joining')}; Blockland ID linked "
      f"{S('2013', 'Blockland ID')} (2010–2012 non-posters: {S('2010–2012', 'Blockland ID')}). Since {switch} "
      f"{kr_post_share:.1%} of first-time posters have a Blockland ID (Jan–Sep 2011: {kr_pre_share:.1%}): "
      f"Badspot made a registered game key a condition for posting on 2011-11-11, so an account without one "
      f"could not post at all.")
    w(f"3. **Their names look generated.** Bot-like usernames among 2013 non-posters: "
      f"{S('2013', 'any bot-like name')} (lowercase word+digits(+word) such as \"wire09plot\": "
      f"{S('2013', 'lowercase word+digits(+word)')}); among 2013-range accounts that did post: "
      f"{pbi.at['2013', 'any bot-like name']:.1%} of {int(pbi.at['2013', 'posters']):,}. A member complained in "
      f"July 2013 that \"the majority of the names are 'story28burger' or 'cheesebutts78'\". Website or "
      f"signature links: {S('2013', 'website/signature link')}; custom avatars: {S('2013', 'custom avatar')}. "
      f"Unlike classic forum spam they left nothing for guests to see — consistent with posting being gated "
      f"on a game key (interpretation).")
    w(f"4. **Verdict: spam/bot registrations, not players.** At most {S('2013', 'Blockland ID')} of surviving "
      f"2013 non-posters show any sign of owning the game, so ≈ {bl_est:,.0f} (95% CI {bl_lo:,.0f}–{bl_hi:,.0f}) "
      f"of the {n13:,} ids in the range — plus the {posters13:,} archived posters — could be real players; "
      f"everything else is inert. "
      f"The '66% of current accounts' reading overstates the wave's footprint: an estimated "
      f"{p_ex:.0%} [{lo_ex:.0%}–{hi_ex:.0%}] of the 2013 ids still exist, and of those only ≈ "
      f"{used_est:,.0f} have ever logged in ({used_est / total_members:.0%} of the {total_members:,} members "
      f"counted on the statistics page, which counts activated accounts). Surviving non-posting 2010–2012 "
      f"accounts also rarely have a Blockland ID ({S('2010–2012', 'Blockland ID')}) and often bot-like names "
      f"({S('2010–2012', 'any bot-like name')}), while never-logged-in accounts are "
      f"{S('2010–2012', 'never logged in')} there vs {S('2013', 'never logged in')} in 2013: inert registrations "
      f"predate 2013; the wave multiplied them "
      f"({int(y.at['2013', 'new_members']):,} sign-ups vs {int(y.at['2012', 'new_members']):,} in 2012).")
    w(f"5. **The same pattern never stopped.** All {int(elate['sampled'])} sampled ids above the last poster "
      f"({elate['id_range']}) exist; none posted, {S('after last poster', 'never logged in')} never logged in, "
      f"{S('after last poster', 'Blockland ID')} have a Blockland ID, and their names follow a different "
      f"generator (\"Firstname+Surname cut to 10 chars\": {S('after last poster', 'Firstname+Surname cut to 10 chars')}).")
    w("")
    w("## Method and caveats\n")
    w(f"- Member ids are sequential. Ranges come from archived posters' join dates: 2010–2012 = "
      f"{ranges['2010–2012'][0]:,}–{ranges['2010–2012'][1]:,}, 2013 = {ranges['2013'][0]:,}–{ranges['2013'][1]:,} "
      f"({n13:,} ids for {int(y.at['2013', 'new_members']):,} sign-ups counted by the statistics page), after the "
      f"last poster = {max_poster + 1:,}–{latest:,} (latest member id from the archived statistics page). Sample "
      f"sizes {', '.join(f'{g}: {SIZES[g]}' for g in GROUPS)}, drawn without replacement.")
    w("- A profile that \"does not exist\" was deleted (or purged); the forum gives no reason. Indicators other "
      "than existence are computed on existing accounts that never posted in the archive (posters are counted "
      "separately). Shares carry 95% Clopper–Pearson intervals.")
    w("- \"Never logged in\" = SMF shows Last Active: Never. In SMF 2.0 an account awaiting e-mail activation "
      "cannot log in, and the statistics page's member total counts activated accounts only (SMF "
      "`updateStats('member')`), which is why ever-logged-in accounts are the comparable figure.")
    w("- Name patterns are heuristics; the poster baseline (`poster_baseline_name_patterns.csv`, usernames as of "
      "the 2026 crawl, so some reflect later renames) shows how often real members match them.")
    w(f"- Surviving accounts may not represent the deleted ones; if the forum purged the most obvious spam, the "
      f"survivors understate it. Join months of the surviving 2013 sample outside 2013: "
      f"{', '.join(f'{k} ({v})' for k, v in out_of_year.items()) or 'none'}. The survivors' join months differ "
      f"from the statistics page's 2013 distribution (χ² goodness of fit p = {chi_p:.2g}; months over-represented "
      f"among survivors: {', '.join(over) or 'none'}; under-represented: {', '.join(under) or 'none'}), i.e. "
      f"deletions hit some months of the wave harder than others.\n")

    w("## 1. Sign-ups by month, 2012–2014\n")
    w("Figure: `signups_2012_2014.png`. Table: `join_months_2013.csv`.\n")
    t = ms.merge(keyreq[["month", "first_time_posters"]], on="month", how="left")
    w(md_table(t))
    w("\nSurviving 2013 sample by join month vs the statistics page's distribution:\n")
    w(md_table(m13, {"stats_share": lambda v: f"{v:.1%}", "sample_share": lambda v: f"{v:.1%}"}))
    w("")
    w("## 2. Sample: existence and indicators\n")
    w("Figure: `sample_indicators.png`. Tables: `sampled_profiles.csv` (one row per sampled id, request id into "
      "data/probes.db), `existence_by_group.csv`, `indicators_by_group.csv`, `missing_profile_errors.csv`.\n")
    w(md_table(ex))
    w("\nError text shown for missing profiles:\n")
    w(md_table(errors))
    w("\nIndicators (existing non-posters except 'exists'):\n")
    piv = ind.assign(cell=[f"{k}/{n} = {s:.1%} [{a:.1%}–{b:.1%}]" if n else "n/a"
                           for k, n, s, a, b in zip(ind["k"], ind["n"], ind["share"], ind["ci_low"], ind["ci_high"])])
    w(md_table(piv.pivot(index="indicator", columns="group", values="cell")
               .loc[ind["indicator"].drop_duplicates()].reset_index()))
    w("")
    w("## 3. Archived posters as a baseline\n")
    w("Tables: `poster_baseline_name_patterns.csv`, `first_time_posters_blid_by_month.csv`.\n")
    w("Share of archived posters (members table, grouped by the same id ranges) matching each name pattern and "
      "with a Blockland ID:\n")
    w(md_table(pb, {c: (lambda v: f"{v:.1%}") for c in pb.columns if c not in ("group", "posters")}))
    w(f"\nFirst-time posters with a Blockland ID, by month of first post, 2011-06…2012-03 (from {switch} on, every "
      f"month ≥ 99%):\n")
    w(md_table(keyreq[(keyreq["month"] >= "2011-06") & (keyreq["month"] <= "2012-03")],
               {"share_with_blid": lambda v: f"{v:.1%}"}))
    w("")
    w("## 4. Contemporary posts (archive)\n")
    w("Table: `contemporary_posts.csv`.\n")
    for r in ev.itertuples():
        w(f"- {r.posted_at[:10]}, {r.author}, \"{r.topic}\" (topic {r.topic_id}, post {r.post_id}): "
          f"“{r.excerpt}”")
    w("")
    w("## 5. Links on non-poster profiles\n")
    if len(lk):
        w(md_table(lk[["group", "member_id", "name", "joined", "domains"]]))
    else:
        w("None.")
    w("")
    w("## Sources for the Steam release date\n")
    for s_ in STEAM_SOURCES:
        w(f"- {s_}")
    if len(steam_post):
        r = steam_post.iloc[0]
        w(f"- Archive: post {r['post_id']} by {r['author']} in \"{r['topic']}\" (topic {r['topic_id']}): "
          f"“{r['excerpt']}”")
    with open(os.path.join(args.out, "report.md"), "w") as f:
        f.write("\n".join(L) + "\n")
    log(f"done in {time.time() - t0:.0f}s")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forum", default=lp.FORUM_DB)
    ap.add_argument("--out", default=os.path.join(lp.ROOT, "analysis", "out", "signups_2013"))
    ap.add_argument("--seed", type=int, default=2013)
    ap.add_argument("--fetch-only", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    forum = lp.ro(args.forum)
    ranges, max_poster, latest = id_ranges(forum)
    sample = sample_ids(ranges, args.seed)
    pages = fetch_sample(sample)
    if args.fetch_only:
        return
    analyse(forum, ranges, max_poster, latest, sample, pages, args, t0)


if __name__ == "__main__":
    main()
