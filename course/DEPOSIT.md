# Blockland Forums archive (forum.blockland.us), November 2026

A complete, polite crawl of the Blockland Forums, the community forum of the
brick-building game *Blockland* (SMF 2.0.19, posting since October 2005).
Made for the course *Foundations of Digital Archaeology* (UTK).

- Crawled 2026-10-20 → 2026-11-05 by `FDAC-ArchivalBot/1.0` (identified user agent,
  6 workers, ≤ 2 requests/s, robots.txt empty).
- 814,235 pages fetched (797,315 forum pages + 16,920 member profiles), 0 failed,
  19 gone on the server.
- 9,532,581 posts in 274,486 topics on 22 public boards, 2005-10-17 → 2026-10-30
  (forum-local timestamps: US Eastern wall time with daylight saving), by 16,920 members.
- Against the forum's own counters: 98.77% of posts (9,651,626) and 98.14% of topics
  (279,675). The rest sits on 8 boards a guest cannot see (the forum reports 30 boards;
  22 are public; 4,935 topics and 126,655 posts) or was deleted. 274,370 topics match
  their board listing exactly; pages that came back short were fetched again and returned
  the same posts, so the remaining ~738 missing posts are missing on the server. A live
  re-check of 20 random topics on 2026-11-08 found all 619 posts identical. Full audit:
  `analysis/integrity.md`, `analysis/live_check/`.
- Follow-up probes on 2026-11-08 (1,120 requests, same user agent, ≤ 2 requests/s):
  700 sampled member profiles, hidden-board and topic-id probes, the 20-topic re-check and
  the forum's display clock.

## Contents

| path | what |
|---|---|
| `forum.db.zst` | The archive as one SQLite database (decompress: `zstd -d --long=27 forum.db.zst`). Schema below. |
| `raw/*.tar` | Every fetched page as gzipped HTML, exactly as served (`board/`, `topic/`, `profile/`, `misc/`), sharded by id/1000. `forum.db` table `pages` maps each URL to its file and SHA-256. |
| `raw_superseded.tar` | Earlier copies of pages that were fetched again (crash repair, audit refetch), with a manifest. |
| `probes.db`, `raw_probes.tar` | The November 2026 follow-up probes: table `requests` records each URL, purpose (`signups_2013`, `hidden_boards`, `live_check`, `timezone`), HTTP status and Date header, timings, SHA-256 and the path of the gzipped page in `raw_probes/`. |
| `exports/` | Analysis-friendly export: `posts.parquet`, `ads.parquet`, `quote_edges.parquet` (zstd Parquet); `boards/topics/members/monthly_stats/forum_totals/link_domains.csv`; `summary.json`. |
| `analysis/` | Reports (`*/report.md`), figures and tables: integrity audit, live re-check, decline and board lifecycles, game vs social boards, quote network and unlinked quotes, poster cohorts, the 2013 sign-up wave, hidden boards, the forum's clock, text over time, link domains and a live link-rot sample. |
| `report/` | The final report (`report.pdf`, `report.md`) and the presentation (`blockland-forum-archive.pptx`). |
| `source.tar` | The crawler, parsers, exporter, analyses, search and results site, report and slides (git archive). |
| `SHA256SUMS` | Checksums of every file (`sha256sum -c SHA256SUMS`). |

## Database tables (`forum.db`)

- `boards` — 22 boards with the forum's own topic/post counts.
- `topics` — the topic census from the board listings: title, starter, replies, views,
  sticky/locked, first/last post.
- `posts` — one row per post: `topic_id`, `board_id`, `author_id`, `author_name`,
  `posted_at` (forum-local `YYYY-MM-DD HH:MM:SS`: America/New_York wall time, daylight
  saving applied; `analysis/timezone/` gives the UTC rule and resolves the repeated
  fall-back hour),
  `body_html` (as served), `body_text` (flattened; includes quoted text), `links` and
  `quote_msg_ids` (JSON arrays), `modified` (edit note), `signature`.
  **`is_ad=1` rows (780,399) are ad blocks the forum puts between posts, not posts;
  filter them out.**
- `members` — every member who posted: profile post counter, registration date, last
  active, Blockland ID (game account id; NULL when unlinked), avatar URL, signature,
  website, and every profile field verbatim in `profile_fields` (JSON).
- `monthly_stats`, `forum_totals` — the forum statistics page (monthly from 2009-08).
- `pages`, `frontier`, `fetch_log`, `meta` — crawl provenance: every URL, HTTP status,
  byte count, SHA-256, raw file path and fetch time.

## Known caveats

- The forum filters words at display time ("fuck" → "forget", "shit" → "stuff");
  the archive keeps what was served.
- Topic moves: `board_id` is the board a topic sat on at crawl time.
- 2,326 posts have no author (guests, deleted accounts); 1 post has no date and 10
  are dated before the forum opened (server clock errors).
- Profiles show `Last Active` as "Today"/"Yesterday" for 39 members; kept verbatim.
- Images, attachments and avatars were not downloaded; only their URLs are kept.
  A live check of 3,000 linked URLs found 60% still working (`analysis/link_domains`).

## Rights

Posts, profiles and images are the work of their authors and of the forum's operator.
This archive was made for research and preservation; it contains only what any guest
could read without logging in (no private messages, no hidden boards). Public profile
fields are kept as shown; some members put contact details in them.
Requests to remove material should go to the archive's maintainer.

## Rebuilding

`source.tar` reproduces everything from `raw/` and `forum.db`: parsers can be re-run on
the raw pages (`scrape/parse.py`), and each analysis is one script
(`analysis/<name>.py`); the probe analyses re-read `probes.db` and `raw_probes/` without
fetching again. See its `README.md`.
