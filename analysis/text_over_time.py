#!/usr/bin/env python3
"""How the text of the Blockland Forums changed, 2005-2026.

Streams posts.body_html from data/forum.db (read-only; bodies are not in core.db),
strips quoted material, and measures per year / month:
  1. post length and style (quote-only, one-liners, emoticons, caps, links, images)
  2. term frequencies per year and distinctive terms per era
     (log-odds ratio with informative Dirichlet prior, Monroe et al. 2008)
  3. monthly trend lines for selected culturally meaningful terms
  4. NMF topic prevalence by year on a year-balanced sample

Usage:
  .venv/bin/python analysis/text_over_time.py [--db data/forum.db]
      [--out analysis/out/text_over_time] [--workers 4] [--reuse]

--reuse skips the streaming pass and rebuilds tables/figures from the cached
term_counts_*.parquet / style_*.csv / topic_sample.parquet in --out.
"""
from __future__ import annotations

import argparse
import collections
import heapq
import html
import json
import math
import multiprocessing as mp
import re
import sqlite3
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

# --------------------------------------------------------------------------- #
# Definitions
# --------------------------------------------------------------------------- #
FIRST_DAY = "2005-10-01"          # earlier posted_at values are clock bugs
LAST_YEAR = 2026
ERAS = [("2005–2009", 2005, 2009), ("2010–2012", 2010, 2012),
        ("2013–2019", 2013, 2019), ("2020–2026", 2020, 2026)]
CLIP = 5                  # per-post cap on any one term's count (anti-spam)
MONTH_MIN = 2             # monthly term counts kept when >= this ...
MONTH_YEAR_MIN = 20       # ... and the term occurs >= this often that year
YEAR_MIN = 3              # yearly term counts kept when >= this
SAMPLE_PER_YEAR = 15000   # topic-model sample size per year (bottom-k by id hash)
SAMPLE_MIN_TOKENS = 15
SHORT_CHARS = 40          # one-liner: single line, 1..40 chars of own text
CAPS_MIN_LETTERS = 10
CAPS_SHARE = 0.7

# Chosen after inspecting distinctive_terms_by_era.csv and term_counts_month
# (see report.md, "Trend terms").
TREND_PANELS = [
    ("retail",), ("v8", "v9"), ("v20", "v21"), ("rtb",), ("badspot",), ("clan", "noob"),
    ("minecraft",), ("pony", "mlp"), ("steam",), ("literally", "tbh"), ("discord",),
    ("brickadia",),
]
TREND_TERMS = [t for p in TREND_PANELS for t in p]
# Word-censor evidence: evasions that survive the display-time filter vs filter outputs.
CHECKED_TERMS = ["eval", "tdm", "cs"]   # suggested a priori; rare/flat, tabulated only
CENSOR_TERMS = ["fuck", "shit", "forget", "loving", "stuff", "stuffty", "bullstuff",
                "motherforgeter", "forgetin"]

QUOTE_HEADER_RE = re.compile(r'<div class="quoteheader">.*?</div></div>', re.S)
QUOTE_FOOTER = '<div class="quotefooter"><div class="botslice_quote"></div></div>'
BQ_RE = re.compile(r"<blockquote\b[^>]*>|</blockquote>")
CODEHEADER_RE = re.compile(r'<div class="codeheader">.*?</div>', re.S)
SMILEY_RE = re.compile(r'<img\b[^>]*?alt="([^"]*)"[^>]*?class="smiley"')
IMG_RE = re.compile(r'<img\b[^>]*class="bbc_img')
LINK_RE = re.compile(r'<a\b[^>]*class="bbc_link"')
BLOCK_RE = re.compile(r"<br\s*/?>|</?(?:div|p|li|tr|ul|ol|table|blockquote|hr)\b[^>]*>", re.I)
TAG_RE = re.compile(
    r"</?(?:a|img|span|strong|em|b|i|u|s|del|ins|code|tt|sub|sup|pre|td|th|tbody|abbr|"
    r"acronym|font|marquee|center|object|embed|param|iframe|video|source|small|big)\b[^>]*>",
    re.I)
URL_RE = re.compile(r"(?:https?|ftp)://\S+|www\.\S+", re.I)
WS_RE = re.compile(r"[ \t\xa0]+")
NL_RE = re.compile(r"\s*\n\s*")
ALNUM_RE = re.compile(r"[A-Za-z0-9]")
LETTER_RE = re.compile(r"[A-Za-z]")
UPPER_RE = re.compile(r"[A-Z]")
TOKEN_RE = re.compile(r"[a-z0-9]+(?:'[a-z]+)*")
HAS_LETTER_RE = re.compile(r"[a-z]")
# ASCII emoticons typed as text (SMF converts some to images, which are counted separately)
ASCII_EMO_RE = re.compile(
    r"(?<![\w:/=])(?:[:;=][-o^']?[)(DPpOoCc3/\\|\]\[*]|[cC]:|D[:;=]|x[DP]|X[DP]|<3+|\^_\^|-_-|[oO]_[oO]|T_T|:'\()"
    r"(?![\w/])")

STYLE_FLAGS = ["has_quote", "quote_only", "one_liner", "emoticon", "smiley_img",
               "ascii_emoticon", "shouting", "all_lowercase", "has_link", "has_image",
               "has_code"]


def strip_quotes(h: str) -> str:
    """Remove SMF quote headers/footers and every (nested) blockquote."""
    if "<blockquote" not in h:
        return h
    h = QUOTE_HEADER_RE.sub("", h).replace(QUOTE_FOOTER, "")
    out, depth, pos = [], 0, 0
    for m in BQ_RE.finditer(h):
        if depth == 0:
            out.append(h[pos:m.start()])
        depth += 1 if m.group(0)[1] != "/" else -1
        depth = max(depth, 0)
        pos = m.end()
    if depth == 0:
        out.append(h[pos:])
    return "".join(out)


def own_text(h: str) -> str:
    h = CODEHEADER_RE.sub("", h)
    h = BLOCK_RE.sub("\n", h)
    h = TAG_RE.sub("", h)
    t = html.unescape(h).replace("\u2019", "'").replace("\u2018", "'")
    t = WS_RE.sub(" ", t)
    t = NL_RE.sub("\n", t)
    return t.strip()


def id_hash(pid: int) -> float:
    return ((pid * 2654435761 + 0x9E3779B9) & 0xFFFFFFFF) / 2**32


