"""Finds Directors of Engineering (likely hiring managers for Engineering Manager roles)
from free, public, non-LinkedIn sources: company engineering blogs and engineering podcast
RSS feeds already read by collector/statements.py.

Every record is verbatim-verified against a real public URL (stored in `leaders.source`).
Former/past titles and non-engineering directors are excluded. Writes into the existing
`leaders` table with no schema change.
"""
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set

from bs4 import BeautifulSoup

from collector import leaders as leaders_mod, statements, store, topics

MAX_AGE_DAYS = 548  # 18 months: avoid importing stale employers

# Matches genuine engineering director titles (with optional area suffix like ", Storage").
_ENG_AREA = r"(?:software |platform |infrastructure |infra |ai |ml |machine learning |data |security |reliability |sre |cloud |product |core |systems |frontend |backend |mobile |developer |devex |search |payments )?"
_DIRECTOR_BASE = (
    rf"(?:(?:senior|sr\.?)\s+)?director(?:,\s*|\s+of\s+){_ENG_AREA}engineering"
    r"|(?:(?:senior|sr\.?)\s+)?engineering\s+director"
)
DIRECTOR_TITLE_RE = re.compile(rf"\b({_DIRECTOR_BASE})\b", re.I)

# Captures an optional area clause right after the title (e.g. "Director of Engineering, Payments").
_AREA_SUFFIX_RE = re.compile(
    r"^(?:,\s*|\s*[-–—]\s*|\s+for\s+)([A-Z][A-Za-z0-9&/ ]{2,45}?)(?=\s+(?:at|for|in|on|with|and|who|where)\b|[.,;()|\n]|$)"
)

_EXCLUDED_TITLE_RE = re.compile(
    r"\b(creative|art|marketing|sales|product management|people|human resources|hr|finance|"
    r"legal|accounting|revenue|operations|managing director|board of directors|communications|"
    r"design|recruiting|talent|partnerships|customer success|support)\b",
    re.I,
)

_FORMER_PREFIX_RE = re.compile(r"\b(former|formerly|previously|ex-|past|departed|left)\s*$", re.I)

_NAME_TOKEN = r"[A-Z][a-zA-Z'’-]{1,22}"
_FULL_NAME = rf"({_NAME_TOKEN}\s+{_NAME_TOKEN}(?:\s+{_NAME_TOKEN})?)"

# Pattern 1: "Jane Doe, Director of Engineering[, Area] [at Company]"
_PAT_AFTER_COMMA = re.compile(
    rf"\b{_FULL_NAME}\s*(?:,|\s+is\s+(?:a\s+|the\s+)?|\s*[-–—]\s*)\s*({_DIRECTOR_BASE})",
    re.I,
)
# Pattern 2: "Director of Engineering Jane Doe"
_PAT_BEFORE_NAME = re.compile(
    rf"\b({_DIRECTOR_BASE})\s+{_FULL_NAME}\b",
    re.I,
)

_BAD_FIRST_WORDS = {
    "die", "der", "das",  # German articles: "Die Zeit" is a newspaper, not a person
    "the", "our", "this", "that", "these", "those", "their", "his", "her", "its", "my", "your",
    "as", "in", "at", "on", "by", "for", "with", "from", "to", "of", "and", "or", "but",
    "meet", "about", "join", "hiring", "former", "previously", "senior", "director", "engineering",
    "head", "vice", "chief", "staff", "principal", "lead", "manager", "new", "open", "read",
    "watch", "listen", "episode", "podcast", "guest", "host", "today", "how", "why", "what",
    "when", "where", "who", "welcome", "hello", "written", "posted", "authored", "published",
    "engineering", "software", "platform", "infrastructure", "data", "security", "cloud",
}

_BAD_ANY_WORDS = {
    "engineering", "director", "senior", "manager", "company", "team", "blog", "post",
    "episode", "podcast", "interview", "article", "platform", "infrastructure", "systems",
    "product", "technology", "leadership", "careers", "hiring", "openings", "roles",
}


