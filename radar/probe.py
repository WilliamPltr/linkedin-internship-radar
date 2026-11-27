"""`radar probe`: measure what a search query is worth BEFORE putting it in production.

One browser session, at most 4 searches, nothing written to the production tables. For each query it
prints the table used in docs/search-playbook.md:
  n     posts on the page
  P     posts written by people (/in/ profiles), the only ones kept with authors = "people"
  P+pf  people posts that pass the local pre-filter (= LLM calls it would cost)
  L     with --score: P+pf posts the LLM scores >= threshold (= leads)
Raw results (texts, authors, scores) go to data/probes/<timestamp>.json.
"""
import json
import logging
import time

from .common import DATA, Lock, ago, config, db, llm_calls_today, llm_count, load_state, now_local, update_state
from .filters import is_person, post_id, posted_at, prefilter
from .proxy import Network

log = logging.getLogger("radar.probe")
MAX_QUERIES = 4


def probe(queries: list[str], sort: str, date: str, score: int, verbose: bool = False):
    cfg = config()
    if not 1 <= len(queries) <= MAX_QUERIES:
        raise SystemExit(f"1 to {MAX_QUERIES} queries per probe")
    st = load_state()
    if st.get("blocked"):
        raise SystemExit(f"blocked ({st['blocked'].get('kind')}): `radar login` then `radar resume` first")
    gap = cfg["probe"]["min_gap_min"] * 60
    last = max(st.get("last_linkedin", 0), (st.get("last_run") or {}).get("at", 0))
    if time.time() - last < gap:
        raise SystemExit(f"last LinkedIn session {int((time.time() - last) / 60)} min ago: "
                         f"wait {int((gap - time.time() + last) / 60) + 1} more min ([probe] min_gap_min)")
    from .linkedin import Blocked, Session
    from .run import finalize, score_one
    out = {"at": now_local(cfg).isoformat(timespec="minutes"), "sort": sort, "date": date, "searches": []}
    with Lock(), Network(cfg) as net:
        log.info("exit IP %s", net.check())
        update_state(last_linkedin=time.time())
        try:
            collect(cfg, net, Session, queries, sort, date, out)
        except Blocked as b:  # same rule as a run: block everything until you look
            update_state(blocked={"kind": b.kind, "detail": b.detail, "at": time.time()})
            raise SystemExit(f"LinkedIn BLOCK ({b.kind}: {b.detail}). Runs blocked: `radar login`, then `radar resume`.")
        if score:
            con = db()
            budget = score
            for srch in out["searches"]:
                for r in srch["posts"]:
                    if budget <= 0 or not (r["person"] and r["prefilter"]):
                        continue
                    if llm_calls_today(con, cfg) >= cfg["limits"]["llm_daily_cap"]:
                        budget = 0
                        break
                    raw = {**r["_raw"], "age": r["age"], "query": srch["query"]}
                    try:
                        res = finalize(net, cfg, raw, {}, score_one(net, cfg, raw, lambda: llm_count(con, cfg)))
                        r["llm"] = {k: res.get(k) for k in ("score", "company", "team_or_role", "location", "reason")}
                    except Exception as e:
                        r["llm"] = {"error": str(e)[:200]}
                    budget -= 1
    for srch in out["searches"]:
        for r in srch["posts"]:
            r.pop("_raw", None)
    d = DATA / "probes"
    d.mkdir(exist_ok=True)
    f = d / f"{now_local(cfg):%Y%m%d-%H%M}.json"
    f.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    print(table(out, cfg["scoring"]["threshold"], bool(score)))
    print(f"\nraw results: {f}")


def collect(cfg, net, Session, queries, sort, date, out):
    with Session(cfg, net) as s:
        s.read_feed()
        for q in queries:
            posts = s.search(q, sort, date, max_posts=cfg["probe"]["max_posts"], max_scrolls=cfg["probe"]["max_scrolls"])
            rows = []
            for p in posts:
                person, pf = is_person(p.get("author_url")), prefilter(p["full"], cfg["filter"])
                if person and pf:
                    p = s.capture(p)
                rows.append({"id": post_id(p["urn"]), "urn": p["urn"], "person": person, "prefilter": pf,
                             "author": p.get("author_name"), "author_url": p.get("author_url"),
                             "age": ago(posted_at(p["urn"])), "text": p["text"][:1500], "_raw": p})
            out["searches"].append({"query": q, "posts": rows})
            log.info("%s: %d posts", q, len(rows))


def table(out: dict, threshold: int, scored: bool) -> str:
    lines = [f"{'query':<42} {'n':>3} {'P':>3} {'P+pf':>4}" + (f" {'L':>3}" if scored else "")]
    for s in out["searches"]:
        ps = s["posts"]
        p = sum(r["person"] for r in ps)
        ppf = sum(r["person"] and r["prefilter"] for r in ps)
        line = f"{s['query'][:42]:<42} {len(ps):>3} {p:>3} {ppf:>4}"
        if scored:
            line += f" {sum(((r.get('llm') or {}).get('score') or 0) >= threshold for r in ps):>3}"
        lines.append(line)
        for r in ps:
            if scored and ((r.get("llm") or {}).get("score") or 0) >= threshold:
                lines.append(f"    {r['llm']['score']:>3}  {r['llm'].get('company') or '?'} | "
                             f"{(r['llm'].get('team_or_role') or '')[:40]} | {r['author']}")
    return "\n".join(lines)