# --------------------------------------------------------------------------- #
# Worker: one calendar month
# --------------------------------------------------------------------------- #
def month_job(args):
    db, month = args
    y, m = int(month[:4]), int(month[5:])
    nxt = f"{y + (m == 12):04d}-{(m % 12) + 1:02d}-01"
    lo = max(f"{month}-01", FIRST_DAY)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    cur = con.execute(
        "SELECT id, body_html, length(body_text) FROM posts "
        "WHERE posted_at >= ? AND posted_at < ? AND is_ad = 0", (lo, nxt))
    own_len, full_len = [], []
    flags = dict.fromkeys(STYLE_FLAGS, 0)
    terms = collections.Counter()
    smileys = collections.Counter()
    n_tokens = 0
    sample = []  # max-heap of (-u, id, text) keeping the SAMPLE_PER_YEAR smallest u
    for pid, h, flen in cur:
        h = h or ""
        has_quote = "<blockquote" in h
        oh = strip_quotes(h)
        sm = SMILEY_RE.findall(oh)
        n_img = len(IMG_RE.findall(oh))
        n_link = len(LINK_RE.findall(oh))
        has_code = 'class="bbc_code"' in oh
        txt = own_text(oh)
        notxt = URL_RE.sub(" ", txt)
        has_alnum = ALNUM_RE.search(notxt) is not None
        ascii_emo = ASCII_EMO_RE.search(notxt) is not None
        n_let = len(LETTER_RE.findall(notxt))
        n_up = len(UPPER_RE.findall(notxt)) if n_let >= CAPS_MIN_LETTERS else 0
        own_len.append(len(txt))
        full_len.append(flen or 0)
        flags["has_quote"] += has_quote
        flags["quote_only"] += has_quote and not has_alnum and not n_img and not n_link
        flags["one_liner"] += (has_alnum and "\n" not in txt and len(txt) <= SHORT_CHARS
                               and not n_img and not n_link)
        flags["smiley_img"] += bool(sm)
        flags["ascii_emoticon"] += ascii_emo
        flags["emoticon"] += bool(sm) or ascii_emo
        flags["shouting"] += n_let >= CAPS_MIN_LETTERS and n_up >= CAPS_SHARE * n_let
        flags["all_lowercase"] += n_let >= CAPS_MIN_LETTERS and n_up == 0
        flags["has_link"] += n_link > 0
        flags["has_image"] += n_img > 0
        flags["has_code"] += has_code
        smileys.update(sm)
        notxt = ASCII_EMO_RE.sub(" ", notxt) if ascii_emo else notxt
        toks = [t for t in TOKEN_RE.findall(notxt.lower())
                if len(t) <= 30 and HAS_LETTER_RE.search(t)]
        n_tokens += len(toks)
        if toks:
            for t, c in collections.Counter(toks).items():
                terms[t] += c if c <= CLIP else CLIP
        if len(toks) >= SAMPLE_MIN_TOKENS:
            u = id_hash(pid)
            item = (-u, pid, notxt[:3000])
            if len(sample) < SAMPLE_PER_YEAR:
                heapq.heappush(sample, item)
            elif -sample[0][0] > u:
                heapq.heapreplace(sample, item)
    con.close()
    return {
        "month": month, "n": len(own_len),
        "own_len": np.asarray(own_len, dtype=np.int32),
        "full_len": np.asarray(full_len, dtype=np.int32),
        "flags": flags, "n_tokens": n_tokens, "terms": dict(terms),
        "smileys": dict(smileys),
        "sample": [(-nu, pid, t) for nu, pid, t in sample],
    }


# --------------------------------------------------------------------------- #
# Streaming pass
# --------------------------------------------------------------------------- #
def stream(db: str, out: Path, workers: int):
    months = [f"{y:04d}-{m:02d}" for y in range(2005, LAST_YEAR + 1) for m in range(1, 13)
              if f"{y:04d}-{m:02d}" >= FIRST_DAY[:7]]
    year_rows, month_rows, smiley_rows = [], [], []
    year_tables, month_tables = [], []
    samples = []
    cur_year, year_terms, year_month_terms = None, collections.Counter(), []
    year_own, year_full, year_flags, year_n, year_tok = [], [], None, 0, 0
    year_sample: list = []

    def flush_year():
        nonlocal year_terms, year_month_terms, year_own, year_full, year_flags, year_n
        nonlocal year_tok, year_sample
        if cur_year is None:
            return
        own = np.concatenate(year_own) if year_own else np.zeros(0, np.int32)
        full = np.concatenate(year_full) if year_full else np.zeros(0, np.int32)
        year_rows.append(summary_row({"year": cur_year}, own, full, year_flags, year_n, year_tok))
        keep = {t: c for t, c in year_terms.items() if c >= YEAR_MIN}
        year_tables.append(pa.table({
            "year": pa.array([cur_year] * len(keep), pa.int16()),
            "term": pa.array(list(keep.keys()), pa.string()),
            "count": pa.array(list(keep.values()), pa.int32())}))
        frequent = {t for t, c in keep.items() if c >= MONTH_YEAR_MIN}
        for month, mt in year_month_terms:
            sel = [(t, c) for t, c in mt.items() if t in frequent]
            month_tables.append(pa.table({
                "month": pa.array([month] * len(sel), pa.string()),
                "term": pa.array([t for t, _ in sel], pa.string()),
                "count": pa.array([c for _, c in sel], pa.int32())}))
        year_sample.sort()
        samples.extend((cur_year, pid, t) for _, pid, t in year_sample[:SAMPLE_PER_YEAR])
        year_terms, year_month_terms = collections.Counter(), []
        year_own, year_full, year_flags, year_n, year_tok = [], [], None, 0, 0
        year_sample = []

    t0 = time.time()
    with mp.get_context("fork").Pool(workers) as pool:
        for i, r in enumerate(pool.imap(month_job, [(db, m) for m in months])):
            y = int(r["month"][:4])
            if y != cur_year:
                flush_year()
                cur_year = y
                year_flags = dict.fromkeys(STYLE_FLAGS, 0)
            month_rows.append(summary_row({"month": r["month"]}, r["own_len"], r["full_len"],
                                          r["flags"], r["n"], r["n_tokens"]))
            year_own.append(r["own_len"]); year_full.append(r["full_len"])
            for k, v in r["flags"].items():
                year_flags[k] += v
            year_n += r["n"]; year_tok += r["n_tokens"]
            year_terms.update(r["terms"])
            year_month_terms.append((r["month"], {t: c for t, c in r["terms"].items()
                                                  if c >= MONTH_MIN}))
            for s, c in r["smileys"].items():
                smiley_rows.append((y, s, c))
            year_sample.extend(r["sample"])
            if len(year_sample) > 4 * SAMPLE_PER_YEAR:
                year_sample = heapq.nsmallest(SAMPLE_PER_YEAR, year_sample)
            if i % 12 == 11 or i == len(months) - 1:
                print(f"  {r['month']}  {time.time() - t0:7.0f}s", flush=True)
        flush_year()

    pd.DataFrame(year_rows).to_csv(out / "style_by_year.csv", index=False)
    pd.DataFrame(month_rows).to_csv(out / "style_by_month.csv", index=False)
    (pd.DataFrame(smiley_rows, columns=["year", "smiley", "posts_with"])
     .groupby(["year", "smiley"], as_index=False)["posts_with"].sum()
     .to_csv(out / "smileys_by_year.csv", index=False))
    pq.write_table(pa.concat_tables(year_tables), out / "term_counts_year.parquet")
    pq.write_table(pa.concat_tables(month_tables), out / "term_counts_month.parquet")
    pd.DataFrame(samples, columns=["year", "id", "text"]).to_parquet(out / "topic_sample.parquet")
    return time.time() - t0


