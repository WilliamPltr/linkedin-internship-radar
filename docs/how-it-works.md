# How it works

```mermaid
flowchart LR
  A[scheduler<br>random 30-60 min] --> B[exit IP check]
  B -->|proxy OK| C[home feed<br>+ 3-4 searches]
  B -->|proxy down| X[run cancelled<br>health e-mail]
  C --> D[dedup by post id<br>SQLite]
  D --> E[local pre-filter<br>92 % dropped]
  E --> F[screenshot + images + PDF<br>lnkd.in resolved]
  F --> G[Gemini<br>JSON schema, 0-100]
  G --> H[closed-offer cap<br>dedup same offer]
  H --> I[one e-mail per run]
```

## Browser

- Chromium runs headed on a virtual screen (Xvfb `:99`, 1920x1080) and is driven by
  [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright-python), a Playwright fork that hides the usual
  automation flags. Headless Chromium differs from a desktop browser in many small ways, a headed one much less.
- The profile (`browser-profile/`) is persistent, so cookies, cache and local storage carry over between runs.
  You log in by hand with `radar login`, which starts the same Chromium binary with no automation attached and
  shows it in your browser through noVNC. The program never stores or types a password and never solves a
  CAPTCHA; one stops everything (see "Safety stops").
- The browser's locale and timezone (`[browser]`) match the proxy's country.
- Pace: each session starts by scrolling the home feed, waits 6-18 s between searches, moves the mouse,
  scrolls by 110-260 px with jitter and sometimes back up, and pauses 1.2-3.5 s. Queries are shuffled, and runs
  are 30-60 min apart at random during the day (80-150 min on weekends).
- The only clicks are "see more" on a post and "show more results". It never likes, comments, connects,
  messages or follows.

## Network

All traffic goes through a local relay (`radar/proxy.py`) whose only destination is the upstream proxy.
Chromium talks to the relay, and the relay adds the proxy credentials, since Chromium can't take them on the
command line. If the proxy is down the relay answers 502 and nothing goes out; there is no fallback to the
server's own IP. Before each run the exit IP is fetched through the relay and compared with the machine's direct
IP, and the run is cancelled if they match. WebRTC is limited to proxied UDP and QUIC is turned off so nothing
goes around the proxy. Link resolution and media downloads use the same relay.

Some providers refuse CONNECT to a few third-party domains (HTTP 403 in the log). LinkedIn isn't affected.

## Extracting posts from the 2026 UI

LinkedIn's CSS classes are obfuscated and change often, so the extractor only uses structure:

- **card**: `[role="listitem"][componentkey^="update-card-focus"]`
- **post id**: the card contains an element whose id looks like `<base64>-replaceableCommentTools...`. The base64
  prefix is a small protobuf message: the field number (1, 2 or 3) gives the kind (`activity`, `ugcPost`,
  `share`) and the varint value is 2 × the numeric id. Decoded in the page with BigInt
  (`EXTRACT_JS` in `radar/linkedin.py`). Fallback for the older UI: a plain `urn:li:activity:<id>` in the HTML.
- **publication time**: LinkedIn ids are snowflake-like, `id >> 22` is the creation time in milliseconds.
  That gives the exact age of a post without parsing "2h" labels, and the detection delay in the report.
- **author**: the first `/in/`, `/company/`, `/school/` or `/showcase/` link that is not part of a "X liked this" line.
  `/in/` means a person.
- **text**: `[data-testid="expandable-text-box"]`, expanded with "see more" before the screenshot.
- **media**: images from `media.licdn.com/dms/image` (avatars and logos excluded), documents (PDF carousels)
  from `media.licdn.com/dms/document`.

If a search returns 0 posts, a screenshot is saved to `data/last_page.png`; after 3 runs in a row with 0 posts a
health e-mail says the page probably changed.

## Scoring

Only posts that pass the pre-filter are scored. The LLM gets the post text (marked as untrusted data, against prompt
injection), the author header, the resolved links, a JPEG screenshot of the card, up to 3 images and the
first PDF. Many offers are an image or a carousel, and the e-mail address is often only in the picture. The
answer is forced into a JSON schema (company, role, location, period, duration, visa, author headline, every
e-mail, application links, summary, score, one-line reason). Plain REST, no SDK, `temperature = 0.2`.

Models are tried in order (`[scoring] models`), each with its own free quota. On a 503 or a timeout it moves
to the next model. If all of them are overloaded it retries after 30 s and 60 s, within 4 minutes per run, and
otherwise leaves the post `pending` for the next run (10 attempts max). Daily and per-run caps keep usage inside
the free tier.

After scoring, a regex caps closed or filled offers at 15, and an offer (company + role) reposted by several
accounts is only e-mailed once in 30 days.

## Safety stops

| Event | What happens |
|---|---|
| redirect to `/checkpoint`, `/challenge`, CAPTCHA iframe | stops at once, runs are blocked, health e-mail; `radar login` then `radar resume` |
| redirect to login / authwall, `li_at` cookie missing | same, kind `session` |
| proxy unreachable, exit IP = own IP | run cancelled before any LinkedIn request, one e-mail until it recovers |
| 0 posts 3 runs in a row | health e-mail with the screenshot path |
| unexpected error | logged, e-mail at most every 6 h |

Nothing retries after a block. Insisting is how accounts get restricted.

## Data kept

Everything stays local, in `data/` (mode 700): `radar.db` (every post seen with its text and score, runs, searches
and which posts each search returned, your ratings, LLM usage), `configs/` (each configuration version used by a
run), `shots/` (screenshots of candidates), `sent/` (every e-mail), `probes/`, `llm.jsonl`, `radar.log`.
The weekly report and the tuning are built on this history.
