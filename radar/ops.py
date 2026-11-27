"""Operations: scheduler loop (systemd), status, pause/resume, leads, feedback, test e-mail."""
import json
import logging
import random
import re
import subprocess
import time
from datetime import datetime, timedelta

from . import mailer
from .common import config, db, llm_calls_today, load_state, now_local, setup_logging, tz, update_state

log = logging.getLogger("radar.ops")


# ---------------------------------------------------------------- scheduling
def window(day: datetime, cfg) -> tuple[datetime, datetime]:
    s = cfg["schedule"]
    wk = "weekend" if day.weekday() >= 5 else "weekday"
    h1, m1 = map(int, s[f"{wk}_start"].split(":"))
    h2, m2 = map(int, s[f"{wk}_end"].split(":"))
    return (day.replace(hour=h1, minute=m1, second=0, microsecond=0),
            day.replace(hour=h2, minute=m2, second=0, microsecond=0))


def in_window(t: datetime, cfg) -> bool:
    a, b = window(t, cfg)
    return a <= t < b


def next_run(now: datetime, cfg, first: bool = False) -> datetime:
    """Random gap inside today's window, otherwise a random time just after the next window opens."""
    s = cfg["schedule"]
    if first and in_window(now, cfg):
        return now + timedelta(minutes=random.uniform(1, 8))
    lo, hi = s["weekend_interval" if now.weekday() >= 5 else "weekday_interval"]
    cand = now + timedelta(minutes=random.uniform(lo, hi))
    if in_window(cand, cfg):
        return cand
    day = now
    for _ in range(8):
        a, _b = window(day, cfg)
        if a > now:
            return a + timedelta(minutes=random.uniform(0, 25))
        day = (day + timedelta(days=1)).replace(hour=0, minute=0)
    return now + timedelta(hours=1)


def daemon():
    setup_logging(stderr=False)
    log.info("daemon started")
    recent = time.time() - (load_state().get("last_run") or {}).get("at", 0) < 30 * 60
    nr = next_run(now_local(), config(), first=not recent)
    update_state(next_run=nr.timestamp())
    log.info("next run: %s", nr.strftime("%a %d/%m %H:%M"))
    while True:
        st = load_state()
        if st.get("paused") or st.get("blocked") or time.time() < (st.get("next_run") or 0):
            time.sleep(30)
            continue
        cfg = config()
        if in_window(now_local(cfg), cfg):
            try:
                from .run import run
                run()
            except SystemExit as e:  # lock taken (manual run, probe...)
                log.warning("run skipped: %s", e)
            except Exception as e:
                log.exception("run failed")
                if time.time() - load_state().get("last_error_mail", 0) > 6 * 3600:
                    mailer.health("error", f"{type(e).__name__}: {e}")
                    update_state(last_error_mail=time.time())
        nr = next_run(now_local(cfg), cfg)
        update_state(next_run=nr.timestamp())
        log.info("next run: %s", nr.strftime("%a %d/%m %H:%M"))


# ---------------------------------------------------------------- commands
def pause():
    update_state(paused=True)
    print("Automatic runs paused. `radar resume` to resume.")


def resume():
    st = load_state()
    if st.get("blocked"):
        print(f"Block lifted ({st['blocked'].get('kind')}). Make sure the session is fine (`radar login`).")
    update_state(paused=False, blocked=None, zero_streak=0)
    print("Automatic runs active.")


def _fmt(ts) -> str:
    return datetime.fromtimestamp(ts, tz()).strftime("%a %d/%m %H:%M") if ts else "-"


