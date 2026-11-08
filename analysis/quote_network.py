#!/usr/bin/env python3
"""The reply/quote network of the Blockland Forums, 2005-2026.

An edge src -> dst means post `src` contains an SMF quote header linking to
post `dst` (core.db quote_edges). The script studies:
  1. volume: quote edges vs posts per month, share of posts that quote,
     self-quotes, same-topic / cross-topic / cross-board scope, quote lag
  2. the member-level directed weighted graph (author -> quoted author):
     degree distributions, most-quoted members, top quoters, reciprocity,
     PageRank, weakly/strongly connected components, k-core
  3. Louvain communities on the undirected weighted member graph
  4. how the network shrank: one graph per calendar year (active posters, graph
     members, components, density, degree, clustering, reciprocity, and the
     share of posts / quotes received by the top 1%), using linked quotes plus
     unlinked quote headers matched to posts by analysis/unlinked_quotes.py
  5. board-to-board flow of cross-board quotes

Usage:
  .venv/bin/python analysis/quote_network.py [--db data/derived/core.db]
      [--forum data/forum.db] [--unlinked data/derived/unlinked_quotes.db]
      [--out analysis/out/quote_network]

Read-only on all databases. Peak RSS stays well below 2.5 GB: the 4.4M
edge rows are held as compact numpy arrays and member edges are aggregated
before any graph is built; directed metrics use scipy.sparse.
"""
from __future__ import annotations

import argparse
import resource
import sqlite3
import time
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import networkx as nx  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.colors import LogNorm  # noqa: E402
from scipy import sparse  # noqa: E402
from scipy.sparse import csgraph  # noqa: E402

SEED = 42
FIRST_DAY = "2005-10-01"      # earlier posted_at values are clock bugs
CLUSTER_SAMPLE = 3000         # nodes sampled for mean clustering when a graph is larger
TOP_N = 25
N_COMMUNITIES = 8
RESOLUTIONS = [1.0, 1.5, 2.0, 3.0]   # Louvain resolutions in the sweep; 1.0 = standard modularity
FINE_RESOLUTION = 2.0                # finer partition used to describe the 8 largest communities
SHARE_MIN_POSTS = 1000               # months with fewer posts are ignored for "peak share" statements
DPI = 150

EDGE_SQL = f"""
SELECT q.src_post, q.dst_post,
       IFNULL(q.src_author, -1), IFNULL(q.dst_author, -1),
       q.src_topic, IFNULL(q.dst_topic, -1), q.src_board, IFNULL(q.dst_board, -1),
       CASE WHEN q.src_at >= '{FIRST_DAY}'
            THEN CAST(substr(q.src_at, 1, 4) AS INT) * 12 + CAST(substr(q.src_at, 6, 2) AS INT) - 1
            ELSE -1 END,
       (julianday(q.src_at) - julianday(q.dst_at)) * 86400.0,
       count(*),
       EXISTS(SELECT 1 FROM quote_edges e3 JOIN quote_edges e4 ON e4.src_post = e3.dst_post
              WHERE e3.src_post = q.src_post AND e3.dst_post <> q.dst_post
                AND e4.dst_post = q.dst_post AND e4.src_post <> e4.dst_post)
FROM quote_edges q
WHERE q.src_post <> q.dst_post
GROUP BY q.src_post, q.dst_post
"""
EDGE_COLS = [("src_post", np.int64), ("dst_post", np.int64), ("sa", np.int64), ("da", np.int64),
             ("st", np.int64), ("dt", np.int64), ("sb", np.int16), ("db", np.int16),
             ("mi", np.int32), ("lag", np.float64), ("mult", np.int16), ("nested", np.bool_)]


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def rss_mb() -> float:
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024


def load_edges(con: sqlite3.Connection) -> dict[str, np.ndarray]:
    """Distinct (src_post, dst_post) quote links, self-referencing posts dropped."""
    parts: dict[str, list[np.ndarray]] = {k: [] for k, _ in EDGE_COLS}
    cur = con.execute(EDGE_SQL)
    while True:
        rows = cur.fetchmany(400_000)
        if not rows:
            break
        a = np.array(rows, dtype=np.float64)
        del rows
        for i, (k, dt) in enumerate(EDGE_COLS):
            col = a[:, i]
            parts[k].append(col.astype(dt) if dt is not np.float64 else col.copy())
        del a
    return {k: np.concatenate(v) for k, v in parts.items()}


def load_unlinked(path: Path, linked_src: np.ndarray, linked_dst: np.ndarray) -> dict | None:
    """Top-level unlinked quote headers matched to an archived post (analysis/unlinked_quotes.py),
    restricted like the member graph (known distinct authors) and minus pairs already linked."""
    if not path.exists():
        return None
    con = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
    rows = con.execute(
        f"SELECT DISTINCT src_post, dst_post, src_author, dst_author, CAST(substr(src_at, 1, 4) AS INT) "
        f"FROM unlinked_quote_edges WHERE dst_post IS NOT NULL AND depth = 0 AND src_post <> dst_post "
        f"AND src_author IS NOT NULL AND dst_author IS NOT NULL AND src_author <> dst_author "
        f"AND src_at >= '{FIRST_DAY}'").fetchall()
    n_rows, n_matched = con.execute(
        "SELECT count(*), sum(dst_post IS NOT NULL) FROM unlinked_quote_edges").fetchone()
    con.close()
    a = np.array(rows, dtype=np.int64).reshape(-1, 5)
    dup = np.isin(a[:, 0] * 16_777_216 + a[:, 1], linked_src * 16_777_216 + linked_dst)
    a = a[~dup]
    return {"sa": a[:, 2], "da": a[:, 3], "year": a[:, 4], "rows": int(n_rows), "matched": int(n_matched),
            "added": len(a), "dup_linked": int(dup.sum())}


