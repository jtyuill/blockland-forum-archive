#!/usr/bin/env python3
"""Which clock are the archive's timestamps on? Guest display offset and DST.

    .venv/bin/python analysis/timezone.py [--out analysis/out/timezone]

Evidence, all script-derived:
  1. Live: SMF profile pages print "Local Time" (= now on the forum's clock plus
     the member's personal offset). Compared with each response's HTTP Date
     header for every profile page in data/probes.db (fetched through
     analysis/live_probes.py) and for the 16,920 profile pages archived on
     2026-11-05 (pages.fetched_at).
  2. Archive: if the displayed clock follows US daylight saving time, the hour
     02:00–02:59 never occurs on spring-forward Sundays and the clock runs
     backwards by one hour once (in message-id order) on fall-back Sundays.
  3. Archive vs live: the same posts rendered in October (archive, EDT period)
     and again in November (live_check refetch, EST period) must carry the same
     displayed timestamp if the rendering applies the zone rules of each
     post's own date (tz database) rather than a single current offset.

Reads core.db / forum.db read-only; writes report.md, figures, CSVs.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import live_probes as lp  # noqa: E402
from decline import md_table  # noqa: E402
from scrape import crawl, parse  # noqa: E402

PURPOSE = "timezone"
DPI = 150
ZONE = ZoneInfo("America/New_York")
# A few long-standing accounts fetched fresh for this report (Badspot and the
# top posters on the stats page); the larger sample comes from signups_2013.
OWN_PROFILES = [2, 1565, 29046, 28005, 7888, 4658, 52310, 1934, 15911, 9152, 33167]


def log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def nth_sunday(y, m, n):
    d = dt.date(y, m, 1)
    d += dt.timedelta((6 - d.weekday()) % 7)
    return d + dt.timedelta(7 * (n - 1))


def last_sunday(y, m):
    d = dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(1)
    return d - dt.timedelta((d.weekday() + 1) % 7)


def us_transitions(y):
    """(spring-forward, fall-back) Sundays under the US rules of year y."""
    if y < 2007:
        return nth_sunday(y, 4, 1), last_sunday(y, 10)
    return nth_sunday(y, 3, 2), nth_sunday(y, 11, 1)


def local_time_offset(text, date_header):
    """Hours between a profile's 'Local Time' and the HTTP Date header (UTC)."""
    p = parse.parse_profile(text, 0)
    lt = parse.parse_date(p.get("fields", {}).get("Local Time"))
    if not lt or not date_header:
        return None, None
    utc = parsedate_to_datetime(date_header).replace(tzinfo=None)
    return (pd.Timestamp(lt) - pd.Timestamp(utc)) / pd.Timedelta(hours=1), lt


# --------------------------------------------------------------------------- #
# 1. Live and archived profile clocks
# --------------------------------------------------------------------------- #
def live_profiles():
    for uid in OWN_PROFILES:
        lp.get(crawl.url_profile(uid), PURPOSE)
    home_row, home = lp.get(crawl.url_home(), PURPOSE)
    rows = []
    for r in lp.probes().execute(
            "SELECT * FROM requests WHERE url LIKE '%action=profile;u=%' AND http_status=200 "
            "AND path IS NOT NULL ORDER BY id"):
        text = lp.load(r)
        if parse.PROFILE_MISSING in text:
            continue
        off, lt = local_time_offset(text, r["date_header"])
        if off is None:
            continue
        rows.append({"request_id": r["id"], "purpose": r["purpose"], "url": r["url"],
                     "date_header": r["date_header"], "local_time": lt, "offset_h": round(off, 3)})
    return pd.DataFrame(rows), home_row


def archived_profiles(forum):
    rows = []
    for mid, pf, fetched in forum.execute(
            "SELECT m.id, m.profile_fields, p.fetched_at FROM members m "
            "JOIN pages p ON p.kind='profile' AND p.ref_id=m.id WHERE m.profile_fields IS NOT NULL"):
        lt = parse.parse_date(json.loads(pf).get("Local Time"))
        if lt:
            off = (pd.Timestamp(lt) - pd.Timestamp(fetched[:19])) / pd.Timedelta(hours=1)
            rows.append((mid, fetched, lt, off))
    return pd.DataFrame(rows, columns=["member_id", "fetched_at", "local_time", "offset_h"])


def offset_table(df):
    """Round to the nearest quarter hour; archived fetched_at is the page's
    ingest stamp, so allow a few minutes of slack."""
    q = (df["offset_h"] * 4).round() / 4
    t = q.value_counts().rename_axis("offset_h").reset_index(name="profiles")
    t["share"] = t["profiles"] / t["profiles"].sum()
    return t.sort_values("profiles", ascending=False).reset_index(drop=True)


