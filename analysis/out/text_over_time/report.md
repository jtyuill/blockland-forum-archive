# Text over time — how Blockland Forums posts changed, 2005–2026

Script: `analysis/text_over_time.py`. Source: `data/forum.db` `posts.body_html` (read-only), 9,532,570 real posts (is_ad=0) dated 2005-10-01 → 2026, 173,083,955 own-text word tokens. Runtime: streaming pass 130 s (4 worker processes), topic model 29 s.

## Key findings

1. **Posts were short and stayed short.** The median post's own text (quotes removed) was 54 characters in 2006 and between 44 (2019) and 60 (2007) characters in every year with ≥10k posts; roughly one post in three is a one-liner of ≤40 characters (2006 33.6%, 2010 35.2%, 2015 30.1%, 2019 37.0%). Only the small remnant community after 2021 writes longer posts (median 68 in 2022, 87 in 2025).
2. **Quoting became the default reply style.** Posts containing a quote rose from 17.4% (2006) to 44.9% (2011), and stayed above 40% until 2017. Because quoted text is counted only in the post that wrote it, the median *displayed* post (incl. quotes) is about twice the own-text median (110 vs 50 chars in 2011).
3. **Emoticons collapsed; lowercase took over.** Posts with an emoticon fell from 16.7% (2008) to 2.0% (2017); the forum's five custom smiley images (`:cookieMonster:`, `:cookie:`, `:panda:`, `:nes:`, `:iceCream:`) fell from 6.1% of posts (2007) to 0.3% (2017). All-lowercase posts (≥10 letters, no capitals) rose from 9.6% (2009) to 44.2% (2018); shouting (≥70% caps) fell from 2.3% (2011) to 0.7% (2021).
4. **More pictures.** Posts embedding an image rose from 2.7% (2007) to 12.0% (2020) and 14.2% in 2025; external links from 3.3% (2006) to 5.4% (2016) and 12.6% (2025).
5. **Each era has its own vocabulary** (top log-odds terms): 2005–2009 — clan, noob, i, blockland, it, fail, v9, epic, ons, ussr, retail, you; 2010–2012 — i, pony, minecraft, ponies, oh, my, god, topic, stupid, you, stocking, bro; 2013–2019 — literally, lmao, blf, tho, their, of, nal, tbh, forgetin, maxx, idk, as; 2020–2026 — brickadia, biden, geese, covid, fuzztoast, discord, epstein, vaccine, lamof, rallypack, corona, bcc. The arc runs from game-version and clan talk (v9, retail, badspot, clan, noob) through the 2010–2012 pop-culture wave (ponies/MLP, Minecraft, Notch, MW2, derp/hurr) to 2010s internet register (literally, lmao, tbh, tho, idk, cringe, meme, discord) and, in the remnant era, the successor game Brickadia plus news/politics (covid, biden, election, israel/gaza, kiwifarms).
6. **Game history is legible in word frequencies:** “retail” peaks 2007-03 (24.4/10k tokens), “v9” 2008-07, “v21” is highest among busy months in 2012-07, “steam” 2020-05, “discord” grows from 0.06/10k (2015) to 4.52 (2018), and “brickadia” from 0.22 (2018) to 4.67 (2020).
7. **A word censor shapes the text.** The forum filter rewrites profanity at display time (fuck→“forget”, shit→“stuff”): the archive holds 30,352 “stuffty”, 22,098 “bullstuff” and 3,049 “motherforgeter”, while literal “fuck”/“shit” only appear where users split the word with BBCode (e.g. `F[color=black]u[/color]ck`), a trick that disappears after mid-2008. “forget”, “stuff” and “loving” are therefore partly profanity counts.

## 1. Length and style by year

