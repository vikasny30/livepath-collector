"""Finds engineering and product leaders for companies LivePath tracks but has no leaders for.

Reads the company's own About or leadership page and asks the AI for the technology and
product leaders it names. A name is kept only if it appears word for word on that page, and
the page is stored as the source. Also looks each leader up on Bluesky and keeps the handle
only when the profile's bio names the company.
"""
import json
import re
import time
from typing import Dict, List, Optional
from urllib.parse import urlparse

import requests

from collector import store
from collector.statements import USER_AGENT, article_text, get

ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com")
LEADER_PATHS = ("/about", "/company", "/about-us", "/leadership", "/team", "/company/leadership", "/about/leadership", "/company/about")
TITLE_PATTERN = re.compile(
    r"\b(cto|chief technology|chief product|chief ai|chief scientist|chief risk|chief compliance|"
    r"chief financial|cfo|chief legal|general counsel|chief revenue|chief marketing|cmo|chief people|"
    r"chief operating|coo|vp,? (?:of )?(?:engineering|product|risk|compliance|finance|legal|sales|marketing|people)|"
    r"vice president,? (?:of )?(?:engineering|product|risk|compliance|finance|legal|sales|marketing|people)|"
    r"head of (?:engineering|product|risk|compliance|audit|finance|legal|security)|"
    r"svp,? (?:engineering|product|risk|compliance|finance|operations)|co-?founder)\b",
    re.I,
)
BSKY_SEARCH = "https://public.api.bsky.app/xrpc/app.bsky.actor.searchActors"


def registrable(host: str) -> str:
    parts = (host or "").lower().split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else ""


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


def leadership_page(domain: str) -> Optional[Dict[str, str]]:
    for path in LEADER_PATHS:
        url = f"https://{domain}{path}"
        text = article_text(url)
        if text and TITLE_PATTERN.search(text):
            return {"url": url, "text": text}
    return None


def extract_leaders(company: str, page: Dict[str, str]) -> List[Dict[str, str]]:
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
    Prioritizes companies with the most open leadership roles first so Matches expands where
    hiring is actually happening."""
    rows, scanned = [], 0
    prioritized = sorted(companies, key=lambda c: len(job_urls.get(c["name"], [])), reverse=True)
    for c in prioritized:
        if known_leaders.get(c["name"]) or scanned >= max_companies:
            continue
        scanned += 1
        domain = company_domain(c, job_urls.get(c["name"], []))
        if domain and not c.get("domain") and not dry_run:
            store.update_company(c["name"], {"domain": domain})
        page = leadership_page(domain) if domain else None
        if not page:
            continue
        for p in extract_leaders(c["name"], page):
            handle = bluesky_handle(p["name"], c["name"])
            rows.append({"company": c["name"], "name": p["name"], "title": p["title"], "focus": None,
                         "profile_url": f"https://bsky.app/profile/{handle}" if handle else None,
                         "source": page["url"], "verified_at": store.now_iso()})
            print(f"[leaders] {c['name']}: {p['name']}, {p['title']}" + (f" (bsky {handle})" if handle else ""))
        time.sleep(3)
    if rows and not dry_run:
        store.upsert("leaders", rows, on_conflict="company,name")
    return {"companies_scanned": scanned, "leaders_found": len(rows)}
