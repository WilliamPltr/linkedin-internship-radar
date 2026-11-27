"""`radar` command line."""
import argparse
import subprocess
import sys

from .common import LOG_FILE, setup_logging


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="radar", description="Watch LinkedIn posts for internship offers, score them, e-mail the best.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="service state, next run, last runs, LLM quota")
    r = sub.add_parser("run", help="run once now")
    r.add_argument("-v", "--verbose", action="store_true")
    r.add_argument("--no-mail", action="store_true", help="log the kept posts instead of e-mailing them")
    r.add_argument("--queries", type=int, help="number of searches (default: from the config)")
    p = sub.add_parser("probe", help="measure 1-4 queries without touching production (see docs/search-playbook.md)")
    p.add_argument("queries", nargs="+")
    p.add_argument("--date", choices=["24h", "week", "month"], default="week")
    p.add_argument("--sort", choices=["relevance", "latest"], default="relevance")
    p.add_argument("--score", type=int, default=0, metavar="N", help="also score up to N candidate posts with the LLM")
    p.add_argument("-v", "--verbose", action="store_true")
    sub.add_parser("login", help="log in to LinkedIn by hand through noVNC")
    sub.add_parser("login-stop", help="close the login browser cleanly")
    sub.add_parser("pause", help="suspend automatic runs")
    sub.add_parser("resume", help="resume (also lifts a checkpoint/session block)")
    lg = sub.add_parser("logs", help="show the log")
    lg.add_argument("-f", "--follow", action="store_true")
    lg.add_argument("-n", type=int, default=60)
    ld = sub.add_parser("leads", help="recent leads, with a short id to rate them")
    ld.add_argument("--days", type=int, default=7)
    rt = sub.add_parser("rate", help="rate a lead: good | meh | bad (shown in the weekly report)")
    rt.add_argument("ref", help="last 6 digits of the id (radar leads) or the post URL")
    rt.add_argument("verdict", choices=["good", "meh", "bad"])
    rt.add_argument("note", nargs="*")
    rp = sub.add_parser("report", help="weekly report (e-mailed on Sunday by the timer)")
    rp.add_argument("--days", type=int, default=7)
    rp.add_argument("--no-mail", action="store_true")
    te = sub.add_parser("test-email", help="send the best scored posts (or a sample) as a test alert")
    te.add_argument("--limit", type=int, default=5)
    sub.add_parser("daemon", help="(systemd) scheduler loop")
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    if a.cmd == "logs":
        sys.exit(subprocess.call(["tail", "-n", str(a.n)] + (["-F"] if a.follow else []) + [str(LOG_FILE)]))
    if a.cmd == "login-stop":
        from .login import login_stop
        return login_stop()
    from . import ops
    if a.cmd == "status":
        return ops.status()
    if a.cmd in ("pause", "resume"):
        return ops.pause() if a.cmd == "pause" else ops.resume()
    if a.cmd == "leads":
        return ops.leads(a.days)
    if a.cmd == "rate":
        return ops.rate(a.ref, a.verdict, " ".join(a.note))
    if a.cmd == "report":
        setup_logging(stderr=False)
        from .report import send
        return send(a.days, mail=not a.no_mail)
    setup_logging(verbose=getattr(a, "verbose", False))
    if a.cmd == "run":
        from .run import run
        run(verbose=a.verbose, send_mail=not a.no_mail, n_queries=a.queries)
    elif a.cmd == "probe":
        from .probe import probe
        probe(a.queries, a.sort, a.date, a.score, a.verbose)
    elif a.cmd == "login":
        from .login import login
        login()
    elif a.cmd == "test-email":
        ops.test_email(a.limit)
    elif a.cmd == "daemon":
        ops.daemon()