| year | posts | median own chars | mean own chars | median incl. quotes | quote | quote-only | one-liner | emoticon | smiley img | shouting | all-lower | link | image |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2005 | 2,786 | 96 | 168 | 119 | 13.0% | 0.2% | 18.7% | 16.9% | 8.5% | 0.8% | 14.4% | 4.8% | 2.2% |
| 2006 | 37,766 | 54 | 106 | 71 | 17.4% | 1.6% | 33.6% | 14.0% | 4.6% | 2.2% | 17.3% | 3.3% | 2.8% |
| 2007 | 107,450 | 60 | 116 | 82 | 19.2% | 1.8% | 30.0% | 16.0% | 6.1% | 1.9% | 14.0% | 3.1% | 2.7% |
| 2008 | 394,494 | 54 | 104 | 91 | 29.2% | 2.1% | 33.0% | 16.7% | 3.9% | 1.8% | 10.2% | 3.3% | 3.1% |
| 2009 | 838,726 | 51 | 98 | 102 | 38.9% | 2.0% | 33.9% | 15.0% | 2.5% | 1.8% | 9.6% | 3.5% | 3.9% |
| 2010 | 1,353,891 | 46 | 88 | 101 | 43.3% | 2.5% | 35.2% | 11.9% | 2.4% | 2.2% | 9.9% | 3.6% | 4.8% |
| 2011 | 1,499,624 | 50 | 94 | 110 | 44.9% | 2.0% | 31.8% | 9.7% | 1.8% | 2.3% | 13.5% | 4.1% | 5.9% |
| 2012 | 1,457,696 | 52 | 98 | 113 | 44.6% | 2.0% | 30.6% | 6.5% | 1.2% | 1.6% | 18.6% | 4.3% | 6.4% |
| 2013 | 941,989 | 55 | 108 | 116 | 44.6% | 1.8% | 29.3% | 5.0% | 0.7% | 1.1% | 21.8% | 4.9% | 7.7% |
| 2014 | 902,348 | 52 | 106 | 110 | 43.3% | 1.9% | 30.2% | 4.2% | 0.7% | 1.3% | 27.3% | 5.1% | 8.9% |
| 2015 | 710,343 | 51 | 114 | 108 | 42.6% | 2.0% | 30.1% | 3.2% | 0.5% | 1.5% | 30.4% | 5.5% | 10.6% |
| 2016 | 584,985 | 52 | 117 | 111 | 43.2% | 1.7% | 30.3% | 2.4% | 0.4% | 1.2% | 33.6% | 5.4% | 10.8% |
| 2017 | 374,705 | 49 | 113 | 106 | 42.7% | 1.8% | 32.5% | 2.0% | 0.3% | 1.2% | 40.1% | 5.4% | 10.6% |
| 2018 | 193,368 | 45 | 101 | 96 | 39.3% | 1.7% | 36.2% | 2.3% | 0.4% | 1.0% | 44.2% | 4.7% | 9.6% |
| 2019 | 61,510 | 44 | 109 | 87 | 35.6% | 1.5% | 37.0% | 2.4% | 0.5% | 0.8% | 42.9% | 5.2% | 10.1% |
| 2020 | 38,132 | 51 | 121 | 98 | 35.7% | 1.4% | 31.7% | 2.4% | 0.7% | 1.1% | 41.8% | 5.8% | 12.0% |
| 2021 | 13,385 | 56 | 131 | 103 | 35.6% | 1.0% | 31.6% | 2.5% | 0.9% | 0.7% | 39.1% | 6.4% | 10.0% |
| 2022 | 7,212 | 68 | 172 | 122 | 37.6% | 1.1% | 26.5% | 3.1% | 1.2% | 0.5% | 38.0% | 6.9% | 11.7% |
| 2023 | 4,664 | 79 | 234 | 154 | 45.1% | 0.8% | 23.6% | 4.3% | 1.9% | 0.6% | 34.0% | 5.6% | 13.1% |
| 2024 | 2,565 | 69 | 218 | 118 | 33.0% | 0.6% | 25.5% | 4.5% | 1.9% | 0.4% | 33.9% | 8.7% | 16.6% |
| 2025 | 1,937 | 87 | 276 | 151 | 36.3% | 0.3% | 22.5% | 3.5% | 2.4% | 0.6% | 32.3% | 12.6% | 14.2% |
| 2026 | 2,994 | 83 | 232 | 147 | 36.5% | 0.9% | 22.0% | 4.1% | 2.6% | 0.3% | 31.1% | 11.8% | 13.9% |

- Means are about twice the medians in every year (long tail of guides, add-on releases, code): e.g. mean 94 vs median 50 in 2011.
- Quote-only posts (a quote with nothing typed) are rare throughout: 2006 1.6%, 2010 2.5%, 2014 1.9%, 2019 1.5%, 2025 0.3%.
- ASCII emoticons (typed `:) :D D: xD <3` …) carried most emoticon use: 2006 9.9%, 2008 13.1%, 2010 9.7%, 2012 5.4%, 2014 3.5%, 2017 1.7%. Smiley images by name per year are in `smileys_by_year.csv`.
- Code blocks: 2007 1.0%, 2011 0.2%, 2016 0.2% of posts.

