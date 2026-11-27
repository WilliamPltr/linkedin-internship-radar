# linkedin-internship-radar

[![CI](https://github.com/WilliamPltr/linkedin-internship-radar/actions/workflows/ci.yml/badge.svg)](https://github.com/WilliamPltr/linkedin-internship-radar/actions/workflows/ci.yml)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
![License: MIT](https://img.shields.io/badge/license-MIT-lightgrey)

A small program that searches LinkedIn posts for internship offers every 30-60 minutes, throws away the obvious
noise locally, has Gemini read and score the rest, and sends me an e-mail with the offers worth answering: who
posted it, their headline, and the address to write to.

<p align="center"><img src="docs/email.png" width="440" alt="Alert e-mail with two scored internship offers (fictional data)"></p>

## Background

I'm a business-school student looking for a finance internship in Paris for 2027. A lot of these offers start
as a LinkedIn post from someone on the team ("our M&A team is looking for its next intern, CV to
firstname.lastname@bank.com"). They get a flood of CVs the same day and show up on job boards days later, or
never. LinkedIn has job alerts but nothing for posts, and post search returns mostly noise.

The code was the easy part. Most of the time went into figuring out which searches actually return posts by
people who hire, and I wrote that down with the numbers in [docs/search-playbook.md](docs/search-playbook.md).

## First week

22-27 November 2026, finance internships in Paris:

| | |
|---|---|
| runs / searches | 73 / 333, no checkpoint or CAPTCHA |
| new posts read | 2,150, of which 92 % dropped by the local filter |
| sent to Gemini | 161 (free tier) |
| e-mailed | 73 posts, at most one e-mail per run |
| delay after publication | median 3.2 h, 17 of 54 leads under 2 h |

## What I learned about LinkedIn search

1. Search for the job title in the local language (`stagiaire M&A`), not a sentence. `je recrute un stagiaire`
   or `I'm hiring an intern` bring people from every industry and country.
2. LinkedIn indexes e-mail addresses in posts. Searching `ca-cib.com` returns posts that contain an
   `@ca-cib.com` address, which are almost all desk interns looking for their successor. It works for some
   domains and returns nothing for others, so test each one.
3. Interns recruit their own replacement and always phrase it the same way (`recherche son prochain stagiaire`).
   The scoring rubric has to know that a "student" headline can be the hiring team.
4. Cities, hashtags, quotes, boolean operators and English all made results worse.
5. Only keep posts written by people. Company pages and job relays can be dropped before calling the LLM.
6. In the scoring rubric, hard caps worked better than negative weights ("outside finance: 15 max",
   "third-party relay: 20 max").
7. Measure a query with `radar probe` before adding it, and let the weekly report tell you which ones never
   find anything new.
8. Some markets don't hire in public. Switzerland gave 0 leads in 12 searches.

## How it works

Chromium runs headed on a virtual screen with a persistent profile that I logged into by hand. It goes out
through one static residential IP and browses slowly: the home feed first, then 3-4 searches. New posts go
through a local filter, the remaining ones are screenshotted, their short links resolved, and Gemini scores
them against a rubric written in plain language, answering in a fixed JSON schema. Each run sends at most one
e-mail. A checkpoint, a CAPTCHA or a proxy failure stops all runs and sends a warning; nothing retries on its own.

The details (extracting posts from the 2026 UI, reading the publication time from the post id, the network
setup) are in [docs/how-it-works.md](docs/how-it-works.md).

## Quick start

```bash
sudo apt-get install -y python3-venv xvfb x11vnc novnc websockify
git clone https://github.com/WilliamPltr/linkedin-internship-radar.git && cd linkedin-internship-radar
deploy/install.sh                 # venv, Chromium, `radar` command, systemd user units
$EDITOR secrets.env               # proxy, Gemini key, SMTP
$EDITOR config.local.toml         # your address, profile, rubric, queries (copied from examples/finance-paris.toml)
radar login                       # log in once, by hand, through noVNC
radar probe "stagiaire M&A" --date week --score 5
systemctl --user enable --now radar.service radar-report.timer
```

The full setup, including how to pick a proxy and the AppArmor fix for Ubuntu 24.04+, is in
[docs/setup.md](docs/setup.md).

## Using it for another search

All the search-specific settings live in `config.local.toml`, which is merged over the defaults in `config.toml`:

- `[scoring] profile` and `criteria`: who you are and how to score a post, in plain language
- `[search] fast_queries` and `queries`: queries run often, and the ones that rotate
- `[filter]`: role words, field words, e-mail domains of the employers you care about, exclusions
- `[browser]`: locale and timezone matching the proxy's country

`examples/finance-paris.toml` is the profile I run, with a comment on each query. The code itself knows nothing
about finance; a data-science internship in Berlin would just be another profile file.

## Commands

| | |
|---|---|
| `radar status` | service state, next run, recent runs, LLM calls today |
| `radar run -v [--no-mail]` | run once now |
| `radar probe "q1" "q2" [--date week] [--score N]` | measure up to 4 queries without touching production data |
| `radar leads`, `radar rate <id> good\|meh\|bad` | rate what you received |
| `radar report` | per-query results, detection delay, suggestions (also e-mailed on Sundays) |
| `radar login`, `pause`, `resume`, `logs -f`, `test-email` | |

## Responsible use

LinkedIn's User Agreement does not allow automated access. This is a personal tool that I'm publishing to share
what I learned. If you run it, the risk to your account is yours. I tried to keep it gentle:

- it only reads: no likes, comments, connection requests, messages or follows
- a few searches per run, runs 30-60 min apart during the day, around 20 runs a day
- you log in yourself; no password is stored, and a CAPTCHA or checkpoint stops everything until you look at it
- posts stay on your machine for your own job search. Don't republish them or use them to build profiles of
  people. A secondary account is a good idea.

## Development

```bash
python3 -I -m unittest discover -s tests -v      # offline, no request to LinkedIn or Gemini
```

```
radar/        cli.py  linkedin.py (browser session, extraction)  run.py (one run)  probe.py  report.py
              filters.py (pre-filter, ids)  llm.py  enrich.py  proxy.py (relay)  browser.py  login.py
              mailer.py  ops.py (scheduler, status)  common.py (config, state, database)
config.toml   engine defaults          examples/   search profiles
deploy/       install.sh, systemd user units, AppArmor profile
docs/         setup, how it works, search playbook
```

## License

MIT