def summary_row(key, own, full, flags, n, ntok):
    row = dict(key)
    row["posts"] = int(n)
    row["tokens"] = int(ntok)
    if n:
        row.update(own_median=float(np.median(own)), own_mean=float(own.mean()),
                   own_p25=float(np.percentile(own, 25)), own_p75=float(np.percentile(own, 75)),
                   full_median=float(np.median(full)), full_mean=float(full.mean()),
                   tokens_per_post=ntok / n)
        for k, v in flags.items():
            row[f"share_{k}"] = v / n
    return row


# --------------------------------------------------------------------------- #
# Log-odds with informative Dirichlet prior (Monroe, Colaresi & Quinn 2008)
# --------------------------------------------------------------------------- #
def log_odds_by_era(ty: pd.DataFrame, top: int = 30):
    era_of = {y: name for name, a, b in ERAS for y in range(a, b + 1)}
    ty = ty.assign(era=ty["year"].map(era_of))
    wide = ty.pivot_table(index="term", columns="era", values="count", aggfunc="sum",
                          fill_value=0)
    wide = wide[[e for e, _, _ in ERAS]]
    total = wide.sum(axis=1)
    wide = wide[total >= 50]
    total = total[wide.index]
    alpha = total.astype(float)          # prior: whole-corpus counts (alpha_0 = N)
    a0 = alpha.sum()
    rows = []
    for era in wide.columns:
        yi = wide[era].astype(float)
        yj = total - yi
        ni, nj = yi.sum(), yj.sum()
        li = np.log((yi + alpha) / (ni + a0 - yi - alpha))
        lj = np.log((yj + alpha) / (nj + a0 - yj - alpha))
        delta = li - lj
        z = delta / np.sqrt(1.0 / (yi + alpha) + 1.0 / (yj + alpha))
        d = pd.DataFrame({"era": era, "term": wide.index, "z": z.values, "delta": delta.values,
                          "count_era": yi.values.astype(int),
                          "per10k_era": (yi / ni * 1e4).values,
                          "per10k_rest": (yj / nj * 1e4).values})
        d = d.sort_values("z", ascending=False)
        d["rank"] = np.arange(1, len(d) + 1)
        rows.append(d.head(top))
        low = d.sort_values("z").head(top).copy()
        low["rank"] = -np.arange(1, len(low) + 1)
        rows.append(low)
    return pd.concat(rows, ignore_index=True)


# --------------------------------------------------------------------------- #
# Topics
# --------------------------------------------------------------------------- #
FORUM_STOP = """im dont just like get got really know think good people make
make would could also one yeah lol yes no oh well thats its it's i'm don't can't cant
doesnt doesn't didnt didn't isnt isn't wont won't youre you're ive i've id i'd ill i'll
theyre they're thats that's whats what's theres there's lot need use want go going
way thing things something much even still see time say said u ur r ok okay gonna
actually pretty right sure though stuff look looks mean probably maybe better best
new first try made used using guys guy man dude he's she's doing did does trying
saying bad point person getting stop wait lmao xd haha yep nope wow omg hey hi uh um
post posted posts read sorry thanks thank""".split()


def topics(out: Path, k: int = 20):
    from sklearn.decomposition import NMF
    from sklearn.feature_extraction.text import ENGLISH_STOP_WORDS, TfidfVectorizer

    s = pd.read_parquet(out / "topic_sample.parquet")
    stop = sorted(set(ENGLISH_STOP_WORDS) | set(FORUM_STOP))
    vec = TfidfVectorizer(lowercase=True, token_pattern=r"(?u)\b[a-z][a-z0-9']+\b",
                          stop_words=stop, max_features=30000, min_df=20, max_df=0.2,
                          sublinear_tf=True, dtype=np.float32)
    X = vec.fit_transform(s["text"].str.lower())
    model = NMF(n_components=k, init="nndsvda", max_iter=400, random_state=0)
    W = model.fit_transform(X)
    vocab = np.array(vec.get_feature_names_out())
    top_words = [list(vocab[np.argsort(row)[::-1][:10]]) for row in model.components_]
    labels = [" / ".join(w[:3]) for w in top_words]
    Wn = W / np.maximum(W.sum(axis=1, keepdims=True), 1e-12)
    has = W.sum(axis=1) > 0
    prev = pd.DataFrame(Wn[has], columns=labels).assign(year=s["year"].values[has])
    late = prev[prev.year >= 2020][labels].mean()
    prev = prev.groupby("year").mean()
    sizes = s.groupby("year").size().rename("sampled_posts")
    big = prev.loc[sizes[sizes >= 5000].index]       # peak only among well-sampled years
    tdf = pd.DataFrame({"topic": range(k), "label": labels,
                        "top_words": [", ".join(w) for w in top_words],
                        "overall_share": Wn[has].mean(axis=0),
                        "peak_year": [int(big[l].idxmax()) for l in labels],
                        "peak_share": [float(big[l].max()) for l in labels],
                        "share_2006_2009": prev.loc[2006:2009, labels].mean().values,
                        "share_2010_2012": prev.loc[2010:2012, labels].mean().values,
                        "share_2013_2019": prev.loc[2013:2019, labels].mean().values,
                        "share_2020_2026_pooled": late.values})
    tdf.to_csv(out / "topics.csv", index=False)
    prev.to_csv(out / "topic_prevalence_by_year.csv")
    sizes.to_csv(out / "topic_sample_sizes.csv")
    return tdf, prev, sizes, X.shape, model.reconstruction_err_


