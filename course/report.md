---
title: "Excavating the Blockland Forums: Rise, Peak, and Decline of a Twenty-Year Game Community"
subtitle: "Final report, Foundations of Digital Archaeology"
author: "Jacob Yuill, Aidan Amphonephong, Larry Wang"
date: "December 2026"
---

## Summary

We archived the public Blockland Forums (forum.blockland.us), the community forum of the
brick-building game *Blockland* since October 2005, and used the archive to explain how the
community grew, peaked and declined. The crawl fetched every public page: 814,235 pages,
9,532,581 posts in 274,486 topics on 22 boards, and the profiles of all 16,920 members who
ever posted. That is 98.77% of the forum's own post counter and 98.14% of its topic counter.
The proposal committed to 5–6 million posts; the stretch goal (every page of every topic)
was reached.

**Answers in brief.**

1. *Game or social?* The 2011 peak was social. The game boards had peaked in 2010 and were
   already shrinking in 2011 (−32%) while the social boards still grew (+29%); 82% of 2011's
   posts were social. After 2012 both types fell together, the game boards a little faster.
   The Steam release (2013-12-16) paused the decline for half a year but did not turn it.
2. *Who stayed?* Most members posted for about three months. The newcomers stopped coming
   (four first posts after 2020), and the 2019–2026 forum belongs to long-time members:
   398 members active in ten or more different years wrote 55% of 2019–2026 posts and 94%
   of 2026's.
3. *How did conversations change?* Quoting stayed the way people replied (42% of posts),
   and every year's reply network stayed one connected group. It shrank from 4,294
   members in 2010 to 85 in 2026, slowed from replies within minutes to replies within hours, and
   became a small group of regulars rather than a crowd around a few stars.
4. *The 2013 sign-up wave* was bot registrations, not players: of 258 surviving sampled
   accounts that never posted, none has a website, avatar or post, 38% never logged in and
   only one has a Blockland game account linked.
