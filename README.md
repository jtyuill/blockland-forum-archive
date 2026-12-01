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
returned the same posts (`analysis/out/integrity.md`, "Refetch history"), and a live
re-check of 20 random topics on 2026-11-08 found all 619 posts identical
(`analysis/out/live_check`).

The final report is `course/final_report.pdf` (LaTeX source `course/final_report.tex`);
`course/report.md` (PDF: `course/report.pdf`) is a longer technical report with every
analysis in full. The presentation is `course/blockland-forum-archive.pptx`. The project
proposal is `course/proposal.pdf`.

## Layout

```
scrape/      crawler (crawl.py), parsers (parse.py), schema (db.py), export.py, package.py
analysis/    integrity audit, derive.py (slim core.db), one script per analysis,
             live_probes.py (polite fetcher for the November 2026 follow-up probes)
analysis/out/<name>/   report.md + figures + tables for each analysis
site/        read-only browse/search web app with the results pages (see site/README.md)
course/      proposal, final report (final_report.tex -> final_report.pdf), longer technical
             report (report.md, build_report.sh -> report.pdf),
             slides (build_slides.py -> blockland-forum-archive.pptx, styled after the forum's
             classic 2008–2018 theme in course/theme/), DEPOSIT.md (package README)
data/        forum.db, raw/, raw_superseded/, probes.db, raw_probes/, derived/, exports/,
             package/   (not in git)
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
.venv/bin/python analysis/unlinked_quotes.py  # -> data/derived/unlinked_quotes.db (quotes matched by author+time)

# analyses (each writes analysis/out/<name>/)
.venv/bin/python analysis/decline.py
.venv/bin/python analysis/game_vs_social.py   # question 1 (imports decline.py and cohorts.py helpers)
.venv/bin/python analysis/cohorts.py          # question 2
.venv/bin/python analysis/quote_network.py    # question 3 (uses unlinked_quotes.db when present)
.venv/bin/python analysis/text_over_time.py   # --reuse rebuilds figures from cached counts
.venv/bin/python analysis/link_domains.py
.venv/bin/python analysis/link_rot.py         # live HTTP check of a 3,000-URL sample; resumable

# live follow-up probes (≤ 2 req/s, logged in data/probes.db, pages in data/raw_probes/;
# re-runs reuse stored pages and make no requests)
.venv/bin/python analysis/signups_2013.py     # 700 sampled member profiles
.venv/bin/python analysis/hidden_boards.py    # board/topic id probes + links mined from posts
.venv/bin/python analysis/live_check.py       # 20 random topics re-fetched and compared
.venv/bin/python analysis/timezone.py         # the forum's display clock (US Eastern, DST)

# products
.venv/bin/python site/app.py --port 8077      # browse + search + /results/ at http://127.0.0.1:8077/
.venv/bin/python scrape/export.py --db data/forum.db --out data/exports/full
course/build_report.sh                        # report.md -> report.pdf (pandoc + typst, via nix if missing)
tectonic course/final_report.tex              # final_report.tex -> final_report.pdf (figures from analysis/out)
.venv/bin/python course/build_slides.py
.venv/bin/python scrape/package.py --out data/package/blockland-forums-archive-2026-11
```

## Findings

Each line is from the named report; method and caveats are there.

- **Q1 game or social** (`game_vs_social`): the 2011 peak was social. Game boards peaked
  in 2010-05 (12-month mean) and fell 31.6% in 2011 while social boards grew 28.8% and
  peaked in 2011-12; 81.6% of 2011's posts were social. From 2013 both types fell together
  (yearly changes correlate r = 0.76). The Steam release (2013-12-16) lifted both by 9% for
  half a year; the 2020 Steam requirement ended first-time posting. The proposal's "72%"
  social share is 61.3% for Off Topic + Drama + Forum Games, 75.6% for all five social boards.
- **Decline** (`decline`): posting peaked in August 2011 (176,799 posts that month;
  1,499,624 in 2011) and fell to 1,937 posts in 2025. It fell at two speeds, about −20%/yr
  to mid-2018, then −49%/yr, steepest in 2020–21. 2026 (2,994 posts through October) is
  the first yearly increase since 2011. Every board lost at least 97.7% of its 2010–12
  volume. Off Topic grew from 47.4% to 60.9% of all posts.
- **Q2 cohorts** (`cohorts`): the median member stopped posting 90 days after their first
  post. 398 members who posted in 10 or more distinct years wrote 55.0% of 2019–2026 posts
  (93.7% in 2026). Half of each year's posts came from 142 members in 2011 and from 8 in
  2026.
- **Q3 quote network** (`quote_network`, `unlinked_quotes`): 41.9% of posts quote another
  post, and 99.0% of quotes stay in the same thread. The yearly network went from 4,294
  members (2010) to 85 (2026) but stayed one connected group. The top 1% of posters wrote
  16.6–26.9% of posts in every year with ≥ 1,000 posters. Unlinked quote headers (1.6%)
  were matched by author and time; they change the networks by 0.03%.
- **2013 sign-ups** (`signups_2013`): bots, not players. Of 258 surviving sampled 2013
  accounts that never posted, 1 has a Blockland game account, none has a website,
  signature link or avatar, 38% never logged in and 40% have generated-looking names. No
  account registered after May 2020 ever posted, yet the statistics page counts 113,690
  sign-ups from June 2020 to October 2026 (`decline`).
- **Hidden boards** (`hidden_boards`): 8 boards, 4,935 topics and 126,655 posts are closed
  to guests; every non-public board id answers like a nonexistent one. Old links name
  some of them (27 "General Modification Help", 38 "Fail Bin", 25 "Coding Help", 40 "RTB
  Listings", 18 "Beta Discussion").
- **Clock** (`timezone`): forum times are US Eastern wall time with daylight saving
  (America/New_York); no post falls in 02:00–02:59 on any spring-forward Sunday.
- **Text** (`text_over_time`): each era has its own words (clan/v9/retail → pony/minecraft
  → literally/tbh/discord → brickadia/covid). The forum filters words at display time
  ("shit" → "stuff"), so the archive keeps 30,352 "stuffty".
- **Links** (`link_domains`): of a 3,000-URL sample of shared links, 60.0% still work.
  The figure is 18.9% for links first posted in 2006 and 6% for ImageShack. The Wayback
  Machine has a copy of 41.6% of the dead ones.

## Caveats

- Timestamps are stored as displayed (America/New_York wall time); `analysis/out/timezone`
  gives the UTC conversion, including the repeated hour on fall-back days.
- `posts.is_ad=1` rows are ad blocks injected between posts; every analysis excludes them.
- `body_text` includes quoted text; `text_over_time` strips quotes from `body_html`.
- The statistics page starts in 2009-08; 968,069 archived posts predate it.
