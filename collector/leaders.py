"""Finds engineering and product leaders for companies LivePath tracks but has no leaders for.

Reads the company's own About or leadership page and asks the AI for the technology and
product leaders it names. A name is kept only if it appears word for word on that page, and
the page is stored as the source. Also looks each leader up on Bluesky and keeps the handle
only when the profile's bio names the company.
"""
import json
import random
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from collector import store
from collector.statements import USER_AGENT, article_text_from, get, html_of

ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com")
LEADER_PATHS = ("/about", "/company", "/about-us", "/leadership", "/team", "/company/leadership", "/about/leadership", "/company/about")
TITLE_PATTERN = re.compile(
    r"\b(cto|chief technology|chief technical|chief engineering|chief information|chief product|chief ai|chief scientist|chief risk|chief compliance|"
    r"chief financial|cfo|chief legal|general counsel|chief revenue|chief marketing|cmo|chief people|"
    r"chief operating|coo|vp,? (?:of )?(?:engineering|technology|product|risk|compliance|finance|legal|sales|marketing|people)|"
    r"vice president,? (?:of )?(?:engineering|technology|product|risk|compliance|finance|legal|sales|marketing|people)|"
    r"head of (?:engineering|technology|product|risk|compliance|audit|finance|legal|security)|"
    r"svp,? (?:of )?(?:engineering|technology|product|risk|compliance|finance|operations)|co-?founder)\b",
    re.I,
)
BSKY_SEARCH = "https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors"


def registrable(host: str) -> str:
    parts = (host or "").lower().split(".")
    # oaknorth.co.uk, not co.uk
    keep = 3 if len(parts) >= 3 and len(parts[-1]) == 2 and parts[-2] in ("co", "com", "org", "net", "ac", "gov") else 2
    return ".".join(parts[-keep:]) if len(parts) >= 2 else ""


def company_domain(company: Dict, job_urls: List[str]) -> str:
    """The company's own domain: stored, or taken from its job links when they aren't on an
    applicant-tracking host, or a name.com guess whose home page names the company."""
    if company.get("domain"):
        return company["domain"]
    for url in job_urls:
        host = urlparse(url).hostname or ""
        if host and not any(host.endswith(a) for a in ATS_HOSTS):
            return registrable(host)
    guess = re.sub(r"[^a-z0-9]", "", company["name"].lower()) + ".com"
    r = get(f"https://{guess}")
    return guess if r is not None and company["name"].split()[0].lower() in r.text.lower() else ""


MAX_PAGES = 8  # pages read per company


def leader_links(html: str, home: str) -> List[str]:
    """Links on the home page that lead to the company's own team page, likeliest first."""
    found: Dict[str, int] = {}
    for a in BeautifulSoup(html or "", "html.parser").find_all("a", href=True):
        url = urljoin(home, a["href"]).split("#")[0].split("?")[0].replace(":443/", "/").rstrip("/")
        path = urlparse(url).path.lower()
        if registrable(urlparse(url).hostname or "") != registrable(urlparse(home).hostname or "") or path.count("/") > 4:
            continue
        for rank, word in enumerate((r"leadership|management", r"our-team|/team|people", r"about|company|who-we-are")):
            if re.search(word, path) and not re.search(r"blog|news|career|job|product|solution|resource|event|customer", path):
                found.setdefault(url, rank)
                break
    return sorted(found, key=lambda u: (found[u], len(u)))[:4]


def leadership_page(domain: str, company: str = "") -> Optional[Dict[str, str]]:
    """The company's page that names its leaders: the first one people can be read from, else
    the first that mentions a leadership title (for the AI fallback)."""
    r = get(f"https://{domain}")
    urls = leader_links(html_of(r), r.url) if r is not None else []
    urls += [u for u in (f"https://{domain}{path}" for path in LEADER_PATHS) if u not in urls]
    mentions = None
    for url in urls[:MAX_PAGES]:
        r = get(url)
        # A page that redirects to another site isn't this company's.
        if r is None or registrable(urlparse(r.url).hostname or "") != registrable(domain) and domain not in r.url:
            continue
        html = html_of(r)
        text = article_text_from(html)
        if not text or not TITLE_PATTERN.search(text):
            continue
        page = {"url": url, "text": text, "html": html}
        if leaders_from_html(html, company):
            return page
        mentions = mentions or page
    return mentions


