"""One run: network check -> feed + searches -> local pre-filter -> LLM score -> one e-mail."""
import json
import logging
import random
import time

from . import enrich, mailer
from .common import SHOTS, Lock, ago, config, config_rev, db, llm_calls_today, llm_count, load_state, now_local, \
    secrets, update_state
from .filters import is_closed, is_person, offer_key, post_id, posted_at, prefilter
from .llm import QuotaError, Unavailable, analyse
from .proxy import Network, ProxyDown

log = logging.getLogger("radar.run")
FEED = "(feed)"


def pick_queries(cfg: dict, n: int | None = None, state: dict | None = None, weekend: bool | None = None) -> list[str]:
    """Fast lane + rotation, with two independent cursors kept in the state.

    `fast_per_run` slots go to `fast_queries` (the broad queries that find most leads, so each one comes
    back every couple of runs); the remaining slots rotate through `queries`."""
    s = cfg["search"]
    fast, rot = s.get("fast_queries", []), s.get("queries", [])
    st = load_state() if state is None else state
    if weekend is None:
        weekend = now_local(cfg).weekday() >= 5
    if n is None:
        n = cfg["schedule"]["queries_per_run_weekend" if weekend else "queries_per_run_weekday"]
    nf = min(s.get("fast_per_run", 0), len(fast), max(n - 1, 0) if rot else n)
    nr = min(n - nf, len(rot))
    fi, ri = st.get("fast_idx", 0) % max(len(fast), 1), st.get("query_idx", 0) % max(len(rot), 1)
    picked = [fast[(fi + k) % len(fast)] for k in range(nf)] + [rot[(ri + k) % len(rot)] for k in range(nr)]
    st.update(fast_idx=(fi + nf) % max(len(fast), 1), query_idx=(ri + nr) % max(len(rot), 1))
    if state is None:
        update_state(fast_idx=st["fast_idx"], query_idx=st["query_idx"])
    random.shuffle(picked)  # a different order every run
    return picked


def query_sort(cfg: dict, q: str) -> str:
    s = cfg["search"]
    return s.get("fast_sort", s["sort"]) if q in s.get("fast_queries", []) else s["sort"]


def store(con, cfg, session, label: str, sort: str, posts: list[dict], res: dict, verbose=False):
    """Records a list of posts: search stats, dedup by id, pre-filter, screenshot of the candidates."""
    if label != FEED:
        res["found"] += len(posts)
    sid = con.execute("INSERT INTO searches(at, query, sort, n, n_person) VALUES(?,?,?,?,?)",
                      (time.time(), label, sort, len(posts), sum(is_person(p.get("author_url")) for p in posts))).lastrowid
    con.executemany("INSERT OR IGNORE INTO search_hits(search_id, post_id) VALUES(?,?)",
                    [(sid, post_id(p["urn"])) for p in posts])
    n_new = 0
    people_only = cfg["search"].get("authors", "people") == "people"
    for p in posts:
        pid = post_id(p["urn"])
        if con.execute("SELECT 1 FROM posts WHERE id=?", (pid,)).fetchone():
            continue
        n_new += 1
        ok = prefilter(p["full"], cfg["filter"]) and (is_person(p.get("author_url")) or not people_only)
        if ok:
            p = session.capture(p)
            res["candidates"] += 1
        if verbose:
            log.debug("  %s %s | %s | %s", "CANDIDATE" if ok else "filtered ", pid, (p.get("author_name") or "")[:40],
                      " ".join(p["text"].split())[:110])
        con.execute("INSERT OR IGNORE INTO posts(id, first_seen, posted_at, query, status, raw) VALUES(?,?,?,?,?,?)",
                    (pid, time.time(), posted_at(p["urn"]), label, "pending" if ok else "filtered",
                     json.dumps({**p, "full": p["full"][:3000]}, ensure_ascii=False)))
    res["new"] += n_new
    con.execute("UPDATE searches SET n_new=? WHERE id=?", (n_new, sid))
    con.commit()


def collect(net, queries: list[str], con, cfg, verbose=False) -> dict:
    from .linkedin import Session  # needs patchright
    res = {"found": 0, "new": 0, "candidates": 0}
    date = cfg["search"].get("date", "24h")
    with Session(cfg, net) as s:
        feed = s.read_feed()
        log.info("home feed: %d post(s)", len(feed))
        if cfg["search"].get("read_feed", True):
            store(con, cfg, s, FEED, "feed", feed, res, verbose)
        for q in queries:
            sort = query_sort(cfg, q)
            log.info("search: %s (%s, %s)", q, sort, date)
            posts = s.search(q, sort, date)
            log.info("  %d post(s) on the page", len(posts))
            store(con, cfg, s, q, sort, posts, res, verbose)
    return res