def status():
    st, cfg = load_state(), config()
    svc = subprocess.run(["systemctl", "--user", "is-active", "radar"], capture_output=True, text=True).stdout.strip()
    state = "BLOCKED" if st.get("blocked") else "PAUSED" if st.get("paused") else "active"
    print(f"systemd service: {svc or 'not installed'} | runs: {state}")
    if b := st.get("blocked"):
        print(f"  block: {b.get('kind')} - {b.get('detail')} ({_fmt(b.get('at'))}) -> radar login, then radar resume")
    print(f"Next run: {_fmt(st.get('next_run'))}")
    con = db()
    print(f"LLM calls today: {llm_calls_today(con, cfg)} / {cfg['limits']['llm_daily_cap']}")
    c = {r["status"]: r["n"] for r in con.execute("SELECT status, COUNT(*) n FROM posts GROUP BY status")}
    sent = con.execute("SELECT COUNT(*) FROM posts WHERE notified_at IS NOT NULL AND status='scored'").fetchone()[0]
    print(f"Posts seen: {sum(c.values())} (filtered {c.get('filtered', 0)}, pending {c.get('pending', 0)}, "
          f"scored {c.get('scored', 0)}, errors {c.get('error', 0)}), e-mailed: {sent}")
    print("Last runs:")
    for r in con.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 8"):
        print(f"  {_fmt(r['started'])}  {r['status']:<10} found={r['found']} new={r['new']} candidates={r['candidates']} "
              f"scored={r['scored']} kept={r['retained']} sent={r['notified']}" + (f"  ({r['note'][:60]})" if r["note"] else ""))


SAMPLE = {"id": "0", "url": "https://www.linkedin.com/feed/", "posted_at": time.time() - 2400,
          "author_url": "https://www.linkedin.com/in/example/", "author_name": "Jane Doe",
          "text": "Our M&A team in Paris is looking for its next intern (6 months, January 2027). "
                  "Send your CV to jane.doe@example.com - happy to answer questions in DM!",
          "data": {"score": 90, "company": "Example Partners", "team_or_role": "M&A analyst intern",
                   "location": "Paris", "country": "France", "period": "January 2027", "duration": "6 months",
                   "visa": "not mentioned", "author_title": "Vice President, M&A",
                   "reason": "Real offer posted by a team member, M&A in Paris, January 2027, direct e-mail.",
                   "emails_all": ["jane.doe@example.com"], "apply_all": []}}


def test_email(limit: int):
    from .run import post_view
    rows = db().execute("SELECT * FROM posts WHERE status='scored' ORDER BY score DESC LIMIT ?", (limit,)).fetchall()
    posts = [post_view(r) for r in rows] or [SAMPLE]
    subject, body, text = mailer.alert(posts)
    mailer.send("[TEST] " + subject, body, text)
    print(f"Test e-mail sent ({len(posts)} post(s)).")


def leads(days: int = 7):
    rows = db().execute(
        "SELECT p.*, (SELECT verdict FROM feedback f WHERE f.post_id=p.id ORDER BY at DESC LIMIT 1) v "
        "FROM posts p WHERE status='scored' AND score >= ? AND first_seen > ? ORDER BY first_seen DESC",
        (config()["scoring"]["threshold"], time.time() - days * 86400)).fetchall()
    for r in rows:
        d = json.loads(r["data"] or "{}")
        print(f"{r['id'][-6:]}  {r['score']:3}  {(r['v'] or '-'):5} {_fmt(r['first_seen'])}  "
              f"{d.get('company') or '?'} | {(d.get('team_or_role') or '')[:50]}")
    print(f"\n{len(rows)} lead(s). Rate one: radar rate <last 6 digits or post URL> good|meh|bad \"note\"")


def rate(ref: str, verdict: str, note: str = ""):
    con = db()
    if m := re.search(r"(\d{15,22})", ref):
        pid = m.group(1)
    else:
        found = con.execute("SELECT id FROM posts WHERE id LIKE ?", ("%" + ref,)).fetchall()
        if len(found) != 1:
            raise SystemExit(f"{len(found)} post(s) match '{ref}' (see radar leads)")
        pid = found[0]["id"]
    r = con.execute("SELECT score, data FROM posts WHERE id=?", (pid,)).fetchone()
    if not r:
        raise SystemExit("unknown post")
    con.execute("INSERT INTO feedback(post_id, at, verdict, note) VALUES(?,?,?,?)", (pid, time.time(), verdict, note))
    con.commit()
    d = json.loads(r["data"] or "{}")
    print(f"Saved: {verdict} for {d.get('company')} / {d.get('team_or_role')} (LLM score {r['score']}).")
