#!/usr/bin/env python3
"""Where Blockland Forums posts linked to, 2005-2026 (offline analysis).

Inputs
  core.db links table: every <a href="http..."> in a real post body (is_ad=0),
    EXCLUDING forum.blockland.us (the scraper dropped self-links), INCLUDING
    links that sit inside quoted text.
  forum.db posts.body_html (read-only, streamed once): embedded images
    (<img src>) and forum self-links (anchors to forum.blockland.us outside
    the "Quote from:" header), which core.db does not have.

Outputs (analysis/out/link_domains/)
  body_scan_month.csv            cached result of the body_html pass (--rescan to redo)
  links_per_post_by_year.csv     links / images / self-links per post by year
  top_hosts.csv                  top 40 hosts overall
  registrable_domains.csv        approximate eTLD+1 grouping (domains with >= 20 links)
  hosts_by_era.csv               top 15 hosts and domains per era
  domain_categories.csv          hand category of the top 150 domains
  category_share_by_year.csv     category share of all outbound anchors (+ self-links)
  image_hosts_by_month.csv       embedded images and anchors per image-host group
  image_host_summary.csv         first / peak / last month per image-host group
  self_links_by_year.csv         forum self-link share and target type
  *.png, report.md

Usage
  .venv/bin/python analysis/link_domains.py [--db data/derived/core.db]
      [--forum data/forum.db] [--out analysis/out/link_domains] [--rescan]
"""
from __future__ import annotations

import argparse
import collections
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

FIRST_YEAR, LAST_YEAR = 2005, 2026
ERAS = [("2005–2009", 2005, 2009), ("2010–2012", 2010, 2012),
        ("2013–2019", 2013, 2019), ("2020–2026", 2020, 2026)]
TOP_HOSTS = 40
TOP_TAGGED = 150
ERA_TOP = 15

# --------------------------------------------------------------------------- #
# Registrable domain (approximate eTLD+1)
# --------------------------------------------------------------------------- #
# Approximation of the Public Suffix List: the registrable domain is the last
# two labels, or the last three when the last two form one of these
# multi-part public suffixes. Private "suffixes" in the real PSL (blogspot.com,
# github.io, wikia.com, tumblr.com subdomains ...) are NOT treated as suffixes,
# so all of a platform's user subdomains group under the platform.
MULTI_SUFFIXES = frozenset("""
co.uk org.uk ac.uk gov.uk me.uk ltd.uk plc.uk net.uk sch.uk
com.au net.au org.au edu.au gov.au id.au
co.nz net.nz org.nz govt.nz ac.nz
co.jp ne.jp or.jp ac.jp go.jp
co.kr or.kr ne.kr
com.br net.br org.br gov.br
com.mx org.mx com.ar com.tr com.pl com.ru com.ua com.de com.my com.ph
com.vn com.pk com.cn net.cn org.cn com.tw com.hk com.sg
co.za co.in co.il co.id co.at or.at co.vu co.cc
""".split())
IPV4 = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
VALID_HOST = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+$")


def registrable(host: str) -> str | None:
    """Approximate eTLD+1; None for malformed hosts (e.g. '"http', 'http')."""
    if not host or not VALID_HOST.match(host):
        return None
    if IPV4.match(host):
        return host
    p = host.split(".")
    if p[-1].isdigit():
        return None
    if len(p) >= 3 and ".".join(p[-2:]) in MULTI_SUFFIXES:
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def host_of(url: str) -> str | None:
    try:
        h = urlsplit(url).hostname
    except ValueError:
        return None
    if not h:
        return None
    h = h.lower().rstrip(".")
    return h[4:] if h.startswith("www.") else h


# --------------------------------------------------------------------------- #
# Categories (hand tagged; chosen after inspecting the top-200 domain list
# and sample URLs of ambiguous domains)
# --------------------------------------------------------------------------- #
CATEGORIES = ["image host", "video", "audio", "file host", "code/paste", "social/forums",
              "Blockland ecosystem", "forum self-links", "wiki/reference", "gaming",
              "shopping", "news", "other (tagged)", "untagged long tail"]