def run(verbose=False, send_mail=True, n_queries=None) -> str:
    st = load_state()
    if st.get("blocked"):
        b = st["blocked"]
        log.error("runs blocked (%s: %s). Fix it, then `radar resume`.", b.get("kind"), b.get("detail"))
        return "blocked"
    cfg = config()
    with Lock():
        con = db()
        rid = con.execute("INSERT INTO runs(started, status, config_rev) VALUES(?, 'running', ?)",
                          (time.time(), config_rev())).lastrowid
        con.commit()
        stats = dict.fromkeys(("found", "new", "candidates", "scored", "retained", "notified"), 0)
        status, note = "ok", ""
        try:
            net = None
            try:
                net = Network(cfg).__enter__()
                ip = net.check()
                log.info("network OK (exit IP %s)", ip)
            except ProxyDown as e:
                if net:
                    net.__exit__()
                status, note = "proxy", str(e)
                log.error("proxy unavailable: %s -> run cancelled, no LinkedIn traffic", e)
                if not load_state().get("proxy_alerted"):
                    mailer.health("proxy", f"{e}. Run cancelled at {now_local(cfg):%H:%M}.")
                    update_state(proxy_alerted=True)
                return status
            try:
                if load_state().get("proxy_alerted"):
                    update_state(proxy_alerted=False)
                    mailer.health("recovered", f"The proxy answers again (exit IP {ip}).")
                queries = pick_queries(cfg, n_queries)
                con.execute("UPDATE runs SET queries=? WHERE id=?", (json.dumps(queries, ensure_ascii=False), rid))
                from .linkedin import Blocked, ProxyFailure
                try:
                    res = collect(net, queries, con, cfg, verbose)
                except Blocked as b:
                    status, note = b.kind, b.detail
                    log.error("LinkedIn BLOCK (%s): %s -> stopping now, no retry", b.kind, b.detail)
                    update_state(blocked={"kind": b.kind, "detail": b.detail, "at": time.time()})
                    mailer.health(b.kind, b.detail)
                    return status
                except ProxyFailure as e:
                    status, note = "proxy", str(e)
                    log.error("proxy failed during the run: %s", e)
                    return status
                stats.update(res)
                update_state(last_linkedin=time.time())

                zs = 0 if res["found"] else load_state().get("zero_streak", 0) + 1
                update_state(zero_streak=zs)
                if zs == cfg["health"]["zero_posts_alert_after"]:
                    mailer.health("zero", f"0 posts found {zs} runs in a row (queries: {queries}).")

                stats["scored"] = score_pending(net, con, cfg)
                retained, dups = drop_duplicate_offers(con, to_notify(con, cfg))
                stats["retained"] = len(retained)
                now = time.time()
                if retained and send_mail:
                    mailer.send(*mailer.alert(retained))
                    con.executemany("UPDATE posts SET notified_at=? WHERE id=?", [(now, p["id"]) for p in retained])
                    stats["notified"] = len(retained)
                if dups and send_mail:  # same offer reposted by several accounts: sent once only
                    con.executemany("UPDATE posts SET notified_at=?, status='duplicate' WHERE id=?",
                                    [(now, p["id"]) for p in dups])
                con.commit()
                for p in retained if not send_mail else []:
                    d = p["data"]
                    log.info("  [%s] %s | %s | %s", d["score"], d.get("company"), d.get("team_or_role"), d.get("reason"))
                return status
            finally:
                net.__exit__()
        except Exception as e:
            status, note = "error", f"{type(e).__name__}: {e}"
            log.exception("run failed")
            raise
        finally:
            con.execute("UPDATE runs SET ended=?, status=?, note=?, found=?, new=?, candidates=?, scored=?, "
                        "retained=?, notified=? WHERE id=?", (time.time(), status, note, *stats.values(), rid))
            con.commit()
            update_state(last_run={"at": time.time(), "status": status, **stats})
            log.info("run done: %s | %s", status, " ".join(f"{k}={v}" for k, v in stats.items()))


def media_for(net, post_id_: str, raw: dict) -> list[tuple[str, bytes]]:
    media = []
    shot = SHOTS / f"{post_id_}.jpg"
    if shot.exists():
        media.append(("image/jpeg", shot.read_bytes()))
    for u in raw.get("images", [])[:3]:
        if m := enrich.download(net, u):
            media.append(m)
    for u in raw.get("docs", [])[:1]:
        if (m := enrich.download(net, u)) and m[0] == "application/pdf":
            media.append(m)
    return media


def score_one(net, cfg, raw: dict, out_cb) -> dict:
    """Calls the LLM with in-run retries on overload. out_cb() counts the call."""
    lim = cfg["limits"]
    waits, spent = list(lim.get("llm_retry_waits", [30, 60])), 0
    while True:
        try:
            out_cb()
            return analyse(cfg["scoring"], raw, media_for(net, post_id(raw["urn"]), raw))
        except Unavailable as e:
            if not waits or spent + waits[0] > lim.get("llm_retry_budget_s", 240):
                raise
            w = waits.pop(0) + random.randint(0, 10)
            log.info("Gemini overloaded (%s): retrying in %d s", str(e)[:90], w)
            time.sleep(w)
            spent += w