def _is_recent(published: Optional[str]) -> bool:
    dt = statements.parse_date(published)
    if dt is None:
        return True
    return dt >= datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)


def _trim_lead_in(name: str) -> str:
    """Strips a leading label word like 'By Maya Lin' or 'Guest Priya Nair' so 3-word captures
    don't discard valid 2-word names preceded by a capitalized introducer."""
    parts = re.sub(r"\s+", " ", (name or "").strip()).split()
    while len(parts) > 2 and parts[0].lower() in _BAD_FIRST_WORDS:
        parts = parts[1:]
    return " ".join(parts)


def _valid_name(name: str) -> bool:
    parts = (name or "").strip().split()
    if len(parts) < 2 or len(parts) > 3:
        return False
    # Require every word to start uppercase (regex uses re.I for the title portion).
    if any(not p[0].isupper() for p in parts):
        return False
    if parts[0].lower() in _BAD_FIRST_WORDS:
        return False
    if any(p.lower() in _BAD_ANY_WORDS for p in parts):
        return False
    if any(len(p) < 2 for p in parts):
        return False
    return True


def _clean_title_and_focus(raw_title: str, trailing_text: str, context_text: str) -> tuple:
    title = re.sub(r"\s+", " ", (raw_title or "").strip())
    focus = ""
    m = _AREA_SUFFIX_RE.match(trailing_text or "")
    if m:
        area = m.group(1).strip()
        if area and not _EXCLUDED_TITLE_RE.search(area):
            title = f"{title}, {area}"
            focus = area
    if not focus:
        tagged = topics.tag(f"{title} {context_text[:200]}")
        if tagged:
            focus = ", ".join(tagged[:2])
    return title, focus or None


def _mentions_company_near(text: str, start: int, end: int, company: str) -> bool:
    window = text[max(0, start - 120):min(len(text), end + 160)]
    return re.search(rf"\b{re.escape(company)}\b", window, re.I) is not None


def extract_directors_from_text(
    text: str,
    company: str,
    *,
    require_company_mention: bool = False,
) -> List[Dict[str, Optional[str]]]:
    """Extracts verbatim-verified engineering directors from plain text.

    When `require_company_mention` is True (e.g., multi-company podcasts), the company name
    must appear right next to the person's title so guests from other companies aren't linked
    to the wrong employer.
    """
    if not text or not company:
        return []

    found: List[Dict[str, Optional[str]]] = []
    seen_names: Set[str] = set()

    def _consider(name: str, raw_title: str, start: int, end: int, title_end: int) -> None:
        name = _trim_lead_in(name)
        if not _valid_name(name) or name.lower() in seen_names:
            return
        if name not in text:
            return
        if _EXCLUDED_TITLE_RE.search(raw_title):
            return
        before = text[max(0, start - 40):start]
        if _FORMER_PREFIX_RE.search(before):
            return
        # Also reject "former Director of Engineering" between name and title.
        between = text[start:end]
        if re.search(r"\b(former|formerly|previously|ex-)\b", between, re.I):
            return
        if require_company_mention and not _mentions_company_near(text, start, end, company):
            return
        trailing = text[title_end:title_end + 80]
        context = text[max(0, start - 80):min(len(text), end + 180)]
        title, focus = _clean_title_and_focus(raw_title, trailing, context)
        seen_names.add(name.lower())
        found.append({"name": name, "title": title, "focus": focus})

    for m in _PAT_AFTER_COMMA.finditer(text):
        _consider(m.group(1), m.group(2), m.start(), m.end(), m.end(2))
    for m in _PAT_BEFORE_NAME.finditer(text):
        _consider(m.group(2), m.group(1), m.start(), m.end(), m.end(1))

    return found


