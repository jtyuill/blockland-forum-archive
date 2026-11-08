# Blockland Forums archive browser

A small read-only web app for browsing and searching the crawl in `data/forum.db`.
Python standard library only (`http.server`, `sqlite3`, `html.parser`); no JavaScript.

## 1. Build the search index

```sh
.venv/bin/python analysis/build_search.py            # --db data/forum.db --out data/derived/search.db
```

Streams real posts (`is_ad = 0`) from `forum.db` opened read-only, in short keyset-paginated
reads so the running crawler's WAL is never pinned, and writes `data/derived/search.db.tmp`,
renamed into place when finished. On the full archive (9,532,581 posts) the build takes
232 s (peak RSS 802 MB) and produces a 3.60 GB file.

`search.db` contains:

| table | purpose |
|---|---|
| `post_fts` | FTS5 over `body_text`, external content `post_text`, rowid = post id, `tokenize='unicode61 remove_diacritics 2'` |
| `post_text` | `(id, body_text)`, the content table `snippet()` reads from |
| `post_meta` | `(id, topic_id, board_id, author_id, posted_at)`, indexed on `topic_id` and `author_id`; used for search filters, topic paging and member pages |
| `topic_fts` / `topic_meta` | FTS5 over topic titles; `topic_meta` also carries listing fields and the archived post count per topic |
| `monthly` | archived posts per board and month (home page chart) |
| `meta` | build time, counts, tokenizer, build seconds, peak RSS |

The body text is stored once in `search.db` because FTS5 resolves an external content table
inside its own database file and `snippet()` needs the original text. No stemming: board
slang, usernames and add-on names are searched as written; use `brick*` for prefixes.

## 2. Run the site

```sh
.venv/bin/python site/app.py --port 8077
```

Then open <http://127.0.0.1:8077/>. Options: `--host` (default `127.0.0.1`),
`--forum-db`, `--search-db`, `--connections` (read-only connection pool, default 6).
Both databases are opened with `mode=ro`; the app never writes.

## Routes

| path | page |
|---|---|
| `/` | boards by category with archived topic/post counts, coverage against the forum's own counters, posts-per-month chart |
| `/board/<id>?sort=last\|start\|replies\|views&dir=asc&page=N` | topic list, 50 per page |
| `/topic/<id>?page=N` | posts, 15 per page as on the forum, anchors `#msg<id>` |
| `/msg/<id>` | redirects to the topic page holding that post (`/topic/T?page=P#msgID`); quote headers and forum-internal links point here |
| `/member/<id>?page=N` | profile fields (once the profile crawl has fetched them), archived post count, first/last post, posts newest first |
| `/search?q=&board=&from=&to=&author=&sort=rank\|new\|old&page=N` | FTS5 search with highlighted snippets and title matches |
| `/results/` | the final report (`course/report.md`), with a link to `course/report.pdf` at `/results/report.pdf` |
| `/results/<name>/` | `analysis/out/<name>/report.md` for each analysis, and `/results/integrity/` for the audit |
| `/results/<name>/<file>` | that analysis's figures (PNG) and tables (CSV) |

The results pages need no database: `site/results.py` renders the reports' Markdown subset
(headings, paragraphs, nested lists, pipe tables, code, images, links, emphasis) after
HTML-escaping it, and serves only `.png/.csv/.md/.txt/.json` files directly inside an
`analysis/out/<name>/` directory.

Search accepts FTS5 syntax: `"exact phrase"`, `brick*`, `A OR B`, `A NOT B`, `NEAR(a b, 5)`.
Input that is not valid FTS5 (an apostrophe, `http://…`) is retried with each word quoted and a
note says so. `sort=rank` orders by `bm25()`; `new`/`old` order by post id, which SMF assigns in
posting order, and are much faster. Counts are exact up to 100,000; paging stops after 10,000
results. Year filters use forum-local `posted_at`; the author filter takes a member name
(case-insensitive) or numeric id.

## Privacy and safety

Post HTML is rebuilt through a whitelist sanitizer (`site/sanitize.py`): scripts, styles,
iframes, objects, embeds and every `on*` attribute are removed, `javascript:`/`data:` links are
dropped, and tag nesting is balanced. Remote images (including smileys and avatars, which are
hosted on forum.blockland.us) are **not loaded** by default: each `<img>` becomes a text link.
Add `?images=1` to a page (or use its "Show remote images" link) to load them on that page only.
A `Content-Security-Policy` header enforces this (`img-src 'self' data:` unless `images=1`) on
every HTML page, and `Referrer-Policy: no-referrer` is sent everywhere.

## Performance notes

Measured on the full data set, warm cache: ranked search for `Badspot` (97,341 matches) ≈ 115 ms
(≈ 600 ms cold), phrase `"return to blockland"` ≈ 65 ms, `Badspot` limited to one board and
2010–2012 ≈ 245 ms, date-sorted searches < 10 ms, topic, board and member pages < 25 ms.
Ranking a very common word (`the`, 3.8 M matches) takes ~3 s because `bm25()` is computed for
every match; sort by date for such queries. The app memory-maps `search.db`
(`mmap_size` 4 GiB), which shows up as file-backed, reclaimable resident memory.

## Design

Modelled on the SMF 2.0 forum the data came from: Verdana at small sizes, dense ruled tables,
slate-blue title bars and `#334466` links, square corners, yellow search-hit highlighting.