_EXEC_NAME_TOKEN = r"[A-Z][a-zA-Z'’-]{1,22}"
# Case matters in names even where the pattern around them ignores it.
_EXEC_FULL_NAME = rf"((?-i:{_EXEC_NAME_TOKEN}[ ]+{_EXEC_NAME_TOKEN}(?:[ ]+{_EXEC_NAME_TOKEN})?))"
_EXEC_BAD_WORDS = {
    "the", "our", "this", "that", "their", "his", "her", "meet", "about", "join", "contact",
    "leadership", "executive", "team", "board", "company", "chief", "officer", "president",
    "vice", "senior", "director", "head", "engineering", "technology", "product", "risk",
    "compliance", "finance", "legal", "general", "counsel", "sales", "marketing", "people",
    "operations", "founder", "former", "directors", "board", "today", "customer", "success", "business",
    "human", "resources", "global", "strategy", "security", "data", "design", "technical", "customers",
    "investors", "investor", "partner", "partners", "managing", "advisor", "revenue", "growth", "commercial", "previously", "learn", "more", "read", "view", "all",
}


def _valid_exec_name(name: str) -> bool:
    parts = re.sub(r"\s+", " ", (name or "").strip()).split()
    while len(parts) > 2 and parts[0].lower() in _EXEC_BAD_WORDS:
        parts = parts[1:]
    if not 2 <= len(parts) <= 3:
        return False
    if any(not p[0].isupper() or len(p) < 2 for p in parts):
        return False
    if parts[0].lower() in _EXEC_BAD_WORDS or parts[-1].lower() in _EXEC_BAD_WORDS:
        return False
    return True


def _clean_exec_name(name: str) -> str:
    parts = re.sub(r"\s+", " ", (name or "").strip()).split()
    while len(parts) > 2 and parts[0].lower() in _EXEC_BAD_WORDS:
        parts = parts[1:]
    return " ".join(parts)


# One line that is only a name: "Diederik van Liere", "Donn D'arcy", "Ray O’Brien", "Jeannie De Guzman".
_NAME_LINE = re.compile(r"[^\W\d_][\w.'’-]*(?: (?:van|von|de|der|den|da|di|del|la|le|bin|al|el))*(?: [^\W\d_][\w.'’-]*){1,3}")
_NOT_STAFF = re.compile(r"\b(?:former|formerly|non-?executive|board|investor|advis[oe]r|partner at|independent)\b", re.I)
_TECH_TITLE = re.compile(r"\b(?:cto|technology|technical|engineering|product|ai|scientist|data|security)\b", re.I)


def _name_line(line: str) -> bool:
    if not 5 <= len(line) <= 40 or not _NAME_LINE.fullmatch(line) or TITLE_PATTERN.search(line):
        return False
    words = line.split()
    particles = {"van", "von", "de", "der", "den", "da", "di", "del", "la", "le", "bin", "al", "el"}
    return (words[0][0].isupper() and words[-1][0].isupper() and not any(w.isupper() and len(w) > 3 for w in words[:1])
            and all(w[0].isupper() or w in particles for w in words) and not any(w.lower() in _EXEC_BAD_WORDS for w in words))


_FUNCTION_WORDS = re.compile(
    r"\b(?:product|engineering|technology|people|culture|sales|finance|legal|marketing|operations|risk|compliance|"
    r"security|data|ai|kyc|platform|infrastructure|design|research|strategy|customer|growth|revenue|international|"
    r"global|emea|apac|europe|americas|india|uk|canada|chief|president|head|vp|cto|ceo|coo|cfo|cpo|founder|officer)\b", re.I)


def other_company(title: str, company: str) -> bool:
    """True for a title at some other company, as team pages list for board members and
    investors: "Chief Product Officer, Chime", "CTO at Sauce Labs"."""
    own = (re.findall(r"[a-z0-9]+", company.lower()) or [""])[0]
    at = re.search(r"(?:\bat\b|@)\s*(.+)", title)
    if at:
        return not own or own not in at.group(1).lower()
    return any(part.strip() and not _FUNCTION_WORDS.search(part) and (not own or own not in part.lower())
               for part in re.split(r"[,|]", title)[1:])