def scan_company_blog(company: Dict, max_posts: int = 8) -> List[Dict]:
    """Scans recent engineering/company blog posts for Directors of Engineering at `company`."""
    domain = company.get("domain") or ""
    if not domain:
        return []
    rows: List[Dict] = []
    seen: Set[str] = set()
    feed_urls = statements.discover_feeds(domain, limit=2)
    items: List[Dict] = []
    for url in feed_urls:
        r = statements.get(url)
        if r is not None:
            items.extend(statements.parse_feed(r.content))

    checked = 0
    for item in items:
        if checked >= max_posts:
            break
        if not _is_recent(item.get("published")):
            continue
        checked += 1
        summary_text = BeautifulSoup(item.get("summary") or "", "html.parser").get_text(" ", strip=True)
        combined = f"{item.get('title', '')}. {item.get('author', '')}. {summary_text}"
        candidates = extract_directors_from_text(combined, company["name"], require_company_mention=False)
        if not candidates and item.get("url"):
            body = statements.article_text(item["url"]) or ""
            if DIRECTOR_TITLE_RE.search(body):
                candidates = extract_directors_from_text(body, company["name"], require_company_mention=False)
        for person in candidates:
            key = person["name"].lower()
            if key in seen:
                continue
            seen.add(key)
            rows.append({
                "company": company["name"],
                "name": person["name"],
                "title": person["title"],
                "focus": person["focus"],
                "source": item["url"],
            })
    return rows


def scan_podcasts(company_names: List[str], episodes: Optional[List[Dict]] = None) -> List[Dict]:
    """Extracts Directors of Engineering at tracked companies from podcast episode notes/text."""
    if not company_names:
        return []
    eps = episodes if episodes is not None else statements.podcast_items()
    rows: List[Dict] = []
    seen: Set[tuple] = set()

    for ep in eps:
        if not _is_recent(ep.get("published")):
            continue
        text = " ".join(x for x in (ep.get("title", ""), ep.get("notes", ""), ep.get("text", "")[:4000]) if x)
        if not DIRECTOR_TITLE_RE.search(text):
            continue
        text_low = text.lower()
        for company in company_names:
            if len(company) < 3 or company.lower() not in text_low:
                continue
            for person in extract_directors_from_text(text, company, require_company_mention=True):
                key = (company.lower(), person["name"].lower())
                if key in seen:
                    continue
                seen.add(key)
                rows.append({
                    "company": company,
                    "name": person["name"],
                    "title": person["title"],
                    "focus": person["focus"],
                    "source": ep.get("url") or "",
                })
    return rows


def run(
    companies: List[Dict],
    known_leaders: Dict[str, List[str]],
    dry_run: bool = False,
    max_companies: int = 60,
) -> Dict[str, int]:
    """Collects verified Directors of Engineering into the existing `leaders` table."""
    existing = {(co.lower(), n.lower()) for co, names in (known_leaders or {}).items() for n in names}
    discovered: List[Dict] = []
    scanned = 0

    # 1. Company engineering blogs (prefer active companies with known domains).
    for c in companies:
        if scanned >= max_companies:
            break
        if not c.get("domain"):
            continue
        scanned += 1
        for row in scan_company_blog(c):
            discovered.append(row)
        time.sleep(1)

    # 2. Engineering podcast feeds (matched against all active company names).
    company_names = [c["name"] for c in companies if c.get("name")]
    for row in scan_podcasts(company_names):
        discovered.append(row)

    rows: List[Dict] = []
    added_keys: Set[tuple] = set()
    now_iso = store.now_iso()
    for d in discovered:
        key = (d["company"].lower(), d["name"].lower())
        if key in existing or key in added_keys or not d.get("source"):
            continue
        added_keys.add(key)
        handle = leaders_mod.bluesky_handle(d["name"], d["company"])
        rows.append({
            "company": d["company"],
            "name": d["name"],
            "title": d["title"],
            "focus": d.get("focus"),
            "profile_url": f"https://bsky.app/profile/{handle}" if handle else None,
            "source": d["source"],
            "verified_at": now_iso,
        })
        print(f"[directors] {d['company']}: {d['name']}, {d['title']} <{d['source']}>")

    if rows and not dry_run:
        store.upsert("leaders", rows, on_conflict="company,name")
    return {"companies_scanned": scanned, "directors_found": len(rows)}
