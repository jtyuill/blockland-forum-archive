# Archive integrity audit

Database: `data/forum.db`, audited 2026-11-05T18:24:10Z.

## Totals vs the forum's own counters

| | Forum says | Archived | Ratio |
|---|---:|---:|---:|
| Posts | 9,651,626 | 9,532,581 | 98.77% |
| Topics | 279,675 | 274,486 | 98.14% |
| Boards | 30 | 22 | |
| Members | 119,775 registered | 16,920 ids seen, 16,920 posted | |

## Post rows

- Real posts: 9,532,581
- Ad rows (`is_ad=1`): 780,399 (780,398 with synthetic negative ids)
- Real + ads = 10,312,980 = `COUNT(*) FROM posts`
- Null `posted_at`: 1 [10091412]
- Posted before 2005-10-01: 10 [31322, 31333, 31337, 31339, 31346, 31365, 31378, 31409, 31411, 31642]
- Null author: 2,326; empty `body_text`: 133,864
- Duplicate posts (same topic/author/time/body, different id): 0 groups
- Quote references: 4,432,986 from 3,989,910 posts; 6,960 (0.16%) point outside the archive
- Topics whose posts carry more than one board id: 0

## Topic coverage (archived posts vs listing replies+1)

- Topics: {'exact': 274370, 'more': 7, 'fewer': 109}
- Expected from listings: 9,533,307; short by 738, over by 12
- Topics with no posts: 2; post topic ids missing from topics: 0

| Topic | Title | Expected | Archived |
|---:|---|---:|---:|
| 132788 | Your BL_ID as a topic? | 85 | 40 |
| 177313 | What topic is your BL_ID? | 76 | 31 |
| 319719 | RIPiecrust | 61 | 17 |
| 319509 | should pie crust/pastry crust/woof be made BOS | 177 | 138 |
| 319668 | Badspot & Rotondo - Completely incompetent lately | 449 | 424 |
| 310325 | Why is All Lives Matter considered tribal? | 62 | 39 |
| 23352 | Ctrl + V game. | 8,696 | 8,681 |
| 66566 | Re: Love Blockland? You'll love this! | 22 | 7 |
| 110830 | ohhh, a new board? | 29 | 14 |
| 137632 | A Ghost - General bullstuff and friendry | 17 | 2 |
| 172245 | What is your destiny? | 21 | 6 |
| 186935 | I'm going to travel into the PAST! (IT'S A JOKE) | 28 | 13 |
| 203307 | Jasa and Furd's CRP [OPEN!] | 131 | 116 |
| 223898 | Trip to Fail Bin? | 23 | 8 |
| 299007 | The Chronology of the Blockland Forums | 1,414 | 1,401 |

## Crawl state

- Frontier: {'done': 814235, 'gone': 19}
- Pages: {'board': {'pages': 13746, 'non_200': 0}, 'home': {'pages': 1, 'non_200': 0}, 'profile': {'pages': 16920, 'non_200': 0}, 'stats': {'pages': 1, 'non_200': 0}, 'topic': {'pages': 783567, 'non_200': 0}}
- Member profiles fetched: 16,920
- Topics with `gone` pages or `content_status<2`: 15 (5 marked complete despite a gone page)

| Topic | Title | Pages | Stored | Gone | Status |
|---:|---|---:|---:|---:|---:|
| 23352 | Ctrl + V game. | 580 | 579 | 1 | 1 |
| 42328 | Homer | 2 | 1 | 1 | 1 |
| 42413 | Shooting Range | 1 | 0 | 1 | 0 |
| 66566 | Re: Love Blockland? You'll love this! | 2 | 1 | 1 | 2 |
| 89136 | slm987 | 2 | 1 | 1 | 1 |
| 110830 | ohhh, a new board? | 2 | 1 | 1 | 2 |
| 132788 | Your BL_ID as a topic? | 6 | 3 | 3 | 1 |
| 134427 | destro2426 - HURR SHOO MEE HAO 2 MAEK CARZ IN BL!! | 2 | 1 | 1 | 1 |
| 137632 | A Ghost - General bullstuff and friendry | 2 | 1 | 1 | 2 |
| 172245 | What is your destiny? | 2 | 1 | 1 | 2 |
| 177313 | What topic is your BL_ID? | 6 | 3 | 3 | 1 |
| 203307 | Jasa and Furd's CRP [OPEN!] | 9 | 8 | 1 | 1 |
| 219652 | Impersonator Badspot | 3 | 2 | 1 | 1 |
| 223898 | Trip to Fail Bin? | 2 | 1 | 1 | 2 |
| 241469 | Add-on breaking client-side add-ons | 1 | 0 | 1 | 0 |

## Board listings re-parsed

Rows repeated across pages mean the server answered a page with another page's topics; the topics that belonged there were never listed.

| Board | Pages | Listed rows | Distinct topics | Repeated | Pages sharing topics | Short pages |
|---:|---:|---:|---:|---:|---:|---:|
| 1 | 1,046 | 20,900 | 20,900 | 0 | 0 | 1 |
| 14 | 5,356 | 107,113 | 106,924 | 189 | 21 | 1 |
| 29 | 739 | 14,765 | 14,765 | 0 | 0 | 1 |
| 31 | 673 | 13,456 | 13,384 | 72 | 8 | 0 |