![length](length_by_year.png)

![style](style_by_year.png)

![smileys](smileys_by_year.png)

## 2. Distinctive words per era

Top 30 per era by log-odds z-score against all other eras (the 30 most *under*-used words per era are also in `distinctive_terms_by_era.csv`; per-year top-200 terms in `top_terms_by_year.csv`):

| era | posts | tokens | most distinctive words (z-score) |
|---|---|---|---|
| 2005–2009 | 1,381,222 | 25,140,360 | clan (81), noob (52), i (51), blockland (50), it (50), fail (48), v9 (46), epic (45), ons (45), ussr (44), retail (44), you (42), build (42), granted (41), badspot (41), noobs (41), make (39), inserts (38), add (37), mote (37), roblox (36), wish (36), tails (36), script (35), plz (34), snot (34), qft (33), post (33), bricks (33), vista (33) |
| 2010–2012 | 4,311,211 | 72,211,397 | i (88), pony (63), minecraft (58), ponies (55), oh (50), my (50), god (43), topic (42), stupid (41), you (40), stocking (40), bro (38), derp (37), nope (33), me (33), mlp (32), mw2 (32), i'm (31), yes (30), hurr (30), awesome (30), asdf (29), bronies (29), notch (29), wat (28), love (28), brony (28), computer (28), ogm (28), luna (27) |
| 2013–2019 | 3,769,248 | 73,893,408 | literally (68), lmao (54), blf (52), tho (49), their (45), of (44), nal (42), tbh (42), forgetin (42), maxx (41), idk (40), as (40), issue (39), support (39), discord (37), rip (37), autism (37), orange (36), crust (36), cringe (36), pls (36), they're (34), nonnel (34), gamemode (34), op (34), there's (34), meme (34), m8 (34), definitely (33), ftfy (33) |
| 2020–2026 | 70,889 | 1,838,790 | brickadia (26), biden (22), geese (22), covid (19), fuzztoast (16), discord (12), epstein (12), vaccine (10), lamof (10), rallypack (9), corona (9), bcc (9), coronavirus (9), orange (9), biden's (9), crook (8), ballots (8), years (8), tiktok (7), simp (7), elon (7), israel (7), election (7), cheesepizza (7), grooming (7), kiwifarms (7), republicans (6), gaza (6), hamas (6), twitter (6) |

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

![eras](distinctive_terms_by_era.png)

## 3. Trend terms

Chosen from the era lists and yearly top-term tables as markers of game history (*retail*, *v8/v9*, *v20/v21*, *rtb*, *badspot*, *steam*, *brickadia*), community structure (*clan/noob*, *discord*) and internet culture (*minecraft*, *pony/mlp*, *literally/tbh*). Also checked and not plotted: *eval* is rare (max 0.24/10k in a year with ≥10k posts), *tdm* small (max 1.11), *cs* ambiguous (Counter-Strike, CS:S, other abbreviations; max 4.31). Per 10k own-text tokens; ‘peak’ = highest 3-month centred mean among months with ≥100k tokens (2006-07 … 2020-05):

