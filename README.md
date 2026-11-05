# Blockland Forums archive

A complete, polite crawl of [forum.blockland.us](https://forum.blockland.us/)
(SMF 2.0.19, October 2005 – November 2026) and an analysis of the community's
twenty-one years. Course project for *Foundations of Digital Archaeology* (UTK).

| | |
|---|---|
| Pages fetched | 814,235 (797,315 forum pages + 16,920 member profiles), 0 failed, 19 gone |
| Archived | 9,532,581 posts · 274,486 topics · 22 public boards · 16,920 posting members |
| Coverage | 98.77% of the forum's post counter, 98.14% of its topic counter; 274,370 topics match their listing exactly |
| Raw HTML | 29.1 GB served, 6.2 GB gzipped under `data/raw/` |

The remaining gap is on the server: pages that came back short were fetched again and
returned the same posts (`analysis/out/integrity.md`, "Refetch history").

## Layout

```
scrape/      crawler (crawl.py), parsers (parse.py), schema (db.py), export.py, package.py
analysis/    integrity audit, derive.py (slim core.db), one script per analysis
analysis/out/<name>/   report.md + figures + tables for each analysis
site/        read-only browse/search web app (see site/README.md)
course/      slides (build_slides.py rebuilds the deck), DEPOSIT.md (package README)
data/        forum.db, raw/, raw_superseded/, derived/, exports/, package/   (not in git)
```

Use the project venv everywhere: `.venv/bin/python` (lxml, requests, pandas, pyarrow,
matplotlib, networkx, scipy, scikit-learn, python-pptx).

## Pipeline

```sh
# crawl (resumable; the SQLite frontier survives restarts)
.venv/bin/python scrape/crawl.py init
.venv/bin/python scrape/crawl.py run --workers 6 --rate 2
.venv/bin/python scrape/crawl.py queue-profiles --top 1000000   # every member who posted
.venv/bin/python scrape/crawl.py reparse-profiles               # after a parse.py fix
.venv/bin/python scrape/crawl.py status

# audit and derived data
.venv/bin/python analysis/integrity.py        # -> analysis/out/integrity.{md,json}, refetch_urls.txt
.venv/bin/python analysis/derive.py           # -> data/derived/core.db (body-free, indexed)
.venv/bin/python analysis/build_search.py     # -> data/derived/search.db (FTS5)

# analyses (each writes analysis/out/<name>/)
.venv/bin/python analysis/decline.py
.venv/bin/python analysis/quote_network.py
.venv/bin/python analysis/cohorts.py
.venv/bin/python analysis/text_over_time.py   # --reuse rebuilds figures from cached counts
.venv/bin/python analysis/link_domains.py
.venv/bin/python analysis/link_rot.py         # live HTTP check of a 3,000-URL sample; resumable

# products
.venv/bin/python site/app.py --port 8077      # browse + search at http://127.0.0.1:8077/
.venv/bin/python scrape/export.py --db data/forum.db --out data/exports/full
.venv/bin/python course/build_slides.py
.venv/bin/python scrape/package.py --out data/package/blockland-forums-archive-2026-11
```

## Findings

Each line is from the named report; method and caveats are there.

- **Decline** (`decline`): posting peaked in August 2011 (176,799 posts that month;
  1,499,624 in 2011) and fell to 1,937 posts in 2025. It fell at two speeds, about −20%/yr
  to mid-2018, then −49%/yr, steepest in 2020–21. 2026 (2,994 posts through October) is
  the first yearly increase since 2011. Every board lost at least 97.7% of its 2010–12
  volume. Off Topic grew from 47.4% to 60.9% of all posts.
- **Sign-ups** (`decline`): no account registered after May 2020 ever posted, yet the
  statistics page counts 113,690 sign-ups from June 2020 to October 2026.
- **Quote network** (`quote_network`): 41.9% of posts quote another post, and 99.0% of
  quotes stay in the same thread. The yearly network went from 4,293 members (2010) to 85
  (2026) but stayed one connected group. Communities follow eras more than boards.
- **Cohorts** (`cohorts`): the median member stopped posting 90 days after their first
  post. 398 members who posted in 10 or more distinct years wrote 55.0% of 2019–2026 posts
  (93.7% in 2026). Half of each year's posts came from 142 members in 2011 and from 8 in
  2026.
- **Text** (`text_over_time`): each era has its own words (clan/v9/retail → pony/minecraft
  → literally/tbh/discord → brickadia/covid). The forum filters words at display time
  ("shit" → "stuff"), so the archive keeps 30,352 "stuffty".
- **Links** (`link_domains`): of a 3,000-URL sample of shared links, 60.0% still work.
  The figure is 18.9% for links first posted in 2006 and 6% for ImageShack. The Wayback
  Machine has a copy of 41.6% of the dead ones.

## Caveats

- Timestamps are forum-local; the forum does not show guests its timezone.
- `posts.is_ad=1` rows are ad blocks injected between posts; every analysis excludes them.
- `body_text` includes quoted text; `text_over_time` strips quotes from `body_html`.
- The statistics page starts in 2009-08; 968,069 archived posts predate it.
