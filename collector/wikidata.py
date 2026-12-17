"""Adds companies from every industry, from Wikidata: name, website and industry.

Each run takes a few industries from collector/industries.json in turn, so the whole list
is covered about once a month. Companies come in as `pending_discovery`; they become active
only when discovery finds their own job board with leadership roles on it. A company that
Wikidata says has 15 or fewer employees is skipped; one with no headcount is kept, and its job
board decides.
"""
import json
import os
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional
from urllib.parse import urlparse

import requests

from collector import store

SPARQL_URL = "https://query.wikidata.org/sparql"
USER_AGENT = "LivePathCollector/1.0 (https://getlivepath.com)"
INDUSTRIES_PATH = os.path.join(os.path.dirname(__file__), "industries.json")
INDUSTRIES_PER_RUN = 4
MIN_EMPLOYEES = 16
QUERY = """SELECT ?c ?cLabel ?site ?emp WHERE {
  ?c wdt:P452 wd:%s; wdt:P856 ?site.
  OPTIONAL { ?c wdt:P1128 ?emp. }
  FILTER NOT EXISTS { ?c wdt:P576 ?dissolved. }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
} LIMIT 5000"""


def industries() -> List[Dict]:
    with open(INDUSTRIES_PATH, encoding="utf-8") as f:
        return json.load(f)["industries"]


def todays_industries(now: Optional[datetime] = None, per_run: int = INDUSTRIES_PER_RUN) -> List[Dict]:
    """The industries for this run: runs are every 6 hours, so the slot advances 4 times a day
    and the list wraps around."""
    now = now or datetime.now(timezone.utc)
    items = industries()
    slot = int(now.timestamp() // (6 * 3600))
    start = (slot * per_run) % len(items)
    return [items[(start + i) % len(items)] for i in range(per_run)]


def domain_of(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def companies_in(qid: str, label: str) -> List[Dict]:
    """{"name", "domain", "category"} for live companies in one industry. [] on failure."""
    try:
        r = requests.get(SPARQL_URL, params={"query": QUERY % qid}, timeout=90,
                         headers={"Accept": "application/sparql-results+json", "User-Agent": USER_AGENT})
        rows = r.json()["results"]["bindings"] if r.status_code == 200 else []
    except Exception:
        rows = []
    out: Dict[str, Dict] = {}
    small = set()
    for b in rows:
        name = b.get("cLabel", {}).get("value", "").strip()
        domain = domain_of(b.get("site", {}).get("value", ""))
        if not name or re.fullmatch(r"Q\d+", name) or "." not in domain:
            continue
        try:
            if float(b.get("emp", {}).get("value", "inf")) < MIN_EMPLOYEES:
                small.add(name)
        except ValueError:
            pass
        out.setdefault(name, {"name": name, "domain": domain, "category": label})
    return [c for name, c in out.items() if name not in small]


def run(dry_run: bool = False) -> Dict[str, int]:
    have = store.companies() or []
    names = {c["name"].lower() for c in have}
    domains = {(c.get("domain") or "").lower() for c in have if c.get("domain")}
    new: List[Dict] = []
    picked = todays_industries()
    for ind in picked:
        for c in companies_in(ind["qid"], ind["label"]):
            if c["name"].lower() in names or c["domain"] in domains:
                continue
            names.add(c["name"].lower())
            domains.add(c["domain"])
            new.append({**c, "source": "seed", "status": "pending_discovery"})
        time.sleep(2)
    added = 0
    if new and not dry_run:
        for i in range(0, len(new), 500):
            added += store.insert_missing("companies", new[i:i + 500], on_conflict="name")
    print(f"[wikidata] {', '.join(i['label'] for i in picked)}: {len(new)} new companies")
    return {"industries": [i["label"] for i in picked], "new_companies": len(new), "added": added}