5. *The missing boards* (8 boards, 4,935 topics, 126,655 posts) cannot be seen by a guest
   at all; old links name some of them ("Fail Bin", "Coding Help", "General Modification
   Help", "RTB Listings", "Beta Discussion").

Each section below states the data it rests on. Every number is produced by a script in
`analysis/` and can be regenerated from the archive; the per-analysis reports in
`analysis/out/<name>/report.md` give full tables, methods and caveats.

## 1. Objective and questions

The forum's statistics page reports 9.65 million posts, 279,675 topics and 119,775 accounts.
Monthly posting peaked at 180,759 posts in August 2011 (the forum's own count) and fell to
64 in February 2025. Those totals record the decline but not which boards, members or
conversations it came from. We collected the posts themselves to answer three questions:

1. **Game or social?** Did the 2011 peak and the decline follow the game boards (Help,
   Add-Ons, Gallery, Suggestions) or the social boards (Off Topic, Drama, Forum Games)?
2. **Who stayed?** For members grouped by the year they first posted, how long did each
   group keep posting? Is the small 2019–2026 community the old core or newcomers?
3. **How did the conversations change?** Using quotes to see who replied to whom, how did
   the number of active people, how connected they were, and how much activity came from
   a few heavy posters change year by year?

and two oddities in the site's own records: 79,559 sign-ups in 2013 in a year when posting
fell 35%, and 30 boards on the statistics page against 22 on the public index.

## 2. Data and collection

**Source.** The public pages of forum.blockland.us (SMF 2.0.19) as served to a logged-out
guest: the board index, every page of every board's topic list, every page of every topic,
the statistics page, and member profiles. robots.txt is empty.

**Crawler** (`scrape/crawl.py`). Pages are queued in an SQLite frontier by priority, so the
whole topic census was mapped before threads were fetched in depth. The crawler identifies
itself (`FDAC-ArchivalBot/1.0`, naming the course project), runs 6 workers at no more than
2 requests per second overall, backs off when the server pushes back, and resumes after a
crash without losing work. Every page is stored exactly as served (gzipped, with its SHA-256
in the `pages` table), so the database can be rebuilt offline whenever a parser is fixed.
The crawl ran 2026-10-20 → 2026-11-05.

| Stage (proposal) | Planned | Done |
|---|---|---|
| 1. Topic list of every board | ≈13,700 pages | 13,746 pages, 274,486 topics |
| 2. Every page of 12 small or unusual boards | ≈42,000 pages | done (all boards captured whole) |
| 3. First page of every topic | ≈275,000 pages | done |
| 4. Last page of every long topic | ≈100,000 pages | done |
| Member profiles | ≈10,000 | 16,920 (every member who posted) |
| Middle pages of long topics (stretch) | ≈260,000 pages | done: 783,567 topic pages in total |

**Database** (`data/forum.db`, `scrape/db.py`). Tables `boards`, `topics` (the census from the
listings: title, starter, replies, views), `posts` (author id and name, forum-local
timestamp, HTML as served, flattened text, links, quoted message ids, edit note, signature),
`members` (profile fields), `monthly_stats` and `forum_totals` (the statistics page), and
crawl provenance (`pages`, `frontier`, `fetch_log`).

**Cleaning.**

- *Ads.* A logged-out visitor sees an "Ad Bot" post injected into threads. These 780,399 rows
  are kept but flagged `is_ad=1` and excluded from every count.
- *Identity.* Members are identified by account number, not name (names change; the archive
  shows each post under the name current at crawl time).
- *Dates.* Timestamps are forum-local, which we established is US Eastern time with
  daylight saving (`analysis/out/timezone`): profile pages show the forum's clock 5 hours
  behind the server's UTC clock in November, no post is dated 02:00–02:59 on any
  spring-forward Sunday, and the clock runs back an hour on fall-back Sundays. Times are
  kept as displayed; that report gives the rule for converting them to UTC. One post has
  no date and 10 are dated before the forum opened (server clock errors); they are
  excluded from time series.
- *Quotes.* 98.4% of the 4.5 million quote headers link to the exact post they quote. The
  71,960 unlinked headers (1.6%) were matched to posts by author and time
  (`analysis/unlinked_quotes.py`): 88.5% of the 217 that carry an author and a date match an
  archived post to the second; most of the rest are an anonymous "Quote" (67.6%) or name a
  source rather than a member ("wikipedia", "steam"). On linked headers the matcher finds the
  linked post in 49,997 of 50,000 trials. Matched quotes add 0.03% to the network's links.
- *Boards.* Each board is labelled game or social for Question 1 (§4).

## 3. Coverage and verification

The archive's post and topic counts were checked against the forum's own counters, its board
listings, and the live site (`analysis/integrity.py`, `analysis/out/integrity.md`).

| | Forum says | Archived | Ratio |
|---|---:|---:|---:|
| Posts | 9,651,626 | 9,532,581 | 98.77% |
| Topics | 279,675 | 274,486 | 98.14% |
| Boards | 30 | 22 | |

- 274,370 of 274,486 topics hold exactly as many posts as their listing says (replies + 1);
  109 are short by 738 posts in total. Every short page was fetched a second time: the 42
  topic pages came back identical, so the missing posts are missing on the server.
- Monthly archived posts divided by the statistics page's count have a median of 0.995
  from 2009-08 (when the statistics page starts) to 2026-10. The decline is not a crawl
  artefact.
- Live re-check (proposal: "compare 20 random topics against the live site"): 20 random
  topics (53 pages, 619 posts) were fetched again on 2026-11-08. All 619 posts are identical
  in author, timestamp, text and edit marker, and no post was added or deleted
  (`analysis/live_check.py`, `analysis/out/live_check`).
- The remaining gap is what a guest cannot see: posts on hidden boards and deleted posts
  (§7).

![Archived posts per month divided by the forum's own monthly count.](../analysis/out/decline/coverage_ratio.png){width=75%}

## 4. Question 1: game or social?

Source: `analysis/game_vs_social.py`, `analysis/out/game_vs_social/report.md`.

**Labels.** A board is *game* if it is about Blockland itself (playing, building, modding,
clans, its files and announcements) and *social* otherwise. This is the forum's own
division: the five social boards (Off Topic, Drama, Forum Games, Games, Creativity) are
exactly its "Off Topic" category; the 16 game boards are its Blockland Forums, Blockland
Files, Announcements and Archive categories. April Fools 2016, a one-day anonymous-posting
event, is left out. Game boards hold 2.31 million archived posts, social boards 7.22 million.
The proposal's "about 72%" does not reproduce: Off Topic, Drama and Forum Games hold 61.3%
of visible posts, all five social boards 75.6%. Two variants bound the labelling: the
proposal's narrow sets (Help, Add-Ons, Gallery, Suggestions vs Off Topic, Drama, Forum
Games) and Games counted as a game board. Every conclusion below holds under all three.

**The 2011 peak was social.** Game boards peaked in 2010-05 (12-month mean; busiest month
2010-07) and posted 31.6% less in 2011 than in 2010. Social boards grew 28.8% in 2011 and
peaked in 2011-12 (busiest month 2011-08, the forum's busiest month overall). 81.6% of 2011's
posts were social. New topics (12-month peaks 2010-03 vs 2011-05) and active posters
(2010-08 vs 2010-12) show the same order.

![Posts, new topics and active posters by board type, each indexed to its own peak (12-month mean, log scale).](../analysis/out/game_vs_social/indexed_decline.png){width=100%}

**Game boards turned first, then both fell together.** The first declining segment of a
piecewise fit starts in 2009-06 for game boards and 2011-10 for social boards. Trailing
12-month posts fell for good below half their peak in 2014-02 (game) vs 2015-08 (social),
below a tenth in 2018-10 vs 2019-03 and below 1% in 2021-08 vs 2021-11: game boards lead by
18, then 5, then 3 months. From 2013 the two types moved in step: yearly changes in posts
correlate at r = 0.76 over 2013–2025 (2013: −34.9% game, −35.5% social). Game boards ended
lower: 2020–2026 monthly posts are 0.56% of their 2010–2012 level, against 0.77% for social
boards. The social share of posts rose from 54.3% (2005–2009) to 76.8% (2010–2012) and
stayed at about 82% through the decline, reaching 93.2% in 2025.

**Members tell the same story.** 12,655 members made their first post on a game board and
4,260 on a social board. Game-first members stayed longer (median 109 vs 47 days from first
to last post; ahead in 10 of 14 yearly cohorts), but members drifted from game to social
boards over their own careers: their game share fell from 68.6% of posts in their first
active year to 53.5% in their last, more than the forum-wide shift over the same years
(63.0% to 50.9%). Of 8,975 members who used both types, 43.6% stopped posting on game
boards first and 35.3% the reverse. Game-only posters fell from 47.1% of 2008's posters to
14.0% of 2025's.

**Game events paused the decline but did not turn it.** Dates were checked against
Badspot's posts on the Development board, the blockland.us news archive and brickadia.com:
Steam Greenlight opened 2012-09-12; Blockland was greenlit 2013-08-28 and released on Steam
2013-12-16 (the proposal's "December 2013" is right); version r2023 required Steam for
internet play from 2020-05-20; the successor game Brickadia reached Alpha 4 on 2019-09-07 and
Early Access on 2025-07-11. We compared posts in the 26 weeks after each date with the 26
weeks before, against the same windows a year earlier and against placebo dates.

| Event | Date | Game posts, after ÷ before | Social posts, after ÷ before |
|---|---|---:|---:|
| Greenlight opens | 2012-09-12 | ×0.75 | ×0.84 |
| Greenlit | 2013-08-28 | ×1.05 | ×0.98 |
| Released on Steam | 2013-12-16 | ×1.09 | ×1.09 |
| Brickadia Alpha 4 | 2019-09-07 | ×0.46 | ×0.45 |
| Steam required (r2023) | 2020-05-20 | ×1.31 | ×1.24 |
| Brickadia Early Access | 2025-07-11 | ×0.73 | ×1.79 |

The Steam release lifted both types alike (+9% while the same window a year earlier had
fallen about 35%) and brought new players to the game boards: first-time posters starting
on a game board rose from 312 to 440 (unusual against placebo dates), on social boards 185
to 189. It did not change the trend; 2014 fell again. The 2020 Steam requirement coincided
with a rise in posts on both types (the same spring as COVID-19 lockdowns and a stolen-key
incident, which the data cannot separate), but first-time posters fell from 53 in the 26
weeks before to 6 after, and no account registered after May 2020 ever posted (§7.1). No
event lifted posts on game boards more than on social boards.

**Answer.** The forum's growth and its 2011 peak were social; the game boards had stopped
growing more than a year earlier. The decline began on the game boards, and from 2013 both
types fell at the same pace, the game boards slightly faster. By the end the forum was a
social board with a little game talk attached.

## 5. Question 2: who stayed?

Members were grouped by the calendar year of their first archived post (`analysis/cohorts.py`,
`analysis/out/cohorts/report.md`; 16,919 members with attributed posts).

**Most members left quickly, in every cohort.** Kaplan–Meier over all members: the median
member stopped posting 90 days after their first post; 33.2% were still posting after a year,
9.5% after five and 2.5% after ten. 12.5% of all posting members wrote exactly one post.
Between 30% (2011) and 59% (2005) of a cohort posted again in the following calendar year
(median 38.4% over cohorts of at least 30 members). The biggest cohorts are 2008–2011
(2,341; 2,865; 2,726; 2,109 members); the 2011 cohort, which arrived at the peak, was the
least attached (median lifespan 26 days, 29.7% back the next year).

![Share of each cohort that posted in each later year.](../analysis/out/cohorts/retention_heatmap.png){width=70%}

**The newcomers stopped coming.** First-time posters fell from 2,726 (2010) to 50 (2020); only
four members made their first post after 2020.

**The 2019–2026 community is the old core.** 398 members (2.4% of all who posted) posted in
ten or more distinct years. They wrote 30.2% of all posts but 55.0% of 2019–2026 posts, and
93.7% of 2026's. Members at least five years past their first post wrote 99.8% of 2026 posts.
The remnant is not only the founders, though: the 2005–2012 cohorts wrote 30.0% of
2019–2026 posts and the 2013–2016 cohorts 41.5%; it is the members who joined in the
forum's first decade and never left.

![Share of each year's posts written by each cohort.](../analysis/out/cohorts/posts_share_by_cohort.png){width=75%}

## 6. Question 3: how did the conversations change?

An edge *A → B* means a post by A contains a quote header that links to a post by B
(`analysis/quote_network.py`, `analysis/out/quote_network/report.md`).

The quote edges come from 4.38 million distinct links between posts plus 1,374 matched
unlinked quotes; one directed member graph is built per calendar year (self-quotes,
unknown authors and quotes nested inside other quotes are excluded).

**Quoting is how people replied.** 41.9% of all posts quote another post (12.1% in 2005,
44.5% in 2011, 35.4% in 2026). 99.0% of quotes stay in the same thread, and the median quote
answers a post 11 minutes old (5 minutes in 2011, 5.4 hours in 2026). Cross-board quoting is
rare (0.6%) and runs mostly from Drama.

**How many people were active.** The yearly graph peaked at 4,294 members and 217,190
member pairs in 2010 (of 4,830 active posters) and shrank to 85 members and 513 pairs in 2026
(of 103). Between 58% (2005) and 92% (2012) of each year's posters quoted or were quoted.

**How connected they were.** The network shrank but never split: every year at least 97.1%
of the year's members form one connected group. In the busy years the strongly connected
core (members who can reach each other along quotes in both directions) grew from 65% of
members (2008) to 80% (2013); reciprocity (pairs who quoted each other both ways) rose to
0.62 in 2012. In the decline, clustering fell from 0.52 (2012) to 0.26 (2024) and reciprocity
to 0.45 (2024): the remaining members still talked to everyone, but less in tight
back-and-forth groups. In 2026's small revival reciprocity returned to 0.61. Communities
found by Louvain clustering are eras more than boards: the four largest are made of members
active in 2008–2012, 2013–2017, 2010–2013 and 2011–2014.

![Yearly quote network: size and connectedness.](../analysis/out/quote_network/yearly_network.png){width=95%}

**How much came from a few heavy posters.** In absolute terms activity concentrated sharply:
half of each year's posts came from 142 members in 2011 and 8 in 2026 (`cohorts`). In
relative terms it did not: the top 1% of posters wrote 26.2% of posts in 2010, between 16.6%
and 26.9% in every year with at least 1,000 posters, and 22.3% in 2026, when the top 1% is a
single member. The top 1% of quoted members received 26.4% of quotes in 2010 and 8.8% in
2026. The Gini coefficient of posts per poster fell from 0.872 (2010–2011) to 0.72–0.76
(2024–2026), and that of quotes received from 0.86 to 0.63–0.66. Over all years, the top 1%
of members received 31.9% of all quotes; an innermost core of 707 members (4.9%) received
62.8%.

![Share of posts and of quotes received by the top 1%.](../analysis/out/quote_network/top1pct_shares.png){width=85%}

**Answer.** Conversations stayed replies inside threads among people who all knew each
other. What changed is scale and pace: from thousands of members answering within minutes
to about a hundred answering within hours or days. The late forum is a small group of
regulars, more equal among themselves than the crowd of 2011, in which nearly everyone
quotes nearly everyone.

## 7. The two oddities

### 7.1 The 2013 sign-up wave

Source: `analysis/signups_2013.py`, `analysis/out/signups_2013/report.md`; 700 member profiles
sampled at random and fetched live on 2026-11-08.

The statistics page records 79,559 sign-ups in 2013, against 11,117 in 2012 and 8,741 in
2014. They take off in 2013-02 (3,199) and peak in 2013-03 (12,081), nine months before the
Steam release, and fall away after it (6,734 in 2013-12, 681 in 2014-02). Steam buyers could
not even register on the forum until 2014-02-02, so the wave cannot be Steam players.

![Sign-ups per month (statistics page) and first-time posters (archive), 2012–2014.](../analysis/out/signups_2013/signups_2012_2014.png){width=95%}

Member ids are sequential, so the 2013 sign-ups are ids 53,484–133,033. We sampled 400 of
them, 150 from 2010–2012 and 150 from after the last account that ever posted. Of the 400,
137 no longer exist (deleted) and 5 belong to members in the archive. Among the 258 that
survive and never posted:

| Indicator | 2013 non-posters (n = 258) | 95% CI |
|---|---:|---:|
| zero posts on the profile counter (any board, hidden ones included) | 100% | 98.6–100% |
| never logged in | 38.4% | 32.4–44.6% |
| last active within a day of registering | 31.4% | 25.8–37.4% |
| Blockland game account (BL_ID) linked | 0.4% (1) | 0.0–2.1% |
| generated-looking username ("wire09plot") | 39.5% | 33.5–45.8% |
| website, signature link or custom avatar | 0% | 0–1.4% |

Only 6.8% of the 1,092 members in the same id range who did post have such usernames, and a
member complained in July 2013 that "the majority of the names are 'story28burger' or
'cheesebutts78'". Since 2011-11-11 posting has required a registered game key, which is
why the accounts left nothing a guest could see. Scaled up, at most about 200 (95% CI
5–1,199) of the 2013 non-posting accounts could belong to players.

**Answer.** The 2013 wave was automated registrations, not new players. The proposal's "66%
of all current accounts" overstates it: about two thirds of the 2013 ids still exist, and
of those only about 32,000 ever logged in (27% of the 119,775 members counted). The pattern
never stopped: all 150 sampled accounts newer than the last poster exist, none posted, 80%
never logged in, none has a game account, and two thirds have names of the form
"Firstname+Surname" cut to ten characters. This is why no account registered after May
2020 ever posted while the statistics page kept counting thousands of sign-ups a year.

### 7.2 The missing boards

Source: `analysis/hidden_boards.py`, `analysis/out/hidden_boards/report.md`; 346 live probes.

The statistics page counts 30 boards, 279,675 topics and 9,651,626 posts; the 22 public
boards' own counters sum to 274,740 topics and 9,524,971 posts. That leaves **8 boards,
4,935 topics (1.8%) and 126,655 posts (1.3%)** unaccounted for, about 26 posts per topic.
The index shows 5 categories against 7 counted, so two whole categories are invisible.

- *Probing board numbers.* All 38 non-public board ids from 1 to 60 return the same
  "missing or off limits" page as made-up ids such as 9999. Search, who's online, recent
  posts and RSS reveal nothing. A guest cannot tell a hidden board from a deleted one.
- *Old links name them.* Posts link to 14 non-public board ids, 7 with readable link text:
  board 27 "General Modification Help", 38 "Fail Bin" (also linked as "Historical
  Archives"), 25 "Coding Help", 40 "RTB Listings", 18 "Beta Discussion", plus an old
  "Add-Ons" (21) and "Maps" board (23). Board 38 received 71 of the 74 "This topic has been
  moved to" notices in the archive, the last in 2018-09; it is the clearest candidate for a
  live hidden board (a moderators' bin for closed threads). This is inference; a guest
  cannot check it.
- *Topic numbers.* Topic ids run to 328,835; 54,349 are missing from the census. The
  forum's own total implies that at least 49,160 of them are deleted or merged topics and
  at most 4,935 (9%) sit on hidden boards. Gaps were heaviest in 2006–2008, when much was
  deleted. Of 200 random missing ids, 198 are closed to guests and 2 are ordinary public
  topics the board listings never showed, so roughly 500 public topics (95% CI 66–1,938) are
  missing from the census, consistent with listing pages that repeated rows
  (`integrity.md`).
- *Quotes into the dark.* Of 6,960 quotes whose target post is not archived, 1,246 point
  into 651 topics missing from the census and 5,714 to deleted posts in public topics.

**Answer.** The missing 1.3% of posts sit on boards a guest cannot open. Their names can
be partly recovered from what members linked to, but their contents cannot be archived
without logging in, which we chose not to do.

## 8. Discussion

The three questions point the same way. The Blockland Forums grew as a game forum and
peaked as a social one: by 2010 the game boards had stopped growing, and the 2011 peak was
carried by Off Topic, Drama, Forum Games and Games, with ponies and Minecraft as its
loudest topics. The game itself mattered most for *who arrived*: posting was tied to a
game key from 2011, first-time posters were game owners, and the Steam release brought a
last wave of them to the game boards. When new players stopped arriving, and from 2020
could no longer arrive at all, the forum kept the people it already had. Those people kept
talking to each other in the same way, quoting and replying within threads, until the
conversation was small enough for everyone to know everyone. The sign-up counter, meanwhile,
measured bots. A community's decline here is less a collapse of conversation than an end
of recruitment, followed by the slow attrition of a fixed group.

## 9. Beyond the questions

**Text** (`analysis/out/text_over_time`). Posts stayed short (median 44–60 characters of
own text in every busy year). Quoting became the default reply (17.4% of posts in 2006,
44.9% in 2011). Each era has its own vocabulary: clan, noob, v9, retail (2005–2009); pony,
minecraft (2010–2012); literally, lmao, tbh, discord (2013–2019); brickadia, covid, biden
(2020–2026). The forum rewrites profanity at display time ("shit" → "stuff",
"fuck" → "forget"), so the archive holds 30,352 "stuffty"; counts of those words are partly
profanity counts.

**Links** (`analysis/out/link_domains`). 684,085 outbound links; YouTube is 32.3% of them.
Images moved from ImageShack and Photobucket to Imgur. In a live check of a stratified sample
of 3,000 links, 60.0% still work, 18.9% of those first posted in 2006; the Wayback Machine
holds a copy of 41.6% of the dead ones. The posts survived; much of what they pointed at did
not.

**Rhythm** (`analysis/out/decline`). On the forum's clock (US Eastern), the peak hour moved
from 21h to 16h and the busiest day from Sunday to Wednesday between the growth and quiet
eras, consistent with a school-age audience giving way to a small adult one.

## 10. Products

| Product | Where |
|---|---|
| Archive database (9.53 M posts, 274,486 topics, 16,920 profiles) | `forum.db` (deposit: `forum.db.zst`) |
| Raw pages as served, with SHA-256 | `data/raw/` (deposit: `raw/*.tar`) |
| Analysis-ready export (Parquet, CSV) | `data/exports/full` (`scrape/export.py`) |
| Browse, search and results website | `site/app.py` (`/results/` shows this report and every analysis) |
| Coverage guide | `analysis/out/integrity.md`, `analysis/out/live_check/`, deposit `README.md` |
| Analyses | `analysis/<name>.py` → `analysis/out/<name>/` |
| Presentation | `course/blockland-forum-archive.pptx` (`course/build_slides.py`) |
| Deposit package with checksums | `scrape/package.py` |

## 11. Ethics

We read only pages any guest can read, never logged in, identified the crawler by name and
purpose, and kept the request rate low (the November follow-up probes made 1,120 requests in
22 minutes). We did not try to identify the people behind usernames. Results are published
as totals; usernames appear only for the most active or most quoted public accounts, as the
forum's own statistics page lists them. The raw archive stays with the team.

## 12. Limitations

- Guest view only: hidden boards and deleted posts are absent (~1.2% of the forum's count).
- One clock: times are US Eastern as the forum shows them; members lived in many time
  zones, so hours describe the forum's day, not each member's.
- Deleted accounts cannot be examined: 34% of sampled 2013 accounts no longer exist, and
  the survivors may differ from them.
- Boards as of 2026: topics moved between boards are counted where they sit now.
- Profiles are a snapshot: post counters, positions and last-active dates are as of the
  crawl.
- Names are not people: one person may own several accounts.
- The word filter rewrites text before we see it.

## 13. Team

- **Jacob Yuill:** crawler and server, archive backup and integrity audit, exports, hidden
  board search, deposit package.
- **Aidan Amphonephong:** Questions 1 and 3: board labels, quote matching, board-activity and
  network analyses, figures.
- **Larry Wang:** Question 2 and the 2013 sign-up investigation: cleaning (ads, timestamps,
  identity), cohort analysis, results website.

All three wrote this report and the presentation and checked each other's results.