def finalize(net, cfg, raw: dict, resolved: dict, out: dict) -> dict:
    """Merges e-mails and application links, applies the closed-offer cap."""
    emails = []
    out["reason"] = out.get("reason") or ""
    for m in enrich.emails_in(raw.get("text", "")) + [x.lower().strip() for x in out.get("contact_emails") or []]:
        if enrich.EMAIL_RE.fullmatch(m) and m not in emails:
            emails.append(m)
    apply = []
    for u in out.get("application_urls") or []:
        u = resolved.get(u, u)
        if "lnkd.in/" in u:
            u = enrich.resolve(net, u)
        if u not in apply:
            apply.append(u)
    if not apply:
        apply = [r for r in resolved.values() if "linkedin.com" not in r][:2]
    out.update(emails_all=emails, apply_all=apply)
    sc = cfg["scoring"]
    cap = sc.get("closed_cap", 15)
    if is_closed(raw.get("text", ""), sc.get("closed_regex", [])) and out["score"] > cap:
        out["reason"] = f"CLOSED/FILLED offer (detected in the text), LLM score {out['score']} capped. " + out.get("reason", "")
        out["score"] = cap
    return out


def score_pending(net, con, cfg) -> int:
    lim = cfg["limits"]
    if not secrets().get("GEMINI_API_KEY"):
        log.warning("no GEMINI_API_KEY: posts stay pending")
        return 0
    rows = con.execute("SELECT * FROM posts WHERE status='pending' AND attempts < ? ORDER BY posted_at DESC LIMIT ?",
                       (lim["max_attempts"], lim["llm_max_per_run"])).fetchall()
    done = 0
    for row in rows:
        if llm_calls_today(con, cfg) >= lim["llm_daily_cap"]:
            log.warning("daily LLM cap reached (%d): the rest waits", lim["llm_daily_cap"])
            break
        raw = json.loads(row["raw"])
        resolved = {u: enrich.resolve(net, u) for u in enrich.links_of(raw)}
        raw.update(links_resolved=[f"{u} -> {r}" if r != u else u for u, r in resolved.items()],
                   age=ago(row["posted_at"]), query=row["query"])
        try:
            out = score_one(net, cfg, raw, lambda: llm_count(con, cfg))
        except QuotaError as e:
            log.warning("Gemini quota reached: %s", str(e)[:160])
            break
        except Exception as e:
            log.warning("Gemini failed for %s: %s", row["id"], e)
            st = "error" if row["attempts"] + 1 >= lim["max_attempts"] else "pending"
            con.execute("UPDATE posts SET attempts=attempts+1, status=? WHERE id=?", (st, row["id"]))
            con.commit()
            time.sleep(lim["llm_min_interval_s"])
            continue
        out = finalize(net, cfg, raw, resolved, out)
        con.execute("UPDATE posts SET status='scored', score=?, data=?, attempts=attempts+1 WHERE id=?",
                    (out["score"], json.dumps(out, ensure_ascii=False), row["id"]))
        con.commit()
        done += 1
        log.info("score %3d | %s | %s | %s", out["score"], out.get("company") or "?", out.get("team_or_role") or "?",
                 out.get("reason", "")[:140])
        time.sleep(lim["llm_min_interval_s"])
    return done


def post_view(r) -> dict:
    raw = json.loads(r["raw"] or "{}")
    urn = raw.get("urn") or f"urn:li:activity:{r['id']}"
    return {"id": r["id"], "url": f"https://www.linkedin.com/feed/update/{urn}/", "posted_at": r["posted_at"],
            "text": raw.get("text", ""), "author_url": raw.get("author_url"), "author_name": raw.get("author_name"),
            "data": json.loads(r["data"] or "{}")}


def to_notify(con, cfg) -> list[dict]:
    rows = con.execute("SELECT * FROM posts WHERE status='scored' AND score >= ? AND notified_at IS NULL "
                       "AND first_seen > ? ORDER BY score DESC",
                       (cfg["scoring"]["threshold"], time.time() - 3 * 86400)).fetchall()
    return [post_view(r) for r in rows]


def drop_duplicate_offers(con, posts: list[dict], days: int = 30) -> tuple[list[dict], list[dict]]:
    """Keeps one post per offer (company + role), and nothing already sent in the last `days` days."""
    seen = set()
    for r in con.execute("SELECT data FROM posts WHERE notified_at > ? AND data IS NOT NULL",
                         (time.time() - days * 86400,)):
        if k := offer_key(json.loads(r["data"])):
            seen.add(k)
    keep, dups = [], []
    for p in posts:  # already sorted by score, best first
        k = offer_key(p["data"])
        if k and k in seen:
            dups.append(p)
        else:
            keep.append(p)
            if k:
                seen.add(k)
    return keep, dups