CAT_COLORS = {
    "image host": "#e6550d", "video": "#d62728", "audio": "#9467bd",
    "file host": "#8c564b", "code/paste": "#17becf", "social/forums": "#1f77b4",
    "Blockland ecosystem": "#2ca02c", "forum self-links": "#98df8a",
    "wiki/reference": "#bcbd22", "gaming": "#ff9896", "shopping": "#c49c94",
    "news": "#7f7f7f", "other (tagged)": "#c7c7c7", "untagged long tail": "#eeeeee",
}
_CAT_DOMAINS = {
    "image host": """imgur.com imageshack.us imageshack.com photobucket.com tinypic.com puu.sh
        flickr.com staticflickr.com gyazo.com deviantart.net servimg.com postimg.org
        postimage.org postimg.cc prntscr.com prnt.sc pixpipeline.com majhost.com
        jetscreenshot.com ploader.net xs.to imagebam.com webshots.com twimg.com fbcdn.net
        gfycat.com spooge.in lightshot.com""",
    "video": """youtube.com youtu.be twitch.tv livestream.com vimeo.com dailymotion.com justin.tv
        vine.co streamable.com ustream.tv wimp.com gametrailers.com plays.tv wegame.com
        synchtube.com cytu.be newgrounds.com ytmnd.com z0r.de""",
    "audio": "soundcloud.com vocaroo.com bandcamp.com spotify.com grooveshark.com beepbox.co",
    "file host": """mediafire.com dropbox.com dropboxusercontent.com db.tt leopard.hosting pecon.us
        hostr.co localhostr.com swololol.com mega.nz mega.co.nz box.net box.com filefront.com
        2shared.com filedropper.com megaupload.com justfilehosting.space filesmelt.com
        anyhub.net googledrive.com sendspace.com rapidshare.com""",
    "code/paste": "pastebin.com github.com github.io bitbucket.org sourceforge.net hastebin.com",
    "social/forums": """twitter.com x.com facebook.com reddit.com tumblr.com discord.gg discord.com
        instagram.com myspace.com omegle.com tinychat.com shamchat.com deviantart.com
        furaffinity.net facepunch.com minecraftforum.net blogspot.com wordpress.com""",
    "Blockland ecosystem": """blockland.us returntoblockland.com blocklandglass.com badspot.us
        kalphiter.com daprogs.com dataorb.net greek2me.us block.land blocklandcloud.com
        zack0wack0.com kenko.dev""",
    "wiki/reference": """wikipedia.org wikia.com fandom.com wikimedia.org nocookie.net tvtropes.org
        urbandictionary.com scp-wiki.net wikidot.com imdb.com knowyourmeme.com reference.com
        minecraftwiki.net bulbagarden.net snopes.com archive.org merriam-webster.com uesp.net
        wikihow.com tf2wiki.net myanimelist.net""",
    "gaming": """steampowered.com steamcommunity.com minecraft.net teamfortress.com tf2items.com
        garrysmod.org kongregate.com tf2outpost.com nexusmods.com playstarbound.com moddb.com
        roblox.com dynablox.com leagueoflegends.com battlefield.com battle.net ppy.sh
        epicmafia.com tf2b.com backpack.tf nintendo.com rockstargames.com gamebanana.com
        terrariaonline.com valvesoftware.com mojang.com humblebundle.com totaljerkface.com
        shapewright.com nationstates.net armorgames.com garagegames.com gamespot.com ign.com
        kotaku.com pcgamer.com wizards.com teamfortress2.fr""",
    "shopping": """newegg.com newegg.ca amazon.com amazon.co.uk pcpartpicker.com ebay.com
        airsoftgi.com thinkgeek.com tigerdirect.com bestbuy.com lego.com craigslist.org
        evike.com walmart.com kickstarter.com""",
    "news": """cnn.com nytimes.com washingtonpost.com bbc.com bbc.co.uk theguardian.com
        huffingtonpost.com foxnews.com go.com dailymail.co.uk independent.co.uk nbcnews.com
        usatoday.com cnet.com reuters.com theverge.com telegraph.co.uk cbsnews.com""",
    "other (tagged)": """google.com thebest404pageever.com speedtest.net mrdictionary.net p3d.in
        yahoo.com tinyurl.com lmgtfy.com goo.gl bit.ly microsoft.com apple.com googlefight.com
        lolbot.net equestriadaily.com co.cc webs.com weebly.com portforward.com explosm.net
        pandyland.net mspaintadventures.com iwantmoar.com youfail.org msn.com googlepages.com
        strawpoll.me scatteredspace.com blender.org mozilla.org cracked.com weavesilk.com
        freewebs.com fanfiction.net pingtest.net host22.com""",
}
DOMAIN_CATEGORY = {d: cat for cat, s in _CAT_DOMAINS.items() for d in s.split()}
# Host-level overrides where one registrable domain hosts different kinds of things.
HOST_CATEGORY = {
    "drive.google.com": "file host", "docs.google.com": "other (tagged)",
    "video.google.com": "video", "sketchup.google.com": "other (tagged)",
    "cdn.discordapp.com": "image host", "media.discordapp.net": "image host",
    "rtb-archive.host22.com": "Blockland ecosystem",
    "blockland.wikia.com": "Blockland ecosystem", "blocklandworld.wikia.com": "Blockland ecosystem",
    "gist.github.com": "code/paste",
}


def categorize(host: str, domain: str | None) -> tuple[str, str]:
    """(category, source) where source is 'host', 'domain', 'rule' or 'none'."""
    if host in HOST_CATEGORY:
        return HOST_CATEGORY[host], "host"
    if domain in DOMAIN_CATEGORY:
        return DOMAIN_CATEGORY[domain], "domain"
    g = image_group(host)
    if g:
        return "image host", "rule"
    if "blockland" in host or re.search(r"(^|\.)rtb[.-]", host):
        return "Blockland ecosystem", "rule"
    return "untagged long tail", "none"


# Image-host groups for the rise/fall series (ordered: first match wins).
IMAGE_GROUPS = [
    ("ImageShack", re.compile(r"(^|\.)imageshack\.(us|com)$|(^|\.)yfrog\.com$")),
    ("Photobucket", re.compile(r"(^|\.)photobucket\.com$")),
    ("TinyPic", re.compile(r"(^|\.)tinypic\.com$")),
    ("Imgur", re.compile(r"(^|\.)imgur\.com$")),
    ("Gyazo", re.compile(r"(^|\.)gyazo\.com$")),
    ("Lightshot (prnt.sc)", re.compile(r"(^|\.)(prntscr\.com|prnt\.sc)$")),
    ("Puush", re.compile(r"(^|\.)puu\.sh$")),
    ("Discord CDN", re.compile(r"(^|\.)(discordapp\.(com|net)|discord\.com)$")),
    ("Steam UGC", re.compile(r"(^|\.)(steamuserimages-a\.akamaihd\.net|steamusercontent\.com)$"
                             r"|^cloud(-\d)?\.steampowered\.com$|^images\.akamai\.steamusercontent\.com$")),
    ("Flickr", re.compile(r"(^|\.)(flickr\.com|staticflickr\.com)$")),
    ("Postimage", re.compile(r"(^|\.)(postimg|postimage)\.(org|cc|io)$")),
    ("Dropbox", re.compile(r"(^|\.)(dropbox\.com|dropboxusercontent\.com|db\.tt)$")),
    ("Tumblr media", re.compile(r"(^|\.)media\.tumblr\.com$")),
]
IMAGE_GROUP_COLORS = {
    "ImageShack": "#1f77b4", "Photobucket": "#2ca02c", "TinyPic": "#ff7f0e", "Imgur": "#17becf",
    "Gyazo": "#9467bd", "Lightshot (prnt.sc)": "#e377c2", "Puush": "#bcbd22",
    "Discord CDN": "#5865f2", "Steam UGC": "#8c564b", "Flickr": "#d62728",
    "Postimage": "#7f7f7f", "Dropbox": "#0061fe", "Tumblr media": "#35465c", "other hosts": "#dddddd",
}