def leaders_from_html(html: str, company: str = "") -> List[Dict[str, str]]:
    """Leaders on a team page, as {"name", "title"}, technology and product first. A name and a
    title are paired only when the smallest part of the page holding the title holds exactly one
    name, or the name is the heading right above it. Anything unclear is skipped, and a page
    needs three such pairs, so a customer's quote ("Ann Lee, VP Engineering") isn't a team."""
    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(["script", "style", "noscript", "nav", "footer", "blockquote"]):
        tag.decompose()
    leaves = [(node.parent, re.sub(r"\s+", " ", str(node)).strip(" ,|–—-")) for node in soup.find_all(string=True)]
    leaves = [(el, t) for el, t in leaves if t]
    names_in: Dict[int, set] = {}
    for el, t in leaves:
        if _name_line(t):
            for up in [el, *el.parents]:
                names_in.setdefault(id(up), set()).add(t)
    pairs: Dict[str, str] = {}
    heading = ""
    for el, t in leaves:
        in_heading = el.name in ("h2", "h3", "h4", "h5", "h6") or el.find_parent(["h2", "h3", "h4", "h5", "h6"]) is not None
        if _name_line(t):
            heading = t if in_heading else ""
            continue
        if in_heading and not TITLE_PATTERN.search(t):
            heading = ""
        if len(t) > 90 or not re.search(rf"{TITLE_PATTERN.pattern}|\bceo\b|chief \w+", t, re.I) or t.endswith((".", "!", "?")):
            continue
        name = ""
        for up in [el, *el.parents]:
            names = names_in.get(id(up))
            if names:
                card = up.get_text(" ", strip=True)
                quoted = re.search(r"[“\"][^”\"]{40,}", card) if len(names) == 1 else None
                name = "" if quoted else next(iter(names)) if len(names) == 1 else heading
                break
        heading = ""
        if name and name not in pairs:
            pairs[name] = t
    if len(pairs) < 3:
        return []
    out = [{"name": re.sub(r"^(?:Dr|Prof|Sir|Dame)\.? ", "", n), "title": t[:80].strip(" &,-")} for n, t in pairs.items()
           if TITLE_PATTERN.search(t) and not _NOT_STAFF.search(t) and not other_company(t, company)]
    return sorted(out, key=lambda p: not _TECH_TITLE.search(p["title"]))[:6]


def extract_leaders_rules(text: str) -> List[Dict[str, str]]:
    """Zero-AI rule-based extractor for executive names + titles directly from a company's
    live /about or /leadership page. Every person is verbatim-verified against `text`."""
    if not text:
        return []
    out: List[Dict[str, str]] = []
    seen = set()
    title_pat = TITLE_PATTERN.pattern
    patterns = (
        # "Jane Doe, Chief Technology Officer" / "Jane Doe — VP of Engineering" / "Jane Doe\nCFO"
        re.compile(rf"\b{_EXEC_FULL_NAME}[ ]*(?:,|[-–—|]|\n+|\s+is\s+(?:the\s+|our\s+)?)\s*({title_pat})", re.I),
    )
    for pat in patterns:
        for m in pat.finditer(text[:12000]):
            raw_name, raw_title = m.group(1), m.group(2)
            name = _clean_exec_name(raw_name)
            title = re.sub(r"\s+", " ", (raw_title or "").strip(" ,.-–—|"))[:80]
            if not _valid_exec_name(name) or not _name_line(name) or name.lower() in seen:
                continue
            if name not in text or not TITLE_PATTERN.search(title):
                continue
            before = text[max(0, m.start() - 30):m.start()]
            if re.search(r"\b(former|formerly|previously|ex-)\s*$", before, re.I):
                continue
            seen.add(name.lower())
            out.append({"name": name, "title": title})
            if len(out) >= 6:
                return out
    return out


# AI calls one run may spend on leaders. The quotes step shares the same daily allowance and runs
# after this one, so without a limit it was left with none.
MAX_AI_CALLS = 10


