"""E-mails over SMTP (STARTTLS): one alert per run with new leads, plus health e-mails."""
import html
import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from .common import DATA, ago, config, now_local, secrets

log = logging.getLogger("radar.mail")


def send(subject: str, html_body: str, text_body: str):
    s, em = secrets(), config()["email"]
    if not em.get("to"):
        raise SystemExit("[email] to is empty in config.local.toml")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((em.get("from_name", "LinkedIn radar"), s["SMTP_FROM"]))
    msg["To"] = ", ".join(em["to"]) if isinstance(em["to"], list) else em["to"]
    msg["Message-ID"] = make_msgid(domain=s["SMTP_FROM"].split("@")[-1])
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    with smtplib.SMTP(s["SMTP_HOST"], int(s.get("SMTP_PORT", 587)), timeout=30) as smtp:
        smtp.starttls(context=ssl.create_default_context())
        smtp.login(s["SMTP_USERNAME"], s["SMTP_PASSWORD"])
        smtp.send_message(msg)
    log.info("e-mail sent: %s", subject)
    d = DATA / "sent"  # every e-mail is archived, to look back at what was sent
    d.mkdir(exist_ok=True)
    stamp = now_local().strftime("%Y%m%d-%H%M%S")
    (d / f"{stamp}.html").write_text(html_body)
    (d / f"{stamp}.txt").write_text(subject + "\n\n" + text_body)


def e(x) -> str:
    return html.escape(str(x or ""), quote=True)


def color(score: int) -> str:
    return "#15803d" if score >= 75 else "#ca8a04" if score >= 55 else "#ea580c" if score >= 40 else "#6b7280"


def _row(label: str, value: str) -> str:
    if not value:
        return ""
    return (f'<tr><td style="padding:2px 10px 2px 0;color:#6b7280;font-size:13px;white-space:nowrap;'
            f'vertical-align:top">{label}</td><td style="padding:2px 0;font-size:14px;color:#111827">{value}</td></tr>')


def card(p: dict) -> str:
    d = p["data"]
    sc = d.get("score", 0)
    title = " · ".join(x for x in (d.get("company"), d.get("team_or_role")) if x) or "Untitled offer"
    loc = e(", ".join(x for x in (d.get("location"), d.get("country")) if x))
    if d.get("visa") and d["visa"] != "not mentioned":
        loc += f' <span style="color:#6b7280">(visa: {e(d["visa"])})</span>'
    period = " · ".join(x for x in (d.get("period"), d.get("duration")) if x)
    author = e(d.get("author_name") or p.get("author_name"))
    if p.get("author_url"):
        author = f'<a href="{e(p["author_url"])}" style="color:#0a66c2;text-decoration:none">{author}</a>'
    if d.get("author_title"):
        author += f'<br><span style="color:#6b7280;font-size:13px">{e(d["author_title"])}</span>'
    mails = ", ".join(f'<a href="mailto:{e(m)}" style="color:#0a66c2">{e(m)}</a>' for m in d.get("emails_all", []))
    apply = "<br>".join(f'<a href="{e(u)}" style="color:#0a66c2;word-break:break-all">{e(u[:90])}</a>'
                        for u in d.get("apply_all", [])[:3])
    text = p.get("text") or ""
    excerpt = e(text[:350].strip()) + ("…" if len(text) > 350 else "")
    return f"""
<table role="presentation" width="100%" cellspacing="0" cellpadding="0" style="background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;margin:0 0 16px">
<tr><td style="padding:16px">
  <table role="presentation" width="100%" cellspacing="0" cellpadding="0"><tr>
    <td width="58" style="vertical-align:top"><div style="width:50px;height:50px;line-height:50px;border-radius:25px;background:{color(sc)};color:#fff;text-align:center;font-size:19px;font-weight:700;font-family:Arial,sans-serif">{sc}</div></td>
    <td style="vertical-align:top;padding-left:6px">
      <div style="font-size:17px;font-weight:700;color:#111827;line-height:1.3">{e(title)}</div>
      <div style="font-size:13px;color:#6b7280;margin-top:3px">Posted {e(ago(p.get("posted_at")))}</div>
    </td></tr></table>
  <div style="background:#f3f4f6;border-radius:6px;padding:8px 10px;margin:12px 0;font-size:13px;color:#374151"><b>Why {sc}:</b> {e(d.get("reason"))}</div>
  <table role="presentation" cellspacing="0" cellpadding="0">
    {_row("Where", loc)}{_row("When", e(period))}{_row("Author", author)}{_row("Contact", mails)}{_row("Apply", apply)}
  </table>
  <div style="font-size:13px;color:#4b5563;margin:12px 0;line-height:1.45;border-left:3px solid #e5e7eb;padding-left:10px">{excerpt}</div>
  <a href="{e(p["url"])}" style="display:inline-block;background:#0a66c2;color:#ffffff;text-decoration:none;font-weight:600;font-size:14px;padding:10px 18px;border-radius:20px">Open the LinkedIn post</a>
</td></tr></table>"""


def alert(posts: list[dict]) -> tuple[str, str, str]:
    posts = sorted(posts, key=lambda p: -p["data"].get("score", 0))
    top = posts[0]["data"]
    name = " ".join(x for x in (top.get("company"), top.get("team_or_role")) if x)[:70] or "offer"
    n, s = len(posts), "s" if len(posts) > 1 else ""
    subject = f"[LinkedIn radar] {n} new post{s}, top {top.get('score', 0)}: {name}"
    body = f"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"></head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif">
<div style="max-width:640px;margin:0 auto;padding:16px">
<div style="font-size:13px;color:#6b7280;margin-bottom:12px">{n} post{s} kept · {now_local():%Y-%m-%d %H:%M} · best first</div>
{"".join(card(p) for p in posts)}
<div style="font-size:12px;color:#9ca3af;text-align:center;margin-top:8px">linkedin-internship-radar · threshold and criteria in config.local.toml</div>
</div></body></html>"""
    text = "\n\n".join(
        f"[{p['data'].get('score')}] {p['data'].get('company')} - {p['data'].get('team_or_role')}\n"
        f"{p['data'].get('location')} | {p['data'].get('period')}\n{p['data'].get('reason')}\n"
        f"Contacts: {', '.join(p['data'].get('emails_all', [])) or '-'}\n{p['url']}" for p in posts)
    return subject, body, text


HEALTH = {
    "checkpoint": ("LinkedIn checkpoint / CAPTCHA: action needed",
                   "Nothing is retried. Run `radar login`, solve the check by hand, then `radar resume`."),
    "session": ("LinkedIn session expired: log in again", "Runs are blocked. `radar login`, then `radar resume`."),
    "proxy": ("Proxy down: runs suspended", "Nothing is sent without the proxy. Runs resume on their own when it answers."),
    "zero": ("0 posts found several runs in a row", "Check `radar logs` and data/last_page.png: LinkedIn may have changed its page."),
    "error": ("Script error", "See `radar logs`."),
    "recovered": ("Back to normal", ""),
}


def health(kind: str, detail: str):
    title, todo = HEALTH.get(kind, (kind, ""))
    body = (f"<html><body style='font-family:Arial,sans-serif;font-size:15px'><p><b>{e(title)}</b></p><p>{e(detail)}</p>"
            f"<p>{e(todo)}</p><p style='color:#6b7280;font-size:12px'>{now_local():%Y-%m-%d %H:%M}</p></body></html>")
    try:
        send(f"[LinkedIn radar][health] {title}", body, f"{detail}\n\n{todo}")
    except Exception as ex:
        log.error("health e-mail failed: %s", ex)