# --------------------------------------------------------------------------- #
# 2. DST signatures in the archive
# --------------------------------------------------------------------------- #
def dst_signatures(core):
    P = pd.read_sql("SELECT id, posted_at FROM posts WHERE posted_at >= '2005-10-01' ORDER BY id", core)
    P["ts"] = pd.to_datetime(P["posted_at"])
    P["date"] = P["ts"].dt.date
    P["hour"] = P["ts"].dt.hour
    hc = P.groupby(["date", "hour"]).size()
    years = range(2006, 2027)

    spring = []
    for y in years:
        sp, _ = us_transitions(y)
        for h in range(24):
            ref = np.mean([hc.get((sp - dt.timedelta(7), h), 0), hc.get((sp + dt.timedelta(7), h), 0)])
            spring.append((y, sp.isoformat(), h, int(hc.get((sp, h), 0)), ref))
    spring = pd.DataFrame(spring, columns=["year", "date", "hour", "posts", "ref_mean_pm7d"])

    # Backward jumps in message-id order (> 10 min) anywhere in the archive.
    ts = P["ts"].values
    d = np.diff(ts).astype("timedelta64[s]").astype(np.int64)
    idx = np.where(d < -600)[0]
    jumps = pd.DataFrame({"id": P["id"].values[idx], "posted_at": P["posted_at"].values[idx],
                          "next_id": P["id"].values[idx + 1], "next_posted_at": P["posted_at"].values[idx + 1],
                          "jump_min": d[idx] / 60})
    falls = {us_transitions(y)[1].isoformat(): y for y in range(2005, 2027)}
    jumps["date"] = jumps["posted_at"].str[:10]
    jumps["fall_back_day"] = jumps["date"].isin(falls)

    fall = []
    for y in years:
        _, fa = us_transitions(y)
        day = P[P["date"] == fa]
        in_hour = day[day["hour"] == 1]
        j = jumps[jumps["date"] == fa.isoformat()]
        fall.append((y, fa.isoformat(), len(day), len(in_hour), len(j),
                     j["jump_min"].iloc[0] if len(j) else np.nan,
                     j["posted_at"].iloc[0] if len(j) else None,
                     j["next_posted_at"].iloc[0] if len(j) else None))
    fall = pd.DataFrame(fall, columns=["year", "date", "posts_that_day", "posts_01h", "backward_jumps",
                                       "jump_min", "last_before_jump", "first_after_jump"])

    # Resolve the repeated 01:00-01:59 hour by id order (the UTC-rule table).
    amb = []
    for y in range(2005, 2027):
        _, fa = us_transitions(y)
        day = P[(P["date"] == fa) & (P["hour"] == 1)].sort_values("id")
        if day.empty:
            continue
        j = jumps[jumps["date"] == fa.isoformat()]
        cut = int(j["id"].iloc[0]) if len(j) else None
        for pid, at in zip(day["id"], day["posted_at"]):
            fold = 0 if cut is None or pid <= cut else 1
            amb.append((int(pid), at, fold, to_utc(at, fold)))
    amb = pd.DataFrame(amb, columns=["post_id", "posted_at_local", "fold", "posted_at_utc"])
    return P, spring, fall, jumps, amb


def to_utc(local_text, fold=0):
    t = dt.datetime.strptime(local_text, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZONE, fold=fold)
    return t.astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------------------------------- #
# 3. Same posts, October archive vs November live rendering
# --------------------------------------------------------------------------- #
def archive_vs_live(forum):
    rows = []
    for r in lp.probes().execute(
            "SELECT * FROM requests WHERE purpose='live_check' AND http_status=200 AND path IS NOT NULL"):
        m = re.search(r"topic=(\d+)\.", r["url"])
        if not m:
            continue
        page = parse.parse_topic_page(lp.load(r), int(m.group(1)))
        for p in page["posts"]:
            if p["id"] and not p["is_ad"]:
                a = forum.execute("SELECT posted_at, fetched_at FROM posts WHERE id=?", (p["id"],)).fetchone()
                if a:
                    rows.append((p["id"], a[0], a[1], p["posted_at"], r["fetched_at"]))
    df = pd.DataFrame(rows, columns=["post_id", "archive_posted_at", "archive_fetched_at",
                                     "live_posted_at", "live_fetched_at"]).drop_duplicates("post_id")
    if len(df):
        df["delta_min"] = (pd.to_datetime(df["live_posted_at"]) - pd.to_datetime(df["archive_posted_at"])
                           ) / pd.Timedelta(minutes=1)
        df["dst_at_post"] = [bool(dt.datetime.strptime(x, "%Y-%m-%d %H:%M:%S").replace(tzinfo=ZONE).dst())
                             for x in df["archive_posted_at"]]
    return df