| term | peak month (/10k) | 2006 | 2008 | 2010 | 2012 | 2014 | 2016 | 2018 | 2020 | 2022 | 2025 |
|---|---|---|---|---|---|---|---|---|---|---|---|
| retail | 2007-03 (24.4) | 5.21 | 1.30 | 0.26 | 0.16 | 0.09 | 0.14 | 0.12 | 0.32 | 1.19 | 0.00 |
| v8 | 2008-09 (3.0) | 0.00 | 1.56 | 0.37 | 0.22 | 0.11 | 0.10 | 0.09 | 0.17 | 0.23 | 0.00 |
| v9 | 2008-07 (6.1) | 0.00 | 3.56 | 0.20 | 0.12 | 0.03 | 0.02 | 0.07 | 0.10 | 0.00 | 0.00 |
| v20 | 2017-11 (0.9) | 0.00 | 0.01 | 0.04 | 0.23 | 0.20 | 0.16 | 0.11 | 0.20 | 0.46 | 0.00 |
| v21 | 2012-07 (1.9) | 0.00 | 0.00 | 0.00 | 1.01 | 0.18 | 0.14 | 0.16 | 0.33 | 1.14 | 0.00 |
| rtb | 2007-03 (9.9) | 10.50 | 3.39 | 3.18 | 2.42 | 2.57 | 0.97 | 0.66 | 0.51 | 0.91 | 0.00 |
| badspot | 2007-03 (17.8) | 16.40 | 6.75 | 3.27 | 3.45 | 3.53 | 2.72 | 3.39 | 3.71 | 6.21 | 3.46 |
| clan | 2006-07 (22.4) | 21.36 | 13.05 | 5.73 | 1.74 | 1.46 | 1.44 | 1.58 | 0.69 | 0.18 | 0.86 |
| noob | 2006-07 (7.4) | 6.29 | 4.49 | 1.58 | 0.66 | 0.38 | 0.20 | 0.25 | 0.45 | 0.00 | 0.32 |
| minecraft | 2011-03 (5.0) | 0.00 | 0.00 | 1.90 | 2.63 | 1.13 | 0.77 | 0.90 | 1.51 | 2.01 | 1.30 |
| pony | 2011-07 (6.8) | 0.07 | 0.04 | 0.06 | 2.34 | 0.27 | 0.12 | 0.33 | 0.06 | 0.00 | 0.00 |
| mlp | 2011-06 (2.3) | 0.00 | 0.00 | 0.00 | 0.89 | 0.21 | 0.16 | 0.16 | 0.00 | 0.00 | 0.54 |
| steam | 2020-05 (13.3) | 0.25 | 1.39 | 3.46 | 4.12 | 5.09 | 3.41 | 2.90 | 7.33 | 5.53 | 1.30 |
| literally | 2019-07 (8.9) | 0.35 | 0.31 | 0.69 | 1.51 | 3.03 | 4.73 | 7.37 | 8.49 | 7.67 | 4.21 |
| tbh | 2018-01 (2.9) | 0.00 | 0.04 | 0.06 | 0.34 | 0.55 | 1.59 | 2.32 | 1.17 | 1.14 | 0.43 |
| discord | 2019-01 (6.5) | 0.00 | 0.00 | 0.00 | 0.10 | 0.01 | 1.20 | 4.52 | 5.26 | 5.53 | 2.48 |
| brickadia | 2020-05 (8.8) | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.00 | 0.22 | 4.67 | 4.89 | 1.73 |

- *rtb* (Return to Blockland, the add-on platform) and *badspot* fall from 10.5 and
  16.4/10k in 2006 to 1.0 and 2.7 in 2016: early
  talk is about the game's infrastructure and its developer; later talk is not.
- Version names spike at release: *v9* to 6.1/10k (2008-07), *v21* to 1.9
  (2012-07).
- *minecraft* (2011-03) and *pony* (2011-07) are short 2010–2012 waves; *literally*
  climbs steadily from 0.31 (2008) to 8.49/10k (2020).
- *clan* falls from 21.4/10k (2006) to 1.5 (2014).

![trends](term_trends_monthly.png)

### Word censor