def top1_share(x: np.ndarray, total: float | None = None) -> tuple[float, int]:
    """Share of `total` (default: sum of x) held by the top 1% of entries of x (at least one entry)."""
    k = max(1, len(x) // 100)
    s = np.sort(x)[::-1]
    return float(s[:k].sum() / (total if total is not None else s.sum())), k


def gini(x: np.ndarray) -> float:
    x = np.sort(np.asarray(x, dtype=np.float64))
    n = len(x)
    return float((2 * np.arange(1, n + 1) - n - 1) @ x / (n * x.sum()))


def pagerank(A: sparse.csr_matrix, alpha: float = 0.85, tol: float = 1e-12) -> np.ndarray:
    """Weighted PageRank, same model as networkx (dangling mass spread uniformly)."""
    n = A.shape[0]
    out = np.asarray(A.sum(axis=1)).ravel()
    dangling = out == 0
    inv = np.divide(1.0, out, out=np.zeros(n), where=~dangling)
    P = sparse.diags(inv) @ A
    x = np.full(n, 1.0 / n)
    for _ in range(1000):
        xn = alpha * (P.T @ x + x[dangling].sum() / n) + (1 - alpha) / n
        if np.abs(xn - x).sum() < tol:
            return xn
        x = xn
    return x


def directed_metrics(src: np.ndarray, dst: np.ndarray, w: np.ndarray, n: int) -> dict:
    A = sparse.csr_matrix((w.astype(np.float64), (src, dst)), shape=(n, n))
    B = (A > 0).astype(np.int8)
    m = B.nnz
    recip = B.multiply(B.T).nnz / m if m else float("nan")
    wrecip = A.minimum(A.T).sum() / A.sum() if m else float("nan")
    nw, wl = csgraph.connected_components(B, directed=True, connection="weak")
    ns, sl = csgraph.connected_components(B, directed=True, connection="strong")
    return {"A": A, "edges": m, "reciprocity": recip, "w_reciprocity": float(wrecip),
            "n_wcc": nw, "giant_wcc": int(np.bincount(wl).max()) if n else 0,
            "n_scc": ns, "giant_scc": int(np.bincount(sl).max()) if n else 0,
            "scc_sizes": np.bincount(sl)}


def undirected_graph(A: sparse.csr_matrix) -> nx.Graph:
    U = sparse.triu(A + A.T, k=1).tocoo()
    G = nx.Graph()
    G.add_nodes_from(range(A.shape[0]))
    G.add_weighted_edges_from(zip(U.row.tolist(), U.col.tolist(), U.data.tolist()))
    return G


def mean_clustering(G: nx.Graph, rng: np.random.Generator) -> tuple[float, int]:
    nodes = list(G.nodes)
    if len(nodes) > CLUSTER_SAMPLE:
        nodes = rng.choice(nodes, CLUSTER_SAMPLE, replace=False).tolist()
    return nx.average_clustering(G, nodes=nodes), len(nodes)


def fmt_dur(sec: float) -> str:
    if not np.isfinite(sec):
        return "n/a"
    if sec < 3600:
        return f"{sec / 60:.0f} min"
    if sec < 86400 * 2:
        return f"{sec / 3600:.1f} h"
    return f"{sec / 86400:.1f} d"


def md_table(df: pd.DataFrame, floatfmt: dict | None = None) -> str:
    floatfmt = floatfmt or {}
    cols = list(df.columns)
    lines = ["| " + " | ".join(map(str, cols)) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for r in df.to_dict("records"):
        cells = []
        for c in cols:
            v = r[c]
            if c in floatfmt:
                cells.append(floatfmt[c].format(v))
            elif isinstance(v, (float, np.floating)):
                cells.append(f"{v:,.3f}")
            elif isinstance(v, (int, np.integer)):
                cells.append(f"{v:,}")
            else:
                cells.append(str(v))
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines)


def ccdf(ax, values: np.ndarray, label: str) -> None:
    v = np.sort(values[values > 0])
    y = 1.0 - np.arange(len(v)) / len(v)
    ax.loglog(v, y, marker=".", ls="none", ms=2, label=label)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default="data/derived/core.db")
    ap.add_argument("--forum", default="data/forum.db")
    ap.add_argument("--unlinked", default="data/derived/unlinked_quotes.db")
    ap.add_argument("--out", default="analysis/out/quote_network")
    args = ap.parse_args()
    t0 = time.time()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(SEED)

    con = sqlite3.connect(f"file:{Path(args.db).resolve()}?mode=ro", uri=True)
    con.execute(f"ATTACH 'file:{Path(args.forum).resolve()}?mode=ro' AS f")

    # ------------------------------------------------------------------ #
    # Reference data
    # ------------------------------------------------------------------ #
    boards = pd.read_sql("SELECT id, name, category FROM f.boards", con).set_index("id")
    names = dict(con.execute("SELECT id, name FROM f.members").fetchall())
    raw_edges = con.execute("SELECT count(*) FROM quote_edges").fetchone()[0]
    raw_selfref = con.execute("SELECT count(*) FROM quote_edges WHERE src_post = dst_post").fetchone()[0]
    log("posts per month / author aggregates")
    monthly = pd.read_sql(
        f"SELECT month, count(*) AS posts, sum(n_quotes > 0) AS quoting_posts FROM posts "
        f"WHERE posted_at >= '{FIRST_DAY}' GROUP BY month ORDER BY month", con)
    yearly_posts = pd.read_sql(
        f"SELECT year, count(*) AS posts, sum(n_quotes > 0) AS quoting_posts, "
        f"count(DISTINCT author_id) AS active_members FROM posts "
        f"WHERE posted_at >= '{FIRST_DAY}' GROUP BY year ORDER BY year", con).set_index("year")
    authors = pd.read_sql(
        "SELECT author_id, count(*) AS posts, sum(n_quotes > 0) AS quoting_posts, "
        "min(year) AS first_year, max(year) AS last_year FROM posts "
        "WHERE author_id IS NOT NULL GROUP BY author_id", con).set_index("author_id")
    author_board = pd.read_sql(
        "SELECT author_id, board_id, count(*) AS n FROM posts "
        "WHERE author_id IS NOT NULL GROUP BY author_id, board_id", con)
    author_year = pd.read_sql(
        f"SELECT author_id, year, count(*) AS n FROM posts "
        f"WHERE author_id IS NOT NULL AND posted_at >= '{FIRST_DAY}' GROUP BY author_id, year", con)

    log("quote-header coverage scan of forum.db (headers with vs without message links)")
    cov = pd.read_sql(
        f"SELECT CAST(substr(posted_at, 1, 4) AS INT) AS year, "
        f"sum(quotes IS NOT NULL AND quotes <> '[]') AS posts_with_quote_header, "
        f"sum(quote_msg_ids IS NOT NULL AND quote_msg_ids <> '[]') AS posts_with_linked_quote, "
        f"sum(CASE WHEN quotes IS NOT NULL AND quotes <> '[]' THEN json_array_length(quotes) ELSE 0 END) AS quote_headers, "
        f"sum(CASE WHEN quote_msg_ids IS NOT NULL AND quote_msg_ids <> '[]' THEN json_array_length(quote_msg_ids) ELSE 0 END) AS linked_quotes "
        f"FROM f.posts WHERE is_ad = 0 AND posted_at >= '{FIRST_DAY}' GROUP BY year ORDER BY year", con
    ).set_index("year")
    cov["linked_header_share"] = cov.linked_quotes / cov.quote_headers

    log("loading quote edges")
    E = load_edges(con)
    n_pairs = len(E["src_post"])
    log(f"{n_pairs:,} distinct quote links; RSS {rss_mb():.0f} MB")
    archived = E["dt"] >= 0
    has_time = E["mi"] >= 0
    year = np.where(has_time, E["mi"] // 12, -1)
    known_authors = (E["sa"] >= 0) & (E["da"] >= 0)
    selfq = known_authors & (E["sa"] == E["da"])
    same_topic = archived & (E["st"] == E["dt"])
    cross_topic_same_board = archived & (E["st"] != E["dt"]) & (E["sb"] == E["db"])
    cross_board = archived & (E["sb"] != E["db"])
    nested = E["nested"]
    lag = E["lag"]
    neg_lag = archived & (lag < 0)
    lag_ok = archived & (lag >= 0) & has_time

    # ------------------------------------------------------------------ #
    # 1. Volume
    # ------------------------------------------------------------------ #
    log("1. volume")
    months = monthly.month.tolist()
    mi_of = {m: int(m[:4]) * 12 + int(m[5:]) - 1 for m in months}
    mi_min = min(mi_of.values())
    cnt = np.bincount(E["mi"][has_time] - mi_min, minlength=max(mi_of.values()) - mi_min + 1)
    monthly["quote_edges"] = [int(cnt[mi_of[m] - mi_min]) for m in months]
    monthly["quoting_share"] = monthly.quoting_posts / monthly.posts
    monthly["edges_per_100_posts"] = 100 * monthly.quote_edges / monthly.posts
    monthly.to_csv(out / "monthly_volume.csv", index=False)

    years = sorted(yearly_posts.index)
    rows = []
    for y in years:
        m = year == y
        ma = m & archived
        lo = lag[m & lag_ok]
        rows.append({
            "year": y,
            "posts": int(yearly_posts.loc[y, "posts"]),
            "quoting_posts": int(yearly_posts.loc[y, "quoting_posts"]),
            "quoting_share": yearly_posts.loc[y, "quoting_posts"] / yearly_posts.loc[y, "posts"],
            "quote_links": int(m.sum()),
            "links_dst_archived": int(ma.sum()),
            "self_quotes": int((m & selfq).sum()),
            "self_quote_share": (m & selfq).sum() / max((m & known_authors).sum(), 1),
            "same_topic_share": (m & same_topic).sum() / max(ma.sum(), 1),
            "cross_topic_same_board_share": (m & cross_topic_same_board).sum() / max(ma.sum(), 1),
            "cross_board_share": (m & cross_board).sum() / max(ma.sum(), 1),
            "nested_share": (m & nested).sum() / max(m.sum(), 1),
            "lag_median_h": np.median(lo) / 3600 if len(lo) else np.nan,
            "lag_p90_h": np.percentile(lo, 90) / 3600 if len(lo) else np.nan,
            "lag_p99_h": np.percentile(lo, 99) / 3600 if len(lo) else np.nan,
            "lag_within_1h_share": (lo <= 3600).mean() if len(lo) else np.nan,
            "lag_over_30d_share": (lo > 30 * 86400).mean() if len(lo) else np.nan,
            "linked_header_share": cov.linked_header_share.get(y, np.nan),
        })
    yearly_q = pd.DataFrame(rows)
    yearly_q.to_csv(out / "yearly_quote_stats.csv", index=False)
    cov.to_csv(out / "quote_header_coverage.csv")

    lo_all = lag[lag_ok]
    tot = {
        "raw_edges": raw_edges, "raw_selfref": raw_selfref,
        "duplicates": raw_edges - raw_selfref - n_pairs, "pairs": n_pairs,
        "dst_not_archived": int((~archived).sum()),
        "dst_archived_null_author": int((archived & (E["da"] < 0)).sum()),
        "src_null_author": int((E["sa"] < 0).sum()),
        "known_authors": int(known_authors.sum()),
        "self_quotes": int(selfq.sum()),
        "same_topic": int(same_topic.sum()), "cross_topic_same_board": int(cross_topic_same_board.sum()),
        "cross_board": int(cross_board.sum()), "archived": int(archived.sum()),
        "nested": int(nested.sum()), "neg_lag": int(neg_lag.sum()),
        "lag_median": float(np.median(lo_all)), "lag_p90": float(np.percentile(lo_all, 90)),
        "lag_p99": float(np.percentile(lo_all, 99)),
        "lag_1h": float((lo_all <= 3600).mean()), "lag_1d": float((lo_all <= 86400).mean()),
        "lag_30d": float((lo_all > 30 * 86400).mean()), "lag_n": int(len(lo_all)),
        "posts": int(yearly_posts.posts.sum()), "quoting_posts": int(yearly_posts.quoting_posts.sum()),
    }

    # figure: volume
    dates = pd.to_datetime(monthly.month + "-01")
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(11, 7), sharex=True)
    a1.semilogy(dates, monthly.posts, label="posts")
    a1.semilogy(dates, monthly.quote_edges, label="quote links (src post → dst post)")
    a1.semilogy(dates, monthly.quoting_posts, label="posts containing ≥1 linked quote", alpha=0.8)
    a1.set_ylabel("per month (log)")
    a1.legend(loc="lower center")
    a1.grid(alpha=0.3, which="both")
    peak = monthly.loc[monthly[monthly.posts >= SHARE_MIN_POSTS].quoting_share.idxmax()]
    a2.plot(dates, 100 * monthly.quoting_share, color="C3")
    a2.set_ylabel("% of posts that quote")
    a2.grid(alpha=0.3)
    a1.set_title(f"Quoting tracked post volume; the share of posts that quote peaked at "
                 f"{100 * peak.quoting_share:.0f}% ({peak.month}) "
                 f"vs {100 * tot['quoting_posts'] / tot['posts']:.0f}% overall")
    fig.tight_layout()
    fig.savefig(out / "volume_monthly.png", dpi=DPI)
    plt.close(fig)

    # figure: lag + scope
    yq = yearly_q[yearly_q.links_dst_archived > 0]
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(13, 4.8))
    a1.semilogy(yq.year, yq.lag_median_h * 60, marker="o", label="median")
    a1.semilogy(yq.year, yq.lag_p90_h * 60, marker="s", label="90th percentile")
    for v, lab in [(60, "1 hour"), (1440, "1 day"), (43200, "30 days")]:
        a1.axhline(v, color="grey", ls=":", lw=0.8)
        a1.text(yq.year.min(), v * 1.1, lab, fontsize=8, color="grey")
    a1.set_ylabel("minutes from quoted post to quoting post (log)")
    a1.set_xlabel("year of quoting post")
    a1.legend()
    a1.grid(alpha=0.3)
    a1.set_title("Quote reach-back: replies to recent posts, longer tail as the forum emptied")
    a2.plot(yq.year, 100 * (1 - yq.same_topic_share), marker="o", label="other topic (any board)")
    a2.plot(yq.year, 100 * yq.cross_board_share, marker="s", label="other board")
    a2.plot(yq.year, 100 * yq.self_quote_share, marker="^", label="self-quote (same author)")
    a2.set_ylabel("% of quote links")
    a2.set_xlabel("year of quoting post")
    a2.legend()
    a2.grid(alpha=0.3)
    a2.set_title("Quotes stay inside the thread")
    fig.tight_layout()
    fig.savefig(out / "quote_lag_and_scope_by_year.png", dpi=DPI)
    plt.close(fig)

    # ------------------------------------------------------------------ #
    # 2. Member graph
    # ------------------------------------------------------------------ #
    log("2. member graph")
    gmask = known_authors & ~selfq & ~nested
    pair_key = E["sa"][gmask] * 10_000_000 + E["da"][gmask]
    keys, w = np.unique(pair_key, return_counts=True)
    src_m, dst_m = keys // 10_000_000, keys % 10_000_000
    node_ids, inv = np.unique(np.concatenate([src_m, dst_m]), return_inverse=True)
    n = len(node_ids)
    si, di = inv[: len(keys)], inv[len(keys):]
    D = directed_metrics(si, di, w, n)
    A = D["A"]
    B = (A > 0)
    in_deg = np.asarray(B.sum(axis=0)).ravel()
    out_deg = np.asarray(B.sum(axis=1)).ravel()
    in_str = np.asarray(A.sum(axis=0)).ravel()
    out_str = np.asarray(A.sum(axis=1)).ravel()
    pr = pagerank(A)
    G = undirected_graph(A)
    core = nx.core_number(G)
    core_arr = np.array([core[i] for i in range(n)])
    clust_all, clust_n = mean_clustering(G, rng)
    log(f"member graph n={n:,} m={D['edges']:,}; RSS {rss_mb():.0f} MB")

    posters = len(authors)
    srt = np.sort(in_str)[::-1]
    g = {
        "n": n, "m": D["edges"], "weight": int(w.sum()), "posters": posters,
        "density": D["edges"] / (n * (n - 1)),
        "quoters": int((out_deg > 0).sum()), "quoted": int((in_deg > 0).sum()),
        "only_quoted": int(((out_deg == 0) & (in_deg > 0)).sum()),
        "only_quoting": int(((in_deg == 0) & (out_deg > 0)).sum()),
        "recip": D["reciprocity"], "w_recip": D["w_reciprocity"],
        "n_wcc": D["n_wcc"], "giant_wcc": D["giant_wcc"],
        "n_scc": D["n_scc"], "giant_scc": D["giant_scc"],
        "scc_singletons": int((D["scc_sizes"] == 1).sum()),
        "scc_2plus": int((D["scc_sizes"] >= 2).sum()),
        "max_core": int(core_arr.max()), "max_core_size": int((core_arr == core_arr.max()).sum()),
        "clust": clust_all, "clust_n": clust_n,
        "gini_in": gini(in_str[in_str > 0]), "gini_out": gini(out_str[out_str > 0]),
        "top1pct_in_share": srt[: max(1, n // 100)].sum() / srt.sum(),
        "top10pct_in_share": srt[: max(1, n // 10)].sum() / srt.sum(),
        "in_deg_median": float(np.median(in_deg[in_deg > 0])), "in_deg_max": int(in_deg.max()),
        "out_deg_median": float(np.median(out_deg[out_deg > 0])), "out_deg_max": int(out_deg.max()),
        "mean_deg": D["edges"] / n,
    }
    a_posts = authors.reindex(node_ids)
    mem = pd.DataFrame({
        "member_id": node_ids, "name": [names.get(int(i), "") for i in node_ids],
        "posts": a_posts.posts.fillna(0).astype(int).values,
        "first_year": a_posts.first_year.values, "last_year": a_posts.last_year.values,
        "quotes_received": in_str.astype(int), "distinct_quoters": in_deg,
        "quotes_made": out_str.astype(int), "distinct_quoted": out_deg,
        "pagerank": pr, "core_number": core_arr,
    })
    mem["received_per_post"] = mem.quotes_received / mem.posts.clip(lower=1)
    mem["made_per_post"] = mem.quotes_made / mem.posts.clip(lower=1)
    cols_top = ["member_id", "name", "posts", "first_year", "last_year"]

    def top(by: str, extra: list[str]) -> pd.DataFrame:
        t = mem.sort_values(by, ascending=False).head(TOP_N)[cols_top + extra].reset_index(drop=True)
        t.insert(0, "rank", range(1, len(t) + 1))
        return t

    top_quoted = top("quotes_received", ["quotes_received", "distinct_quoters", "received_per_post", "pagerank"])
    top_quoters = top("quotes_made", ["quotes_made", "distinct_quoted", "made_per_post"])
    top_pr = top("pagerank", ["pagerank", "quotes_received", "distinct_quoters", "core_number"])
    top_quoted.to_csv(out / "top_quoted_members.csv", index=False)
    top_quoters.to_csv(out / "top_quoters.csv", index=False)
    top_pr.to_csv(out / "pagerank_top25.csv", index=False)
    kdist = pd.Series(core_arr).value_counts().sort_index()
    kcore = pd.DataFrame({"k": kdist.index, "members_with_core_number_k": kdist.values})
    kcore["members_in_k_core"] = kcore.members_with_core_number_k[::-1].cumsum()[::-1].values
    kcore.to_csv(out / "kcore_distribution.csv", index=False)
    max_core_members = mem[mem.core_number == g["max_core"]]
    g["max_core_median_first"] = float(max_core_members.first_year.median())
    g["max_core_median_last"] = float(max_core_members.last_year.median())
    g["max_core_in_share"] = max_core_members.quotes_received.sum() / in_str.sum()

    fig, axs = plt.subplots(1, 2, figsize=(12, 4.8))
    ccdf(axs[0], in_deg, "in-degree (distinct quoters)")
    ccdf(axs[0], out_deg, "out-degree (distinct members quoted)")
    axs[0].set_xlabel("degree")
    ccdf(axs[1], in_str, "in-strength (quotes received)")
    ccdf(axs[1], out_str, "out-strength (quotes made)")
    axs[1].set_xlabel("strength (quote links)")
    for ax in axs:
        ax.set_ylabel("P(X ≥ x)")
        ax.grid(alpha=0.3, which="both")
        ax.legend()
    fig.suptitle(f"Heavy-tailed attention: top 1% of {n:,} members receive "
                 f"{100 * g['top1pct_in_share']:.0f}% of quotes (Gini of quotes received {g['gini_in']:.2f})")
    fig.tight_layout()
    fig.savefig(out / "degree_distributions.png", dpi=DPI)
    plt.close(fig)

    # ------------------------------------------------------------------ #
    # 3. Communities
    # ------------------------------------------------------------------ #
    log("3. Louvain communities")
    coo = A.tocoo()
    strength = in_str + out_str
    sweep, labels = [], {}
    for res in RESOLUTIONS:
        cs = sorted(nx.community.louvain_communities(G, weight="weight", seed=SEED, resolution=res),
                    key=len, reverse=True)
        lab = np.empty(n, dtype=np.int32)
        for c, members in enumerate(cs):
            lab[list(members)] = c
        same = lab[coo.row] == lab[coo.col]
        sweep.append({"resolution": res, "communities": len(cs),
                      "with_50plus_members": sum(len(c) >= 50 for c in cs), "largest": len(cs[0]),
                      "modularity": nx.community.modularity(G, cs, weight="weight"),
                      "intra_weight_share": coo.data[same].sum() / coo.data.sum()})
        labels[res] = lab
        log(f"   resolution {res}: {len(cs)} communities")
    sweep = pd.DataFrame(sweep)
    sweep.to_csv(out / "louvain_resolution_sweep.csv", index=False)
    del G
    mem["community"] = labels[1.0]
    mem["community_fine"] = labels[FINE_RESOLUTION]
    mem.sort_values(["community", "community_fine", "quotes_received"], ascending=[True, True, False]).to_csv(
        out / "member_metrics.csv", index=False)

    def year_q(row: pd.Series, q: float) -> int:
        c = row.cumsum() / row.sum()
        return int(c.index[np.searchsorted(c.values, q)])

    def describe(lab: np.ndarray) -> tuple[pd.DataFrame, pd.DataFrame]:
        k = int(lab.max()) + 1
        same = lab[coo.row] == lab[coo.col]
        internal_w = np.bincount(lab[coo.row][same], weights=coo.data[same], minlength=k)
        vol = np.bincount(lab, weights=strength, minlength=k)
        cm = pd.DataFrame({"member_id": node_ids, "c": lab})
        cb = author_board.merge(cm, left_on="author_id", right_on="member_id").pivot_table(
            index="c", columns="board_id", values="n", aggfunc="sum", fill_value=0)
        cb_share = cb.div(cb.sum(axis=1), axis=0)
        overall_board = cb.sum(axis=0) / cb.values.sum()
        cy = author_year.merge(cm, left_on="author_id", right_on="member_id").pivot_table(
            index="c", columns="year", values="n", aggfunc="sum", fill_value=0)
        rows_ = []
        for c in range(k):
            sub = mem[lab == c].sort_values("quotes_received", ascending=False)
            bshare = cb_share.loc[c].sort_values(ascending=False)
            top_b = [f"{boards.loc[b, 'name']} {100 * s:.0f}% (×{s / overall_board[b]:.1f})"
                     for b, s in bshare.head(3).items() if s > 0]
            lift = (bshare / overall_board)[bshare >= 0.05]
            db_ = lift.idxmax()
            distinct_b = f"{boards.loc[db_, 'name']} {100 * bshare[db_]:.0f}% (×{lift[db_]:.1f})"
            yrow = cy.loc[c]
            rows_.append({
                "community": c, "size": len(sub), "share_of_members": len(sub) / n,
                "posts": int(sub.posts.sum()), "quotes_received": int(sub.quotes_received.sum()),
                "internal_weight_share": 2 * internal_w[c] / vol[c] if vol[c] else np.nan,
                "dominant_boards": "; ".join(top_b), "distinctive_board": distinct_b,
                "year_p10": year_q(yrow, 0.10), "year_median": year_q(yrow, 0.5),
                "year_p90": year_q(yrow, 0.90), "peak_year": int(yrow.idxmax()),
                "top_members": ", ".join(f"{r['name']} ({r['quotes_received']:,})"
                                         for r in sub.head(6).to_dict("records")),
            })
        return pd.DataFrame(rows_), cb_share

    comm_df, cb_share = describe(labels[1.0])
    fine_df, cb_share_fine = describe(labels[FINE_RESOLUTION])
    comm_df.to_csv(out / "communities.csv", index=False)
    fine_df.to_csv(out / "communities_fine.csv", index=False)
    s1 = sweep.set_index("resolution")
    g["n_comms"] = int(s1.loc[1.0, "communities"])
    g["modularity"] = float(s1.loc[1.0, "modularity"])
    g["intra_share"] = float(s1.loc[1.0, "intra_weight_share"])
    g["comm_ge50"] = int(s1.loc[1.0, "with_50plus_members"])
    g["n_fine"] = int(s1.loc[FINE_RESOLUTION, "communities"])
    g["modularity_fine"] = float(s1.loc[FINE_RESOLUTION, "modularity"])
    g["fine_top8_share"] = fine_df["size"].head(N_COMMUNITIES).sum() / n

    # figure: board composition of the communities (resolution 1) and the 8 largest at FINE_RESOLUTION
    big = comm_df[comm_df["size"] >= 50]
    top8 = fine_df.head(N_COMMUNITIES)
    both = pd.concat([cb_share.loc[big.community], cb_share_fine.loc[top8.community]])
    main_boards = both.max(axis=0).sort_values(ascending=False).index[:9].tolist()
    cmap = plt.get_cmap("tab10")
    fig, axs = plt.subplots(2, 1, figsize=(12, 9), height_ratios=[len(big), len(top8)])
    for ax, df, share, title in [
            (axs[0], big, cb_share, f"resolution 1.0: {g['n_comms']} communities, modularity "
                                    f"{g['modularity']:.3f} (communities with ≥50 members)"),
            (axs[1], top8, cb_share_fine, f"resolution {FINE_RESOLUTION}: {g['n_fine']} communities, modularity "
                                          f"{g['modularity_fine']:.3f} ({N_COMMUNITIES} largest)")]:
        plot = share.loc[df.community, main_boards].copy()
        plot["other"] = 1 - plot.sum(axis=1)
        left = np.zeros(len(plot))
        for i, b in enumerate(plot.columns):
            ax.barh(range(len(plot)), 100 * plot[b].values, left=left,
                    color=cmap(i) if b != "other" else "lightgrey",
                    label=boards.loc[b, "name"] if b != "other" else "other boards")
            left += 100 * plot[b].values
        ax.set_yticks(range(len(plot)))
        ax.set_yticklabels([f"C{r['community']}: {r['size']:,} members, posts {r['year_p10']}–{r['year_p90']}"
                            for r in df.to_dict("records")], fontsize=9)
        ax.invert_yaxis()
        ax.set_xlim(0, 100)
        ax.set_title(title, fontsize=10)
    axs[1].set_xlabel("% of community members' posts, by board (years: 10th–90th percentile of their posts)")
    axs[1].legend(ncol=5, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.18))
    fig.suptitle("Louvain communities of the quote graph are cohorts of an era, then board cultures")
    fig.tight_layout()
    fig.savefig(out / "communities_boards.png", dpi=DPI)
    plt.close(fig)

    # ------------------------------------------------------------------ #
    # 4. Yearly graphs
    # ------------------------------------------------------------------ #
    log("4. yearly graphs")
    U = load_unlinked(Path(args.unlinked), E["src_post"], E["dst_post"])
    ysrc, ydst, yyear = E["sa"][gmask], E["da"][gmask], year[gmask]
    y_unl = np.zeros(len(ysrc), dtype=bool)
    if U is not None:
        log(f"   + {U['added']:,} matched unlinked quote links from {args.unlinked}")
        ysrc = np.concatenate([ysrc, U["sa"]])
        ydst = np.concatenate([ydst, U["da"]])
        yyear = np.concatenate([yyear, U["year"]])
        y_unl = np.concatenate([y_unl, np.ones(U["added"], dtype=bool)])
    else:
        log(f"   {args.unlinked} not found: linked quotes only")
    posts_by_year = {y: g_.n.to_numpy() for y, g_ in author_year.groupby("year")}
    yrows = []
    for y in years:
        m = yyear == y
        if not m.any():
            continue
        k, wy = np.unique(ysrc[m] * 10_000_000 + ydst[m], return_counts=True)
        s_, d_ = k // 10_000_000, k % 10_000_000
        ids, iv = np.unique(np.concatenate([s_, d_]), return_inverse=True)
        ny = len(ids)
        Dy = directed_metrics(iv[: len(k)], iv[len(k):], wy, ny)
        Gy = undirected_graph(Dy["A"])
        cl, cln = mean_clustering(Gy, rng)
        recv = np.asarray(Dy["A"].sum(axis=0)).ravel()
        recv = recv[recv > 0]
        pc = posts_by_year[y]
        p_share, p_k = top1_share(pc, float(yearly_posts.loc[y, "posts"]))
        q_share, q_k = top1_share(recv)
        yrows.append({
            "year": y, "posts": int(yearly_posts.loc[y, "posts"]),
            "active_members": int(yearly_posts.loc[y, "active_members"]), "nodes": ny,
            "node_share_of_active": ny / yearly_posts.loc[y, "active_members"],
            "edges": Dy["edges"], "quote_links": int(wy.sum()), "unlinked_links": int(y_unl[m].sum()),
            "density": Dy["edges"] / (ny * (ny - 1)) if ny > 1 else np.nan,
            "mean_degree": Dy["edges"] / ny,
            "giant_wcc_share": Dy["giant_wcc"] / ny, "giant_scc_share": Dy["giant_scc"] / ny,
            "mean_clustering": cl, "clustering_nodes": cln,
            "reciprocity": Dy["reciprocity"], "w_reciprocity": Dy["w_reciprocity"],
            "top1pct_posters": p_k, "top1pct_posts_share": p_share, "gini_posts": gini(pc),
            "quoted_members": len(recv), "top1pct_quoted": q_k, "top1pct_quotes_received_share": q_share,
            "gini_quotes_received": gini(recv),
        })
        del Gy, Dy
    ynet = pd.DataFrame(yrows)
    ynet.to_csv(out / "yearly_network.csv", index=False)
    unl = {"present": U is not None, "path": args.unlinked}
    if U is not None:
        unl.update({k_: U[k_] for k_ in ("rows", "matched", "added", "dup_linked")})
        unl["share_of_links"] = ynet.unlinked_links.sum() / ynet.quote_links.sum()
        unl["max_year_share"] = (ynet.unlinked_links / ynet.quote_links).max()
        unl["max_year"] = int(ynet.loc[(ynet.unlinked_links / ynet.quote_links).idxmax(), "year"])

    fig, axs = plt.subplots(1, 3, figsize=(15, 4.6))
    axs[0].semilogy(ynet.year, ynet.active_members, marker="o", label="active posters (members with a post)")
    axs[0].semilogy(ynet.year, ynet.nodes, marker="s", label="quote-graph members")
    axs[0].semilogy(ynet.year, ynet.quoted_members, marker="^", label="members quoted at least once")
    axs[0].set_title("people per year (log)")
    axs[1].plot(ynet.year, 100 * ynet.top1pct_posts_share, marker="o", label="posts written by top 1% of posters")
    axs[1].plot(ynet.year, 100 * ynet.top1pct_quotes_received_share, marker="s",
                label="quotes received by top 1% of quoted members")
    axs[1].set_ylabel("%")
    axs[1].set_title("share held by the top 1%")
    axs[2].plot(ynet.year, ynet.gini_posts, marker="o", label="posts per poster")
    axs[2].plot(ynet.year, ynet.gini_quotes_received, marker="s", label="quotes received per quoted member")
    axs[2].set_title("Gini coefficient")
    for ax in axs:
        ax.grid(alpha=0.3, which="both")
        ax.set_xlabel("year")
        ax.legend(fontsize=8)
    pk_a = ynet.loc[ynet.active_members.idxmax()]
    last_a = ynet.iloc[-1]
    fig.suptitle(f"Top 1% of posters wrote {100 * pk_a.top1pct_posts_share:.0f}% of posts in {int(pk_a.year)} "
                 f"({int(pk_a.active_members):,} active) and {100 * last_a.top1pct_posts_share:.0f}% in "
                 f"{int(last_a.year)} ({int(last_a.active_members):,} active); top 1% of quoted members received "
                 f"{100 * pk_a.top1pct_quotes_received_share:.0f}% → {100 * last_a.top1pct_quotes_received_share:.0f}%"
                 f" of quotes")
    fig.tight_layout()
    fig.savefig(out / "top1pct_shares.png", dpi=DPI)
    plt.close(fig)

    fig, axs = plt.subplots(2, 3, figsize=(14, 7.5))
    axs = axs.ravel()
    axs[0].semilogy(ynet.year, ynet.nodes, marker="o", label="members (nodes)")
    axs[0].semilogy(ynet.year, ynet.edges, marker="s", label="member pairs (edges)")
    axs[0].semilogy(ynet.year, ynet.quote_links, marker="^", label="quote links")
    axs[0].legend(fontsize=8)
    axs[0].set_title("size (log)")
    axs[1].semilogy(ynet.year, ynet.density, marker="o")
    axs[1].set_title("density (directed, log)")
    axs[2].plot(ynet.year, 100 * ynet.giant_wcc_share, marker="o", label="giant weak component")
    axs[2].plot(ynet.year, 100 * ynet.giant_scc_share, marker="s", label="giant strong component")
    axs[2].plot(ynet.year, 100 * ynet.node_share_of_active, marker="^", label="posters in graph")
    axs[2].legend(fontsize=8)
    axs[2].set_title("% of nodes")
    axs[3].plot(ynet.year, ynet.mean_clustering, marker="o")
    axs[3].set_title("mean clustering (undirected)")
    axs[4].plot(ynet.year, ynet.reciprocity, marker="o", label="unweighted")
    axs[4].plot(ynet.year, ynet.w_reciprocity, marker="s", label="weighted")
    axs[4].legend(fontsize=8)
    axs[4].set_title("reciprocity")
    axs[5].plot(ynet.year, ynet.mean_degree, marker="o")
    axs[5].set_title("mean out-degree (edges / nodes)")
    for ax in axs:
        ax.grid(alpha=0.3, which="both")
        ax.set_xlabel("year")
    pk = ynet.loc[ynet.nodes.idxmax()]
    last = ynet.iloc[-1]
    fig.suptitle(f"The quote network shrank from {int(pk.nodes):,} members / {int(pk.edges):,} pairs "
                 f"({int(pk.year)}) to {int(last.nodes):,} / {int(last.edges):,} ({int(last.year)}); "
                 f"it stayed one giant component while mean degree fell {pk.mean_degree:.0f} → "
                 f"{last.mean_degree:.0f}")
    fig.tight_layout()
    fig.savefig(out / "yearly_network.png", dpi=DPI)
    plt.close(fig)

    # ------------------------------------------------------------------ #
    # 5. Board-to-board flow
    # ------------------------------------------------------------------ #
    log("5. board flow")
    order = boards.sort_values(["category", "id"]).index.tolist()
    pos = {b: i for i, b in enumerate(order)}
    sb = np.array([pos[b] for b in E["sb"][cross_board]])
    db = np.array([pos[b] for b in E["db"][cross_board]])
    M = np.zeros((len(order), len(order)), dtype=np.int64)
    np.add.at(M, (sb, db), 1)
    blabels = [f"{boards.loc[b, 'name']} [{boards.loc[b, 'category']}]" for b in order]
    flow = pd.DataFrame(M, index=blabels, columns=[boards.loc[b, "name"] for b in order])
    flow.index.name = "quoting board \\ quoted board"
    flow.to_csv(out / "board_flow_matrix.csv")
    fl = [(boards.loc[order[i], "name"], boards.loc[order[j], "name"], int(M[i, j]))
          for i in range(len(order)) for j in range(len(order)) if M[i, j] > 0]
    flow_long = pd.DataFrame(fl, columns=["src_board", "dst_board", "quote_links"]).sort_values(
        "quote_links", ascending=False)
    flow_long["share_of_cross_board"] = flow_long.quote_links / M.sum()
    flow_long.to_csv(out / "board_flow_pairs.csv", index=False)
    # per-board share of quote links leaving the board
    bstats = []
    for b in order:
        s = archived & (E["sb"] == b)
        bstats.append({"board": boards.loc[b, "name"], "quote_links": int(s.sum()),
                       "to_other_board": int((s & cross_board).sum()),
                       "to_other_topic": int((s & ~same_topic).sum()),
                       "from_other_board": int((cross_board & (E["db"] == b)).sum())})
    bstats = pd.DataFrame(bstats)
    bstats["other_board_share"] = bstats.to_other_board / bstats.quote_links.clip(lower=1)
    bstats["other_topic_share"] = bstats.to_other_topic / bstats.quote_links.clip(lower=1)
    bstats.to_csv(out / "board_outflow.csv", index=False)

    fig, ax = plt.subplots(figsize=(12, 10))
    Mm = np.ma.masked_equal(M, 0)
    im = ax.imshow(Mm, cmap="viridis", norm=LogNorm(vmin=1, vmax=M.max()))
    ax.set_xticks(range(len(order)))
    ax.set_xticklabels([boards.loc[b, "name"] for b in order], rotation=60, ha="right", fontsize=8)
    ax.set_yticks(range(len(order)))
    ax.set_yticklabels(blabels, fontsize=8)
    for i in range(len(order)):
        for j in range(len(order)):
            if M[i, j] >= 100:
                ax.text(j, i, f"{M[i, j]:,}", ha="center", va="center", fontsize=6,
                        color="white" if M[i, j] < M.max() ** 0.6 else "black")
    ax.set_xlabel("quoted post's board")
    ax.set_ylabel("quoting post's board")
    fig.colorbar(im, ax=ax, label="cross-board quote links (log)", shrink=0.8)
    tf = flow_long.iloc[0]
    ax.set_title(f"Cross-board quotes ({M.sum():,} links, {100 * M.sum() / tot['archived']:.2f}% of all): "
                 f"largest flow {tf.src_board} → {tf.dst_board} ({tf.quote_links:,})")
    fig.tight_layout()
    fig.savefig(out / "board_flow_heatmap.png", dpi=DPI)
    plt.close(fig)

    runtime = time.time() - t0
    peak_rss = rss_mb()
    log(f"done in {runtime:.0f}s, peak RSS {peak_rss:.0f} MB")
    write_report(out, tot, yearly_q, cov, g, top_quoted, top_quoters, top_pr, comm_df, fine_df, sweep, ynet,
                 flow_long, bstats, monthly, runtime, peak_rss, unl)


def write_report(out, tot, yq, cov, g, top_quoted, top_quoters, top_pr, comm, fine, sweep, ynet,
                 flow_long, bstats, monthly, runtime, peak_rss, unl) -> None:
    pct = lambda x: f"{100 * x:.1f}%"  # noqa: E731
    pk_m = monthly.loc[monthly.quote_edges.idxmax()]
    pk_ys = yq.loc[yq[yq.posts >= 12 * SHARE_MIN_POSTS].quoting_share.idxmax()]
    pk_y = ynet.loc[ynet.nodes.idxmax()]
    last = ynet.iloc[-1]
    after = ynet[ynet.year >= pk_y.year]
    cl_pk = ynet.loc[ynet.mean_clustering.idxmax()]
    cl_min = after.loc[after.mean_clustering.idxmin()]
    rc_pk = ynet.loc[ynet.reciprocity.idxmax()]
    rc_min = after.loc[after.reciprocity.idxmin()]
    big_y = yq[yq.quote_links >= 10_000]
    lag_min = big_y.loc[big_y.lag_median_h.idxmin()]
    sq_max = big_y.loc[big_y.self_quote_share.idxmax()]
    ly = yq.iloc[-1]
    cov_all = cov.linked_quotes.sum() / cov.quote_headers.sum()
    cov_min = cov.loc[cov.linked_header_share.idxmin()]
    pr_only = top_pr[~top_pr.member_id.isin(top_quoted.member_id)]
    big_c = comm[comm["size"] >= 50]
    top_src = flow_long.groupby("src_board").quote_links.sum().sort_values(ascending=False)
    L = []
    w = L.append
    w("# The quote network of the Blockland Forums\n")
    w("An edge *src → dst* means post *src* contains an SMF quote header that links to post *dst*. "
      "Source: `data/derived/core.db` `quote_edges` (real posts only, ad rows excluded), with boards and "
      "member names from `data/forum.db` (read-only). Generated by `analysis/quote_network.py`.\n")
    w("## Key findings\n")
    w(f"- **Quoting is a core reply mechanic.** {tot['quoting_posts']:,} of {tot['posts']:,} posts "
      f"({pct(tot['quoting_posts'] / tot['posts'])}) contain at least one linked quote. The share rose from "
      f"{pct(yq.iloc[0].quoting_share)} in {int(yq.iloc[0].year)} to {pct(pk_ys.quoting_share)} in "
      f"{int(pk_ys.year)} (years with ≥{12 * SHARE_MIN_POSTS:,} posts); since then the yearly share has ranged "
      f"{pct(yq[yq.year > pk_ys.year].quoting_share.min())}–{pct(yq[yq.year > pk_ys.year].quoting_share.max())} "
      f"({pct(ly.quoting_share)} in {int(ly.year)}). "
      f"Quote links peaked at {int(pk_m.quote_edges):,} in {pk_m.month} "
      f"({pk_m.edges_per_100_posts:.1f} per 100 posts).")
    w(f"- **Quotes are replies inside the same thread.** {pct(tot['same_topic'] / tot['archived'])} of links "
      f"to archived posts stay in the same topic; {pct(tot['cross_topic_same_board'] / tot['archived'])} "
      f"point to another topic on the same board and {pct(tot['cross_board'] / tot['archived'])} to another "
      f"board. Self-quotes are {pct(tot['self_quotes'] / tot['known_authors'])} of links between known authors "
      f"(highest {pct(sq_max.self_quote_share)} in {int(sq_max.year)}).")
    w(f"- **Quotes reach back minutes, not days.** Median lag from quoted to quoting post is "
      f"{fmt_dur(tot['lag_median'])}, p90 {fmt_dur(tot['lag_p90'])}; {pct(tot['lag_1h'])} of quotes answer "
      f"a post less than an hour old. The busiest years were the fastest (median {fmt_dur(lag_min.lag_median_h * 3600)}, "
      f"p90 {fmt_dur(lag_min.lag_p90_h * 3600)} in {int(lag_min.year)}); by {int(ly.year)} the median was "
      f"{fmt_dur(ly.lag_median_h * 3600)} and the p90 {fmt_dur(ly.lag_p90_h * 3600)}.")
    w(f"- **Attention is concentrated.** The member graph has {g['n']:,} members and {g['m']:,} directed "
      f"member pairs carrying {g['weight']:,} quote links. The top 1% of members receive "
      f"{pct(g['top1pct_in_share'])} of all quotes, the top 10% receive {pct(g['top10pct_in_share'])} "
      f"(Gini {g['gini_in']:.3f}). The most-quoted member is {top_quoted.iloc[0]['name']} "
      f"({top_quoted.iloc[0].quotes_received:,} quotes from {top_quoted.iloc[0].distinct_quoters:,} members); "
      f"the top quoter is {top_quoters.iloc[0]['name']} ({top_quoters.iloc[0].quotes_made:,} quotes). "
      f"Heavy quoters and heavily quoted members are largely the same people: "
      f"{len(set(top_quoted.member_id) & set(top_quoters.member_id))} names appear in both top-{TOP_N} lists.")
    w(f"- **PageRank adds people who are quoted by the well-connected.** {len(pr_only)} of the PageRank "
      f"top {TOP_N} are not among the {TOP_N} most-quoted: "
      + ", ".join(f"{r['name']} (#{r['rank']}, {r['posts']:,} posts, {r['quotes_received']:,} quotes received)"
                  for r in pr_only.to_dict("records")) + ".")
    w(f"- **One connected conversation with a huge dense core.** The giant weak component holds "
      f"{pct(g['giant_wcc'] / g['n'])} of members and the giant strong component {pct(g['giant_scc'] / g['n'])}; "
      f"reciprocity is {g['recip']:.3f} (share of member pairs quoted in both directions) and "
      f"{g['w_recip']:.3f} weighted. The innermost k-core (k = {g['max_core']}) has {g['max_core_size']:,} "
      f"members ({pct(g['max_core_size'] / g['n'])}) who receive {pct(g['max_core_in_share'])} of all quotes.")
    w(f"- **Communities are cohorts of an era first, board cultures second.** Louvain (resolution 1.0) finds "
      f"{g['n_comms']:,} communities (modularity {g['modularity']:.3f}), {g['comm_ge50']} with ≥50 members, "
      f"whose posts cluster in successive periods: "
      + "; ".join(f"C{r['community']} {r['size']:,} members, {r['year_p10']}–{r['year_p90']}"
                  for r in big_c.to_dict("records"))
      + f". At resolution {FINE_RESOLUTION} ({g['n_fine']} communities, modularity {g['modularity_fine']:.3f}) "
      f"the {N_COMMUNITIES} largest ({pct(g['fine_top8_share'])} of members) also separate by board "
      f"(most over-represented board with ≥5% of the members' posts): "
      + "; ".join(f"C{r['community']} {r['year_p10']}–{r['year_p90']}, {r['distinctive_board']}"
                  for r in fine.head(N_COMMUNITIES).to_dict("records")) + ".")
    w(f"- **The network shrank but stayed one piece.** The yearly graph peaked at {int(pk_y.nodes):,} members and "
      f"{int(pk_y.edges):,} pairs in {int(pk_y.year)}; in {int(last.year)} it had {int(last.nodes):,} members and "
      f"{int(last.edges):,} pairs. Every year's graph has a giant weak component of ≥"
      f"{pct(ynet.giant_wcc_share.min())} of its nodes. Mean out-degree fell from {pk_y.mean_degree:.1f} to "
      f"{last.mean_degree:.1f} while density rose from {pk_y.density:.2e} to {last.density:.2e} (smaller graph). "
      f"Mean clustering peaked at {cl_pk.mean_clustering:.3f} ({int(cl_pk.year)}) and fell to "
      f"{cl_min.mean_clustering:.3f} ({int(cl_min.year)}); reciprocity peaked at {rc_pk.reciprocity:.3f} "
      f"({int(rc_pk.year)}), fell to {rc_min.reciprocity:.3f} ({int(rc_min.year)}) and was "
      f"{last.reciprocity:.3f} in {int(last.year)}.")
    pk_a = ynet.loc[ynet.active_members.idxmax()]
    big_a = ynet[ynet.active_members >= 1000]
    ps_lo, ps_hi = big_a.loc[big_a.top1pct_posts_share.idxmin()], big_a.loc[big_a.top1pct_posts_share.idxmax()]
    qs_lo = big_a.loc[big_a.top1pct_quotes_received_share.idxmin()]
    qs_hi = big_a.loc[big_a.top1pct_quotes_received_share.idxmax()]
    w(f"- **What share came from the top 1%.** In {int(pk_a.year)}, the year with most active posters "
      f"({int(pk_a.active_members):,}), the top 1% ({int(pk_a.top1pct_posters):,} posters) wrote "
      f"{pct(pk_a.top1pct_posts_share)} of posts and the top 1% of quoted members ({int(pk_a.top1pct_quoted):,} "
      f"of {int(pk_a.quoted_members):,}) received {pct(pk_a.top1pct_quotes_received_share)} of quotes. In "
      f"{int(last.year)} ({int(last.active_members):,} active posters) the top 1% ({int(last.top1pct_posters):,}) "
      f"wrote {pct(last.top1pct_posts_share)} and the top 1% of quoted members ({int(last.top1pct_quoted):,}) "
      f"received {pct(last.top1pct_quotes_received_share)}. In years with ≥1,000 active posters the posts share "
      f"ranged {pct(ps_lo.top1pct_posts_share)} ({int(ps_lo.year)}) to {pct(ps_hi.top1pct_posts_share)} "
      f"({int(ps_hi.year)}) and the quotes-received share {pct(qs_lo.top1pct_quotes_received_share)} "
      f"({int(qs_lo.year)}) to {pct(qs_hi.top1pct_quotes_received_share)} ({int(qs_hi.year)}). Gini of posts per "
      f"poster: {pk_a.gini_posts:.3f} ({int(pk_a.year)}) vs {last.gini_posts:.3f} ({int(last.year)}); of quotes "
      f"received: {pk_a.gini_quotes_received:.3f} vs {last.gini_quotes_received:.3f}."
      + (f" Yearly graphs include {unl['added']:,} unlinked quote headers matched to a post by author and time "
         f"({100 * unl['share_of_links']:.3f}% of yearly-graph links)." if unl["present"] else
         " Yearly graphs use linked quotes only (`unlinked_quotes.db` not found)."))
    tf = flow_long.head(3)
    w(f"- **Cross-board quoting is rare and runs through {top_src.index[0]}.** {tot['cross_board']:,} links "
      f"({pct(tot['cross_board'] / tot['archived'])}) cross boards; {top_src.index[0]} is the source of "
      f"{pct(top_src.iloc[0] / top_src.sum())} of them. Largest flows: " + "; ".join(
        f"{r['src_board']} → {r['dst_board']} {r['quote_links']:,}" for r in tf.to_dict("records")) + ".\n")

    w("## Method and data caveats\n")
    w(f"- `quote_edges` has {tot['raw_edges']:,} rows. Dropped: {tot['raw_selfref']:,} rows where a post links "
      f"to itself, and {tot['duplicates']:,} repeat links (the same post quoting the same post twice). Unit of "
      f"analysis: {tot['pairs']:,} distinct (quoting post, quoted post) links.")
    w(f"- {tot['dst_not_archived']:,} links point to posts not in the archive (deleted or not crawled); they count "
      f"for volume but have no board/topic/lag/author. {tot['dst_archived_null_author']:,} more point to "
      f"guest/deleted-author posts and {tot['src_null_author']:,} come from such posts.")
    w(f"- Nested quotes: the scraper records every quote header in a post, including quotes inside quotes. A "
      f"link src → A is flagged *nested* when src also quotes some post B that itself quotes A. "
      f"{tot['nested']:,} links ({pct(tot['nested'] / tot['pairs'])}) are flagged; they count for volume but are "
      f"excluded from the member graphs, so an edge means a member quoted someone directly.")
    w(f"- Only quote headers carrying a message link are edges of the all-time graph. {pct(cov_all)} of all quote "
      f"headers in archived posts carry a link (lowest {pct(cov_min.linked_header_share)} in "
      f"{int(cov_min.name)}; `quote_header_coverage.csv`), so the network covers nearly all quoting, slightly "
      f"less in the first years.")
    if unl["present"]:
        w(f"- Yearly graphs (section 4) add unlinked quote headers matched to an archived post by author name and "
          f"timestamp (`{unl['path']}`, `analysis/unlinked_quotes.py`): {unl['rows']:,} unlinked headers, "
          f"{unl['matched']:,} matched to a post; {unl['added']:,} are top-level quotes between known distinct "
          f"authors not already linked ({unl['dup_linked']:,} duplicates of a linked pair dropped). They are "
          f"{100 * unl['share_of_links']:.3f}% of yearly-graph links, at most {pct(unl['max_year_share'])} "
          f"({unl['max_year']}).")
    else:
        w(f"- `{unl['path']}` not found: yearly graphs use linked quotes only.")
    w(f"- Lag = quoting post time − quoted post time (forum-local timestamps). {tot['neg_lag']:,} links where the "
      f"quoted post is *later* than the quoting post (clock bugs, merged topics) are excluded from lag statistics; "
      f"{tot['lag_n']:,} links remain. Year = year of the quoting post; posts dated before {FIRST_DAY} are "
      f"excluded from time series.")
    w("- Board = the board where the post sits now (after topic moves). Archive coverage is 98.8% of the forum's "
      "own post counter; 2005 covers Oct–Dec only and 2026 runs to the crawl date.")
    w(f"- Member graph: directed, weighted by number of quote links, self-loops and unknown authors removed. "
      f"Degree = distinct partners; strength = quote links. PageRank: α = 0.85 on the weighted graph. k-core and "
      f"clustering use the undirected simple graph. Mean clustering is computed on a random sample of "
      f"{CLUSTER_SAMPLE:,} nodes when a graph is larger (seed {SEED}). Louvain: "
      f"`networkx.community.louvain_communities(weight='weight', seed={SEED}, resolution=r)` on the undirected "
      f"graph whose weight is the sum of both directions, for r in {RESOLUTIONS}.\n")

    w("## 1. Volume\n")
    w("![volume](volume_monthly.png)\n")
    w(f"Peak month for quote links: {pk_m.month} with {int(pk_m.quote_edges):,} links over "
      f"{int(pk_m.posts):,} posts ({pk_m.edges_per_100_posts:.1f} links per 100 posts). "
      f"Overall {tot['pairs']:,} links over {tot['posts']:,} posts. Monthly series: `monthly_volume.csv`.\n")
    w("![lag and scope](quote_lag_and_scope_by_year.png)\n")
    t = yq[["year", "posts", "quoting_share", "quote_links", "self_quote_share", "same_topic_share",
            "cross_topic_same_board_share", "cross_board_share", "lag_median_h", "lag_p90_h",
            "lag_within_1h_share", "lag_over_30d_share", "linked_header_share"]].copy()
    w(md_table(t, {"year": "{}", "quoting_share": "{:.1%}", "self_quote_share": "{:.2%}",
                   "same_topic_share": "{:.2%}", "cross_topic_same_board_share": "{:.2%}",
                   "cross_board_share": "{:.2%}", "lag_median_h": "{:.2f}", "lag_p90_h": "{:.1f}",
                   "lag_within_1h_share": "{:.1%}", "lag_over_30d_share": "{:.1%}",
                   "linked_header_share": "{:.1%}"}))
    w("\nLag columns in hours. Shares of scope are of links to archived posts. Full table: "
      "`yearly_quote_stats.csv`.\n")
    w(f"Totals: self-quotes {tot['self_quotes']:,} ({pct(tot['self_quotes'] / tot['known_authors'])}); same topic "
      f"{tot['same_topic']:,}; other topic same board {tot['cross_topic_same_board']:,}; other board "
      f"{tot['cross_board']:,}. Lag overall: median {fmt_dur(tot['lag_median'])}, p90 {fmt_dur(tot['lag_p90'])}, "
      f"p99 {fmt_dur(tot['lag_p99'])}; {pct(tot['lag_1d'])} within a day, {pct(tot['lag_30d'])} older than 30 days.\n")

    w("## 2. Member graph\n")
    w(f"- {g['n']:,} members (of {g['posters']:,} members with any archived post), {g['m']:,} directed edges, "
      f"{g['weight']:,} quote links; density {g['density']:.2e}, mean out-degree {g['mean_deg']:.1f}.")
    w(f"- {g['quoters']:,} members quote someone, {g['quoted']:,} are quoted; {g['only_quoted']:,} were quoted "
      f"but never quoted anyone, {g['only_quoting']:,} quoted but were never quoted.")
    w(f"- In-degree (distinct quoters): median {g['in_deg_median']:.0f}, max {g['in_deg_max']:,}. Out-degree: "
      f"median {g['out_deg_median']:.0f}, max {g['out_deg_max']:,}. Gini of quotes received {g['gini_in']:.3f}, "
      f"of quotes made {g['gini_out']:.3f}.")
    w(f"- Reciprocity {g['recip']:.3f} (unweighted), {g['w_recip']:.3f} (weighted: Σ min(w_ij, w_ji) / Σ w).")
    w(f"- Weakly connected components: {g['n_wcc']:,}, giant {g['giant_wcc']:,} ({pct(g['giant_wcc'] / g['n'])}). "
      f"Strongly connected components: {g['n_scc']:,} ({g['scc_2plus']:,} with ≥2 members, "
      f"{g['scc_singletons']:,} singletons), giant {g['giant_scc']:,} ({pct(g['giant_scc'] / g['n'])}).")
    w(f"- k-core: max core number {g['max_core']} with {g['max_core_size']:,} members (median first/last post "
      f"year {g['max_core_median_first']:.0f}/{g['max_core_median_last']:.0f}); they receive "
      f"{pct(g['max_core_in_share'])} of all quotes. Distribution: `kcore_distribution.csv`.")
    w(f"- Mean clustering (undirected, {g['clust_n']:,} sampled nodes): {g['clust']:.3f}.\n")
    w("![degrees](degree_distributions.png)\n")
    w("The complementary CDFs bend downward on log-log axes, with a cut-off around 10³ partners and 10⁴ quote "
      "links: heavy-tailed (a few hundred members carry most of the conversation) but not a clean power law, as "
      "expected when the number of possible partners is bounded by who was active at the same time.\n")
    w("### Most-quoted members (`top_quoted_members.csv`)\n")
    w(md_table(top_quoted.drop(columns=["pagerank"]), {"first_year": "{:.0f}", "last_year": "{:.0f}",
                                                         "received_per_post": "{:.2f}", "rank": "{}",
                                                         "member_id": "{}"}))
    w("\n### Top quoters (`top_quoters.csv`)\n")
    w(md_table(top_quoters, {"first_year": "{:.0f}", "last_year": "{:.0f}", "made_per_post": "{:.2f}",
                             "rank": "{}", "member_id": "{}"}))
    w("\n### PageRank top 25 (`pagerank_top25.csv`)\n")
    w(md_table(top_pr, {"first_year": "{:.0f}", "last_year": "{:.0f}", "pagerank": "{:.5f}", "rank": "{}",
                        "member_id": "{}"}))
    ov = len(set(top_pr.member_id) & set(top_quoted.member_id))
    w(f"\n{ov} of the PageRank top 25 are also in the most-quoted top 25.\n")

    w("## 3. Communities\n")
    w("Resolution sweep (`louvain_resolution_sweep.csv`; modularity is the standard one, resolution 1):\n")
    w(md_table(sweep, {"resolution": "{:.1f}", "modularity": "{:.3f}", "intra_weight_share": "{:.1%}"}))
    w(f"\nAt the standard resolution Louvain finds {g['n_comms']:,} communities (modularity "
      f"{g['modularity']:.3f}), only {g['comm_ge50']} with ≥50 members; {pct(g['intra_share'])} of quote weight "
      f"falls inside communities. To describe {N_COMMUNITIES} communities the finer partition at resolution "
      f"{FINE_RESOLUTION} is also shown. Board shares are of the members' posts; (×L) is the lift over the "
      f"board's share among all graph members' posts. Years are the 10th/50th/90th percentiles of the members' "
      f"post dates. Internal share = fraction of the members' quote strength (in + out) that stays inside the "
      f"community. Top members by quotes received (count).\n")
    w("![communities](communities_boards.png)\n")
    cols = ["community", "size", "share_of_members", "internal_weight_share", "dominant_boards",
            "distinctive_board", "year_p10", "year_median", "year_p90", "top_members"]
    cf = {"community": "C{}", "share_of_members": "{:.1%}", "internal_weight_share": "{:.1%}",
          "year_p10": "{}", "year_median": "{}", "year_p90": "{}"}
    w("### Resolution 1.0 (`communities.csv`)\n")
    w(md_table(big_c[cols], cf))
    w(f"\n### Resolution {FINE_RESOLUTION}: {N_COMMUNITIES} largest (`communities_fine.csv`)\n")
    w(md_table(fine.head(N_COMMUNITIES)[cols], cf))
    w("\nPer-member metrics with both community labels: `member_metrics.csv`.\n")

    w("## 4. How the network shrank\n")
    w("![yearly](yearly_network.png)\n")
    w("![top 1%](top1pct_shares.png)\n")
    w("Structure (`unlinked_links` = matched unlinked quotes included in `quote_links`):\n")
    w(md_table(ynet[["year", "active_members", "nodes", "node_share_of_active", "edges", "quote_links",
                     "unlinked_links", "density", "mean_degree", "giant_wcc_share", "giant_scc_share",
                     "mean_clustering", "reciprocity"]],
               {"year": "{}", "node_share_of_active": "{:.1%}", "density": "{:.2e}", "mean_degree": "{:.1f}",
                "giant_wcc_share": "{:.1%}", "giant_scc_share": "{:.1%}", "mean_clustering": "{:.3f}",
                "reciprocity": "{:.3f}"}))
    w("\nConcentration:\n")
    w(md_table(ynet[["year", "posts", "active_members", "top1pct_posters", "top1pct_posts_share", "gini_posts",
                     "quoted_members", "top1pct_quoted", "top1pct_quotes_received_share", "gini_quotes_received"]],
               {"year": "{}", "top1pct_posts_share": "{:.1%}", "gini_posts": "{:.3f}",
                "top1pct_quotes_received_share": "{:.1%}", "gini_quotes_received": "{:.3f}"}))
    w(f"\nOne directed graph per calendar year of the quoting post (linked quotes"
      f"{' plus matched unlinked quotes' if unl['present'] else ''}; self-quotes, unknown authors and nested quotes "
      f"excluded). `active_members` = members with ≥1 post that year (guest posts excluded), `nodes` = members in "
      f"that year's quote graph. Top 1% = the ⌊n/100⌋ (at least 1) members with most posts (share of all the "
      f"year's posts) or most quotes received (share of quotes received, among members quoted that year). "
      f"Clustering on a sample of {CLUSTER_SAMPLE:,} nodes in years with more nodes. Full table incl. weighted "
      f"reciprocity: `yearly_network.csv`.\n")

    w("## 5. Board-to-board flow\n")
    w("![flow](board_flow_heatmap.png)\n")
    w(md_table(flow_long.head(15), {"share_of_cross_board": "{:.1%}"}))
    bo = bstats[bstats.quote_links >= 1000].sort_values("other_board_share", ascending=False)
    w("\nPer board (boards with ≥1,000 quote links): share of its quote links that leave the thread / the board, "
      "and links it receives from other boards:\n")
    w(md_table(bo[["board", "quote_links", "other_topic_share", "other_board_share", "from_other_board"]],
               {"other_topic_share": "{:.2%}", "other_board_share": "{:.2%}"}))
    w("\nMatrix: `board_flow_matrix.csv`; all pairs: `board_flow_pairs.csv`; per board: `board_outflow.csv`.\n")
    w(f"## Run\n\nRuntime {runtime:.0f} s, peak RSS {peak_rss:.0f} MB.\n")
    (out / "report.md").write_text("\n".join(L))


if __name__ == "__main__":
    main()