def extract_leaders(company: str, page: Dict[str, str], use_ai: bool = True) -> List[Dict[str, str]]:
    """Extracts leaders with zero-AI rules first; falls back to Groq only when rules find
    nothing and AI enrichment is enabled (offline groq-enrichment workflow)."""
    rule_hits = leaders_from_html(page.get("html") or "", company) or extract_leaders_rules(page.get("text") or "")
    if rule_hits or not use_ai:
        return rule_hits
    from collector.shared import llm_client
    text = page["text"][:6000]
    reply = llm_client.chat(
        "quotes",
        [{"role": "system", "content": "You list people exactly as named in the text. Never add anyone who isn't named there."},
         {"role": "user", "content": (
             f"From this {company} web page, list the senior leaders who lead engineering, technology, AI, product, "
             f"risk, compliance, finance, legal, sales, marketing or people (for example CTO, VP of Engineering, "
             f"Chief Product Officer, Chief Risk Officer, Chief Compliance Officer, CFO, General Counsel, technical co-founder). "
             f'Reply as JSON: {{"leaders": [{{"name": "...", "title": "..."}}]}}. Use an empty list if none.\n\n{text}')}],
        max_tokens=500, temperature=0.0, json_mode=True,
    )
    try:
        people = json.loads(reply or "{}").get("leaders", [])
    except ValueError:
        return []
    out = []
    for p in people:
        name, title = (p.get("name") or "").strip(), (p.get("title") or "").strip()
        if len(name.split()) >= 2 and name in page["text"] and TITLE_PATTERN.search(title):
            out.append({"name": name, "title": title})
    return out[:6]


def bluesky_handle(name: str, company: str) -> Optional[str]:
    try:
        r = requests.get(BSKY_SEARCH, params={"q": name, "limit": 5}, headers={"User-Agent": USER_AGENT}, timeout=10)
        actors = r.json().get("actors", []) if r.status_code == 200 else []
    except Exception:
        return None
    for a in actors:
        bio = (a.get("description") or "").lower()
        if (a.get("displayName") or "").strip().lower() == name.lower() and company.lower() in bio:
            return a.get("handle")
    return None


def run(companies: List[Dict], known_leaders: Dict[str, List[str]], job_urls: Dict[str, List[str]],
        dry_run: bool = False, max_companies: int = 100) -> Dict[str, int]:
    """`companies`: active company rows; `known_leaders`: {company: [names]} already tracked.
    Companies added this week come first, then those with the most open leadership roles; the rest of the batch is drawn
    at random, so companies with no readable page don't fill every run."""
    from collector.shared import llm_client
    rows, scanned = [], 0
    calls_before = llm_client.calls_today()
    # A garbled name saved by an older version ("Directors Dave Wessinger") doesn't count as known.
    prioritized = sorted((c for c in companies if not any(_name_line(n) for n in known_leaders.get(c["name"], []))),
                         key=lambda c: len(job_urls.get(c["name"], [])), reverse=True)
    week_ago = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()
    new = [c for c in prioritized if str(c.get("created_at") or "") >= week_ago]
    random.shuffle(new)
    new = new[:max_companies // 3]
    prioritized = [c for c in prioritized if c not in new]
    top = max_companies // 3
    rest = prioritized[top:]
    random.shuffle(rest)
    prioritized = new + prioritized[:top] + rest
    for c in prioritized:
        if scanned >= max_companies:
            break
        scanned += 1
        domain = company_domain(c, job_urls.get(c["name"], []))
        if domain and not c.get("domain") and not dry_run:
            store.update_company(c["name"], {"domain": domain})
        page = leadership_page(domain, c["name"]) if domain else None
        if not page:
            continue
        for p in extract_leaders(c["name"], page, llm_client.calls_today() - calls_before < MAX_AI_CALLS):
            handle = bluesky_handle(p["name"], c["name"])
            rows.append({"company": c["name"], "name": p["name"], "title": p["title"], "focus": None,
                         "profile_url": f"https://bsky.app/profile/{handle}" if handle else None,
                         "source": page["url"], "verified_at": store.now_iso()})
            print(f"[leaders] {c['name']}: {p['name']}, {p['title']}" + (f" (bsky {handle})" if handle else ""))
        time.sleep(1)
    if rows and not dry_run:
        store.upsert("leaders", rows, on_conflict="company,name")
    return {"companies_scanned": scanned, "leaders_found": len(rows)}
