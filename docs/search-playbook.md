# Search playbook

LinkedIn post search is not a job board. Most results are relay pages, candidates looking for an internship, or
"we're hiring" posts from the other side of the world. These notes come from 96 experimental searches (three
sessions, 22-24 November 2026) and 333 production searches, all looking for finance internships in Paris. The
numbers only apply to that niche, but the patterns held for every kind of query I tried.

## Measuring a query

```console
$ radar probe "stagiaire M&A" "offre de stage desk" --date week --score 10
query                                        n   P P+pf   L
stagiaire M&A                               27  11    8   4
offre de stage desk                          6   5    2   2
```

| Column | Meaning |
|---|---|
| `n` | posts on the results page. Not very useful: LinkedIn pads weak queries with unrelated posts |
| `P` | posts by people (`/in/` profiles), the only ones kept with `authors = "people"` |
| `P+pf` | people posts that pass the local pre-filter, i.e. how many LLM calls the query costs |
| `L` | posts the LLM scores above the threshold, i.e. what the query is worth |

Look at `L` and at `L / P+pf`, over a week (`--date week`) rather than 24 h. One day, and a Sunday in
particular, is too small a sample. Later, the weekly report shows which queries only find leads that other
queries already found ("alone = 0"); those can be removed.

## What worked

### Short job titles in the local language

