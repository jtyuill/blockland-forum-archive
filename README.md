# Blockland Forums archive

A full crawl of [forum.blockland.us](https://forum.blockland.us/) (2005–2026) and an analysis
of how the community grew, peaked and declined. Final project for *Foundations of Digital
Archaeology* (UTK).

**Report:** [`course/final_report.pdf`](course/final_report.pdf)

## Folders

| Folder | What is in it |
|---|---|
| `scrape/` | The crawler. `crawl.py` fetches pages, `parse.py` reads them, `db.py` is the database schema, `export.py` writes Parquet/CSV, `package.py` bundles the archive. |
| `analysis/` | One script per analysis (table below), plus `integrity.py` (audits the crawl), `derive.py` and `build_search.py` (build the databases the other scripts read). |
| `analysis/out/` | What each script produced: a `report.md`, figures and CSV tables, one folder per analysis. |
| `site/` | Local web app for browsing and searching the archive (`app.py`). |
| `course/` | Proposal, final report (`final_report.tex`, `final_report.pdf`), a longer technical report (`report.md`), slides. |
| `data/` | Not in git. The database (`forum.db`), raw pages, derived databases and exports. Rebuilt by the crawler. |

## Analysis scripts

| Script | Question |
|---|---|
| `decline.py` | How posting rose and fell, by month and board |
| `game_vs_social.py` | Was the peak driven by game boards or social boards? |
| `cohorts.py` | Who stayed, by year of first post |
| `quote_network.py`, `unlinked_quotes.py` | Who replied to whom, year by year |
| `signups_2013.py` | Were the 2013 sign-ups real players? |
| `hidden_boards.py` | Which boards are hidden from guests |
| `timezone.py` | Which clock the forum's timestamps use |
| `live_check.py` | Does the archive still match the live site? |
| `text_over_time.py`, `link_domains.py`, `link_rot.py` | Vocabulary by era; shared links and how many still work |

## Run

Python 3.12 with `lxml requests pandas pyarrow matplotlib networkx scipy scikit-learn python-pptx`.

```sh
python scrape/crawl.py init                          # create data/forum.db
python scrape/crawl.py run --workers 6 --rate 2      # crawl (resumable)
python scrape/crawl.py queue-profiles --top 1000000  # member profiles, then run again
python analysis/integrity.py                         # audit the crawl
python analysis/derive.py                            # data/derived/core.db
python analysis/build_search.py                      # data/derived/search.db
python analysis/unlinked_quotes.py                   # run before quote_network.py
python analysis/<name>.py                            # writes analysis/out/<name>/
python site/app.py --port 8077                       # http://127.0.0.1:8077/
tectonic course/final_report.tex                     # rebuild the report
```