# --------------------------------------------------------------------------- #
# Figures + report
# --------------------------------------------------------------------------- #
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/forum.db")
    ap.add_argument("--out", default="analysis/out/text_over_time")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--topics", type=int, default=20)
    ap.add_argument("--reuse", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    timings = {}
    t0 = time.time()
    if not a.reuse:
        print("streaming posts ...", flush=True)
        timings["stream_s"] = stream(a.db, out, a.workers)
    else:
        timings["stream_s"] = json.loads((out / "timings.json").read_text())["stream_s"] \
            if (out / "timings.json").exists() else None

    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    sy = pd.read_csv(out / "style_by_year.csv")
    sm = pd.read_csv(out / "style_by_month.csv")
    ty = pq.read_table(out / "term_counts_year.parquet").to_pandas()
    tm = pq.read_table(out / "term_counts_month.parquet").to_pandas()

    # ---- 1. length & style -------------------------------------------------
    fig, ax = plt.subplots(1, 2, figsize=(13, 4.8))
    ax[0].fill_between(sy.year, sy.own_p25, sy.own_p75, alpha=.2, color="C0",
                       label="own text IQR")
    ax[0].plot(sy.year, sy.own_median, "o-", color="C0", label="own text median")
    ax[0].plot(sy.year, sy.own_mean, "s--", color="C0", alpha=.7, label="own text mean")
    ax[0].plot(sy.year, sy.full_median, "o-", color="C1", label="incl. quotes median")
    ax[0].plot(sy.year, sy.full_mean, "s--", color="C1", alpha=.7, label="incl. quotes mean")
    ax[0].set_ylabel("characters per post"); ax[0].legend(fontsize=8)
    ax[0].set_title("Post length by year (characters)")
    ax[0].grid(alpha=.3)
    ax[1].bar(sy.year, sy.posts / 1e3, color="grey")
    ax[1].set_ylabel("posts (thousands)"); ax[1].set_title("Archived posts per year (denominator)")
    ax[1].grid(alpha=.3, axis="y")
    bigy = sy[sy.posts >= 10000]
    fig.suptitle(f"In every year with ≥10k posts the median post's own text was "
                 f"{bigy.own_median.min():.0f}–{bigy.own_median.max():.0f} characters; "
                 f"quoting roughly doubles the displayed length")
    fig.tight_layout(); fig.savefig(out / "length_by_year.png", dpi=150); plt.close(fig)

    panels = [("share_has_quote", "contains a quote"), ("share_quote_only", "quote-only (no own text)"),
              ("share_one_liner", f"one-liner (≤{SHORT_CHARS} chars, 1 line)"),
              ("share_emoticon", "any emoticon"), ("share_smiley_img", "forum smiley image"),
              ("share_ascii_emoticon", "typed ASCII emoticon"),
              ("share_shouting", f"shouting (≥{CAPS_SHARE:.0%} caps)"),
              ("share_all_lowercase", "all-lowercase"), ("share_has_link", "external link"),
              ("share_has_image", "embedded image"), ("share_has_code", "code block")]
    fig, axs = plt.subplots(3, 4, figsize=(15, 9.5), sharex=True)
    sparse = sy.year[sy.posts < 10000]
    for axx, (c, lab) in zip(axs.flat, panels):
        for y in sparse:
            axx.axvspan(y - .5, y + .5, color="grey", alpha=.12, lw=0)
        axx.plot(sy.year, sy[c] * 100, "o-", ms=3)
        axx.set_title(lab, fontsize=10); axx.grid(alpha=.3); axx.set_ylabel("% of posts")
    axs.flat[-1].axis("off")
    fig.suptitle("Quoting rose to ~45%, emoticons collapsed, all-lowercase posts quadrupled, images rose — "
                 "share of posts per year\n(own text, quotes excluded; grey = years with <10k posts)")
    fig.tight_layout(); fig.savefig(out / "style_by_year.png", dpi=150); plt.close(fig)

    # ---- 2. distinctive terms per era -------------------------------------
    lo = log_odds_by_era(ty)
    lo.to_csv(out / "distinctive_terms_by_era.csv", index=False)
    era_tok = {name: int(sy[(sy.year >= a1) & (sy.year <= b1)].tokens.sum())
               for name, a1, b1 in ERAS}
    era_posts = {name: int(sy[(sy.year >= a1) & (sy.year <= b1)].posts.sum())
                 for name, a1, b1 in ERAS}
    fig, axs = plt.subplots(1, 4, figsize=(18, 10))
    for axx, (name, _, _) in zip(axs, ERAS):
        d = lo[(lo.era == name) & (lo["rank"] > 0)].head(30)[::-1]
        axx.barh(d.term, d.z, color="C2")
        axx.set_title(f"{name}\n{era_posts[name]:,} posts", fontsize=11)
        axx.set_xlabel("log-odds z-score vs other eras"); axx.tick_params(axis="y", labelsize=9)
    fig.suptitle("Each era has its own vocabulary: clans & versions → ponies & Minecraft → "
                 "literally/tbh/Discord → Brickadia & politics\n(log-odds z-score with informative "
                 "Dirichlet prior, era vs all other eras; own text only)")
    fig.tight_layout(); fig.savefig(out / "distinctive_terms_by_era.png", dpi=150); plt.close(fig)

    # ---- 3. trend terms ----------------------------------------------------
    tokm = sm.set_index("month")["tokens"]
    terms_all = TREND_TERMS + [t for t in CHECKED_TERMS + CENSOR_TERMS if t not in TREND_TERMS]
    tt = (tm[tm.term.isin(terms_all)]
          .pivot_table(index="month", columns="term", values="count", aggfunc="sum")
          .reindex(index=tokm.index, columns=terms_all).fillna(0))
    tokm = tokm[tokm.index <= tokm[tokm > 0].index.max()]
    tt = tt.loc[tokm.index]
    # months too small for stable rates become gaps (NaN) rather than being bridged
    per10k = (tt.div(tokm, axis=0) * 1e4).where(tokm >= 20000, axis=0)
    busy = tokm >= 100000   # months used for peak detection
    trend = per10k.copy(); trend.insert(0, "tokens", tokm[per10k.index])
    trend.round(4).to_csv(out / "term_trends_monthly.csv")
    idx = pd.to_datetime(per10k.index + "-01")
    fig, axs = plt.subplots(3, 4, figsize=(16, 10), sharex=True)
    peaks = {}
    for axx, panel in zip(axs.flat, TREND_PANELS):
        for j, term in enumerate(panel):
            roll = per10k[term].rolling(3, center=True, min_periods=1).mean()
            if len(panel) == 1:
                axx.plot(idx, per10k[term].values, color="C0", alpha=.3, lw=.8)
            axx.plot(idx, roll.values, color=f"C{j}", lw=1.6, label=term)
            peaks[term] = (roll[busy].idxmax(), float(roll[busy].max()))
        lead = max(panel, key=lambda t: peaks[t][1])
        axx.set_title(" / ".join(f"“{t}”" for t in panel)
                      + f" — peak {peaks[lead][0]} ({peaks[lead][1]:.1f}/10k)", fontsize=10)
        if len(panel) > 1:
            axx.legend(fontsize=8)
        axx.grid(alpha=.3)
    for axx in axs[:, 0]:
        axx.set_ylabel("per 10k tokens")
    fig.suptitle("Game history and slang in word counts: retail/v9/clan peak 2006–08, pony/minecraft "
                 "2011, literally/discord/brickadia rise after 2015\n(per 10k own-text tokens, 3-month "
                 "centred mean; months with <20k tokens left blank; peak among ≥100k-token months)")
    fig.tight_layout(); fig.savefig(out / "term_trends_monthly.png", dpi=150); plt.close(fig)

    # word censor: raw profanity only survives via BBCode-split evasions; filter outputs
    fig, axs = plt.subplots(1, 2, figsize=(15, 4.8), sharex=True)
    for j, t in enumerate(["fuck", "shit"]):
        axs[0].plot(idx, per10k[t].values, color=("black", "grey")[j], lw=1.2, label=f"“{t}” (literal)")
    for j, t in enumerate(["stuffty", "bullstuff", "motherforgeter", "forgetin"]):
        axs[0].plot(idx, per10k[t].rolling(3, center=True, min_periods=1).mean().values,
                    color=f"C{j}", lw=1.2, label=f"“{t}” (filter output)")
    axs[0].legend(fontsize=8); axs[0].grid(alpha=.3); axs[0].set_ylabel("per 10k tokens")
    axs[0].set_title("Literal profanity vs unambiguous filter artefacts")
    for j, t in enumerate(["forget", "loving", "stuff"]):
        axs[1].plot(idx, per10k[t].rolling(3, center=True, min_periods=1).mean().values,
                    color=f"C{j}", lw=1.4, label=f"“{t}”")
    axs[1].legend(fontsize=8); axs[1].grid(alpha=.3)
    axs[1].set_title("Ordinary words that the filter substitutes for profanity")
    last = busy[busy].index[-1]
    axs[1].set_xlim(idx[0], pd.Timestamp(last + "-01") + pd.DateOffset(months=6))
    for axx, cols in ((axs[0], ["fuck", "shit", "stuffty", "bullstuff", "motherforgeter", "forgetin"]),
                      (axs[1], ["forget", "loving", "stuff"])):
        axx.set_ylim(0, per10k.loc[:last, cols].max().max() * 1.05)
    fig.suptitle("The forum's display-time word censor rewrites profanity "
                 "(fuck→forget, shit→stuff) — literal forms vanish after mid-2008 "
                 "(shown through the last month with ≥100k tokens)")
    fig.tight_layout(); fig.savefig(out / "word_censor_monthly.png", dpi=150); plt.close(fig)

    # term frequencies per year for the trend/censor terms + top terms table
    toky = sy.set_index("year")["tokens"]
    tyw = (ty[ty.term.isin(terms_all)].pivot_table(index="year", columns="term",
                                                   values="count", aggfunc="sum")
           .reindex(index=toky.index, columns=terms_all).fillna(0))
    (tyw.div(toky, axis=0) * 1e4).round(3).to_csv(out / "term_trends_yearly_per10k.csv")
    topy = (ty.sort_values(["year", "count"], ascending=[True, False]).groupby("year").head(200))
    topy = topy.assign(per10k=topy["count"] / topy.year.map(toky) * 1e4)
    topy.to_csv(out / "top_terms_by_year.csv", index=False)

    # ---- smileys -----------------------------------------------------------
    smy = pd.read_csv(out / "smileys_by_year.csv")
    smy = smy.assign(per1k_posts=smy.posts_with / smy.year.map(sy.set_index("year").posts) * 1e3)
    top_sm = smy.groupby("smiley").posts_with.sum().nlargest(10).index
    fig, axx = plt.subplots(figsize=(10, 5))
    for s_ in top_sm:
        d = smy[smy.smiley == s_]
        axx.plot(d.year, d.per1k_posts, "o-", ms=3, label=s_)
    axx.set_ylabel("posts using it per 1,000 posts"); axx.legend(fontsize=8, ncol=2)
    axx.grid(alpha=.3)
    axx.set_title("The forum's custom smiley images faded after 2010 "
                  "(posts using each, per 1,000 posts)")
    fig.tight_layout(); fig.savefig(out / "smileys_by_year.png", dpi=150); plt.close(fig)

    # ---- 4. topics ---------------------------------------------------------
    tt0 = time.time()
    tdf, prev, sizes, xshape, rerr = topics(out, a.topics)
    timings["topics_s"] = time.time() - tt0
    tdf_o = tdf.sort_values("peak_year")
    order = tdf_o.label.tolist()
    fig, axx = plt.subplots(figsize=(14, 8))
    rel = np.log2(prev[order] / prev[order].mean()).clip(-1.5, 1.5)   # vs topic's own mean
    im = axx.imshow(rel.T.values, aspect="auto", cmap="RdBu_r", vmin=-1.5, vmax=1.5)
    axx.set_yticks(range(len(order)))
    axx.set_yticklabels([f"{l}  ({100 * v:.1f}%)" for l, v in zip(order, tdf_o.overall_share)],
                        fontsize=9)
    axx.set_xticks(range(len(prev.index))); axx.set_xticklabels(prev.index, rotation=45)
    cb = fig.colorbar(im, ax=axx, ticks=[-1.5, -1, -.5, 0, .5, 1, 1.5])
    cb.ax.set_yticklabels(["≤0.35×", "0.5×", "0.71×", "1×", "1.41×", "2×", "≥2.8×"])
    cb.set_label("prevalence relative to the topic's mean over all years")
    axx.set_title(f"Clan, building, server and add-on topics fade; nostalgia and (censored) insults grow\n"
                  f"NMF, {a.topics} topics, ≤{SAMPLE_PER_YEAR:,} posts/year; label = top words "
                  f"(overall share); rows ordered by peak year")
    fig.tight_layout(); fig.savefig(out / "topics_by_year.png", dpi=150); plt.close(fig)

    timings["total_s"] = time.time() - t0 + (timings["stream_s"] if a.reuse and timings["stream_s"] else 0)
    (out / "timings.json").write_text(json.dumps(timings, indent=1))
    write_report(out, sy, lo, era_tok, era_posts, per10k, peaks, tyw.div(toky, axis=0) * 1e4,
                 smy, top_sm, tdf, prev, sizes, xshape, timings, list(busy[busy].index))
    print(json.dumps(timings))


def fmt_pct(x):
    return f"{100 * x:.1f}%"


def write_report(out, sy, lo, era_tok, era_posts, per10k, peaks, tyr, smy, top_sm, tdf, prev,
                 sizes, xshape, timings, busy_months):
    sy = sy.set_index("year")
    big = sy[sy.posts >= 10000]                      # years with stable rates (2006-2021)

    def pk(col, fn="idxmax"):
        y = getattr(big[col], fn)()
        return y, big[col][y]

    def pct(col, y):
        return fmt_pct(sy[col][y])

    def series(col, years):
        return ", ".join(f"{y} {pct(col, y)}" for y in years)

    def era_words(name, n=30):
        return lo[(lo.era == name) & (lo["rank"] > 0)].head(n)

    def topic_with(word):
        hit = tdf[tdf.top_words.str.split(", ").map(lambda ws: word in ws[:5])]
        return hit.iloc[0] if len(hit) else None

    L = []
    L.append("# Text over time — how Blockland Forums posts changed, 2005–2026\n")
    L.append(f"Script: `analysis/text_over_time.py`. Source: `data/forum.db` `posts.body_html` "
             f"(read-only), {int(sy.posts.sum()):,} real posts (is_ad=0) dated "
             f"{FIRST_DAY} → {LAST_YEAR}, {int(sy.tokens.sum()):,} own-text word tokens. "
             f"Runtime: streaming pass {timings['stream_s']:.0f} s (4 worker processes), "
             f"topic model {timings['topics_s']:.0f} s.\n")

    # ---------------- key findings ----------------
    e_hi, e_lo = pk("share_emoticon"), pk("share_emoticon", "idxmin")
    lc_lo, lc_hi = pk("share_all_lowercase", "idxmin"), pk("share_all_lowercase")
    q_lo, q_hi = pk("share_has_quote", "idxmin"), pk("share_has_quote")
    im_lo, im_hi = pk("share_has_image", "idxmin"), pk("share_has_image")
    sh_hi, sh_lo = pk("share_shouting"), pk("share_shouting", "idxmin")
    m_lo, m_hi = pk("own_median", "idxmin"), pk("own_median")
    L.append("## Key findings\n")
    L.append(f"1. **Posts were short and stayed short.** The median post's own text (quotes removed) was "
             f"{sy.own_median[2006]:.0f} characters in 2006 and between {m_lo[1]:.0f} ({m_lo[0]}) and "
             f"{m_hi[1]:.0f} ({m_hi[0]}) characters in every year with ≥10k posts; roughly one post in three is a "
             f"one-liner of ≤{SHORT_CHARS} characters ({series('share_one_liner', (2006, 2010, 2015, 2019))}). "
             f"Only the small remnant community after 2021 writes longer posts (median {sy.own_median[2022]:.0f} "
             f"in 2022, {sy.own_median[2025]:.0f} in 2025).")
    L.append(f"2. **Quoting became the default reply style.** Posts containing a quote rose from "
             f"{fmt_pct(q_lo[1])} ({q_lo[0]}) to {fmt_pct(q_hi[1])} ({q_hi[0]}), and stayed above 40% until "
             f"{max(y for y in big.index if sy.share_has_quote[y] >= 0.40)}. Because quoted text is counted only in "
             f"the post that wrote it, the median *displayed* post (incl. quotes) is about twice the own-text median "
             f"({sy.full_median[2011]:.0f} vs {sy.own_median[2011]:.0f} chars in 2011).")
    L.append(f"3. **Emoticons collapsed; lowercase took over.** Posts with an emoticon fell from "
             f"{fmt_pct(e_hi[1])} ({e_hi[0]}) to {fmt_pct(e_lo[1])} ({e_lo[0]}); the forum's five custom smiley "
             f"images ({', '.join(f'`{s}`' for s in top_sm[:5])}) fell from {pct('share_smiley_img', 2007)} of posts "
             f"(2007) to {pct('share_smiley_img', 2017)} (2017). All-lowercase posts (≥10 letters, no capitals) rose "
             f"from {fmt_pct(lc_lo[1])} ({lc_lo[0]}) to {fmt_pct(lc_hi[1])} ({lc_hi[0]}); shouting (≥70% caps) "
             f"fell from {fmt_pct(sh_hi[1])} ({sh_hi[0]}) to {fmt_pct(sh_lo[1])} ({sh_lo[0]}).")
    L.append(f"4. **More pictures.** Posts embedding an image rose from {fmt_pct(im_lo[1])} ({im_lo[0]}) to "
             f"{fmt_pct(im_hi[1])} ({im_hi[0]}) and {pct('share_has_image', 2025)} in 2025; external links "
             f"from {pct('share_has_link', 2006)} (2006) to {pct('share_has_link', 2016)} (2016) and "
             f"{pct('share_has_link', 2025)} (2025).")
    w = {e: ", ".join(era_words(e, 12).term) for e, _, _ in ERAS}
    L.append(f"5. **Each era has its own vocabulary** (top log-odds terms): 2005–2009 — {w['2005–2009']}; "
             f"2010–2012 — {w['2010–2012']}; 2013–2019 — {w['2013–2019']}; 2020–2026 — {w['2020–2026']}. "
             f"The arc runs from game-version and clan talk (v9, retail, badspot, clan, noob) through the "
             f"2010–2012 pop-culture wave (ponies/MLP, Minecraft, Notch, MW2, derp/hurr) to 2010s internet "
             f"register (literally, lmao, tbh, tho, idk, cringe, meme, discord) and, in the remnant era, the "
             f"successor game Brickadia plus news/politics (covid, biden, election, israel/gaza, kiwifarms).")
    L.append(f"6. **Game history is legible in word frequencies:** “retail” peaks {peaks['retail'][0]} "
             f"({peaks['retail'][1]:.1f}/10k tokens), “v9” {peaks['v9'][0]}, “v21” is highest among busy months in "
             f"{peaks['v21'][0]}, “steam” {peaks['steam'][0]}, “discord” grows from "
             f"{tyr.loc[2015, 'discord']:.2f}/10k (2015) to {tyr.loc[2018, 'discord']:.2f} (2018), and "
             f"“brickadia” from {tyr.loc[2018, 'brickadia']:.2f} (2018) to {tyr.loc[2020, 'brickadia']:.2f} (2020).")
    L.append(f"7. **A word censor shapes the text.** The forum filter rewrites profanity at display time "
             f"(fuck→“forget”, shit→“stuff”): the archive holds {int(tyr_total(tyr, sy, 'stuffty')):,} “stuffty”, "
             f"{int(tyr_total(tyr, sy, 'bullstuff')):,} “bullstuff” and {int(tyr_total(tyr, sy, 'motherforgeter')):,} "
             f"“motherforgeter”, while literal “fuck”/“shit” only appear where users split the word with BBCode "
             f"(e.g. `F[color=black]u[/color]ck`), a trick that disappears after mid-2008. “forget”, “stuff” and "
             f"“loving” are therefore partly profanity counts.\n")

    # ---------------- 1. length & style ----------------
    L.append("## 1. Length and style by year\n")
    L.append("| year | posts | median own chars | mean own chars | median incl. quotes | quote | quote-only | "
             "one-liner | emoticon | smiley img | shouting | all-lower | link | image |")
    L.append("|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    for y, r in sy.iterrows():
        L.append(f"| {y} | {int(r.posts):,} | {r.own_median:.0f} | {r.own_mean:.0f} | {r.full_median:.0f} | "
                 + " | ".join(fmt_pct(r[c]) for c in ("share_has_quote", "share_quote_only", "share_one_liner",
                                                       "share_emoticon", "share_smiley_img", "share_shouting",
                                                       "share_all_lowercase", "share_has_link",
                                                       "share_has_image")) + " |")
    L.append(f"\n- Means are about twice the medians in every year (long tail of guides, add-on releases, code): "
             f"e.g. mean {sy.own_mean[2011]:.0f} vs median {sy.own_median[2011]:.0f} in 2011.")
    L.append(f"- Quote-only posts (a quote with nothing typed) are rare throughout: "
             f"{series('share_quote_only', (2006, 2010, 2014, 2019, 2025))}.")
    L.append(f"- ASCII emoticons (typed `:) :D D: xD <3` …) carried most emoticon use: "
             f"{series('share_ascii_emoticon', (2006, 2008, 2010, 2012, 2014, 2017))}. Smiley images by name per year "
             f"are in `smileys_by_year.csv`.")
    L.append(f"- Code blocks: {series('share_has_code', (2007, 2011, 2016))} of posts.")
    L.append("\n![length](length_by_year.png)\n\n![style](style_by_year.png)\n\n![smileys](smileys_by_year.png)\n")

    # ---------------- 2. distinctive words ----------------
    L.append("## 2. Distinctive words per era\n")
    L.append("Top 30 per era by log-odds z-score against all other eras (the 30 most *under*-used words per era "
             "are also in `distinctive_terms_by_era.csv`; per-year top-200 terms in `top_terms_by_year.csv`):\n")
    L.append("| era | posts | tokens | most distinctive words (z-score) |")
    L.append("|---|---|---|---|")
    for name, _, _ in ERAS:
        d = era_words(name)
        L.append(f"| {name} | {era_posts[name]:,} | {era_tok[name]:,} | "
                 + ", ".join(f"{t} ({z:.0f})" for t, z in zip(d.term, d.z)) + " |")
    L.append("""
Reading the lists:
- **2005–2009**: the game and its social structure — versions (*v9*), *retail* (the paid release), the
  developer *badspot*, *add-ons* (“ons”), *script*, *bricks*, *build*; clan culture (*clan*, *ussr*, *noob(s)*,
  *fail*, *epic*, *plz*, *qft*); the forum game “*wish* … *granted*”; *roblox* and *vista* as period references.
  *inserts*, *mote*, *tails*, *snot* are unexplained (forum games or in-jokes [not verified]).
- **2010–2012**: first-person, exclamatory chat (*i*, *my*, *me*, *oh*, *god*, *yes*, *nope*, *wat*, *derp*,
  *hurr*, *asdf*) and the pop-culture wave of the busiest years (*pony/ponies/mlp/brony*, *minecraft*, *notch*,
  *mw2*).
- **2013–2019**: 2010s internet register (*literally*, *lmao*, *tbh*, *tho*, *idk*, *rip*, *cringe*, *meme*, *m8*,
  *ftfy*), the community naming itself (*blf* = Blockland Forums), *discord*, *gamemode*, and the censor form
  *forgetin*. More standard spelling also rises (*their*, *they're*, *there's*). Several tokens (*nal*, *maxx*,
  *crust*, *nonnel*, *orange*) look like usernames or in-jokes [not verified].
- **2020–2026**: the remnant community — *brickadia* (successor game), news and politics (*covid*, *vaccine*,
  *biden*, *ballots*, *election*, *epstein*, *israel*, *gaza*, *hamas*, *elon*, *tiktok*, *twitter*, *kiwifarms*),
  and in-group names (*geese*, *fuzztoast*, *lamof*, *cheesepizza* [not verified]). With only ~71k posts the
  z-scores are smaller (max ≈ 26 vs 50–90 earlier).

Under-used words mirror this: 2005–2009 under-uses *forget*, *stuff*, *loving* (censor outputs) and *literally*;
2013–2019 under-uses *clan*, *noob*, *awesome*, *bump*, *epic*.
""")
    L.append("![eras](distinctive_terms_by_era.png)\n")

    # ---------------- 3. trends ----------------
    L.append("## 3. Trend terms\n")
    L.append("Chosen from the era lists and yearly top-term tables as markers of game history (*retail*, "
             "*v8/v9*, *v20/v21*, *rtb*, *badspot*, *steam*, *brickadia*), community structure (*clan/noob*, "
             "*discord*) and internet culture (*minecraft*, *pony/mlp*, *literally/tbh*). Also checked and not "
             f"plotted: *eval* is rare (max {tyr.loc[big.index, 'eval'].max():.2f}/10k in a year with ≥10k posts), "
             f"*tdm* small (max {tyr.loc[big.index, 'tdm'].max():.2f}), *cs* ambiguous (Counter-Strike, CS:S, "
             f"other abbreviations; max {tyr.loc[big.index, 'cs'].max():.2f}). "
             "Per 10k own-text tokens; ‘peak’ = highest 3-month centred mean among months with ≥100k tokens "
             f"({busy_months[0]} … {busy_months[-1]}):\n")
    yrs = [2006, 2008, 2010, 2012, 2014, 2016, 2018, 2020, 2022, 2025]
    L.append("| term | peak month (/10k) | " + " | ".join(map(str, yrs)) + " |")
    L.append("|---|---|" + "---|" * len(yrs))
    for t in TREND_TERMS:
        p, v = peaks[t]
        L.append(f"| {t} | {p} ({v:.1f}) | " + " | ".join(f"{tyr.loc[y, t]:.2f}" for y in yrs) + " |")
    L.append(f"""
- *rtb* (Return to Blockland, the add-on platform) and *badspot* fall from {tyr.loc[2006, 'rtb']:.1f} and
  {tyr.loc[2006, 'badspot']:.1f}/10k in 2006 to {tyr.loc[2016, 'rtb']:.1f} and {tyr.loc[2016, 'badspot']:.1f} in 2016: early
  talk is about the game's infrastructure and its developer; later talk is not.
- Version names spike at release: *v9* to {peaks['v9'][1]:.1f}/10k ({peaks['v9'][0]}), *v21* to {peaks['v21'][1]:.1f}
  ({peaks['v21'][0]}).
- *minecraft* ({peaks['minecraft'][0]}) and *pony* ({peaks['pony'][0]}) are short 2010–2012 waves; *literally*
  climbs steadily from {tyr.loc[2008, 'literally']:.2f} (2008) to {tyr.loc[2020, 'literally']:.2f}/10k (2020).
- *clan* falls from {tyr.loc[2006, 'clan']:.1f}/10k (2006) to {tyr.loc[2014, 'clan']:.1f} (2014).
""")
    L.append("![trends](term_trends_monthly.png)\n")

    L.append("### Word censor\n")
    L.append(f"""SMF's censor is applied when a page is rendered, so every archived post shows filtered text. Evidence that
fuck→*forget* and shit→*stuff* (substring replacement): the non-words *stuffty* ({int(tyr_total(tyr, sy, 'stuffty')):,}), *bullstuff*
({int(tyr_total(tyr, sy, 'bullstuff')):,}), *motherforgeter* ({int(tyr_total(tyr, sy, 'motherforgeter')):,}) and *forgetin*
({int(tyr_total(tyr, sy, 'forgetin')):,}) occur. *loving* tracks *forget* closely ({tyr.loc[2009, 'loving']:.1f} vs {tyr.loc[2009, 'forget']:.1f}/10k in 2009,
{tyr.loc[2018, 'loving']:.1f} vs {tyr.loc[2018, 'forget']:.1f} in 2018) and is probably the replacement for “fucking”
[inference]. Literal *fuck*/*shit* survive only via BBCode-split evasions; their rate is
{tyr.loc[2006, 'fuck']:.2f}/10k in 2006 and {tyr.loc[2009, 'fuck']:.2f} in 2009. Censor outputs jump in mid-2008
(*forget* {tyr.loc[2007, 'forget']:.1f}/10k in 2007 → {tyr.loc[2009, 'forget']:.1f} in 2009,
{tyr.loc[2009, 'forget'] / tyr.loc[2007, 'forget']:.1f}×) and then keep rising to
{tyr.loc[2018, 'forget']:.1f} in 2018 — more (censored) swearing, though a change in the filter's word list around
2008 cannot be ruled out from the archive alone.

![censor](word_censor_monthly.png)
""")

    # ---------------- 4. topics ----------------
    L.append("## 4. Topics (NMF)\n")
    L.append(f"NMF with {len(tdf)} topics on TF-IDF of {xshape[0]:,} sampled posts × {xshape[1]:,} terms "
             f"(≤{SAMPLE_PER_YEAR:,} posts per year; `topic_sample_sizes.csv`). Era columns are means of yearly "
             f"prevalence (each year weighted equally); peak year is among years with ≥5,000 sampled posts.\n")
    L.append("| top words | overall | 2006–09 | 2010–12 | 2013–19 | 2020–26 | peak year |")
    L.append("|---|---|---|---|---|---|---|")
    for _, r in tdf.sort_values("overall_share", ascending=False).iterrows():
        L.append(f"| {r.top_words} | {fmt_pct(r.overall_share)} | {fmt_pct(r.share_2006_2009)} | "
                 f"{fmt_pct(r.share_2010_2012)} | {fmt_pct(r.share_2013_2019)} | "
                 f"{fmt_pct(r.share_2020_2026_pooled)} | {r.peak_year} |")
    notes = []
    gen = tdf.sort_values("overall_share").iloc[-1]
    notes.append(f"The largest component ({gen.top_words.split(', ')[0]}, {gen.top_words.split(', ')[1]}, …) is "
                 f"generic conversation and takes {fmt_pct(gen.overall_share)} of post weight: short chat posts "
                 f"resist topic modelling.")
    for word, verb in (("clan", "clan recruiting"), ("build", "building"), ("server", "server hosting"),
                       ("help", "help requests"), ("loving", "censored-profanity/insult"),
                       ("years", "nostalgia (old/years/ago)")):
        r = topic_with(word)
        if r is not None:
            notes.append(f"The {verb} topic goes from {fmt_pct(r.share_2006_2009)} (2006–09) to "
                         f"{fmt_pct(r.share_2013_2019)} (2013–19) and {fmt_pct(r.share_2020_2026_pooled)} (2020–26).")
    L.append("\n" + " ".join(notes) + "\n")
    L.append("![topics](topics_by_year.png)\n")
    L.append("## Method\n")
    L.append(f"""- **Own text.** `body_text` in forum.db *includes* quoted text (parse.py flattens the whole
  post div, quote headers and blockquotes included), so everything here is computed from `body_html`:
  SMF quote headers/footers and every `<blockquote>` (nested ones via a depth counter) are removed,
  as are code-block headers; `<br>`/block tags become newlines, remaining tags are stripped and entities
  unescaped. URLs are removed before tokenising and before emoticon/caps checks. Quoted text is therefore
  counted once, in the post that wrote it. "Incl. quotes" lengths use `length(body_text)`.
- **Flags** (share of posts, per year/month): *contains a quote* = any `<blockquote>`; *quote-only* =
  contains a quote and the own text has no letter/digit, no link and no image; *one-liner* = own text has a
  letter/digit, no newline, ≤{SHORT_CHARS} chars, no link/image; *smiley image* = an `<img class="smiley">`
  outside quotes; *ASCII emoticon* = regex for `:) :( :D :P :o :c ;) :/ :3 D: c: xD XD <3 ^_^ -_- o_O T_T :'(`
  and variants (not preceded by a word char, colon, slash or `=`; not followed by a word char or slash);
  matched emoticons are removed before tokenising; *emoticon* = either; *shouting* = ≥{CAPS_MIN_LETTERS}
  ASCII letters and ≥{CAPS_SHARE:.0%} uppercase; *all-lowercase* = ≥{CAPS_MIN_LETTERS} letters, none uppercase;
  *external link* = an `<a class="bbc_link">` outside quotes; *embedded image* = `<img class="bbc_img">` outside
  quotes; *code block* = `<code class="bbc_code">` outside quotes.
- **Tokens.** Lowercased own text, regex `[a-z0-9]+('[a-z]+)*` (so *don't*, *v20*, *rtb* are tokens),
  keeping tokens with ≥1 letter and ≤30 chars. A single post contributes at most {CLIP} occurrences of any one
  term (anti-spam clip); token totals (denominators) are unclipped. Year tables keep terms with ≥{YEAR_MIN}
  (clipped) occurrences that year; month tables keep a term-month cell when the count is ≥{MONTH_MIN} and the term
  has ≥{MONTH_YEAR_MIN} occurrences that year — monthly rates of rare terms are slight underestimates.
- **Distinctive words.** Era counts summed from yearly counts; vocabulary = terms with ≥50 occurrences in the
  whole corpus. For each era vs all other eras pooled: log-odds ratio with an informative Dirichlet prior whose
  pseudo-counts are the whole-corpus term counts (α_w = y_w, α₀ = N, as in "Fightin' Words", Monroe, Colaresi &
  Quinn 2008), z = δ / √(1/(y_i+α_w) + 1/(y_j+α_w)).
- **Trend terms.** Chosen from the era lists and top-term tables, plotted per 10k own-text tokens per month
  with a 3-month centred mean; months with <20k tokens are dropped and peaks use only months with ≥100k tokens
  ({busy_months[0]} … {busy_months[-1]}; 2021–2026 months hold under 45k tokens each, so their rates are noisy — use
  the yearly table).
- **Topics.** Year-balanced sample: per year, the {SAMPLE_PER_YEAR:,} posts with ≥{SAMPLE_MIN_TOKENS} tokens having the smallest
  deterministic hash of post id (= uniform random sample; small years contribute all eligible posts — see
  `topic_sample_sizes.csv`). TF-IDF (sublinear tf, ≤30k terms, min_df 20, max_df 0.2, English + forum filler
  stop-words), NMF (nndsvda init, seed 0). Topic prevalence = mean per-post normalised topic weight per year.
""")
    L.append("## Caveats\n")
    L.append(f"""- Archive covers 98.8% of the forum's own post counter; ad rows (is_ad=1) excluded; timestamps are
  forum-local; {FIRST_DAY} lower bound drops 10 clock-bug posts and the 1 undated post.
- Volume collapses after 2016 (2020–2026 = {era_posts['2020–2026']:,} posts vs {era_posts['2010–2012']:,} in 2010–2012), so late-era
  rates come from a small, self-selected remnant community; the 2005 figures cover Oct–Dec only
  ({int(sy.posts[2005]):,} posts).
- Standard emoticons are not converted to images on this forum (only five custom smileys exist as images), so
  the ASCII regex carries most of the emoticon measure; it can miss or over-match unusual emoticons.
- The display-time word censor (section 3) means profanity is counted under *forget*, *stuff*, *loving*, which
  are also ordinary words.
- Board mix changes over time (e.g. off-topic vs game boards), so text change is partly composition change.
- Username mentions and single prolific users can make a word "distinctive"; the per-post clip limits
  repetition spam but not many posts by one person.
- Signatures are not in the body and are excluded. Code blocks are kept as text (TorqueScript words like
  *function*, *eval* count).
""")
    (out / "report.md").write_text("\n".join(L))



def tyr_total(tyr, sy, term):
    """Total (clipped) count of a term over all years from its per-10k yearly rates."""
    return int(round(float((tyr[term] * sy["tokens"] / 1e4).sum())))


if __name__ == "__main__":
    sys.exit(main())
