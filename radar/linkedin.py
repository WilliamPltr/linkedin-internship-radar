"""LinkedIn session: real headed browser, human pace, post extraction. Read-only: it never clicks
anything but "see more" / "show more results"."""
import json
import logging
import random
import time
import urllib.parse

from patchright.sync_api import Error as PWError
from patchright.sync_api import sync_playwright

from .browser import Xvfb, launch_context
from .common import DATA, SHOTS
from .filters import post_id

log = logging.getLogger("radar.linkedin")
BASE = "https://www.linkedin.com/search/results/content/?keywords={q}&origin=FACETED_SEARCH"
DATES = {"24h": "past-24h", "week": "past-week", "month": "past-month"}
LOGIN_PATHS = ("/login", "/authwall", "/signup", "/uas/login", "/checkpoint/lg/login")
CHECK_MARKERS = ("/checkpoint", "/challenge", "captcha", "/security/", "/uas/")


class Blocked(Exception):
    """Checkpoint, CAPTCHA or lost session: stop at once, never retry automatically."""

    def __init__(self, kind: str, detail: str):
        super().__init__(detail)
        self.kind, self.detail = kind, detail


class ProxyFailure(Exception):
    pass


def search_url(q: str, sort: str = "relevance", date: str = "24h") -> str:
    url = BASE.format(q=urllib.parse.quote(q)) + "&datePosted=" + urllib.parse.quote(json.dumps([DATES[date]]))
    if sort == "latest":
        url += "&sortBy=" + urllib.parse.quote(json.dumps(["date_posted"]))
    return url


def pause(a: float, b: float):
    time.sleep(random.uniform(a, b))


# Post cards in the 2026 LinkedIn UI (obfuscated CSS classes):
# - card  = [role="listitem"][componentkey^="update-card-focus"]
# - id    = base64 (protobuf) prefix of the element id "...-replaceableCommentTools...":
#           field number 1/2/3 = activity/ugcPost/share, varint value = 2 x id
# - fallback for the older UI: a plain urn:li:activity:<id> in data-urn attributes or the HTML.
EXTRACT_JS = r"""
() => {
  const KIND = {1: 'activity', 2: 'ugcPost', 3: 'share'};
  const decode = (b64) => {
    try {
      const s = atob(b64.replace(/-/g, '+').replace(/_/g, '/'));
      const b = [...s].map(c => c.charCodeAt(0));
      const field = b[0] >> 3;
      if (b[2] !== 0x08) return null;
      let v = 0n, sh = 0n, i = 3;
      while (i < b.length) { const x = BigInt(b[i]); v |= (x & 0x7fn) << sh; sh += 7n; i++; if (!(x & 0x80n)) break; }
      const id = (v >> 1n).toString();
      return (KIND[field] && id.length >= 15) ? `urn:li:${KIND[field]}:${id}` : null;
    } catch (e) { return null; }
  };
  const RE = /urn:li:(activity|ugcPost|share):(\d{15,22})/;
  const cards = [...document.querySelectorAll('[role="listitem"][componentkey^="update-card-focus"]')];
  const old = [...document.querySelectorAll('[data-urn*="urn:li:activity:"], [data-chameleon-result-urn*="urn:li:activity:"]')];
  const SOCIAL = /likes this|liked this|commented|reposted|celebrates|supports|loves this|finds this|is interested|aime ça|a aimé|a commenté|a republié|célèbre|soutient|trouve ça|s.intéresse/i;
  const out = [];
  for (const el of (cards.length ? cards : old)) {
    let urn = el.getAttribute('data-radar-id');
    if (!urn) {
      const t = el.querySelector('[id*="-replaceableCommentTools"]');
      if (t) urn = decode(t.id.split('-replaceableCommentTools')[0]);
      if (!urn) { const m = (el.getAttribute('data-urn') || el.getAttribute('data-chameleon-result-urn') || el.outerHTML).match(RE); if (m) urn = `urn:li:${m[1]}:${m[2]}`; }
      if (!urn) continue;
      el.setAttribute('data-radar-id', urn);
    }
    const all = (el.innerText || '').replace(/^Feed post\s*/, '').replace(/^Post du fil d.actualit.\s*/i, '').trim();
    const txtEl = el.querySelector('[data-testid="expandable-text-box"], .update-components-text');
    const text = (txtEl ? txtEl.innerText : all).trim();
    const cut = txtEl ? all.indexOf(text.slice(0, 40)) : -1;
    // author = first profile/page link that is not a "X liked this" social line
    const authorA = [...el.querySelectorAll('a[href*="/in/"], a[href*="/company/"], a[href*="/school/"], a[href*="/showcase/"]')]
      .find(a => (a.innerText || '').trim() && !SOCIAL.test(((a.parentElement && a.parentElement.parentElement) ? a.parentElement.parentElement.innerText : '').slice(0, 160)));
    const links = [...el.querySelectorAll('a[href]')].map(a => ({href: a.href, text: (a.innerText || '').trim().slice(0, 120)}))
      .filter(l => l.href.startsWith('http'));
    const imgs = [...el.querySelectorAll('img')].map(i => i.currentSrc || i.src)
      .filter(s => s && /media\.licdn\.com\/dms\/image/.test(s) && !/profile-displayphoto|company-logo|profile-framedphoto|school-logo/.test(s));
    const docs = [...new Set((el.outerHTML.match(/https:\/\/media\.licdn\.com\/dms\/document\/[^"'\s<>]+/g) || []).map(u => u.replace(/&amp;/g, '&')))];
    out.push({
      urn, text, full: all.slice(0, 5000),
      header: (cut > 0 ? all.slice(0, cut) : all.slice(0, 350)).trim(),
      author_url: authorA ? authorA.href.split('?')[0] : '',
      author_name: authorA ? (authorA.innerText || '').trim().split('\n')[0] : '',
      links, images: [...new Set(imgs)], docs,
    });
  }
  return out;
}
"""