def image_group(host: str | None) -> str | None:
    if not host:
        return None
    for name, rx in IMAGE_GROUPS:
        if rx.search(host):
            return name
    return None


# --------------------------------------------------------------------------- #
# Body scan (forum.db, read-only)
# --------------------------------------------------------------------------- #
IMG_RE = re.compile(r'<img\s[^>]*?src="([^"]*)"')
A_RE = re.compile(r'<a\s[^>]*?href="([^"]*)"')
QUOTE_HEADER_RE = re.compile(r'<div class="quoteheader">.*?</div></div>', re.S)
SELF_HOST = "forum.blockland.us"
# The forum's original address was www.blockland.us/smf/ (links to it cluster in 2006-2008); the
# scraper only dropped "forum.blockland.us", so old-address links sit in core.db.links as host blockland.us.
FORUM_URL_RE = re.compile(r"forum\.blockland\.us|^https?://(www\.)?blockland\.us/smf(/|$)", re.I)
OLD_FORUM_SQL = "NOT (host = 'blockland.us' AND url LIKE '%blockland.us/smf%')"


def is_forum_url(url: str) -> bool:
    return bool(FORUM_URL_RE.search(url))


def self_link_type(url: str) -> str:
    u = url.replace("&amp;", "&").replace(";", "&")
    if "/index.php" not in u and "?" not in u:
        if "/Smileys/" in u or "/Themes/" in u or "/avatars/" in u:
            return "smiley/theme asset"
        return "other"
    if re.search(r"[?&]topic=\d+\.msg\d+|[?&]msg=\d+", u):
        return "specific post"
    if re.search(r"[?&]topic=\d+", u):
        return "topic"
    if re.search(r"[?&]board=\d+", u):
        return "board"
    if "action=profile" in u:
        return "profile"
    if "action=dlattach" in u:
        return "attachment"
    if "action=search" in u:
        return "search"
    return "other"


def body_scan(forum_db: str, cache: Path) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{forum_db}?mode=ro", uri=True)
    agg: collections.Counter = collections.Counter()
    t0 = time.time()
    n = 0
    cur = con.execute("SELECT posted_at, body_html FROM posts WHERE is_ad=0")
    for at, body in cur:
        n += 1
        if not at or not body:
            continue
        month = at[:7]
        imgs = IMG_RE.findall(body)
        if imgs:
            ext = 0
            for s in imgs:
                h = SELF_HOST if is_forum_url(s) else (host_of(s) or "")
                agg[(month, "img", h)] += 1
                ext += h != SELF_HOST
            if ext:
                agg[(month, "posts_with_ext_img", "")] += 1
        if "<a " in body:
            nself = 0
            for s in A_RE.findall(QUOTE_HEADER_RE.sub("", body)):
                if not s.startswith("http"):
                    continue
                if is_forum_url(s):  # scraper's "forum.blockland.us" test + the old /smf/ address
                    nself += 1
                    agg[(month, "self:" + self_link_type(s), SELF_HOST)] += 1
                else:
                    agg[(month, "ext_anchor", "")] += 1
            if nself:
                agg[(month, "posts_with_self", "")] += 1
        if n % 1_000_000 == 0:
            print(f"  body scan {n:,} posts, {time.time() - t0:.0f}s", flush=True)
    con.close()
    df = pd.DataFrame([(m, k, h, c) for (m, k, h), c in agg.items()],
                      columns=["month", "kind", "host", "n"]).sort_values(["month", "kind", "host"])
    df.to_csv(cache, index=False)
    print(f"  body scan done: {n:,} posts in {time.time() - t0:.0f}s", flush=True)
    return df


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def savefig(fig, path: Path):
    fig.tight_layout()
    fig.savefig(path, dpi=150)
    plt.close(fig)


