"""Finds a company's public job board.

Tries the slugs a company is likely to use on Greenhouse, Lever and Ashby, and keeps the one
that returns real postings with leadership roles among them. Failing that, reads the
company's careers pages for a link to its Workday board (most large non-tech companies). Used for the top-100 seed and,
later, for any company a user adds. Never guesses: no board found means None.
"""
import re
from typing import Dict, List, Optional

import requests

from collector.shared.job_boards import _PROVIDERS, LEADERSHIP_TITLE_PATTERN

PROVIDER_ORDER = ("greenhouse", "ashby", "lever")


def candidate_slugs(name: str, domain: str = "") -> List[str]:
    """Likely board slugs for a company: its name squashed, hyphenated, without suffixes,
    and its domain's first label."""
    base = name.lower().replace("&", "and")
    base = re.sub(r"\b(inc|labs|technologies|technology|software|systems|ai|hq)\b\.?", " ", base).strip() or name.lower()
    words = re.findall(r"[a-z0-9]+", base)
    full_words = re.findall(r"[a-z0-9]+", name.lower())
    out = []
    for c in ("".join(words), "-".join(words), "".join(full_words), "-".join(full_words), (domain or "").split(".")[0].lower()):
        if c and c not in out:
            out.append(c)
    return out


def probe(provider: str, slug: str) -> Optional[Dict]:
    """{"provider", "slug", "total", "leadership"} if the board exists and has postings."""
    p = _PROVIDERS[provider]
    try:
        raw = p.probe_jobs(slug) if hasattr(p, "probe_jobs") else p.fetch_raw_jobs(slug)
    except Exception:
        return None
    if not raw:
        return None
    try:
        jobs = p.normalize("probe", raw)
    except Exception:
        return None
    leadership = sum(1 for j in jobs if j.get("title") and LEADERSHIP_TITLE_PATTERN.search(j["title"]))
    sample = " ".join((j.get("description_text") or "")[:2000] for j in jobs[:10]).lower()
    return {"provider": provider, "slug": slug, "total": len(jobs), "leadership": leadership, "sample": sample}


def mentions_company(sample: str, name: str, domain: str = "") -> bool:
    """True when the postings name the company or its domain: a slug like "figure" can
    belong to a different company (Figure Lending, not Figure AI)."""
    if domain and domain.lower() in sample:
        return True
    # A one-word name ("Neon", "Figure") is too common to prove anything on its own.
    full = name.lower().strip()
    return " " in full and full in sample


WORKDAY_LINK = re.compile(r"https?://([a-z0-9-]+\.wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_\-]+)")
WORKDAY_NOT_SITES = {"login", "wday", "en-US", "job", "details"}


def careers_pages(domain: str) -> List[str]:
    d = (domain or "").lower().strip().removeprefix("www.")
    if not d:
        return []
    return [f"https://careers.{d}", f"https://jobs.{d}", f"https://www.{d}/careers", f"https://www.{d}/careers/",
            f"https://www.{d}/about/careers", f"https://www.{d}/jobs"]


def workday_slugs(html: str) -> List[str]:
    """"<tenant>.wd<N>/<site>" for every Workday board a page links to, most-linked first."""
    counts: Dict[str, int] = {}
    for host, site in WORKDAY_LINK.findall(html or ""):
        if site not in WORKDAY_NOT_SITES:
            counts[f"{host}/{site}"] = counts.get(f"{host}/{site}", 0) + 1
    return sorted(counts, key=lambda k: -counts[k])


def find_workday(domain: str) -> List[str]:
    """Workday boards linked from the company's own careers pages: the company itself
    points to the board, so it is theirs."""
    for url in careers_pages(domain):
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; LivePathCollector/1.0)"}, timeout=12)
        except Exception:
            continue
        found = workday_slugs(r.text) if r.status_code == 200 else []
        if found:
            return found
    return []


SITEMAP_SEARCH_SECONDS = 60


def find_sitemaps(domain: str) -> List[str]:
    """Sitemaps of the company's careers sites (careers.<domain>, jobs.<domain>, and careers
    hosts its careers pages link to) that list job pages."""
    from collector.shared.job_boards import _PROVIDERS as P
    d = (domain or "").lower().strip().removeprefix("www.")
    if not d:
        return []
    hosts = [f"careers.{d}", f"jobs.{d}", f"www.{d}"]
    for url in careers_pages(d)[:4]:
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; LivePathCollector/1.0)"}, timeout=12)
        except Exception:
            continue
        if r.status_code == 200:
            hosts.append((requests.utils.urlparse(r.url).hostname or ""))
            hosts += re.findall(r"https?://((?:careers?|jobs|talent|join)[a-z0-9-]*\.[a-z0-9.-]+)", r.text, re.I)
    import time
    deadline = time.monotonic() + SITEMAP_SEARCH_SECONDS
    found = []
    for host in dict.fromkeys(h.lower() for h in hosts if h):
        if time.monotonic() > deadline:
            break
        try:
            robots = requests.get(f"https://{host}/robots.txt", headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            maps = re.findall(r"(?im)^sitemap:\s*(\S+)", robots.text) if robots.status_code == 200 else []
        except Exception:
            maps = []
        for sm in maps[:3] + [f"https://{host}/sitemap.xml"]:
            if time.monotonic() > deadline:
                break
            urls = P["sitemap"].job_urls(sm)
            if any(P["sitemap"].leadership_url(u) for u in urls):
                found.append(sm)
                break
        if len(found) >= 2:
            break
    return found


def employer_matches(employer: str, name: str, domain: str = "") -> bool:
    """The JobPosting's employer is the company: same name, ignoring legal suffixes."""
    norm = lambda t: re.sub(r"\b(inc|corp|corporation|company|co|plc|ltd|llc|gmbh|ag|sa|se|nv|group|holdings?)\b\.?|[^a-z0-9]", "", (t or "").lower())
    e, n = norm(employer), norm(name)
    return bool(e and n) and (e == n or e.startswith(n) or n.startswith(e) or e == norm((domain or "").split(".")[0]))


def discover_board(name: str, domain: str = "", slugs: Optional[List[str]] = None) -> Optional[Dict]:
    """The best board for a company, or None. Prefers the board with the most leadership roles.
    `verified` is False when the postings don't name the company: such a board needs a
    person to confirm it before it's used. {"retry": True} means the company links a board
    that couldn't be read this time."""
    best = None
    for slug in slugs or candidate_slugs(name, domain):
        for provider in PROVIDER_ORDER:
            hit = probe(provider, slug)
            if hit and hit["leadership"] > 0 and (best is None or hit["leadership"] > best["leadership"]):
                best = hit
        if best:
            break
    if best:
        best["verified"] = mentions_company(best.pop("sample", ""), name, domain)
        return best
    retry = False
    for slug in find_workday(domain)[:2]:
        try:
            raw = _PROVIDERS["workday"].probe_jobs(slug)
        except Exception:
            retry = True  # usually Workday's rate limit: try again next run
            continue
        if raw:
            # linked from the company's own careers page, so it is theirs
            return {"provider": "workday", "slug": slug, "total": len(raw), "leadership": len(raw), "verified": True}
    if retry:
        return {"retry": True}
    for sm in find_sitemaps(domain):
        p = _PROVIDERS["sitemap"]
        jobs = p.normalize(name, p.probe_jobs(sm))
        if jobs:
            return {"provider": "sitemap", "slug": sm, "total": len(jobs), "leadership": len(jobs),
                    "verified": any(employer_matches(j["_employer"], name, domain) for j in jobs)}
    return None
