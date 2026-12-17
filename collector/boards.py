"""Finds a company's public job board.

Tries the slugs a company is likely to use on Greenhouse, Lever and Ashby, and keeps the one
that returns real postings with leadership roles among them. Used for the top-100 seed and,
later, for any company a user adds. Never guesses: no board found means None.
"""
import re
from typing import Dict, List, Optional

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
        raw = p.fetch_raw_jobs(slug)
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


def discover_board(name: str, domain: str = "", slugs: Optional[List[str]] = None) -> Optional[Dict]:
    """The best board for a company, or None. Prefers the board with the most leadership roles.
    `verified` is False when the postings don't name the company: such a board needs a
    person to confirm it before it's used."""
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