Recruiters write the post as an offer with the title in it ("On recrute un(e) stagiaire Analyste M&A pour fin
janvier 2027"), so the query should be the title and nothing more.

| Query (one week) | P+pf | Leads | |
|---|---:|---:|---|
| `stagiaire M&A` | 8 | 4 | best single query, 4 of the 11 leads of the first night |
| `stagiaire asset management` | 5 | 3 | |
| `stagiaire M&A janvier 2027` | 8 | 3 | |
| `stagiaire analyste M&A` | 8 | 2 | |
| `stage analyste asset management` | 2 | 2 | |
| `stagiaire analyste private equity` | 3 | 1 | |
| `stagiaire banque privée` | 2 | 1 | |

### E-mail domains

LinkedIn search indexes e-mail addresses. `ca-cib.com` returns posts containing an `@ca-cib.com` address, and
nearly all of them are desk interns or analysts recruiting their successor ("CV à prenom.nom@ca-cib.com").
These are the best leads I got: a named person, a direct address, and usually hours before any job board.

| Query (one week) | People posts with a real address | Leads |
|---|---:|---:|
| `ca-cib.com` | 3 | 1 (new, scored 85-90) |
| `bnpparibas.com stage` | 2 / 2 | 1 |
| `sgcib.com`, `socgen.com`, `gs.com`, `amundi.com` | 0 | 0 |
| `pictet.com`, `lombardodier.com`, `ubp.ch`, `ardian.com`, `eurazeo.com` | 0 | 0 |

It only works for domains people actually write in posts, so each one needs testing. The pre-filter uses the
same idea: an address at a bank or fund domain (`[filter] email_domains`) is enough to send a post to the LLM.

### Interns hiring their successor

Interns post their own replacement and use the same words every time: `recherche son prochain stagiaire`
(2 leads), `recherche son futur stagiaire` (1 new lead, first result in 24 h). Their headline says "student",
so the rubric explicitly counts them as part of the hiring team.

### Trading desks

Desk interns title their post `***OFFRE DE STAGE*** [Assistant Sales ...]`. `offre de stage desk` gave 2 people
posts past the pre-filter and both were desk offers (one new). `stage XVA` and `offre de stage assistant trader`
work the same way for market roles.

### A few broad queries, run often

The same posts come back across queries (one offer was found by 5 of them). In this niche there are only
10-12 posts a week from real finance recruiters in France. So a run spends 3 slots on the fast lane
(`fast_queries`, each one comes back every couple of runs) and 1 on a rotation of narrower queries (`queries`).
`radar report` helps decide which query goes where.

### Relevance sort

`sort = "relevance"` with `date = "24h"` puts the day's posts first, then LinkedIn fills the page with
worldwide posts that the pre-filter drops at no cost. See the note on "latest" below.

## What didn't work

| Query type | Example | Result |
|---|---|---|
| First person, generic | `je recrute un stagiaire`, `I'm hiring an intern` | people from every field and country, 1 lead per 8-9 LLM calls at best |
| English | `looking for an intern to join our team` | 13 people posts past the pre-filter, all HR in Asia or the Middle East |
| City in the query | `je recrute un stagiaire Genève`, `hiring an intern Geneva` | 0, the city is ignored or matches noise |
| Hashtags | `#stage #privateequity` | 0 |
| Operators, quotes | `stage AND "private equity"` | worse or empty |
| `authorIndustry` URL filter | | LinkedIn then ignores the keywords |
| Company + title | `stagiaire Pictet`, `stage H/F` + a bank name | the name is dropped, same as searching "stagiaire" |
| Other successor phrasings | `mon remplaçant`, `ma relève`, `my replacement` | 0 leads in 4 searches |
| HR titles | `chargée de recrutement stage banque`, `talent acquisition stage finance` | HR people from every industry |
| Ambiguous words | `stage sales trading`, `stagiaire structuration`, `stage produits structurés` | B2B sales, construction, composite materials |
| Too rare | `stagiaire dette privée`, `stage leveraged finance` | no lead |

I tried `sort = "latest"` twice, since it promises fresh posts and no padding. Over a week it returns the same
posts as relevance, ordered by date. In production, though, it dropped the "M&A" from `stagiaire M&A` (the `&`
seems to break it, and I got the 25 latest posts mentioning "stagiaire" in France), and it returned nothing for
`stagiaire banque privée` over 24 h. I went back to relevance. If you want to try it, test the exact query first.

Switzerland gave 0 leads in 12 searches (bank names, e-mail domains, French and German wording). Swiss private
banks seem to hire interns through career sites and schools rather than through employee posts, so post search
is not the right tool there, and probably not in other markets where hiring isn't done in public.

## Filtering

Production, 22-27 November 2026: 2,150 new posts read, 1,987 dropped locally (92 %), 161 sent to the LLM,
73 e-mailed. The local filter (`[filter]`) does three cheap things:

- With `authors = "people"`, company and relay pages never reach the LLM. About two thirds of a results page
  is people; job-title queries in particular bring lots of aggregator pages.
- A post needs a role term and a field term, or an address at a target domain. Role terms match whole words
  ("intern" must not match "international"), and "stage" alone only counts in French phrasings ("un stage",
  "stage de 6 mois") because of "early stage".
- `exclude_regex` drops candidates and announcements ("je recherche un stage", "looking for an internship",
  "I accepted an offer", "aidez-moi"...). On 61 real posts it removed 8 noise posts and no real lead.

## Scoring

The rubric in `examples/finance-paris.toml` adds points: 40 for a real offer, +15 if the author is on the hiring
team, +20 for the target field, +15 for the location, +10 for the period, +10 for a direct contact, and so on.
My first version took 30 points off for "outside finance", and 6 of the 9 posts above the threshold in the first
test were HR or engineering offers posted by Paris managers (40 + 15 + 15 - 30 = 40). Replacing the penalty with
caps fixed it: outside the field is 15 at most and a third-party relay 20 at most, whatever else the post has.
A regex (`closed_regex`) also caps closed or filled offers at 15, because two different models gave a
"//CLÔTURÉ\\" post 70-75.

Rate the leads you get with `radar rate <id> good|meh|bad`. The weekly report lists the posts where your rating
and the LLM's score disagree, which is where the rubric needs changing.

## Gemini free tier

Out of 248 logged calls, the free Flash-Lite models answered 503 (overloaded) 124 times and 429 (quota) 72 times,
mostly in the afternoon Paris time. With 4 models tried in order, 81 % of posts were scored on the first pass.
The rest were retried after 30 and 60 s, then left for the next run (up to 10 attempts), and none was lost.
Every call is logged in `data/llm.jsonl` if you want to check this on your side.

## Detection delay

The median time between publication and e-mail was 3.2 h over 54 leads, 17 of them under 2 h, with runs every
30-60 min on weekdays. The post id contains the publication time (see [how-it-works.md](how-it-works.md)), so the
weekly report can measure it for every lead.
