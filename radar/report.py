"""Weekly report: yield of every query, detection delay, feedback disagreements, suggestions."""
import html
import json
import statistics
import time
from datetime import datetime

from . import mailer
from .common import config, db, tz


def compute(days: int = 7, con=None, cfg=None) -> dict:
    cfg, con = cfg or config(), con or db()
    th = cfg["scoring"]["threshold"]
    since = time.time() - days * 86400
    leads = {r["id"]: r for r in con.execute(
        "SELECT * FROM posts WHERE status='scored' AND score >= ? AND first_seen > ?", (th, since))}
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]  # noqa: E731
    g = {"runs": {r["status"]: r["n"] for r in con.execute(
             "SELECT status, COUNT(*) n FROM runs WHERE started > ? GROUP BY status", (since,))},
         "searches": one("SELECT COUNT(*) FROM searches WHERE at > ?", since),
         "new_posts": one("SELECT COUNT(*) FROM posts WHERE first_seen > ?", since),
         "candidates": one("SELECT COUNT(*) FROM posts WHERE first_seen > ? AND status != 'filtered'", since),
         "sent": one("SELECT COUNT(*) FROM posts WHERE notified_at > ? AND status='scored'", since),
         "leads": len(leads),
         "llm": one("SELECT COALESCE(SUM(calls),0) FROM llm_usage WHERE day >= ?",
                    datetime.fromtimestamp(since, tz(cfg)).strftime("%Y-%m-%d"))}
    delays = [(r["first_seen"] - r["posted_at"]) / 3600 for r in leads.values() if r["posted_at"]]
    g["delay_median_h"] = round(statistics.median(delays), 1) if delays else None
    g["delay_lt2h"], g["delay_n"] = sum(d < 2 for d in delays), len(delays)

    fast = set(cfg["search"].get("fast_queries", []))
    active = fast | set(cfg["search"].get("queries", []))
    hits = {}  # post id -> queries that saw it
    for r in con.execute("SELECT s.query, h.post_id FROM search_hits h JOIN searches s ON s.id = h.search_id "
                         "WHERE s.at > ?", (since,)):
        hits.setdefault(r["post_id"], set()).add(r["query"])
    queries = {r["query"] for r in con.execute("SELECT DISTINCT query FROM searches WHERE at > ?", (since,))} | active
    per = []
    for q in sorted(queries):
        st = con.execute("SELECT COUNT(*) n, COALESCE(AVG(n),0) avg_n, COALESCE(SUM(n_new),0) new "
                         "FROM searches WHERE query=? AND at > ?", (q, since)).fetchone()
        seen = [pid for pid, qs in hits.items() if q in qs and pid in leads]
        per.append({"query": q, "lane": "fast" if q in fast else "rotation" if q in active else "retired",
                    "searches": st["n"], "avg_posts": round(st["avg_n"], 1), "new": st["new"],
                    "leads": len(seen), "unique": sum(hits[pid] == {q} for pid in seen)})
    per.sort(key=lambda x: (-x["leads"], -x["unique"], x["query"]))

    tips = []
    for p in per:
        if p["lane"] == "retired":
            continue
        if p["searches"] >= 8 and p["leads"] == 0:
            tips.append(f"'{p['query']}': {p['searches']} searches, 0 leads -> replace it.")
        elif p["leads"] and p["unique"] == 0 and p["searches"] >= 8:
            tips.append(f"'{p['query']}': all its {p['leads']} leads were also found by other queries -> redundant?")
        elif p["unique"] >= 2 and p["lane"] != "fast":
            tips.append(f"'{p['query']}': {p['unique']} leads no other query found -> move it to the fast lane.")
    if g["delay_median_h"] and g["delay_median_h"] > 3:
        tips.append(f"Median detection delay {g['delay_median_h']} h: more frequent runs or more fast-lane slots.")

    fb = []
    for r in con.execute("SELECT f.verdict, f.note, p.score, p.data FROM feedback f JOIN posts p ON p.id=f.post_id "
                         "WHERE f.at > ?", (since,)):
        d = json.loads(r["data"] or "{}")
        s = r["score"] or 0
        fb.append({"verdict": r["verdict"], "note": r["note"], "score": s, "company": d.get("company"),
                   "role": d.get("team_or_role"),
                   "disagree": (r["verdict"] == "bad" and s >= 60) or (r["verdict"] == "good" and s < 50)})
    if n := sum(f["disagree"] for f in fb):
        tips.append(f"{n} disagreement(s) between your ratings and the LLM score: tune the criteria.")
    top = []
    for r in sorted(leads.values(), key=lambda r: -(r["score"] or 0)):
        d, raw = json.loads(r["data"] or "{}"), json.loads(r["raw"] or "{}")
        top.append({"score": r["score"], "company": d.get("company"), "role": d.get("team_or_role"),
                    "author": raw.get("author_name"), "query": r["query"],
                    "delay_h": round((r["first_seen"] - r["posted_at"]) / 3600, 1) if r["posted_at"] else None,
                    "url": f"https://www.linkedin.com/feed/update/{raw.get('urn') or 'urn:li:activity:' + r['id']}/"})
    return {"days": days, "global": g, "per_query": per, "tips": tips, "feedback": fb, "leads": top}