## Pages to refetch

Topic pages re-parsed for short/incomplete topics: 28,237.

92 URLs in `refetch_urls.txt`:

- 42 × topic page has N of M posts
- 29 × board listing shares topics with another page
- 19 × not stored
- 2 × board listing has N of M topics

### Refetch history

72 pages were fetched a second time; their first copies are in `data/raw_superseded/`. Re-parsing both copies:

- Topic pages: {'identical': 42} (same real post ids = identical)
- Board listings: {'identical': 10, 'changed': 20}; topic ids that appeared only in the new copy: 79, of which not in the topic census: 0
- URLs flagged above that were already refetched: 71 of 92

## Boards

| Id | Board | Topics listed | archived | Posts listed | archived | Ratio |
|---:|---|---:|---:|---:|---:|---:|
| 1 | General Discussion | 20,901 | 20,900 | 627,965 | 626,650 | 99.79% |
| 3 | Help | 26,135 | 26,135 | 182,473 | 182,402 | 99.96% |
| 9 | Clan Discussion | 4,567 | 4,567 | 264,464 | 264,567 | 100.04% |
| 13 | AoT General | 1,810 | 1,810 | 35,001 | 35,001 | 100.00% |
| 14 | Off Topic | 107,114 | 106,934 | 4,405,695 | 4,413,260 | 100.17% |
| 16 | AoT Clan Discussion | 170 | 170 | 4,486 | 4,486 | 100.00% |
| 19 | Forum Games | 4,314 | 4,314 | 648,767 | 649,197 | 100.07% |
| 20 | Gallery | 14,248 | 14,248 | 318,953 | 318,827 | 99.96% |
| 24 | Music | 3,917 | 3,917 | 29,842 | 29,802 | 99.87% |
| 26 | Mapping Help | 1,215 | 1,215 | 8,805 | 8,805 | 100.00% |
| 28 | Suggestions & Requests | 26,461 | 26,461 | 285,629 | 285,147 | 99.83% |
| 29 | Modification Help | 14,766 | 14,765 | 273,161 | 272,964 | 99.93% |
| 31 | Drama | 13,456 | 13,384 | 783,220 | 784,333 | 100.14% |
| 32 | Games | 23,475 | 23,475 | 1,074,565 | 1,075,514 | 100.09% |
| 34 | Add-Ons | 4,456 | 4,456 | 197,870 | 197,592 | 99.86% |
| 35 | Maps | 336 | 336 | 19,530 | 19,530 | 100.00% |
| 37 | Faces, Decals, Prints | 1,822 | 1,822 | 32,687 | 32,773 | 100.26% |
| 39 | Creativity | 4,593 | 4,593 | 292,231 | 292,897 | 100.23% |
| 41 | Development | 70 | 70 | 25,082 | 25,107 | 100.10% |
| 43 | Game Modes | 198 | 198 | 4,955 | 4,943 | 99.76% |
| 44 | Environment Files | 138 | 138 | 2,341 | 2,345 | 100.17% |
| 45 | April Fools 2016 | 578 | 578 | 7,249 | 6,439 | 88.83% |

## By year (statistics page vs archive, by post date)

| Year | Stat posts | Archived | Ratio | Stat topics | Archived topics |
|---:|---:|---:|---:|---:|---:|
| 2009 | 406,927 | 413,163 | 101.53% | 14,721 | 14,461 |
| 2010 | 1,404,613 | 1,353,891 | 96.39% | 43,675 | 40,708 |
| 2011 | 1,534,818 | 1,499,624 | 97.71% | 39,251 | 37,336 |
| 2012 | 1,480,798 | 1,457,696 | 98.44% | 35,464 | 34,452 |
| 2013 | 956,725 | 941,989 | 98.46% | 27,141 | 26,146 |
| 2014 | 909,675 | 902,348 | 99.19% | 23,368 | 22,830 |
| 2015 | 715,893 | 710,343 | 99.22% | 17,708 | 17,411 |
| 2016 | 588,117 | 584,985 | 99.47% | 15,166 | 14,846 |
| 2017 | 350,876 | 374,705 | 106.79% | 8,835 | 9,424 |
| 2018 | 195,729 | 193,368 | 98.79% | 5,735 | 5,553 |
| 2019 | 63,190 | 61,510 | 97.34% | 2,946 | 2,666 |
| 2020 | 38,742 | 38,132 | 98.43% | 1,777 | 1,692 |
| 2021 | 13,497 | 13,385 | 99.17% | 867 | 858 |
| 2022 | 7,211 | 7,212 | 100.01% | 347 | 346 |
| 2023 | 4,680 | 4,664 | 99.66% | 185 | 181 |
| 2024 | 2,666 | 2,565 | 96.21% | 209 | 132 |
| 2025 | 1,942 | 1,937 | 99.74% | 110 | 108 |
| 2026 | 2,981 | 2,994 | 100.44% | 223 | 222 |

Archived posts dated before the statistics page begins (2009-08): 968,069 across 47 months.

## Raw pages

- Checked 814,235: {'ok': 814235}
