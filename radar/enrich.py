"""Post enrichment: lnkd.in links resolved, e-mails found, images and PDFs fetched (always through the Network)."""
import html
import logging
import re
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("radar.enrich")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
URL_RE = re.compile(r"https?://[^\s<>\"')\]]+|lnkd\.in/[A-Za-z0-9_\-]+")
MAX_MEDIA = 6_000_000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def emails_in(text: str) -> list[str]:
    out = []
    for m in EMAIL_RE.findall(text or ""):
        m = m.strip(".").lower()
        if m not in out and not m.endswith((".png", ".jpg", ".jpeg", ".gif")):
            out.append(m)
    return out


def unwrap(url: str) -> str:
    """Strips LinkedIn redirect wrappers (/safety/go, /redir) to keep the real destination."""
    p = urllib.parse.urlparse(url)
    if p.netloc.endswith("linkedin.com") and ("/safety/go" in p.path or "/redir" in p.path):
        q = urllib.parse.parse_qs(p.query)
        for k in ("url", "dest"):
            if q.get(k):
                return q[k][0]
    return url


def links_of(raw: dict) -> list[str]:
    """External links of a post (<a> tags + URLs typed in the text), internal LinkedIn links excluded."""
    out = []
    for u in [l.get("href", "") for l in raw.get("links", [])] + URL_RE.findall(raw.get("text", "")):
        u = u.strip().rstrip(".,;")
        if not u or u.startswith("mailto:"):
            continue
        host = urllib.parse.urlparse(u if "://" in u else "https://" + u).netloc
        if host.endswith("linkedin.com") and "/redir" not in u and "/safety/go" not in u:
            continue
        if u not in out:
            out.append(u)
    return out[:12]


def resolve(net, url: str) -> str:
    """Follows up to 6 redirects of a lnkd.in short link without downloading the final page."""
    if url.startswith("lnkd.in/"):
        url = "https://" + url
    url = unwrap(url)
    if "lnkd.in/" not in url and "linkedin.com/redir" not in url:
        return url
    opener = net.opener(_NoRedirect)
    cur = url
    for _ in range(6):
        try:
            with opener.open(cur, timeout=20) as r:
                body = r.read(200_000).decode("utf-8", "replace")
            # interstitial "you are leaving LinkedIn" page: the external link is in the HTML
            m = re.search(r'data-tracking-control-name="external_url_click"[^>]*href="([^"]+)"', body) or \
                re.search(r'href="([^"]+)"[^>]*data-tracking-control-name="external_url_click"', body)
            return unwrap(html.unescape(m.group(1))) if m else cur
        except urllib.error.HTTPError as e:
            loc = e.headers.get("Location")
            if e.code in (301, 302, 303, 307, 308) and loc:
                cur = unwrap(urllib.parse.urljoin(cur, loc))
                if "lnkd.in/" not in cur and "linkedin.com" not in urllib.parse.urlparse(cur).netloc:
                    return cur
                continue
            return cur
        except Exception as e:
            log.debug("resolve %s: %s", url, type(e).__name__)
            return cur
    return cur


def download(net, url: str) -> tuple[str, bytes] | None:
    """Image or PDF attached to a post, at most 6 MB."""
    try:
        req = urllib.request.Request(url, headers={"Referer": "https://www.linkedin.com/"})
        with net.opener().open(req, timeout=30) as r:
            mime = (r.headers.get("Content-Type") or "").split(";")[0].strip()
            data = r.read(MAX_MEDIA + 1)
        if len(data) > MAX_MEDIA or not (mime.startswith("image/") or mime == "application/pdf"):
            return None
        return mime, data
    except Exception as e:
        log.debug("media download: %s", type(e).__name__)
        return None
