#!/usr/bin/env python3
"""Live link-rot check of a stratified sample of outbound Blockland Forums links.

Touches the network (kept separate from the offline analysis/link_domains.py).

1. Sample: 3,000 distinct external URLs from core.db links (forum.blockland.us
   excluded), stratified by the year each URL was FIRST posted, an equal
   ceil(3000/21) = 143 per year 2006-2026 where available (fixed seed), trimmed
   to exactly 3,000 by dropping one URL from the latest years.
2. Check: HEAD, then GET fallback (HEAD error or status >= 400) and GET body sniff
   for HTML; 10 s timeout, redirects followed, polite User-Agent, at most 8
   concurrent requests overall and 1 per registrable domain at a time. YouTube
   and Twitter/X status links also query the sites' public oEmbed endpoints,
   because their HTML pages answer 200 for removed items. Raw observations are
   appended to link_rot_results.csv as they arrive, so reruns resume.
3. Classify (offline, from the raw observations, so heuristics can be refined
   without refetching): alive / soft-404 / dead, plus "blocked" for bot walls.
4. Wayback Machine availability API for a fixed-seed 500-URL subsample of the
   dead + soft-404 URLs (<= 1 request/s; cached in wayback_results.csv).
5. Alive rate by link year and category with 95% Wilson intervals, figures,
   link_rot_report.md.

Usage
  .venv/bin/python analysis/link_rot.py [--db data/derived/core.db]
      [--out analysis/out/link_domains] [--n 3000] [--seed 20261105]
      [--wayback-n 500] [--skip-fetch]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import math
import random
import re
import sqlite3
import sys
import threading
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402
import requests  # noqa: E402
import urllib3  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_domains import CAT_COLORS, CATEGORIES, categorize, host_of, is_forum_url, registrable  # noqa: E402

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

UA = "FDAC-ArchivalBot/1.0 (UTK Foundations of Digital Archaeology course project; link-rot sample)"
YEARS = list(range(2006, 2027))
TIMEOUT = 10
MAX_WORKERS = 8
SNIFF_BYTES = 256 * 1024
RESULT_FIELDS = ["url", "year", "host", "domain", "category", "method", "status", "final_url",
                 "n_redirects", "content_type", "content_length", "body_bytes", "title", "marker",
                 "oembed_status", "ssl_invalid", "error", "elapsed_s", "checked_at"]
WAYBACK_FIELDS = ["url", "year", "category", "class", "query_timestamp", "api_status", "available",
                  "snapshot_url", "snapshot_timestamp", "snapshot_status", "error", "checked_at"]

# --------------------------------------------------------------------------- #
# Sample
# --------------------------------------------------------------------------- #


def build_sample(db: str, n: int, seed: int) -> pd.DataFrame:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    rows = con.execute(
        "SELECT url, min(posted_at) FROM links WHERE host <> 'forum.blockland.us' GROUP BY url").fetchall()
    con.close()
    by_year: dict[int, list[str]] = {y: [] for y in YEARS}
    first_seen = {}
    for url, first in rows:
        if not first or not url.lower().startswith(("http://", "https://")):
            continue
        y = int(first[:4])
        h = host_of(url)
        if y in by_year and h and registrable(h) and not is_forum_url(url):
            by_year[y].append(url)
            first_seen[url] = first
    per = math.ceil(n / len(YEARS))
    rng = random.Random(seed)
    picked = {}
    for y in YEARS:
        pool = sorted(by_year[y])
        picked[y] = rng.sample(pool, min(per, len(pool)))
    # trim to exactly n, dropping one URL at a time from the latest years
    excess = sum(len(v) for v in picked.values()) - n
    for y in reversed(YEARS):
        if excess <= 0:
            break
        if len(picked[y]) == per:
            picked[y].pop()
            excess -= 1
    out = [(u, y) for y in YEARS for u in picked[y]]
    df = pd.DataFrame(out, columns=["url", "year"])
    df["first_posted"] = df["url"].map(first_seen)
    df["host"] = df["url"].map(host_of)
    df["domain"] = df["host"].map(registrable)
    df["category"] = [categorize(h, d)[0] for h, d in zip(df["host"], df["domain"])]
    df["available_in_year"] = df["year"].map(lambda y: len(by_year[y]))
    return df


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #
_tls = threading.local()


def session() -> requests.Session:
    s = getattr(_tls, "s", None)
    if s is None:
        s = requests.Session()
        s.headers.update({"User-Agent": UA, "Accept": "*/*"})
        s.max_redirects = 15
        _tls.s = s
    return s


def err_kind(e: Exception) -> str:
    t = f"{type(e).__name__}: {e}"
    if isinstance(e, requests.exceptions.SSLError):
        return "ssl"
    if isinstance(e, requests.exceptions.TooManyRedirects):
        return "redirect_loop"
    if isinstance(e, (requests.exceptions.ConnectTimeout, requests.exceptions.ReadTimeout, TimeoutError)):
        return "timeout"
    if re.search(r"NameResolution|getaddrinfo|Name or service not known|No address associated|nodename",
                 t):
        return "dns"
    if isinstance(e, (requests.exceptions.InvalidURL, requests.exceptions.MissingSchema,
                      requests.exceptions.InvalidSchema, ValueError, UnicodeError)):
        return "invalid_url"
    if re.search(r"Connection refused", t):
        return "conn_refused"
    if re.search(r"timed out", t):
        return "timeout"
    return "conn_error"


TITLE_RE = re.compile(rb"<title[^>]*>(.*?)</title>", re.S | re.I)
PARKED_RE = re.compile(
    rb"(this domain (name )?(is|may be) for sale|buy this domain|domain is for sale|sedoparking|"
    rb"parkingcrew|bodis\.com|hugedomains|afternic|dan\.com/buy|domain has expired|"
    rb"this domain has been registered|godaddy\.com/domainsearch|parked free|domainmarket\.com|"
    rb"window\.park\s*=|/park\.js|domain-for-sale|"
    # parking service JS hop seen on returntoblockland.com (-> ww80.<domain>/?subid1=..., a
    # 'most relevant links' landing page with a for-sale banner)
    rb"location\.replace\('[^']*[?&]js=eyJ|most relevant links on all topics)", re.I)
CHALLENGE_TITLE = re.compile(r"just a moment|attention required|verify(ing)? you are (a )?human|"
                             r"checking your browser|ddos-guard|prove your humanity", re.I)


def one_request(method: str, url: str, verify: bool = True) -> dict:
    t0 = time.time()
    r = session().request(method, url, timeout=TIMEOUT, allow_redirects=True, stream=True,
                          verify=verify)
    try:
        body = b""
        ctype = r.headers.get("Content-Type", "")
        if method == "GET" and ("html" in ctype.lower() or not ctype):
            chunks = []
            got = 0
            for chunk in r.iter_content(16384):
                chunks.append(chunk)
                got += len(chunk)
                if got >= SNIFF_BYTES or time.time() - t0 > TIMEOUT:
                    break
            body = b"".join(chunks)
        title, marker = "", ""
        if body:
            m = TITLE_RE.search(body)
            if m:
                title = re.sub(r"\s+", " ", m.group(1).decode("utf-8", "replace")).strip()[:200]
            pm = PARKED_RE.search(body)
            if pm:
                marker = "parked:" + pm.group(0).decode("latin-1")[:40]
            # Cloudflare injects /cdn-cgi/challenge-platform/ into many normal pages, so only the
            # explicit challenge header or interstitial title count as a bot wall.
            if r.headers.get("cf-mitigated") == "challenge" or CHALLENGE_TITLE.search(title):
                marker = marker or "cloudflare-challenge"
        return {"method": method, "status": r.status_code, "final_url": r.url,
                "n_redirects": len(r.history), "content_type": ctype[:80],
                "content_length": r.headers.get("Content-Length", ""), "body_bytes": len(body),
                "title": title, "marker": marker}
    finally:
        r.close()


YT_ID = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|v/|embed/|shorts/)|youtu\.be/)([\w-]{11})")
TW_STATUS = re.compile(r"(?:twitter|x)\.com/(?:#!/)?\w+/status(?:es)?/\d+")


def oembed_check(url: str) -> str:
    """oEmbed HTTP status for YouTube videos / tweets, '' if not applicable."""
    m = YT_ID.search(url)
    if m:
        target = f"https://www.youtube.com/watch?v={m.group(1)}"
        api = "https://www.youtube.com/oembed?format=json&url=" + quote(target, safe="")
    elif TW_STATUS.search(url):
        api = "https://publish.twitter.com/oembed?url=" + quote(url, safe="")
    else:
        return ""
    try:
        r = session().get(api, timeout=TIMEOUT, allow_redirects=True)
        r.close()
        return str(r.status_code)
    except Exception as e:  # noqa: BLE001
        return "err:" + err_kind(e)


def check_url(url: str) -> dict:
    t0 = time.time()
    res: dict = {"ssl_invalid": 0, "error": ""}
    verify = True
    head = None
    try:
        head = one_request("HEAD", url)
    except Exception as e:  # noqa: BLE001
        k = err_kind(e)
        if k == "ssl":
            try:
                head = one_request("HEAD", url, verify=False)
                verify, res["ssl_invalid"] = False, 1
            except Exception as e2:  # noqa: BLE001
                res["error"] = err_kind(e2)
        else:
            res["error"] = k
        if res["error"] in ("dns", "invalid_url"):
            res.update({"method": "HEAD", "status": ""})
            res["elapsed_s"] = round(time.time() - t0, 2)
            return res
    need_get = head is None or head["status"] >= 400 or "html" in head["content_type"].lower() \
        or not head["content_type"]
    final = head
    if need_get:
        try:
            g = one_request("GET", url, verify=verify)
            final = g
            res["error"] = ""
        except Exception as e:  # noqa: BLE001
            k = err_kind(e)
            if k == "ssl" and verify:
                try:
                    final = one_request("GET", url, verify=False)
                    res["ssl_invalid"], res["error"] = 1, ""
                except Exception as e2:  # noqa: BLE001
                    if head is None:
                        res["error"] = err_kind(e2)
            elif head is None:
                res["error"] = k
    if final is not None:
        res.update(final)
        if final["status"] < 400:
            res["oembed_status"] = oembed_check(url)
    else:
        res.update({"method": "GET", "status": ""})
    res["elapsed_s"] = round(time.time() - t0, 2)
    return res


def lock_key(host: str, domain: str | None) -> str:
    d = domain or host
    return "youtube.com" if d == "youtu.be" else d


RECHECK_GAP_S = 8  # min seconds between requests to one domain when re-checking HTTP 429s


def run_checks(sample: pd.DataFrame, results_path: Path):
    """First pass over unchecked URLs, then one slower re-check of URLs answered 429."""
    done = set()
    if results_path.exists():
        done = set(pd.read_csv(results_path, usecols=["url"], keep_default_na=False)["url"])
    todo = sample[~sample["url"].isin(done)]
    print(f"link check: {len(done):,} cached, {len(todo):,} to fetch", flush=True)
    fetch_batch(todo, results_path, gap=0)
    prev = pd.read_csv(results_path, usecols=["url", "status"], keep_default_na=False, dtype=str)
    seen = prev["url"].value_counts()
    rate_limited = set(prev.loc[(prev["status"] == "429") & prev["url"].map(seen).eq(1), "url"])
    recheck = sample[sample["url"].isin(rate_limited)]
    print(f"re-check of HTTP 429 answers ({RECHECK_GAP_S} s per-domain spacing): {len(recheck):,}", flush=True)
    fetch_batch(recheck, results_path, gap=RECHECK_GAP_S)


def fetch_batch(todo: pd.DataFrame, results_path: Path, gap: float):
    if todo.empty:
        return
    queues: dict[str, deque] = {}
    for r in todo.itertuples(index=False):
        queues.setdefault(lock_key(r.host, r.domain), deque()).append(r)
    order = sorted(queues, key=lambda k: -len(queues[k]))  # longest per-domain queues first
    active: set[str] = set()
    last_done: dict[str, float] = {}
    cond = threading.Condition()
    wlock = threading.Lock()
    new_file = not results_path.exists()
    fh = open(results_path, "a", newline="", encoding="utf-8")
    w = csv.DictWriter(fh, fieldnames=RESULT_FIELDS)
    if new_file:
        w.writeheader()
        fh.flush()
    counter = {"n": 0}
    t0 = time.time()
    total = len(todo)

    def take():
        with cond:
            while True:
                pending = False
                soonest = None
                now = time.time()
                for k in order:
                    if queues[k]:
                        pending = True
                        if k in active:
                            continue
                        ready_at = last_done.get(k, 0) + gap
                        if ready_at <= now:
                            active.add(k)
                            return k, queues[k].popleft()
                        soonest = ready_at if soonest is None else min(soonest, ready_at)
                if not pending:
                    return None
                cond.wait(timeout=None if soonest is None else max(0.05, soonest - now))

    def worker():
        while True:
            got = take()
            if got is None:
                return
            k, r = got
            try:
                res = check_url(r.url)
            except Exception as e:  # noqa: BLE001  (never lose the worker)
                res = {"method": "", "status": "", "error": "internal:" + type(e).__name__}
            finally:
                with cond:
                    active.discard(k)
                    last_done[k] = time.time()
                    cond.notify_all()
            row = {"url": r.url, "year": r.year, "host": r.host, "domain": r.domain,
                   "category": r.category, "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            row.update({f: res.get(f, "") for f in RESULT_FIELDS if f not in row})
            with wlock:
                w.writerow(row)
                fh.flush()
                counter["n"] += 1
                if counter["n"] % 100 == 0:
                    el = time.time() - t0
                    print(f"  {counter['n']:,}/{total:,} checked, {el:.0f}s", flush=True)

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(MAX_WORKERS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    fh.close()
    print(f"link check finished in {time.time() - t0:.0f}s", flush=True)


# --------------------------------------------------------------------------- #
# Classification (pure function of the raw observation row)
# --------------------------------------------------------------------------- #
SOFT_PATH = re.compile(r"(^|[/_.?=&-])(removed|error|errors|404|not[-_]?found|notfound|unavailable|deleted|"
                       r"expired|suspended|missing|nopage|no[-_]?image|shutdown|shut[-_]down)([/_.?=&-]|$)", re.I)
SOFT_TITLE = re.compile(r"\b404\b|not found|page not found|doesn.?t exist|does not exist|no longer (available|exists)|"
                        r"page unavailable|file (is )?unavailable|has been (removed|deleted|shut down)|"
                        r"(^|[\s:|\-])error([\s:|\-]|$)|account suspended|invalid (file|link)|"
                        r"video unavailable|content unavailable|nothing found", re.I)
LOGIN_PATH = re.compile(r"(^|/)(login|signin|sign-in|log-in|accounts/login|auth)(\.|/|$)|"
                        r"accounts\.google\.com|/account/login", re.I)
PARKING_HOSTS = re.compile(r"(^|\.)(hugedomains|sedo|sedoparking|afternic|dan|bodis|parkingcrew|above|"
                           r"godaddy|domainmarket|undeveloped|buydomains|namecheap|uniregistry|"
                           r"perfectdomain|parklogic|domainnameshop)\.(com|net|io)$")
# Web-host default / "coming soon" pages left behind when a site's content is gone (seen in the
# sample: lolbot.net "Lets get your new site up and running…", danball.jp "公開準備中").
PLACEHOLDER_TITLE = re.compile(r"get your new site up and running|welcome to nginx|apache2? \w* ?default page|"
                               r"test page for (the )?(apache|nginx)|^it works!?$|website coming soon|"
                               r"^coming soon$|under construction|公開準備中", re.I)
# Sites that serve their generic homepage (HTTP 200, same URL) for removed items; title verified
# against the site's homepage during development.
GENERIC_HOME_TITLE = {"photobucket.com": "Private Group Photo & Video Sharing"}


def _path_q(u: str) -> tuple[str, str, str]:
    try:
        p = urlsplit(u)
    except ValueError:
        return "", "", ""
    return (p.hostname or "").lower(), p.path or "", p.query or ""


# Final statuses that may mean "gone" or merely "not for bots"; resolved with a homepage probe.
AMBIGUOUS_STATUS = {401, 403, 405, 406, 451, 500, 502, 503, 999}
BOT_BLOCK_HOME = {401, 403, 405, 406, 429, 451, 503, 999}
HOME_FIELDS = ["host", "url", "status", "title", "challenge", "error", "checked_at"]


def probe_homepages(res: pd.DataFrame, path: Path):
    """GET https?://<final host>/ once per host whose URLs ended in an ambiguous status."""
    st = pd.to_numeric(res["status"], errors="coerce")
    amb = res[st.isin(AMBIGUOUS_STATUS)]
    targets = {}
    for u in amb["final_url"]:
        try:
            p = urlsplit(u)
        except ValueError:
            continue
        if p.hostname:
            targets.setdefault(p.hostname.lower(), f"{p.scheme}://{p.hostname}/")
    done = set()
    if path.exists():
        done = set(pd.read_csv(path, usecols=["host"], keep_default_na=False)["host"])
    todo = [(h, u) for h, u in sorted(targets.items()) if h not in done]
    print(f"homepage probes: {len(targets):,} hosts with ambiguous 4xx/5xx, {len(todo):,} to fetch", flush=True)
    if not todo:
        return
    new_file = not path.exists()
    lock = threading.Lock()
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=HOME_FIELDS)
        if new_file:
            w.writeheader()

        def one(item):
            h, u = item
            row = {"host": h, "url": u, "status": "", "title": "", "challenge": 0, "error": ""}
            try:
                g = one_request("GET", u)
                row.update(status=g["status"], title=g["title"],
                           challenge=int(g["marker"] == "cloudflare-challenge"))
            except Exception as e:  # noqa: BLE001
                row["error"] = err_kind(e)
            row["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            with lock:
                w.writerow(row)
                fh.flush()

        # distinct hosts, so <= 1 request per host; <= MAX_WORKERS overall
        with ThreadPoolExecutor(MAX_WORKERS) as ex:
            list(ex.map(one, todo))


def load_home(path: Path) -> dict:
    if not path.exists():
        return {}
    d = pd.read_csv(path, keep_default_na=False, dtype=str).drop_duplicates("host", keep="last")
    return {r.host: {"status": int(r.status) if r.status.isdigit() else None, "title": r.title,
                     "challenge": r.challenge == "1" or bool(CHALLENGE_TITLE.search(r.title))}
            for r in d.itertuples(index=False)}


def classify(r: dict, home: dict | None = None) -> tuple[str, str]:
    """(class, reason). class in alive / soft-404 / dead / blocked.

    home: {host: {"status", "challenge"}} from probe_homepages, used to tell a site that
    refuses bots everywhere from a URL that is gone."""
    st = str(r.get("status", "")).strip()
    err = str(r.get("error", "") or "")
    if not st:
        return "dead", (err or "no_response")
    st = int(float(st))
    title = str(r.get("title", "") or "")
    marker = str(r.get("marker", "") or "")
    fhost, fpath, fq = _path_q(str(r.get("final_url", "")))
    ohost, opath, oq = _path_q(str(r.get("url", "")))
    challenge = marker == "cloudflare-challenge" or bool(CHALLENGE_TITLE.search(title))
    if st == 429 or (st in (401, 403, 503) and challenge):
        return "blocked", f"http_{st}_bot_wall"
    if st in AMBIGUOUS_STATUS and home is not None and not (title and SOFT_TITLE.search(title)):
        h = home.get(fhost)
        # The site refuses our client even on its homepage, so the answer says nothing about this
        # URL. Requires a real (titled) homepage response: CDN hosts forbid "/" by design, and
        # "Account Suspended"-style homepages mean the whole site is gone.
        if h is not None and (h["challenge"] or (h["status"] in BOT_BLOCK_HOME and h["title"]
                                                  and not SOFT_TITLE.search(h["title"]))):
            return "blocked", f"http_{st}_site_refuses_bots"
    if st >= 500:
        return "dead", f"http_{st // 100}xx"
    if st >= 400:
        cl = str(r.get("content_length", "") or "").strip()
        if registrable(fhost) == "photobucket.com" and cl == "94178":
            return "dead", "photobucket_placeholder_image"  # 94,178-byte PNG served with 403/404
        return "dead", f"http_{st}" if st in (403, 404, 410) else "http_4xx_other"
    # ---- 2xx / 3xx final ---------------------------------------------------
    oe = str(r.get("oembed_status", "") or "")
    if oe in ("404", "400"):
        return "soft-404", "oembed_removed"
    if oe == "403":
        return "soft-404", "oembed_private"
    if marker.startswith("parked:") or PARKING_HOSTS.search(fhost):
        return "soft-404", "parked_domain"
    if int(float(r.get("n_redirects") or 0)) > 0:
        orig_has_target = opath not in ("", "/") or bool(oq)
        if orig_has_target and fpath in ("", "/") and not fq:
            return "soft-404", "redirect_to_homepage"
        if SOFT_PATH.search(fpath + ("?" + fq if fq else "")) and not SOFT_PATH.search(opath + "?" + oq):
            return "soft-404", "redirect_to_error_page"
        if LOGIN_PATH.search(fhost + fpath) and not LOGIN_PATH.search(ohost + opath):
            return "soft-404", "redirect_to_login"
    if title and SOFT_TITLE.search(title):
        return "soft-404", "error_page_title"
    if title and PLACEHOLDER_TITLE.search(title):
        return "soft-404", "host_placeholder_page"
    dom = registrable(fhost) if fhost else None
    if dom in GENERIC_HOME_TITLE and title == GENERIC_HOME_TITLE[dom] and (opath not in ("", "/") or oq):
        return "soft-404", "generic_homepage_content"
    cl = str(r.get("content_length", "") or "").strip()
    if cl.isdigit() and int(cl) == 0 and str(r.get("method")) == "HEAD":
        return "soft-404", "empty_body"
    if challenge:
        return "blocked", "bot_wall_2xx"
    return "alive", "ok"


# --------------------------------------------------------------------------- #
# Wayback availability
# --------------------------------------------------------------------------- #

def wayback_subsample(dead: pd.DataFrame, n: int, seed: int) -> pd.DataFrame:
    """Bottom-n by a seeded hash of the URL: stable when the dead pool changes slightly."""
    key = dead["url"].map(lambda u: hashlib.sha1(f"{seed}:{u}".encode()).hexdigest())
    return dead.assign(_k=key).sort_values("_k").head(n).drop(columns="_k")


def run_wayback(sub: pd.DataFrame, path: Path):
    """Query the availability API for URLs without a successful cached answer (errors are retried)."""
    done = set()
    if path.exists():
        prev = pd.read_csv(path, usecols=["url", "error"], keep_default_na=False, dtype=str)
        done = set(prev.loc[prev["error"] == "", "url"])
    todo = sub[~sub["url"].isin(done)]
    print(f"wayback: {len(sub):,} subsample, {len(sub) - len(todo):,} cached, {len(todo):,} to query", flush=True)
    new_file = not path.exists()
    s = requests.Session()
    s.headers["User-Agent"] = UA
    last = 0.0
    with open(path, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=WAYBACK_FIELDS)
        if new_file:
            w.writeheader()
        for i, r in enumerate(todo.itertuples(index=False), 1):
            ts = str(r.first_posted)[:10].replace("-", "")
            row = {"url": r.url, "year": r.year, "category": r.category, "class": r.cls,
                   "query_timestamp": ts, "api_status": "", "available": "", "snapshot_url": "",
                   "snapshot_timestamp": "", "snapshot_status": "", "error": ""}
            for attempt in range(5):
                wait = 1.05 - (time.time() - last)
                if wait > 0:
                    time.sleep(wait)
                last = time.time()
                try:
                    resp = s.get("https://archive.org/wayback/available",
                                 params={"url": r.url, "timestamp": ts}, timeout=30)
                    row["api_status"] = resp.status_code
                    if resp.status_code == 200:
                        snap = (resp.json().get("archived_snapshots") or {}).get("closest") or {}
                        row["available"] = int(bool(snap.get("available")))
                        row["snapshot_url"] = snap.get("url", "")
                        row["snapshot_timestamp"] = snap.get("timestamp", "")
                        row["snapshot_status"] = snap.get("status", "")
                        row["error"] = ""
                        break
                    row["error"] = f"http_{resp.status_code}"
                except Exception as e:  # noqa: BLE001
                    row["error"] = type(e).__name__
                # back off hard on rate limiting (HTTP 429), lightly on other errors
                time.sleep(30 * (attempt + 1) if row["api_status"] == 429 else 2 * (attempt + 1))
            row["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            w.writerow(row)
            fh.flush()
            if i % 50 == 0:
                print(f"  wayback {i}/{len(todo)}", flush=True)
    return sub


# --------------------------------------------------------------------------- #
# Stats / report
# --------------------------------------------------------------------------- #

def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return c - h, c + h


def ci_err(rate, lo, hi):
    """Asymmetric error-bar lengths in percentage points (clipped at 0 for float noise)."""
    return [(100 * (rate - lo)).clip(lower=0), (100 * (hi - rate)).clip(lower=0)]


def _rates(key, g: pd.DataFrame, by: str) -> dict:
    n = len(g)
    c = g["cls"].value_counts()
    k, blocked = int(c.get("alive", 0)), int(c.get("blocked", 0))
    lo, hi = wilson(k, n)
    nd = n - blocked
    lo2, hi2 = wilson(k, nd)
    return {by: key, "n": n, "alive": k, "soft_404": int(c.get("soft-404", 0)), "dead": int(c.get("dead", 0)),
            "blocked": blocked, "alive_rate": k / n, "ci95_lo": lo, "ci95_hi": hi,
            "alive_rate_excl_blocked": k / nd if nd else float("nan"), "excl_ci95_lo": lo2, "excl_ci95_hi": hi2}


def rate_table(df: pd.DataFrame, by: str) -> pd.DataFrame:
    """alive_rate counts blocked as not alive; alive_rate_excl_blocked drops them from n."""
    rows = [_rates(key, g, by) for key, g in df.groupby(by, sort=True)]
    rows.append(_rates("ALL", df, by))
    return pd.DataFrame(rows)


def md_table(df: pd.DataFrame) -> str:
    cols = list(df.columns)
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r[c]
            if isinstance(v, float):
                cells.append("" if math.isnan(v) else (f"{v:.3f}" if abs(v) < 10 else f"{v:,.0f}"))
            else:
                cells.append(str(v) if c == "year" else f"{v:,}" if isinstance(v, int) else str(v))
        out.append("| " + " | ".join(cells) + " |")
    return "\n".join(out)


def pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="data/derived/core.db")
    ap.add_argument("--out", default="analysis/out/link_domains")
    ap.add_argument("--n", type=int, default=3000)
    ap.add_argument("--seed", type=int, default=20261105)
    ap.add_argument("--wayback-n", type=int, default=500)
    ap.add_argument("--skip-fetch", action="store_true",
                    help="only (re)classify and report from cached results")
    a = ap.parse_args()
    t_start = time.time()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)

    sample = build_sample(a.db, a.n, a.seed)
    sample.to_csv(out / "link_rot_sample.csv", index=False)
    print(f"sample: {len(sample):,} URLs; per year {sample.groupby('year').size().to_dict()}", flush=True)

    results_path = out / "link_rot_results.csv"
    if not a.skip_fetch:
        run_checks(sample, results_path)
    res = pd.read_csv(results_path, keep_default_na=False, dtype=str)
    res = res[res["url"].isin(set(sample["url"]))]
    n_rechecked = int((res["url"].value_counts() > 1).sum())
    res = res.drop_duplicates("url", keep="last")
    res = res.drop(columns=["year", "host", "domain", "category"]).merge(
        sample[["url", "year", "first_posted", "host", "domain", "category"]], on="url")
    home_path = out / "link_rot_home_probe.csv"
    if not a.skip_fetch:
        probe_homepages(res, home_path)
    home = load_home(home_path)
    cr = res.apply(lambda r: classify(r.to_dict(), home), axis=1, result_type="expand")
    res["cls"], res["reason"] = cr[0], cr[1]
    # Parking is a property of the whole host: URLs on a host seen parked whose own check was
    # rate-limited/blocked (the returntoblockland.com parking server answers 429 to bursts) are
    # parked too.
    parked_hosts = set(res.loc[res["reason"] == "parked_domain", "host"])
    m = (res["cls"] == "blocked") & res["host"].isin(parked_hosts)
    res.loc[m, "cls"], res.loc[m, "reason"] = "soft-404", "parked_domain_host_level"
    res.to_csv(out / "link_rot_classified.csv", index=False)
    missing = len(sample) - len(res)

    by_year = rate_table(res, "year")
    by_cat = rate_table(res, "category")
    by_year.to_csv(out / "link_rot_by_year.csv", index=False)
    by_cat.to_csv(out / "link_rot_by_category.csv", index=False)
    reasons = res.groupby(["cls", "reason"]).size().rename("n").reset_index().sort_values(
        ["cls", "n"], ascending=[True, False])
    reasons.to_csv(out / "link_rot_reasons.csv", index=False)
    dom_tab = res.groupby("domain").agg(n=("url", "size"), alive=("cls", lambda s: int((s == "alive").sum())),
                                        soft_404=("cls", lambda s: int((s == "soft-404").sum())),
                                        dead=("cls", lambda s: int((s == "dead").sum())),
                                        blocked=("cls", lambda s: int((s == "blocked").sum())))
    dom_tab = dom_tab[dom_tab["n"] >= 15].sort_values("n", ascending=False)
    dom_tab["alive_rate"] = dom_tab["alive"] / dom_tab["n"]
    dom_tab.reset_index().to_csv(out / "link_rot_by_domain.csv", index=False)

    # ---- wayback --------------------------------------------------------------
    wb_path = out / "wayback_results.csv"
    deadish = res[res["cls"].isin(["dead", "soft-404"])]
    wb_sub = wayback_subsample(deadish, a.wayback_n, a.seed)
    if not a.skip_fetch:
        run_wayback(wb_sub, wb_path)
    wb = pd.read_csv(wb_path, keep_default_na=False, dtype=str) if wb_path.exists() else pd.DataFrame()
    wb_lines = "Wayback results not available."
    wb_year = pd.DataFrame()
    if len(wb) and "query_timestamp" in wb.columns:
        wb = wb.drop_duplicates("url", keep="last")
        wb = wb[wb["url"].isin(set(wb_sub["url"]))]
        # class may have changed with heuristic refinement: take current class
        wb = wb.drop(columns=["class", "year", "category"]).merge(
            res[["url", "cls", "year", "category", "domain"]], on="url")
        wb["ok"] = (wb["available"] == "1") & (wb["snapshot_status"] == "200")
        snap_y = pd.to_numeric(wb["snapshot_timestamp"].str[:4], errors="coerce")
        wb["near"] = wb["ok"] & ((snap_y - wb["year"].astype(int)).abs() <= 1)
        wb["kind"] = wb["domain"].map(lambda d: "YouTube (archived page, not the video)"
                                      if d in ("youtube.com", "youtu.be") else "all other sites")
        ans = wb[wb["error"] == ""]

        def recov(by: str) -> pd.DataFrame:
            rows = []
            for key, g in list(ans.groupby(by)) + [("ALL", ans)]:
                kk, kn, nn = int(g["ok"].sum()), int(g["near"].sum()), len(g)
                l2, h2 = wilson(kk, nn)
                l3, h3 = wilson(kn, nn)
                rows.append({by: key, "n": nn, "recoverable": kk, "rate": kk / nn, "ci95_lo": l2, "ci95_hi": h2,
                             "within_1y_of_posting": kn, "rate_within_1y": kn / nn,
                             "within_ci95_lo": l3, "within_ci95_hi": h3})
            return pd.DataFrame(rows)

        wb_cls, wb_kind, wb_year = recov("cls"), recov("kind"), recov("year")
        wb_cls.to_csv(out / "wayback_by_class.csv", index=False)
        wb_kind.to_csv(out / "wayback_by_site_kind.csv", index=False)
        wb_year = wb_year[wb_year["year"] != "ALL"]
        wb_year.to_csv(out / "wayback_by_year.csv", index=False)
        k, kn, n = int(ans["ok"].sum()), int(ans["near"].sum()), len(ans)
        lo, hi = wilson(k, n)
        lo3, hi3 = wilson(kn, n)
        other = wb_kind[wb_kind["kind"] == "all other sites"].iloc[0]
        wb_lines = (f"{n:,} of the {len(wb):,} sub-sampled dead/soft-404 URLs got a valid API answer; "
                    f"**{k:,} ({pct(k / n)}, 95% CI {pct(lo)}–{pct(hi)}) have an archived HTTP-200 snapshot**, "
                    f"and for {kn:,} ({pct(kn / n)}, CI {pct(lo3)}–{pct(hi3)}) that snapshot is within a year of "
                    f"when the link was first posted (i.e. likely the content the poster meant). Excluding YouTube, "
                    f"whose archived watch pages do not preserve the video itself: {pct(other['rate'])} with a "
                    f"snapshot, {pct(other['rate_within_1y'])} within a year (n={int(other['n'])}).\n\n"
                    + md_table(wb_cls) + "\n\n" + md_table(wb_kind))

    # ---- figures ----------------------------------------------------------------
    yy = by_year[by_year["year"] != "ALL"].copy()
    yy["year"] = yy["year"].astype(int)
    fig, ax = plt.subplots(figsize=(11, 5.5))
    shares = {c: yy[c] / yy["n"] for c in ["alive", "soft_404", "blocked", "dead"]}
    bottom = 0
    colors = {"alive": "#2ca02c", "soft_404": "#ffbb78", "blocked": "#c7c7c7", "dead": "#d62728"}
    labels = {"alive": "alive", "soft_404": "soft-404", "blocked": "blocked / indeterminate", "dead": "dead"}
    for c in ["alive", "soft_404", "blocked", "dead"]:
        ax.bar(yy["year"], 100 * shares[c], bottom=bottom, color=colors[c], label=labels[c], width=0.8)
        bottom = bottom + 100 * shares[c]
    ax.errorbar(yy["year"], 100 * yy["alive_rate"],
                yerr=ci_err(yy["alive_rate"], yy["ci95_lo"], yy["ci95_hi"]),
                fmt="none", ecolor="black", capsize=3, lw=1, label="alive 95% Wilson CI")
    ax.set_ylim(0, 100)
    ax.set_xlabel("year the URL was first posted")
    ax.set_ylabel(f"% of sampled URLs (≈{int(yy['n'].median())} per year)")
    allr = by_year[by_year["year"] == "ALL"].iloc[0]
    first, last = yy.iloc[0], yy.iloc[-1]
    ax.set_title(f"Link rot: {pct(allr['alive_rate'])} of sampled links still work; "
                 f"{pct(first['alive_rate'])} of {int(first['year'])} links vs {pct(last['alive_rate'])} of "
                 f"{int(last['year'])}")
    ax.legend(loc="center left", bbox_to_anchor=(1.01, 0.5), fontsize=9)
    fig.tight_layout()
    fig.savefig(out / "link_rot_by_year.png", dpi=150)
    plt.close(fig)

    cc = by_cat[by_cat["category"] != "ALL"].sort_values("alive_rate")
    fig, ax = plt.subplots(figsize=(10, 6))
    ylab = cc["category"] + cc["n"].map(lambda n: f" (n={n})")
    ax.barh(ylab, 100 * cc["alive_rate"], color=[CAT_COLORS.get(c, "#999") for c in cc["category"]],
            edgecolor="#555")
    ax.barh(ylab, 100 * cc["blocked"] / cc["n"], left=100 * cc["alive_rate"], color="white",
            edgecolor="#888", hatch="///", label="blocked / indeterminate (bot walls)")
    ax.errorbar(100 * cc["alive_rate"], range(len(cc)),
                xerr=ci_err(cc["alive_rate"], cc["ci95_lo"], cc["ci95_hi"]),
                fmt="none", ecolor="black", capsize=3, lw=1)
    ax.set_xlim(0, 100)
    ax.set_xlabel("% of sampled URLs (alive with 95% Wilson CI; hatched = blocked, status unknown)")
    ax.legend(loc="lower right", fontsize=8)
    det = cc.sort_values("alive_rate_excl_blocked")
    worst, best = det.iloc[0], det.iloc[-1]
    ax.set_title(f"Survival by category: {worst['category']} links fare worst "
                 f"({pct(worst['alive_rate_excl_blocked'])} alive of checkable), "
                 f"{best['category']} best ({pct(best['alive_rate_excl_blocked'])})", fontsize=10)
    fig.tight_layout()
    fig.savefig(out / "link_rot_by_category.png", dpi=150)
    plt.close(fig)

    if len(wb_year):
        fig, ax = plt.subplots(figsize=(10, 4.5))
        wy = wb_year.copy()
        wy["year"] = wy["year"].astype(int)
        ax.bar(wy["year"] - 0.2, 100 * wy["rate"], width=0.4, color="#9ecae1", label="any HTTP-200 snapshot")
        ax.bar(wy["year"] + 0.2, 100 * wy["rate_within_1y"], width=0.4, color="#1f77b4",
               label="snapshot within 1 year of posting")
        ax.errorbar(wy["year"] - 0.2, 100 * wy["rate"], yerr=ci_err(wy["rate"], wy["ci95_lo"], wy["ci95_hi"]),
                    fmt="none", ecolor="black", capsize=2, lw=0.8)
        ax.errorbar(wy["year"] + 0.2, 100 * wy["rate_within_1y"],
                    yerr=ci_err(wy["rate_within_1y"], wy["within_ci95_lo"], wy["within_ci95_hi"]),
                    fmt="none", ecolor="black", capsize=2, lw=0.8)
        ax.set_ylim(0, 100)
        ax.set_xlabel(f"year the URL was first posted (≈{int(wy['n'].median())} dead/soft-404 URLs per year)")
        ax.set_ylabel("% recoverable from the Wayback Machine")
        ax.legend(fontsize=9)
        ax.set_title(f"Wayback Machine: {pct(k / n)} of dead links have a snapshot, "
                     f"{pct(kn / n)} one from within a year of posting (n={n})")
        fig.tight_layout()
        fig.savefig(out / "wayback_recoverable_by_year.png", dpi=150)
        plt.close(fig)

    # ---- report -------------------------------------------------------------------
    cls_counts = res["cls"].value_counts()
    res_t = pd.to_datetime(res["checked_at"], errors="coerce")
    top_dom = dom_tab.head(20).reset_index()
    runtime = time.time() - t_start
    soft = reasons[reasons["cls"] == "soft-404"]
    dead_r = reasons[reasons["cls"] == "dead"]
    rep = f"""# Live link-rot sample

Generated by `analysis/link_rot.py` (this invocation {runtime:.0f} s). The HTTP checks used here were made between {res_t.min():%Y-%m-%d %H:%M} and {res_t.max():%Y-%m-%d %H:%M} UTC.

## Findings

- **{pct(allr['alive_rate'])} of {int(allr['n']):,} sampled outbound URLs are alive** (95% Wilson CI {pct(allr['ci95_lo'])}–{pct(allr['ci95_hi'])}); {cls_counts.get('soft-404', 0):,} soft-404 ({pct(cls_counts.get('soft-404', 0) / len(res))}), {cls_counts.get('dead', 0):,} dead ({pct(cls_counts.get('dead', 0) / len(res))}), {cls_counts.get('blocked', 0):,} blocked/indeterminate ({pct(cls_counts.get('blocked', 0) / len(res))}; counted as not alive in the rate). If blocked URLs behave like the rest, the rate is {pct(allr['alive_rate_excl_blocked'])} (CI {pct(allr['excl_ci95_lo'])}–{pct(allr['excl_ci95_hi'])}). The sample is year-balanced, so this is an average over link years, not over all links.
- By year first posted: {', '.join(f"{int(r.year)} {pct(r.alive_rate)}" for r in yy.itertuples())}.
- By category: {', '.join(f"{r.category} {pct(r.alive_rate)} (n={r.n})" for r in cc.sort_values('alive_rate', ascending=False).itertuples())}.
- Big domains (≥15 sampled URLs; alive share): {', '.join(f"{d} {pct(r.alive_rate)} (n={int(r.n)})" for d, r in dom_tab.iterrows())}.
- Soft-404 reasons: {', '.join(f"{r.reason} {r.n}" for r in soft.itertuples())}. Dead reasons: {', '.join(f"{r.reason} {r.n}" for r in dead_r.itertuples())}.
- **Wayback Machine:** {wb_lines.split(chr(10))[0]}

## Alive rate by link year

{md_table(by_year)}

## Alive rate by category

{md_table(by_cat)}

## Domains with ≥15 sampled URLs

{md_table(top_dom)}

## Wayback recoverability

{wb_lines}

## Method

- **Sample.** Distinct URLs from `core.db.links` (outbound anchors in real posts; links into the forum — forum.blockland.us and its original address www.blockland.us/smf/ — excluded; malformed hosts dropped), each assigned to the year it was first posted (forum-local time). For each year 2006–2026, {math.ceil(a.n / len(YEARS))} URLs drawn with `random.Random({a.seed})` from the sorted pool (all years had enough: smallest pool {int(sample['available_in_year'].min()):,} URLs), trimmed to {a.n:,} by dropping one URL from each of the latest years. Equal allocation means the overall rate is a *year-balanced* rate, not a link-weighted one (busy 2009–2014 are under-weighted relative to their volume). {'All sampled URLs have results.' if missing == 0 else f'{missing} sampled URLs have no result yet.'}
- **Check.** HTTP HEAD with redirects followed (max 15), {TIMEOUT} s connect/read timeout, User-Agent `{UA}`. GET follows when HEAD errors or returns ≥400 (many servers mishandle HEAD) and for HTML responses (to read up to {SNIFF_BYTES // 1024} KB for the page title and parking markers). TLS certificate failures are retried without verification and flagged (`ssl_invalid`). DNS failures are not retried with GET. At most {MAX_WORKERS} requests in flight overall and one per registrable domain (youtu.be shares youtube.com's slot). URLs answered HTTP 429 in the first pass are re-checked once, with at least {RECHECK_GAP_S} s between requests to the same domain ({n_rechecked:,} URLs; the re-check result is the one used). YouTube video links and Twitter/X status links additionally query the public oEmbed endpoint (youtube.com/oembed, publish.twitter.com/oembed), because both sites return HTTP 200 HTML for removed items; verified by hand: a removed YouTube video's watch page reports `playabilityStatus` ERROR "Video unavailable" while oEmbed answers 404, a private one LOGIN_REQUIRED / oEmbed 403.
- **Classes** (computed from the cached raw observation, `classify()`):
  - *dead*: no response (DNS failure, timeout, connection refused/reset, TLS failure, redirect loop) or final HTTP 4xx/5xx (except bot walls). Photobucket's direct-image URLs that answer 403/404 with its 94,178-byte placeholder PNG are labelled `photobucket_placeholder_image`.
  - *blocked* (indeterminate): HTTP 429; or 401/403/503/2xx with a bot-check interstitial (Cloudflare `cf-mitigated: challenge` header or a "Just a moment…"/"Attention Required"/"Prove your humanity"-style title); or an ambiguous final status ({', '.join(map(str, sorted(AMBIGUOUS_STATUS)))}) without an error-page title, from a host whose *homepage* also answers {', '.join(map(str, sorted(BOT_BLOCK_HOME)))} with a real titled page (not an "Account Suspended"-type page) or a challenge ({len(home):,} hosts probed once each with GET `/`, `link_rot_home_probe.csv`) — e.g. news sites and retailers that refuse all automated clients (nytimes.com, wsj.com, reuters.com, newgrounds.com "NG Guard"), so the response says nothing about the linked page. Reported separately and counted as not alive in the alive rate.
  - *soft-404*: final 2xx/3xx but the content is gone. Rules, each checked against observed responses during development: oEmbed 404/400 (removed) or 403 (private); parked/for-sale domain (final host is a domain marketplace, or the page contains parking markers, including the JavaScript hop `location.replace('…&js=eyJ…')` that returntoblockland.com now serves before a parking page; parking is treated as a host-level fact, so other URLs on a parked host whose own check was rate-limited are counted as parked too, `parked_domain_host_level`); a URL with a path/query redirected to the bare homepage (e.g. every old `sNNN.photobucket.com/user/…` page → `https://photobucket.com`, ImageShack pages); redirect to an error/removed/shutdown page (e.g. `i.imgur.com/<id>.png` → `i.imgur.com/removed.png`, MediaFire → `/error.php?errno=…`, freewebs.com → vistaprint "webs-shutdown"); redirect to a login page; HTML title saying 404 / not found / error / unavailable / has been shut down; web-host placeholder titles ("Lets get your new site up and running", "公開準備中", nginx/Apache default pages); Photobucket album pages that return its generic homepage (title "Private Group Photo & Video Sharing") at the original URL; empty body on HEAD.
  - *alive*: everything else with a final 2xx/3xx.
- **Wayback.** {a.wayback_n} of the dead + soft-404 URLs, chosen as the lowest SHA-1(seed:url) values (a fixed-seed random subsample that stays stable if a few classifications change), were sent to `https://archive.org/wayback/available?url=…&timestamp=<date first posted>`, so the API returns the capture closest to when the link was shared rather than the newest one (which for removed pages is usually a capture of the error page). Sequential, ≤1 request/s, up to 5 attempts (backing off 30–150 s after an HTTP 429; failures are retried on the next run). "Recoverable" = `archived_snapshots.closest` is available and has HTTP status 200; "within 1 year" additionally requires the snapshot year to be within ±1 of the posting year. `wayback_results.csv` is a cache and may contain rows for URLs outside the current subsample; only the subsample is reported.
- **Intervals.** 95% Wilson score intervals (z = 1.96) per year / category.

## Caveats

- Liveness was measured once, from one network location, on the dates above; transient failures count as dead.
- "Alive" means the server returns content at that URL, not that it is the *same* content that was linked (domains re-registered by new owners, rewritten pages and generic landing pages that keep a 200 status are only partly caught by the parking / homepage-redirect / title rules). Expect the alive rate to be an upper bound.
- Hotlink-protected image hosts answer 403 to our bot even when the image exists in-browser for a logged-in owner (Photobucket's direct-image URLs answer 403 with a placeholder image) — counted dead, which matches what a reader of the archived forum sees.
- Sites that render content client-side (Imgur album pages, MediaFire share keys, Discord invite pages) return 200 for both live and dead items unless a rule above applies; this inflates "alive" for those domains.
- The Wayback availability API reports only the single closest snapshot and is known to occasionally miss captures that the CDX index has; a 200 snapshot can still be a soft-404 page, and a YouTube watch-page capture does not contain the video. Recoverability is therefore approximate in both directions.
- Archive coverage: links come from the 98.8%-complete archive; ad rows excluded.
"""
    (out / "link_rot_report.md").write_text(rep)
    print(f"done in {runtime:.0f}s; alive {pct(allr['alive_rate'])}", flush=True)


if __name__ == "__main__":
    main()