SEE_MORE_JS = r"""
(el) => {
  const b = el.querySelector('[data-testid="expandable-text-button"]') ||
    [...el.querySelectorAll('button, [role="button"]')].find(b =>
      /^(…\s*)?(see more|voir plus|plus|more)$/i.test((b.innerText || '').trim()) || /see-more|show-more/.test(b.className || ''));
  if (b && (b.innerText || '').trim().length < 20) { b.click(); return true; }
  return false;
}
"""

CAPTCHA_SEL = ('iframe[src*="captcha" i], #captcha-internal, iframe[title*="captcha" i], '
               'iframe[src*="arkoselabs" i], iframe[src*="recaptcha" i]')
MORE_RESULTS = 'button:has-text("Show more results"), button:has-text("Afficher plus de résultats")'


class Session:
    """with Session(cfg, net) as s: s.read_feed(); s.search("..."); s.capture(post)"""

    def __init__(self, cfg: dict, net):
        self.cfg, self.net = cfg, net

    def __enter__(self):
        self._x = Xvfb().__enter__()
        self._pwcm = self.ctx = None
        try:
            self._pwcm = sync_playwright()
            pw = self._pwcm.__enter__()
            self.ctx = launch_context(pw, self.cfg, self.net.browser_proxy)
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *a):
        try:
            if self.ctx:
                pause(2, 5)
                self.ctx.close()
        finally:
            try:
                if self._pwcm:
                    self._pwcm.__exit__(*a)
            finally:
                self._x.__exit__(*a)

    # ---- navigation
    def goto(self, url: str):
        errs = self.net.errors
        try:
            self.page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except PWError as e:
            msg = str(e)
            if self.net.errors > errs or "ERR_TUNNEL" in msg or "ERR_PROXY" in msg:
                raise ProxyFailure(msg.splitlines()[0][:160]) from None
            raise

    def check(self):
        """Raises Blocked on a checkpoint, a CAPTCHA, a login wall or a missing session cookie."""
        u = self.page.url
        path = urllib.parse.urlparse(u).path
        if any(x in path for x in LOGIN_PATHS):
            raise Blocked("session", f"redirected to {path}")
        if any(x in u for x in CHECK_MARKERS):
            raise Blocked("checkpoint", f"redirected to {path}")
        if self.page.locator(CAPTCHA_SEL).count():
            raise Blocked("checkpoint", f"CAPTCHA shown on {path}")
        if not any(c["name"] == "li_at" for c in self.ctx.cookies("https://www.linkedin.com")):
            raise Blocked("session", "session cookie li_at missing")

    def human_scroll(self):
        m = self.page.mouse
        m.move(random.randint(500, 1300), random.randint(300, 800), steps=random.randint(5, 15))
        for _ in range(random.randint(3, 6)):
            m.wheel(0, random.randint(110, 260))
            time.sleep(random.uniform(0.05, 0.25))
        if random.random() < 0.12:  # sometimes scroll back up a bit
            pause(0.5, 1.2)
            m.wheel(0, -random.randint(100, 300))
        pause(1.2, 3.5)

    def extract(self) -> list[dict]:
        return self.page.evaluate(EXTRACT_JS)

    # ---- high level
    def read_feed(self) -> list[dict]:
        """Every session starts on the home feed, like a person; its posts are analysed too."""
        self.goto("https://www.linkedin.com/feed/")
        pause(2.5, 5)
        self.check()
        for _ in range(random.randint(2, 4)):
            self.human_scroll()
        self.check()
        return self.extract()

    def search(self, q: str, sort: str = "relevance", date: str = "24h",
               max_posts: int | None = None, max_scrolls: int | None = None) -> list[dict]:
        s = self.cfg["search"]
        max_posts, max_scrolls = max_posts or s["max_posts_per_query"], max_scrolls or s["max_scrolls"]
        pause(6, 18)
        self.goto(search_url(q, sort, date))
        pause(3, 6)
        self.check()
        seen, stale = {}, 0
        for _ in range(max_scrolls):
            for p in self.extract():
                seen.setdefault(p["urn"], p)
            if len(seen) >= max_posts:
                break
            before = len(seen)
            self.human_scroll()
            more = self.page.locator(MORE_RESULTS)
            if more.count() and more.first.is_visible():
                pause(0.6, 1.5)
                try:
                    more.first.click(timeout=5000)
                    pause(1.5, 3)
                except PWError:
                    pass  # the button went away while we paused
            for p in self.extract():
                seen.setdefault(p["urn"], p)
            stale = stale + 1 if len(seen) == before else 0
            if stale >= 3:
                break
        self.check()
        if not seen:  # page layout changed? keep a picture for debugging
            self.page.screenshot(path=str(DATA / "last_page.png"))
        return list(seen.values())

    def capture(self, post: dict) -> dict:
        """Expands "see more" and saves a JPEG of the card (the LLM reads images and the first document page)."""
        loc = self.page.locator(f'[data-radar-id="{post["urn"]}"]').first
        try:
            loc.scroll_into_view_if_needed(timeout=5000)
            pause(0.6, 1.6)
            if loc.evaluate(SEE_MORE_JS):
                pause(0.8, 1.8)
                fresh = [p for p in self.extract() if p["urn"] == post["urn"]]
                if fresh:
                    post = {**post, **fresh[0]}
            loc.screenshot(path=str(SHOTS / f"{post_id(post['urn'])}.jpg"), type="jpeg", quality=70, timeout=10000)
        except PWError as e:
            log.debug("capture %s: %s", post["urn"], str(e).splitlines()[0][:100])
        return post