def as_text(b: dict) -> str:
    g = b["global"]
    out = [f"LAST {b['days']} DAYS",
           f"runs {g['runs']} | searches {g['searches']} | new posts {g['new_posts']} | candidates {g['candidates']} | "
           f"LLM calls {g['llm']} | leads {g['leads']} | e-mailed {g['sent']}",
           f"publication -> detection: median {g['delay_median_h']} h, {g['delay_lt2h']}/{g['delay_n']} under 2 h",
           "", "PER QUERY (leads = leads this query saw; alone = leads no other query found)"]
    out += [f"  {p['leads']:2} leads ({p['unique']} alone) | {p['searches']:3} searches | {p['avg_posts']:5} posts/search "
            f"| {p['lane']:8} | {p['query']}" for p in b["per_query"]]
    out += ["", "SUGGESTIONS"] + ([f"  - {t}" for t in b["tips"]] or ["  (none)"])
    out += ["", "YOUR RATINGS"] + ([f"  {'!! ' if f['disagree'] else ''}{f['verdict']:5} score {f['score']} | "
                                    f"{f['company']} | {f['role']} | {f['note']}" for f in b["feedback"]] or ["  (none)"])
    out += ["", "LEADS"] + [f"  {l['score']:3} | {l['company']} | {l['role']} | {l['author']} | +{l['delay_h']} h | "
                            f"{l['query']} | {l['url']}" for l in b["leads"]]
    return "\n".join(out)


def as_html(b: dict) -> str:
    h = lambda x: html.escape(str(x if x is not None else ""))  # noqa: E731
    g = b["global"]
    rows = "".join(f"<tr><td>{h(p['query'])}</td><td>{h(p['lane'])}</td><td align=right>{p['searches']}</td>"
                   f"<td align=right>{p['avg_posts']}</td><td align=right><b>{p['leads']}</b></td>"
                   f"<td align=right>{p['unique']}</td></tr>" for p in b["per_query"])
    lis = lambda items: "".join(f"<li>{i}</li>" for i in items) or "<li>none</li>"  # noqa: E731
    leads = [f"<b>{l['score']}</b> · {h(l['company'])} · {h(l['role'])} · {h(l['author'])} "
             f"<span style='color:#6b7280'>(+{l['delay_h']} h, '{h(l['query'])}')</span> <a href='{h(l['url'])}'>post</a>"
             for l in b["leads"][:40]]
    return f"""<html><body style="font-family:-apple-system,Segoe UI,Roboto,Arial,sans-serif;font-size:14px;max-width:760px;margin:0 auto;padding:12px">
<h2>Weekly report</h2>
<p><b>{g['leads']}</b> leads, <b>{g['sent']}</b> e-mailed · {g['searches']} searches · {g['new_posts']} new posts ·
{g['candidates']} candidates · {g['llm']} LLM calls<br>Publication → detection: median <b>{g['delay_median_h']} h</b>,
{g['delay_lt2h']}/{g['delay_n']} under 2 h</p>
<h3>Per query</h3><table border=1 cellpadding=4 style="border-collapse:collapse;font-size:13px">
<tr><th>Query</th><th>Lane</th><th>Searches</th><th>Posts/search</th><th>Leads</th><th>Alone</th></tr>{rows}</table>
<h3>Suggestions</h3><ul>{lis(h(t) for t in b['tips'])}</ul>
<h3>Your ratings</h3><ul>{lis(f"{'⚠️ ' if f['disagree'] else ''}{h(f['verdict'])} · {f['score']} · {h(f['company'])} · {h(f['note'])}" for f in b['feedback'])}</ul>
<h3>Leads</h3><ul>{lis(leads)}</ul></body></html>"""


def send(days: int = 7, mail: bool = True):
    b = compute(days)
    print(as_text(b))
    if mail:
        g = b["global"]
        mailer.send(f"[LinkedIn radar] Weekly report: {g['leads']} leads, median detection {g['delay_median_h']} h",
                    as_html(b), as_text(b))