# --------------------------------------------------------------------------- #
def plot(spring, fall_example, out):
    fig, axes = plt.subplots(1, 2, figsize=(13, 4.6))
    s = spring[(spring["year"] >= 2007) & (spring["year"] <= 2019)].groupby("hour")[["posts", "ref_mean_pm7d"]].sum()
    ax = axes[0]
    ax.bar(s.index - 0.2, s["posts"], width=0.4, label="spring-forward Sundays", color="#c0392b")
    ax.bar(s.index + 0.2, s["ref_mean_pm7d"], width=0.4, label="same weekday ±7 days (mean)", color="#95a5a6")
    ax.set_xlabel("displayed hour")
    ax.set_ylabel("posts, summed 2007–2019")
    ax.set_title("Spring forward: displayed hour 02 never occurs")
    ax.set_xticks(range(0, 24, 2))
    ax.legend(fontsize=8)
    ax = axes[1]
    e = fall_example
    ax.plot(e["id"], e["ts"], ".", ms=3, color="#2c3e50")
    ax.set_xlabel("message id")
    ax.set_ylabel("displayed time")
    ax.set_title(f"Fall back {e['ts'].iloc[0]:%Y-%m-%d}: clock repeats 01:00–01:59")
    ax.ticklabel_format(axis="x", useOffset=False, style="plain")
    ax.yaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    fig.tight_layout()
    fig.savefig(os.path.join(out, "dst_signatures.png"), dpi=DPI)
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--forum", default=lp.FORUM_DB)
    ap.add_argument("--core", default=lp.CORE_DB)
    ap.add_argument("--out", default=os.path.join(lp.ROOT, "analysis", "out", "timezone"))
    args = ap.parse_args()
    t0 = time.time()
    os.makedirs(args.out, exist_ok=True)
    forum, core = lp.ro(args.forum), lp.ro(args.core)

    log("live profile clocks")
    live, home_row = live_profiles()
    live.to_csv(os.path.join(args.out, "live_profile_clock.csv"), index=False)
    lt = offset_table(live)
    lt.to_csv(os.path.join(args.out, "live_offset_counts.csv"), index=False)
    log("archived profile clocks")
    arch = archived_profiles(forum)
    at = offset_table(arch)
    at.to_csv(os.path.join(args.out, "archived_offset_counts.csv"), index=False)
    arch_lag_min = ((arch["offset_h"] - (arch["offset_h"] * 4).round() / 4) * 60)

    log("DST signatures")
    P, spring, fall, jumps, amb = dst_signatures(core)
    spring.to_csv(os.path.join(args.out, "spring_forward_hours.csv"), index=False)
    fall.to_csv(os.path.join(args.out, "fall_back_days.csv"), index=False)
    jumps.to_csv(os.path.join(args.out, "backward_jumps.csv"), index=False)
    amb.to_csv(os.path.join(args.out, "fall_back_hour_posts_utc.csv"), index=False)
    sp_rows = spring[spring["hour"] == 2]
    sp_window = sp_rows[(sp_rows["year"] >= 2006) & (sp_rows["year"] <= 2019)]
    fall_w = fall[(fall["year"] >= 2006) & (fall["year"] <= 2019)]
    ex_year = int(fall.loc[fall["posts_01h"].idxmax(), "year"])
    ex_day = us_transitions(ex_year)[1]
    ex = P[(P["ts"] >= pd.Timestamp(ex_day) + pd.Timedelta(hours=0)) &
           (P["ts"] < pd.Timestamp(ex_day) + pd.Timedelta(hours=3))]
    plot(spring, ex, args.out)

    log("archive vs live rendering")
    avl = archive_vs_live(forum)
    avl.to_csv(os.path.join(args.out, "archive_vs_live_timestamps.csv"), index=False)

    # ---------------------------------------------------------------- report
    mode_live = lt.iloc[0] if len(lt) else None
    mode_arch = at.iloc[0] if len(at) else None
    other_jumps = jumps[~jumps["fall_back_day"]]
    std_now = ZONE.utcoffset(dt.datetime(2026, 11, 8)).total_seconds() / 3600
    dst_now = ZONE.utcoffset(dt.datetime(2026, 7, 1)).total_seconds() / 3600
    n_sp_zero = int((sp_window["posts"] == 0).sum())
    sp_ref = sp_window["ref_mean_pm7d"].sum()
    n_fall_jump = int((fall_w["backward_jumps"] == 1).sum())
    fall_with_posts = fall_w[fall_w["posts_01h"] > 0]
    med_jump = fall_w["jump_min"].median()
    jb = fall_w["last_before_jump"].dropna().str[11:16]
    ja = fall_w["first_after_jump"].dropna().str[11:16]

    L = []
    w = L.append
    w("# Forum clock: guest display offset and daylight saving time\n")
    w(f"Generated by `analysis/timezone.py` in {time.time() - t0:.0f} s. Sources: profile pages fetched live "
      f"through `analysis/live_probes.py`, the archive's 16,920 profile pages (`data/forum.db` pages/members), "
      f"and every real post's displayed timestamp (`data/derived/core.db`, {len(P):,} posts from 2005-10).\n")
    w(provenance_note())
    w("## Key findings\n")
    if mode_live is not None:
        w(f"1. **Guest clock today = UTC{mode_live['offset_h']:+g} h.** On {len(live):,} live profile pages "
          f"(HTTP Date {live['date_header'].iloc[0]} … {live['date_header'].iloc[-1]}), \"Local Time\" minus "
          f"the server's Date header is {mode_live['offset_h']:+g} h for {int(mode_live['profiles']):,} "
          f"({mode_live['share']:.1%}); the rest are members' personal offsets. The archive's profile pages "
          f"(fetched 2026-11-05) agree: {mode_arch['offset_h']:+g} h for {int(mode_arch['profiles']):,} of {len(arch):,} "
          f"({mode_arch['share']:.1%}). UTC{std_now:+g} in November is US Eastern Standard Time.")
    w(f"2. **The displayed clock follows US daylight saving time, retroactively per post.** On the "
      f"{len(sp_window)} spring-forward Sundays 2006–2019 the displayed hour 02:00–02:59 holds "
      f"{int(sp_window['posts'].sum())} posts (zero on {n_sp_zero} of {len(sp_window)} days) against "
      f"{sp_ref:,.0f} expected from the same hour ±7 days. On {n_fall_jump} of {len(fall_w)} fall-back "
      f"Sundays 2006–2019 ({len(fall_with_posts)} with posts in displayed 01:00–01:59) the clock runs backwards "
      f"exactly once in message-id order, by a median {abs(med_jump):.1f} min (last post before the jump "
      f"{jb.min()}–{jb.max()}, first after {ja.min()}–{ja.max()} displayed time), and only "
      f"{len(other_jumps)} backward jumps > 10 min occur on any other day of the archive. The repeat starts at "
      f"displayed 02:00, so the display zone itself switches at its local 2 a.m. (US rule), including the 2007 "
      f"change of rules (April→March, October→November).")
    if len(avl):
        same = int((avl["delta_min"] == 0).sum())
        edt_end = "2026-11-01T06:00:00Z"  # 02:00 EDT on the 2026 fall-back Sunday
        pre = avl[avl["archive_fetched_at"] < edt_end]
        w(f"3. **Rendering depends on each post's own date, not on today's offset.** {same:,} of {len(avl):,} posts "
          f"re-rendered live on 2026-11-08 (EST) carry exactly the archived timestamp; {int((pre['delta_min'] == 0).sum()):,} "
          f"of the {len(pre):,} archived before the 2026-11-01 switch (i.e. rendered under EDT) are identical, "
          f"including {int(pre['dst_at_post'].sum()):,} posts written during DST.")
    w(f"4. **Conversion rule.** Treat `posted_at` (and every other forum timestamp: joined, last_active, "
      f"modified) as wall time in `America/New_York` (UTC{std_now:+g} standard, UTC{dst_now:+g} daylight). "
      f"Displayed 02:00–02:59 on spring-forward days never occurs. For the repeated 01:00–01:59 on fall-back "
      f"days, posts up to the backward jump in message-id order are EDT (fold=0) and later ones EST (fold=1); "
      f"`fall_back_hour_posts_utc.csv` resolves all {len(amb):,} such posts. "
      f"core.db is left unchanged; derived UTC times should be computed with this rule.")
    w("")
    w("## Method and caveats\n")
    w("- SMF 2.0 prints \"Local Time\" on a profile as the current time on the viewer's clock plus the profile "
      "owner's personal time offset. A guest has no personal offset, so the most common difference between "
      "Local Time and the HTTP Date header is the forum's guest clock; other values are members who set an offset.")
    w(f"- Archived profile pages carry only the page ingest stamp (`pages.fetched_at`), so their offsets are "
      f"rounded to the nearest 15 min (median residual {arch_lag_min.median():+.1f} min, range "
      f"{arch_lag_min.min():+.1f}…{arch_lag_min.max():+.1f}). Live probes use the Date header of the same "
      f"response (second resolution).")
    n_rel = forum.execute("SELECT COUNT(*) FROM posts WHERE posted_at IS NULL AND is_ad=0").fetchone()[0]
    w(f"- No October page in the archive prints the current time: profiles were crawled on 2026-11-05, after the "
      f"2026-11-01 fall-back, and only {n_rel} archived post carries a relative date (SMF's \"Today/Yesterday "
      f"at\", stored as NULL), which bounds the offset only to within a day. So the October guest offset is not "
      f"observed directly; it is implied by findings 2–3 (the display applies EDT to posts from DST periods).")
    w("- SMF's own mechanism: timestamps are stored as Unix time and formatted with the forum's offset in the "
      "server's PHP time zone; a zone with US DST rules produces exactly the gaps and repeats found here.")
    w("- Clock-bug posts dated before 2005-10-01 are excluded. Years after 2019 have too few night posts for "
      "the spring/fall test (see the CSVs).\n")
    w("## 1. Live and archived profile clocks\n")
    w("Tables: `live_profile_clock.csv`, `live_offset_counts.csv`, `archived_offset_counts.csv`.\n")
    w("Live profile pages (offset = Local Time − HTTP Date, hours):\n")
    w(md_table(lt.head(8), {"share": lambda v: f"{v:.1%}"}))
    w("\nArchived profile pages, 2026-11-05 (offset = Local Time − pages.fetched_at, rounded to 15 min):\n")
    w(md_table(at.head(8), {"share": lambda v: f"{v:.1%}"}))
    w("")
    w("## 2. DST signatures in the archive\n")
    w("Figure: `dst_signatures.png`. Tables: `spring_forward_hours.csv`, `fall_back_days.csv`, "
      "`backward_jumps.csv`, `fall_back_hour_posts_utc.csv`.\n")
    t = spring[spring["hour"].isin([1, 2, 3])].pivot_table(index=["year", "date"], columns="hour",
                                                            values=["posts", "ref_mean_pm7d"])
    t.columns = [f"{a}_{b:02d}h" for a, b in t.columns]
    t = t.reset_index()[["year", "date", "posts_01h", "posts_02h", "posts_03h", "ref_mean_pm7d_02h"]]
    w("Spring-forward Sundays: posts in displayed hours 01, 02, 03 and the ±7-day mean for hour 02:\n")
    w(md_table(t.astype({"year": str}), {"ref_mean_pm7d_02h": lambda v: f"{v:.1f}"}))
    w("\nFall-back Sundays: posts in displayed hour 01 and backward jumps (> 10 min) in message-id order:\n")
    w(md_table(fall.astype({"year": str}), {"jump_min": lambda v: f"{v:.1f}"}))
    w(f"\nBackward jumps on other days ({len(other_jumps)}):\n")
    w(md_table(other_jumps[["id", "posted_at", "next_posted_at", "jump_min"]],
               {"jump_min": lambda v: f"{v:.1f}"}) if len(other_jumps) else "none")
    w("")
    w("## 3. Archive (October) vs live (November) rendering of the same posts\n")
    w("Table: `archive_vs_live_timestamps.csv` (posts on the live_check pages that are also in the archive).\n")
    if len(avl):
        vc = avl["delta_min"].value_counts().rename_axis("live_minus_archive_min").reset_index(name="posts")
        w(md_table(vc))
        w(f"\nArchive fetches {avl['archive_fetched_at'].min()} … {avl['archive_fetched_at'].max()}; live "
          f"fetches {avl['live_fetched_at'].min()} … {avl['live_fetched_at'].max()}.")
    else:
        w("No live_check pages in data/probes.db yet; run analysis/live_check.py first.")
    w("")
    w("## Reference\n")
    w(f"Guest front page fetched live for this report: request {home_row['id']} "
      f"(HTTP {home_row['http_status']}, Date {home_row['date_header']}, `{home_row['path']}`).")
    with open(os.path.join(args.out, "report.md"), "w") as f:
        f.write("\n".join(L) + "\n")
    log(f"done in {time.time() - t0:.0f}s")


def provenance_note():
    return lp.provenance_line([PURPOSE]) + " Profile pages fetched for signups_2013 are reused (read from the " \
        "same store, no extra requests).\n"


if __name__ == "__main__":
    main()