SMF's censor is applied when a page is rendered, so every archived post shows filtered text. Evidence that
fuck→*forget* and shit→*stuff* (substring replacement): the non-words *stuffty* (30,352), *bullstuff*
(22,098), *motherforgeter* (3,049) and *forgetin*
(12,996) occur. *loving* tracks *forget* closely (9.4 vs 9.6/10k in 2009,
21.5 vs 18.6 in 2018) and is probably the replacement for “fucking”
[inference]. Literal *fuck*/*shit* survive only via BBCode-split evasions; their rate is
0.90/10k in 2006 and 0.00 in 2009. Censor outputs jump in mid-2008
(*forget* 2.5/10k in 2007 → 9.6 in 2009,
3.9×) and then keep rising to
18.6 in 2018 — more (censored) swearing, though a change in the filter's word list around
2008 cannot be ruled out from the archive alone.

![censor](word_censor_monthly.png)

## 4. Topics (NMF)

NMF with 20 topics on TF-IDF of 238,092 sampled posts × 14,778 terms (≤15,000 posts per year; `topic_sample_sizes.csv`). Era columns are means of yearly prevalence (each year weighted equally); peak year is among years with ≥5,000 sampled posts.

| top words | overall | 2006–09 | 2010–12 | 2013–19 | 2020–26 | peak year |
|---|---|---|---|---|---|---|
| day, life, tell, little, making, feel, makes, real, come, long | 27.1% | 21.1% | 27.2% | 30.0% | 29.6% | 2017 |
| build, bricks, brick, nice, building, map, save, builds, idea, great | 5.4% | 7.8% | 5.4% | 4.4% | 3.7% | 2007 |
| game, playing, played, fun, buy, video, lego, badspot, engine, steam | 5.1% | 4.9% | 4.7% | 5.3% | 5.6% | 2019 |
| old, years, year, ago, remember, long, days, months, account, school | 5.0% | 3.7% | 4.5% | 5.3% | 7.6% | 2021 |
| loving, god, stupid, hate, damn, ass, handicapped, holy, hell, literally | 4.7% | 2.8% | 4.8% | 5.6% | 5.7% | 2018 |
| server, host, join, servers, admin, hosting, dedicated, client, ban, list | 4.7% | 6.1% | 4.6% | 4.1% | 3.6% | 2007 |
| edit, link, picture, avatar, file, download, image, page, button, forgot | 4.4% | 5.4% | 4.9% | 4.0% | 3.1% | 2009 |
| banned, forums, badspot, ban, reason, forum, account, user, posting, admin | 4.3% | 5.0% | 3.9% | 4.1% | 4.5% | 2006 |
| thought, cool, idea, guess, saw, funny, nice, looked, kinda, avatar | 4.1% | 4.1% | 4.3% | 4.0% | 3.9% | 2010 |
| play, games, fun, playing, steam, friends, online, played, computer, able | 4.1% | 4.0% | 4.5% | 4.0% | 3.6% | 2010 |
| work, tried, working, mod, works, fine, link, idea, script, version | 3.9% | 4.4% | 3.9% | 3.8% | 3.5% | 2007 |
| blockland, forums, roblox, folder, community, key, steam, rtb, version, retail | 3.9% | 5.1% | 3.4% | 3.1% | 4.9% | 2007 |
| add, ons, folder, download, list, file, rtb, client, mod, files | 3.5% | 4.4% | 3.5% | 3.1% | 2.6% | 2007 |
| love, god, hate, nice, great, gay, awesome, having, song, music | 3.3% | 2.7% | 3.7% | 3.4% | 3.5% | 2011 |
| help, problem, ask, tried, plz, section, map, fix, coding, pm | 3.3% | 4.0% | 3.3% | 3.0% | 2.3% | 2007 |
| thread, posting, drama, op, threads, forum, page, pictures, lock, pages | 3.2% | 2.2% | 2.9% | 3.6% | 4.1% | 2018 |
| forget, shut, holy, talking, ass, god, seriously, damn, bitch, wrong | 2.9% | 1.7% | 3.1% | 3.4% | 3.3% | 2018 |
| topic, drama, lock, topics, bump, forum, link, discussion, posting, page | 2.7% | 3.3% | 3.3% | 2.4% | 1.9% | 2009 |
| wish, granted, warning, review, reply, typing, die, reading, replies, computer | 2.3% | 3.1% | 2.3% | 1.9% | 2.0% | 2006 |
| clan, join, members, clans, ussr, leader, making, member, building, app | 2.1% | 4.1% | 1.8% | 1.3% | 1.1% | 2006 |

The largest component (day, life, …) is generic conversation and takes 27.1% of post weight: short chat posts resist topic modelling. The clan recruiting topic goes from 4.1% (2006–09) to 1.3% (2013–19) and 1.1% (2020–26). The building topic goes from 7.8% (2006–09) to 4.4% (2013–19) and 3.7% (2020–26). The server hosting topic goes from 6.1% (2006–09) to 4.1% (2013–19) and 3.6% (2020–26). The help requests topic goes from 4.0% (2006–09) to 3.0% (2013–19) and 2.3% (2020–26). The censored-profanity/insult topic goes from 2.8% (2006–09) to 5.6% (2013–19) and 5.7% (2020–26). The nostalgia (old/years/ago) topic goes from 3.7% (2006–09) to 5.3% (2013–19) and 7.6% (2020–26).

![topics](topics_by_year.png)

## Method

- **Own text.** `body_text` in forum.db *includes* quoted text (parse.py flattens the whole
  post div, quote headers and blockquotes included), so everything here is computed from `body_html`:
  SMF quote headers/footers and every `<blockquote>` (nested ones via a depth counter) are removed,
  as are code-block headers; `<br>`/block tags become newlines, remaining tags are stripped and entities
  unescaped. URLs are removed before tokenising and before emoticon/caps checks. Quoted text is therefore
  counted once, in the post that wrote it. "Incl. quotes" lengths use `length(body_text)`.
- **Flags** (share of posts, per year/month): *contains a quote* = any `<blockquote>`; *quote-only* =
  contains a quote and the own text has no letter/digit, no link and no image; *one-liner* = own text has a
  letter/digit, no newline, ≤40 chars, no link/image; *smiley image* = an `<img class="smiley">`
  outside quotes; *ASCII emoticon* = regex for `:) :( :D :P :o :c ;) :/ :3 D: c: xD XD <3 ^_^ -_- o_O T_T :'(`
  and variants (not preceded by a word char, colon, slash or `=`; not followed by a word char or slash);
  matched emoticons are removed before tokenising; *emoticon* = either; *shouting* = ≥10
  ASCII letters and ≥70% uppercase; *all-lowercase* = ≥10 letters, none uppercase;
  *external link* = an `<a class="bbc_link">` outside quotes; *embedded image* = `<img class="bbc_img">` outside
  quotes; *code block* = `<code class="bbc_code">` outside quotes.
- **Tokens.** Lowercased own text, regex `[a-z0-9]+('[a-z]+)*` (so *don't*, *v20*, *rtb* are tokens),
  keeping tokens with ≥1 letter and ≤30 chars. A single post contributes at most 5 occurrences of any one
  term (anti-spam clip); token totals (denominators) are unclipped. Year tables keep terms with ≥3
  (clipped) occurrences that year; month tables keep a term-month cell when the count is ≥2 and the term
  has ≥20 occurrences that year — monthly rates of rare terms are slight underestimates.
- **Distinctive words.** Era counts summed from yearly counts; vocabulary = terms with ≥50 occurrences in the
  whole corpus. For each era vs all other eras pooled: log-odds ratio with an informative Dirichlet prior whose
  pseudo-counts are the whole-corpus term counts (α_w = y_w, α₀ = N, as in "Fightin' Words", Monroe, Colaresi &
  Quinn 2008), z = δ / √(1/(y_i+α_w) + 1/(y_j+α_w)).
- **Trend terms.** Chosen from the era lists and top-term tables, plotted per 10k own-text tokens per month
  with a 3-month centred mean; months with <20k tokens are dropped and peaks use only months with ≥100k tokens
  (2006-07 … 2020-05; 2021–2026 months hold under 45k tokens each, so their rates are noisy — use
  the yearly table).
- **Topics.** Year-balanced sample: per year, the 15,000 posts with ≥15 tokens having the smallest
  deterministic hash of post id (= uniform random sample; small years contribute all eligible posts — see
  `topic_sample_sizes.csv`). TF-IDF (sublinear tf, ≤30k terms, min_df 20, max_df 0.2, English + forum filler
  stop-words), NMF (nndsvda init, seed 0). Topic prevalence = mean per-post normalised topic weight per year.

## Caveats

- Archive covers 98.8% of the forum's own post counter; ad rows (is_ad=1) excluded; timestamps are
  forum-local; 2005-10-01 lower bound drops 10 clock-bug posts and the 1 undated post.
- Volume collapses after 2016 (2020–2026 = 70,889 posts vs 4,311,211 in 2010–2012), so late-era
  rates come from a small, self-selected remnant community; the 2005 figures cover Oct–Dec only
  (2,786 posts).
- Standard emoticons are not converted to images on this forum (only five custom smileys exist as images), so
  the ASCII regex carries most of the emoticon measure; it can miss or over-match unusual emoticons.
- The display-time word censor (section 3) means profanity is counted under *forget*, *stuff*, *loving*, which
  are also ordinary words.
- Board mix changes over time (e.g. off-topic vs game boards), so text change is partly composition change.
- Username mentions and single prolific users can make a word "distinctive"; the per-post clip limits
  repetition spam but not many posts by one person.
- Signatures are not in the body and are excluded. Code blocks are kept as text (TorqueScript words like
  *function*, *eval* count).