def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def md_table(df: pd.DataFrame, floatfmt: str = "{:.3f}") -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join(map(str, cols)) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, float):
                cells.append(floatfmt.format(v))
            elif "year" in str(c) or "month" in str(c):
                cells.append(str(v))
            elif isinstance(v, int) or (hasattr(v, "dtype") and str(getattr(v, "dtype", "")).startswith("int")):
                cells.append(f"{int(v):,}")
            else:
                cells.append(str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="data/derived/core.db")
    ap.add_argument("--forum", default="data/forum.db")
    ap.add_argument("--out", default="analysis/out/link_domains")
    ap.add_argument("--rescan", action="store_true", help="redo the body_html pass even if cached")
    a = ap.parse_args()
    t_start = time.time()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    # ---- body scan (cached) -------------------------------------------------
    cache = out / "body_scan_month.csv"
    scanned = not (cache.exists() and not a.rescan)
    if not scanned:
        print(f"reusing {cache}")
        scan = pd.read_csv(cache, keep_default_na=False)
    else:
        print("scanning forum.db body_html ...")
        scan = body_scan(a.forum, cache)
    scan["year"] = scan["month"].str[:4].astype(int)
    scan = scan[scan["year"].between(FIRST_YEAR, LAST_YEAR)]

    # ---- core.db aggregates -------------------------------------------------
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    posts_y = pd.read_sql("SELECT year, count(*) posts FROM posts WHERE year BETWEEN ? AND ? GROUP BY year",
                          con, params=(FIRST_YEAR, LAST_YEAR))
    posts_y = posts_y.merge(pd.read_sql(
        f"SELECT CAST(substr(month,1,4) AS INTEGER) year, count(*) links, count(DISTINCT post_id) posts_with_link "
        f"FROM links WHERE {OLD_FORUM_SQL} GROUP BY year", con), on="year", how="left").fillna(0)
    posts_m = pd.read_sql("SELECT month, count(*) posts FROM posts WHERE year BETWEEN ? AND ? "
                          "GROUP BY month", con, params=(FIRST_YEAR, LAST_YEAR))
    lm = pd.read_sql(f"SELECT month, host, count(*) n FROM links WHERE {OLD_FORUM_SQL} GROUP BY month, host", con)
    core_links = con.execute("SELECT count(*) FROM links").fetchone()[0]
    total_links_all = con.execute(f"SELECT count(*) FROM links WHERE {OLD_FORUM_SQL}").fetchone()[0]
    span = dict(con.execute(f"SELECT host, min(month)||'|'||max(month) FROM links WHERE {OLD_FORUM_SQL} "
                            "GROUP BY host").fetchall())
    late = pd.read_sql("SELECT host, author_id FROM links WHERE month >= '2024'", con)
    con.close()
    late["category"] = [categorize(h, registrable(h))[0] for h in late["host"]]
    late_news = late[late["category"] == "news"]
    late_news_top = late_news["author_id"].value_counts()
    lm = lm[lm["month"].notna()]
    lm["year"] = lm["month"].str[:4].astype(int)
    lm = lm[lm["year"].between(FIRST_YEAR, LAST_YEAR)]
    hosts = pd.DataFrame({"host": lm["host"].unique()})
    hosts["domain"] = hosts["host"].map(registrable)
    cats = hosts.apply(lambda r: categorize(r["host"], r["domain"]), axis=1, result_type="expand")
    hosts["category"], hosts["cat_source"] = cats[0], cats[1]
    hosts["image_group"] = hosts["host"].map(image_group)
    lm = lm.merge(hosts, on="host", how="left")
    total_links = int(lm["n"].sum())
    malformed = int(lm.loc[lm["domain"].isna(), "n"].sum())

    # ---- 1. links per post by year -------------------------------------------
    img = scan[scan["kind"] == "img"]
    img_ext = img[img["host"] != SELF_HOST]
    selfl = scan[scan["kind"].str.startswith("self:")]
    lpp = posts_y.copy()
    lpp["links_per_post"] = lpp["links"] / lpp["posts"]
    lpp["share_posts_with_link"] = lpp["posts_with_link"] / lpp["posts"]
    by = lambda d: d.groupby("year")["n"].sum()  # noqa: E731
    lpp = lpp.set_index("year")
    lpp["ext_img_embeds"] = by(img_ext)
    lpp["posts_with_ext_img"] = by(scan[scan["kind"] == "posts_with_ext_img"])
    lpp["forum_local_img"] = by(img[img["host"] == SELF_HOST])
    lpp["self_links"] = by(selfl)
    lpp["posts_with_self_link"] = by(scan[scan["kind"] == "posts_with_self"])
    lpp["scan_ext_anchors"] = by(scan[scan["kind"] == "ext_anchor"])
    lpp = lpp.fillna(0)
    lpp["ext_imgs_per_post"] = lpp["ext_img_embeds"] / lpp["posts"]
    lpp["share_posts_with_ext_img"] = lpp["posts_with_ext_img"] / lpp["posts"]
    lpp["self_links_per_1000_posts"] = 1000 * lpp["self_links"] / lpp["posts"]
    lpp = lpp.reset_index()
    for c in ["links", "posts_with_link", "ext_img_embeds", "posts_with_ext_img", "forum_local_img",
              "self_links", "posts_with_self_link", "scan_ext_anchors"]:
        lpp[c] = lpp[c].astype(int)
    lpp.to_csv(out / "links_per_post_by_year.csv", index=False)
    scan_check = int(lpp["scan_ext_anchors"].sum()), int(lpp["links"].sum())

    fig, ax = plt.subplots(figsize=(10, 5))
    ax.plot(lpp["year"], lpp["links_per_post"], "o-", label="outbound links (anchors) per post")
    ax.plot(lpp["year"], lpp["ext_imgs_per_post"], "s-", label="embedded external images per post")
    ax.plot(lpp["year"], lpp["self_links_per_1000_posts"] / 1000, "^-", label="links into the forum per post")
    ax.set_xlabel("year (2005 and 2026 partial)")
    ax.set_ylabel("per post")
    peak_l = lpp.loc[lpp["links_per_post"].idxmax()]
    peak_i = lpp.loc[lpp["ext_imgs_per_post"].idxmax()]
    li = lpp.set_index("year")["ext_imgs_per_post"]
    ax.set_title(f"Media per post kept rising as the forum shrank: external images {li.loc[2010]:.3f}/post (2010) "
                 f"→ {li.loc[2025]:.3f} (2025)")
    ax.grid(alpha=.3)
    ax.legend()
    savefig(fig, out / "links_per_post_by_year.png")

    # ---- 2. top hosts / registrable domains -----------------------------------
    hc = lm.groupby(["host", "domain", "category"], dropna=False)["n"].sum().sort_values(ascending=False)
    yearly = lm.groupby(["host", "year"])["n"].sum()
    top = hc.head(TOP_HOSTS).reset_index()
    top["share_of_links"] = top["n"] / total_links
    top["first_month"] = top["host"].map(lambda h: span[h].split("|")[0])
    top["last_month"] = top["host"].map(lambda h: span[h].split("|")[1])
    top["peak_year"] = top["host"].map(lambda h: int(yearly[h].idxmax()))
    top.insert(0, "rank", range(1, len(top) + 1))
    top = top.rename(columns={"n": "links"})
    top.to_csv(out / "top_hosts.csv", index=False)

    fig, ax = plt.subplots(figsize=(9, 11))
    t = top.iloc[::-1]
    ax.barh(t["host"], t["links"], color=[CAT_COLORS[c] for c in t["category"]], edgecolor="#888", linewidth=0.4)
    ax.set_xscale("log")
    ax.set_xlabel("links (log scale)")
    ax.set_title(f"YouTube alone is {pct(top.iloc[0]['share_of_links'])} of all outbound links\n"
                 f"(top {TOP_HOSTS} hosts, coloured by category)")
    handles = [plt.Rectangle((0, 0), 1, 1, color=CAT_COLORS[c]) for c in CATEGORIES if c in set(t["category"])]
    ax.legend(handles, [c for c in CATEGORIES if c in set(t["category"])], loc="lower right", fontsize=8)
    savefig(fig, out / "top_hosts.png")

    dom = lm.dropna(subset=["domain"]).groupby("domain").agg(links=("n", "sum"), hosts=("host", "nunique"))
    dom = dom.sort_values("links", ascending=False)
    dom["share_of_links"] = dom["links"] / total_links
    dom["category"] = [categorize(d, d)[0] if d not in DOMAIN_CATEGORY else DOMAIN_CATEGORY[d] for d in dom.index]
    dom["peak_year"] = lm.dropna(subset=["domain"]).groupby(["domain", "year"])["n"].sum() \
        .groupby(level=0).idxmax().map(lambda t: t[1])
    dom.insert(0, "rank", range(1, len(dom) + 1))
    n_domains = len(dom)
    dom[dom["links"] >= 20].reset_index().to_csv(out / "registrable_domains.csv", index=False)

    # ---- 3. hosts by era -------------------------------------------------------
    rows = []
    for name, y0, y1 in ERAS:
        e = lm[lm["year"].between(y0, y1)]
        tot = e["n"].sum()
        for level in ("host", "domain"):
            s = e.dropna(subset=[level]).groupby(level)["n"].sum().sort_values(ascending=False).head(ERA_TOP)
            for r, (k, v) in enumerate(s.items(), 1):
                rows.append((name, level, r, k, int(v), v / tot, int(tot)))
    era = pd.DataFrame(rows, columns=["era", "level", "rank", "name", "links", "share_of_era", "era_links"])
    era.to_csv(out / "hosts_by_era.csv", index=False)

    fig, axes = plt.subplots(1, 4, figsize=(17, 6.5), sharex=True)
    for ax, (name, _, _) in zip(axes, ERAS):
        e = era[(era["era"] == name) & (era["level"] == "domain")].iloc[::-1]
        colors = [CAT_COLORS[DOMAIN_CATEGORY.get(d, categorize(d, d)[0])] for d in e["name"]]
        ax.barh(e["name"], 100 * e["share_of_era"], color=colors, edgecolor="#888", linewidth=0.4)
        ax.set_title(f"{name}\n({int(e['era_links'].iloc[0]):,} links)")
        ax.set_xlabel("% of era's links")
        ax.tick_params(axis="y", labelsize=8)
    fig.suptitle("Top 15 registrable domains per era: image/file hosts churn, YouTube dominates throughout")
    savefig(fig, out / "hosts_by_era.png")

    # ---- 4. category tagging and share by year ---------------------------------
    tagged = dom.head(TOP_TAGGED).reset_index()[["rank", "domain", "links", "share_of_links", "category"]]
    tagged["tag"] = tagged["domain"].map(lambda d: "hand" if d in DOMAIN_CATEGORY else "rule")
    tagged.to_csv(out / "domain_categories.csv", index=False)
    untagged_top = tagged[tagged["category"] == "untagged long tail"]
    coverage = lm.loc[lm["cat_source"] != "none", "n"].sum() / total_links

    cy = lm.groupby(["year", "category"])["n"].sum().unstack(fill_value=0)
    cy["forum self-links"] = selfl.groupby("year")["n"].sum()
    cy = cy.fillna(0).reindex(columns=CATEGORIES, fill_value=0)
    share = cy.div(cy.sum(axis=1), axis=0)
    out_cat = cy.astype(int).add_suffix(" (n)").join(share.add_suffix(" (share)"))
    out_cat.reset_index().to_csv(out / "category_share_by_year.csv", index=False)

    fig, ax = plt.subplots(figsize=(12, 6.5))
    ax.stackplot(share.index, *(100 * share[c] for c in CATEGORIES), labels=CATEGORIES,
                 colors=[CAT_COLORS[c] for c in CATEGORIES], edgecolor="white", linewidth=0.3)
    ax.set_xlim(share.index.min(), share.index.max())
    ax.set_xticks(range(FIRST_YEAR, LAST_YEAR + 1, 3))
    ax.set_ylim(0, 100)
    ax.set_ylabel("% of the year's links (outbound anchors + links into the forum)")
    ax.set_xlabel("year")
    vid = share["video"]
    ax.set_title(f"Video links grew from {pct(vid.loc[2006])} (2006) to {pct(vid.max())} ({int(vid.idxmax())}); "
                 f"links back into the forum are {pct(cy['forum self-links'].sum() / cy.values.sum())} of all links")
    h, l = ax.get_legend_handles_labels()
    ax.legend(h[::-1], l[::-1], loc="center left", bbox_to_anchor=(1.01, 0.5), fontsize=9)
    savefig(fig, out / "category_share_by_year.png")

    # ---- 5. image hosts by month ----------------------------------------------
    img_ext = img_ext.assign(group=img_ext["host"].map(image_group).fillna("other hosts"))
    im = img_ext.groupby(["month", "group"])["n"].sum().unstack(fill_value=0)
    am = lm.assign(group=lm["image_group"]).dropna(subset=["group"]).groupby(["month", "group"])["n"].sum() \
        .unstack(fill_value=0)
    groups = [g for g, _ in IMAGE_GROUPS] + ["other hosts"]
    months = pd.Index(sorted(set(posts_m["month"])), name="month")
    im = im.reindex(index=months, columns=groups, fill_value=0)
    am = am.reindex(index=months, columns=groups[:-1], fill_value=0)
    ims = im.div(im.sum(axis=1).where(lambda s: s > 0), axis=0).fillna(0)
    rows = []
    for m in months:
        for g in groups:
            rows.append((m, g, int(im.at[m, g]), float(ims.at[m, g]),
                         int(am.at[m, g]) if g in am.columns else None))
    imgm = pd.DataFrame(rows, columns=["month", "group", "img_embeds", "share_of_month_ext_img",
                                       "anchor_links"])
    imgm = imgm.merge(posts_m, on="month")
    imgm.to_csv(out / "image_hosts_by_month.csv", index=False)

    summ = []
    tot_img = im.values.sum()
    for g in groups:
        s = im[g]
        if s.sum() == 0:
            continue
        nz = s[s > 0]
        big = im.sum(axis=1) >= 200  # months with enough embeds for a meaningful share
        sig = ims[g][(ims[g] >= 0.05) & big]
        summ.append((g, int(s.sum()), s.sum() / tot_img, nz.index.min(), nz.index.max(),
                     s.idxmax(), int(s.max()),
                     sig.index.min() if len(sig) else "", sig.index.max() if len(sig) else "",
                     ims[g][big].idxmax(), float(ims[g][big].max())))
    summ = pd.DataFrame(summ, columns=["group", "img_embeds", "share_of_all_ext_img", "first_month",
                                       "last_month", "peak_month", "peak_month_embeds",
                                       "first_month_ge5pct", "last_month_ge5pct",
                                       "peak_share_month", "peak_share"])
    summ.to_csv(out / "image_host_summary.csv", index=False)

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13, 9), sharex=True,
                                   gridspec_kw={"height_ratios": [1, 1.3]})
    x = pd.to_datetime(months + "-01")
    for g in groups[:-1]:
        if im[g].sum() >= 500:
            ax1.plot(x, im[g].rolling(3, min_periods=1).mean(), label=g, color=IMAGE_GROUP_COLORS[g], lw=1.4)
    ax1.plot(x, im["other hosts"].rolling(3, min_periods=1).mean(), label="other hosts",
             color="#999999", lw=1, ls="--")
    ax1.set_yscale("log")
    ax1.set_ylabel("embedded images / month\n(3-month mean, log)")
    ax1.legend(ncol=4, fontsize=8)
    ax1.grid(alpha=.3)
    ax2.stackplot(x, *(100 * ims[g] for g in groups), labels=groups,
                  colors=[IMAGE_GROUP_COLORS[g] for g in groups], edgecolor="none")
    ax2.set_ylim(0, 100)
    ax2.set_ylabel("% of month's embedded external images")
    ax2.set_xlim(x.min(), x.max())
    h, l = ax2.get_legend_handles_labels()
    ax2.legend(h[::-1], l[::-1], loc="center left", bbox_to_anchor=(1.01, 0.5), fontsize=8)
    lead = ims.drop(columns="other hosts").idxmax(axis=1)
    lead = lead[im.sum(axis=1) >= 200]
    seq = [g for i, g in enumerate(lead) if i == 0 or g != lead.iloc[i - 1]]
    order = list(dict.fromkeys(seq))
    fig.suptitle("Image-host succession in embedded images: " + " → ".join(order[:6]))
    savefig(fig, out / "image_hosts_by_month.png")

    # ---- 6. self-links -----------------------------------------------------------
    st = selfl.assign(type=selfl["kind"].str[5:]).groupby(["year", "type"])["n"].sum().unstack(fill_value=0)
    sl = lpp.set_index("year")[["posts", "self_links", "posts_with_self_link", "links"]].copy()
    sl["self_share_of_all_links"] = sl["self_links"] / (sl["self_links"] + sl["links"])
    sl["share_posts_with_self_link"] = sl["posts_with_self_link"] / sl["posts"]
    sl = sl.join(st.add_prefix("type: ")).fillna(0)
    sl.reset_index().to_csv(out / "self_links_by_year.csv", index=False)
    self_total = int(sl["self_links"].sum())
    self_share_all = self_total / (self_total + total_links)
    types_all = st.sum().sort_values(ascending=False)

    fig, ax = plt.subplots(figsize=(10, 5))
    ax.bar(sl.index, 100 * sl["self_share_of_all_links"], color=CAT_COLORS["forum self-links"],
           edgecolor="#2ca02c")
    ax.set_ylabel("% of all links in posts that point into forum.blockland.us")
    ax.set_xlabel("year")
    pk = sl["self_share_of_all_links"].idxmax()
    ax.set_title(f"Links into the forum itself: {pct(self_share_all)} of all links overall, "
                 f"peak {pct(sl.loc[pk, 'self_share_of_all_links'])} in {pk}")
    ax.grid(axis="y", alpha=.3)
    savefig(fig, out / "self_links_by_year.png")

    # ---- report -------------------------------------------------------------------
    runtime = time.time() - t_start
    lp = lpp.set_index("year")
    yt = dom.loc["youtube.com", "links"] + dom.loc["youtu.be", "links"]
    era_dom = era[era["level"] == "domain"]
    def era_line(name):  # noqa: E301
        e = era_dom[era_dom["era"] == name].head(8)
        return ", ".join(f"{r.name} {pct(r.share_of_era)}" for r in e.itertuples())
    cat_tot = cy.sum()
    cat_share_all = (cat_tot / cat_tot.sum()).sort_values(ascending=False)
    ihs = summ.set_index("group")
    def ih_line(g):  # noqa: E301
        if g not in ihs.index:
            return f"- {g}: none"
        r = ihs.loc[g]
        span5 = (f"≥5% of monthly embeds {r.first_month_ge5pct} – {r.last_month_ge5pct}"
                 if r.first_month_ge5pct else "never ≥5% of a month's embeds")
        return (f"   - **{g}**: {r.img_embeds:,} embeds ({pct(r.share_of_all_ext_img)}); first {r.first_month}, "
                f"busiest month {r.peak_month} ({r.peak_month_embeds:,}), last {r.last_month}; {span5}; "
                f"peak share {pct(r.peak_share)} ({r.peak_share_month})")
    cs = share
    rep = f"""# Link domains: where Blockland Forums posts pointed, 2005–2026

Generated by `analysis/link_domains.py` (runtime {runtime:.0f} s{', incl. the body_html scan' if scanned else ', body_html scan reused from cache'}).
All numbers below are produced by the script; see the CSVs for full tables.

## Key findings

1. **Volume.** {total_links_all:,} outbound hyperlinks (anchors, excluding the forum itself) over {len(hosts):,} hosts / {n_domains:,} approximate registrable domains ({core_links:,} in core.db minus {core_links - total_links_all:,} that point at the forum's original address www.blockland.us/smf/ and are counted as self-links here). Posts also embed {int(lpp['ext_img_embeds'].sum()):,} images from external hosts and contain {self_total:,} links back into the forum itself.
   Outbound links per post peaked in {int(peak_l['year'])} at {peak_l['links_per_post']:.3f} (share of posts with ≥1 link {pct(lp.loc[int(peak_l['year']), 'share_posts_with_link'])}); embedded external images per post peaked in {int(peak_i['year'])} at {peak_i['ext_imgs_per_post']:.3f} — both in the low-volume final years ({int(lp.loc[int(peak_l['year']), 'posts']):,} and {int(lp.loc[int(peak_i['year']), 'posts']):,} posts), when the remaining posters shared more media per post. In absolute terms links peaked in {int(lp['links'].idxmax())} ({int(lp['links'].max()):,}) and external image embeds in {int(lp['ext_img_embeds'].idxmax())} ({int(lp['ext_img_embeds'].max()):,}). In 2006: {lp.loc[2006, 'links_per_post']:.3f} links and {lp.loc[2006, 'ext_imgs_per_post']:.3f} images per post; in 2012: {lp.loc[2012, 'links_per_post']:.3f} and {lp.loc[2012, 'ext_imgs_per_post']:.3f}; in 2025: {lp.loc[2025, 'links_per_post']:.3f} and {lp.loc[2025, 'ext_imgs_per_post']:.3f}.
2. **YouTube dominates.** youtube.com + youtu.be = {int(yt):,} links ({pct(yt / total_links)} of all outbound links). The top host list mixes video, file hosts (MediaFire, Dropbox), image hosts, Wikipedia, Steam, Newegg/PCPartPicker (the hardware-help boards) and Blockland's own add-on ecosystem (Return to Blockland, blockland.us, Blockland Glass).
3. **Eras** (top registrable domains, share of era's links):
   - 2005–2009: {era_line('2005–2009')}
   - 2010–2012: {era_line('2010–2012')}
   - 2013–2019: {era_line('2013–2019')}
   - 2020–2026: {era_line('2020–2026')}
4. **Categories** (all years, outbound anchors + self-links): {', '.join(f'{c} {pct(v)}' for c, v in cat_share_all.items())}. Video went from {pct(cs.loc[2006, 'video'])} (2006) to a peak of {pct(cs['video'].max())} ({int(cs['video'].idxmax())}) and {pct(cs.loc[2025, 'video'])} in 2025; image-host anchors peaked at {pct(cs['image host'].max())} ({int(cs['image host'].idxmax())}); the Blockland ecosystem (external sites) peaked at {pct(cs['Blockland ecosystem'].max())} ({int(cs['Blockland ecosystem'].idxmax())}). The late jump in news links (2024–2026: {len(late_news):,} of {len(late):,} links, {pct(len(late_news) / len(late))}) comes from only {late_news['author_id'].nunique()} posters, the most active of whom posted {pct(late_news_top.iloc[0] / len(late_news)) if len(late_news) else 'n/a'} of them — a small-community effect, not a forum-wide shift.
5. **Image-host succession** (embedded `<img>`, which is how images were actually posted): {' → '.join(order)} (month-by-month leader among named hosts, months with ≥200 external embeds).
{chr(10).join(ih_line(g) for g in groups[:-1])}
   - other/unnamed hosts: {pct(ihs.loc['other hosts', 'share_of_all_ext_img'])} of external embeds.
6. **Self-links.** {self_total:,} links point back into forum.blockland.us ({pct(self_share_all)} of all links in posts; peak {pct(sl.loc[pk, 'self_share_of_all_links'])} in {pk}; {pct(sl.loc[2025, 'self_share_of_all_links'])} in 2025). Targets: {', '.join(f'{k} {pct(v / types_all.sum())}' for k, v in types_all.items())}.

## Top {TOP_HOSTS} hosts

{md_table(top[['rank', 'host', 'links', 'share_of_links', 'category', 'first_month', 'last_month', 'peak_year']], '{:.4f}')}

## Links per post by year

{md_table(lpp[['year', 'posts', 'links', 'links_per_post', 'share_posts_with_link', 'ext_img_embeds', 'ext_imgs_per_post', 'self_links']])}

## Method

- **Outbound links**: `core.db.links` = every `<a href="http…">` in real posts (is_ad=0), as extracted by the scraper (`scrape/parse.py::_extract_links`, which drops hrefs containing `forum.blockland.us`), host lower-cased without leading `www.`, minus links to the forum's old address `www.blockland.us/smf/…` (host blockland.us, URL containing `blockland.us/smf`). Year/month from forum-local `posted_at`.
- **Embedded images and self-links**: one read-only streaming pass over `forum.db posts.body_html` (is_ad=0). Images = `<img src>`; images served by the forum itself (smileys, theme graphics, at forum.blockland.us or the old blockland.us/smf/: {int(lpp['forum_local_img'].sum()):,}) are excluded from image-host analysis. Self-links = anchors whose href starts with `http` and contains `forum.blockland.us` (the scraper's own exclusion test) or starts with `http(s)://(www.)blockland.us/smf/` (the forum's original address), after removing the automatic "Quote from: …" header link that SMF adds to every quote. Cross-check: the same pass counted {scan_check[0]:,} external anchors vs {scan_check[1]:,} outbound links used here from core.db (regex vs lxml extraction).
- **Registrable domain** is an approximation of eTLD+1: the last two labels of the host, or the last three when the last two are one of {len(MULTI_SUFFIXES)} hand-listed multi-part public suffixes (co.uk, com.au, co.jp, com.br, co.cc, co.vu, …). Private PSL suffixes (blogspot.com, github.io, tumblr/wikia subdomains) are deliberately *not* split, so each platform groups as one domain. IPv4 hosts are their own domain. {malformed:,} links ({pct(malformed / total_links)}) have malformed hosts (e.g. `"http`, `http`) and get no domain.
- **Categories** were assigned by hand to the top {TOP_TAGGED} registrable domains (after looking at sample URLs of ambiguous ones; `domain_categories.csv`) plus a few host overrides (e.g. drive.google.com → file host, cdn.discordapp.com → image host, rtb-archive.host22.com → Blockland ecosystem), and two rules for the long tail: any image-host-group host → image host; any host containing "blockland" or an `rtb.`/`rtb-` label → Blockland ecosystem. Hand tags + rules cover {pct(coverage)} of outbound links; the rest is "untagged long tail". {len(untagged_top)} of the top {TOP_TAGGED} domains remained untagged{(' (' + ', '.join(untagged_top['domain']) + ')') if len(untagged_top) else ''}. "Forum self-links" come from the body pass and are added as their own category in the yearly share.
- **Image-host groups** are host regexes (ImageShack incl. yfrog; Photobucket; TinyPic; Imgur; Gyazo; Lightshot prntscr.com/prnt.sc; Puush puu.sh; Discord CDN cdn.discordapp.com/media.discordapp.net; Steam UGC; Flickr; Postimage; Dropbox; Tumblr media CDN). Dropbox and Tumblr are general file/social services but are listed because they were among the largest sources of embedded images; for the category tagging they stay "file host" and "social/forums". Monthly shares are of all external `<img>` embeds that month; peak shares and the "≥5%" spans only consider months with ≥200 external embeds.

## Caveats

- Archive coverage is 98.8% of the forum's own post counter (98.1% of topics); missing posts are not uniformly distributed (see `analysis/out/integrity.md`).
- Links and images inside quoted text are counted again in the quoting post (both in core.db and in the body pass), so heavily quoted links are over-represented relative to "original" posting.
- 2005 (Oct–Dec) and 2026 (to the crawl date) are partial years; late years have few posts, so monthly image-host shares after ~2020 are noisy.
- Timestamps are forum-local time, not UTC; month boundaries are approximate by a few hours.
- Category boundaries are judgement calls (e.g. Steam Community → gaming, DeviantArt → social/forums, deviantart.net CDN → image host, Newgrounds → video).
- Hosts that serve both images and pages (imgur.com vs i.imgur.com, photobucket.com album pages) are grouped by host regex, not by file type.
- The registrable-domain approximation will mis-group hosts under multi-part suffixes not in the hand list (e.g. `example.com.es` → `com.es`).

## Files

- `links_per_post_by_year.csv/.png`, `top_hosts.csv/.png`, `registrable_domains.csv` (domains with ≥20 links), `hosts_by_era.csv/.png`, `domain_categories.csv`, `category_share_by_year.csv/.png`, `image_hosts_by_month.csv/.png`, `image_host_summary.csv`, `self_links_by_year.csv/.png`, `body_scan_month.csv` (cached body pass; `--rescan` to rebuild).
- Live link-rot sample (`analysis/link_rot.py`): `link_rot_sample.csv`, `link_rot_results.csv` (raw cached checks), `link_rot_home_probe.csv` (homepage probes), `link_rot_classified.csv`, `link_rot_by_year.csv/.png`, `link_rot_by_category.csv/.png`, `link_rot_by_domain.csv`, `link_rot_reasons.csv`, `wayback_results.csv` (cache), `wayback_by_class.csv`, `wayback_by_site_kind.csv`, `wayback_by_year.csv`, `wayback_recoverable_by_year.png`, `link_rot_report.md` (appended below when present).
"""
    rot = out / "link_rot_report.md"
    if rot.exists():  # fold the live check's report in, one heading level down
        body = re.sub(r"(?m)^(#+) ", lambda m: "#" + m.group(1) + " ", rot.read_text())
        rep += "\n" + body
    (out / "report.md").write_text(rep)
    print(f"done in {runtime:.0f}s -> {out}")


if __name__ == "__main__":
    main()
