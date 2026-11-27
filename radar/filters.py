"""Pure text logic, no network: normalisation, local pre-filter, closed-offer cap, ids, offer keys.

Everything here is unit-tested (tests/test_filters.py)."""
import re
import unicodedata


def norm(s: str) -> str:
    """Lower case, accents stripped: "Stagiaire Banque Privée" -> "stagiaire banque privee"."""
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def terms(words: list[str], whole: bool) -> re.Pattern:
    """Matches any of `words` at a word start; `whole` also requires a word end ("intern" != "international")."""
    end = r"(?![a-z0-9])" if whole else ""
    return re.compile("|".join(r"(?<![a-z0-9])" + re.escape(norm(w)) + end for w in words) or r"(?!x)x")


EMAIL_DOMAIN = re.compile(r"[a-z0-9._%+\-]+@([a-z0-9.\-]+\.[a-z]{2,})")


def has_target_email(text_norm: str, stems: list[str]) -> bool:
    """True if the text contains an e-mail address whose domain contains one of `stems` (e.g. "examplebank")."""
    return any(stem in d for d in EMAIL_DOMAIN.findall(text_norm) for stem in stems)


def prefilter(text: str, f: dict) -> bool:
    """Cheap local gate before any LLM call. `f` is the [filter] table of the configuration.

    pass = not excluded AND (target e-mail domain OR (role term AND field term))."""
    t = norm(text)
    if any(re.search(rx, t) for rx in f.get("exclude_regex", [])):
        return False  # candidates looking for a job, personal announcements...
    if has_target_email(t, f.get("email_domains", [])):
        return True   # an address @bank/@fund in a post is a strong hiring signal; the LLM decides
    role = terms(f.get("role_terms", []), True).search(t) or any(re.search(rx, t) for rx in f.get("role_regex", []))
    return bool(role and terms(f.get("field_terms", []), False).search(t))


def is_closed(text: str, closed_regex: list[str]) -> bool:
    t = norm(text)
    return any(re.search(rx, t) for rx in closed_regex)


def post_id(urn: str) -> str:
    return urn.rsplit(":", 1)[1]


def posted_at(urn_or_id: str) -> float:
    """LinkedIn activity ids are snowflake-like: the first 41 bits are the creation time in ms."""
    try:
        return (int(str(urn_or_id).rsplit(":", 1)[-1]) >> 22) / 1000
    except ValueError:
        return 0.0


def offer_key(d: dict) -> str | None:
    """Same company + same role = same offer, even when several accounts repost it."""
    c, r = norm(d.get("company") or ""), norm(d.get("team_or_role") or "")
    if not c or not r:
        return None
    return re.sub(r"[^a-z0-9]+", " ", f"{c} | {r}").strip()[:100]


def is_person(author_url: str) -> bool:
    return "/in/" in (author_url or "")
