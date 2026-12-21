"""
Job Board Backend — Real, Live Job Postings via Public ATS APIs
Fetches actual open postings from Greenhouse and Lever's public, unauthenticated job-board
APIs (no scraping, no ToS risk — these are documented public endpoints). A company only
appears in JOB_BOARD_COMPANIES if its board was curl-verified to return real postings; there
is no fallback slug-guessing and no fabricated/placeholder entry for companies without one.
"""

import html
import re
import requests
from bs4 import BeautifulSoup
from typing import Dict, List, Any, Optional

GREENHOUSE_JOBS_URL = "https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
LEVER_JOBS_URL = "https://api.lever.co/v0/postings/{slug}?mode=json"
ASHBY_JOBS_URL = "https://api.ashbyhq.com/posting-api/job-board/{slug}?includeCompensation=true"
REQUEST_TIMEOUT = 8
USER_AGENT = "AthenisJobBoardBot/1.0 (candidate job-market fit research)"
DESCRIPTION_TEXT_LIMIT = 10000  # the whole posting; 4000 cut most mid-sentence
# How many leadership postings per company are stored. The full count is kept separately
# (fetch_company_jobs_with_total), so the app never shows this limit as if it were a count.
MAX_JOBS_PER_COMPANY = 60

# Only Director+/VP/CTO/Principal/Staff-tier postings are relevant to this app's stated
# audience. Without this filter a single company's raw board (e.g. 400+ postings) would
# flood the tab with IC/sales/support roles that don't match who this tool is for.
LEADERSHIP_TITLE_PATTERN = re.compile(
    r"\b(director|vp|vice president|head of|principal|staff|distinguished|chief|cto|"
    r"sr\.?\s*manager|senior manager|engineering manager|eng\.?\s*manager|fellow)\b",
    re.IGNORECASE,
)

# "Leadership-tier" conflates two different things: how senior a role is, and whether it
# manages people. Principal/Staff/Distinguished/Fellow are individual-contributor titles at
# most companies (deep technical track, no direct reports); Director/VP/Head of/Engineering
# Manager are people-management titles. A candidate whose background is one track often isn't
# actually a fit for the other despite both being "senior" — surface the distinction rather
# than presenting both as an undifferentiated pile of "leadership" postings.
MANAGEMENT_TRACK_PATTERN = re.compile(
    r"\b(director|vp|vice president|head of|chief|cto|coo|ceo|cfo|cpo|general manager|"
    r"engineering manager|eng\.?\s*manager|sr\.?\s*manager|senior manager)\b",
    re.IGNORECASE,
)
IC_TRACK_PATTERN = re.compile(r"\b(principal|staff|distinguished|fellow)\b", re.IGNORECASE)

# Pay-transparency laws (CA, CO, NY, WA, and others) mean a real, meaningful share of postings
# disclose a salary range directly in the description text — genuine structured signal, not
# something we're inferring or guessing. Matches "$180,000 - $220,000", "$180K-$220K",
# "$180,000 to $220,000 USD", etc. Sanity-bounded to reject false positives (e.g. a phone
# number or an unrelated dollar figure) rather than trusting any two numbers near a dash.
COMP_RANGE_PATTERN = re.compile(
    r"\$\s?(\d{2,3}(?:,\d{3})?)\s*(k)?\s*(?:-|–|—|to)\s*\$?\s?(\d{2,3}(?:,\d{3})?)\s*(k)?",
    re.IGNORECASE,
)
COMP_MIN_PLAUSIBLE = 30_000
COMP_MAX_PLAUSIBLE = 2_000_000

# "8+ years", "5-8 years of experience" — a real structured requirement, used only as a floor
# signal (never a hard filter) since phrasing varies too much to trust as an exact cutoff.
SENIORITY_YEARS_PATTERN = re.compile(r"\b(\d{1,2})\+?\s*(?:-\s*\d{1,2}\s*)?\+?\s*years?\b", re.IGNORECASE)
SENIORITY_MIN_PLAUSIBLE = 1
SENIORITY_MAX_PLAUSIBLE = 30


def parse_money(digits: str, k_suffix: Optional[str]) -> int:
    value = float(digits.replace(",", ""))
    if k_suffix:
        value *= 1000
    return int(value)


def extract_comp_range(description_text: str) -> Optional[Dict[str, int]]:
    """Best-effort {"min": int, "max": int} parsed from a disclosed salary range in the job
    description, or None if no plausible range is present. Only the first match is used —
    postings with multiple level-based ranges (e.g. "L4: $X-$Y, L5: $Y-$Z") get the first one,
    a known limitation rather than an attempt to guess which level applies. Never fabricates a
    range for a posting that doesn't disclose one."""
    if not description_text:
        return None
    match = COMP_RANGE_PATTERN.search(description_text)
    if not match:
        return None
    lo_digits, lo_k, hi_digits, hi_k = match.groups()
    try:
        lo = parse_money(lo_digits, lo_k)
        hi = parse_money(hi_digits, hi_k)
        if hi_k and not lo_k and lo < 1000:
            lo *= 1000
        elif lo_k and not hi_k and hi < 1000:
            hi *= 1000
    except ValueError:
        return None
    if lo > hi:
        lo, hi = hi, lo
    if not (COMP_MIN_PLAUSIBLE <= lo <= COMP_MAX_PLAUSIBLE and COMP_MIN_PLAUSIBLE <= hi <= COMP_MAX_PLAUSIBLE):
        return None
    return {"min": lo, "max": hi}


def extract_seniority_years_min(description_text: str) -> Optional[int]:
    """Best-effort minimum years-of-experience requirement stated in the description, or None
    if not present/plausible. A floor signal only — never used as a hard filter, since real
    postings vary too much in how (or whether) they state this."""
    if not description_text:
        return None
    match = SENIORITY_YEARS_PATTERN.search(description_text)
    if not match:
        return None
    years = int(match.group(1))
    if not (SENIORITY_MIN_PLAUSIBLE <= years <= SENIORITY_MAX_PLAUSIBLE):
        return None
    return years


def classify_role_track(title: str) -> str:
    """Returns 'management', 'ic', or 'unclear' based on title conventions. A title matching
    both (e.g. a Director title that happens to also contain an IC-sounding word elsewhere)
    is classified as management — a Director/VP/Head-of title implies people leadership
    regardless of other words in a long title."""
    is_mgmt = bool(MANAGEMENT_TRACK_PATTERN.search(title))
    is_ic = bool(IC_TRACK_PATTERN.search(title))
    if is_mgmt:
        return "management"
    if is_ic:
        return "ic"
    return "unclear"

# name -> {"provider": "greenhouse"|"lever"|"ashby", "slug": str}
# Every entry here has been curl-verified (HTTP 200 + non-empty jobs array) at the time it was
# added. Absence means "no live job data" — never a guess, never a stub. Companies also
# tracked in TARGET_ROSTER intentionally overlap here (that overlap is what lets the
# executive-insight upgrade fire) — this registry is otherwise independent of that roster.
JOB_BOARD_COMPANIES: Dict[str, Dict[str, str]] = {
    # Already-tracked executive-roster companies with a live board
    "Anthropic": {"provider": "greenhouse", "slug": "anthropic"},
    "OpenAI": {"provider": "ashby", "slug": "openai"},
    "Perplexity AI": {"provider": "ashby", "slug": "perplexity"},
    "Cohere": {"provider": "ashby", "slug": "cohere"},
    "ElevenLabs": {"provider": "ashby", "slug": "elevenlabs"},
    "Snowflake": {"provider": "ashby", "slug": "snowflake"},
    "Cerebras": {"provider": "ashby", "slug": "cerebras"},
    "xAI": {"provider": "greenhouse", "slug": "xai"},
    "Stripe": {"provider": "greenhouse", "slug": "stripe"},
    "Databricks": {"provider": "greenhouse", "slug": "databricks"},
    "Scale AI": {"provider": "greenhouse", "slug": "scaleai"},
    "Together AI": {"provider": "greenhouse", "slug": "togetherai"},
    "CoreWeave": {"provider": "greenhouse", "slug": "coreweave"},
    "Airbnb": {"provider": "greenhouse", "slug": "airbnb"},
    "Block": {"provider": "greenhouse", "slug": "block"},
    "LinkedIn": {"provider": "greenhouse", "slug": "linkedin"},
    "Waymo": {"provider": "greenhouse", "slug": "waymo"},
    "Figma": {"provider": "greenhouse", "slug": "figma"},
    "Palantir": {"provider": "lever", "slug": "palantir"},
    "Spotify": {"provider": "lever", "slug": "spotify"},
    # New companies (not in the executive roster) — dev tools / infra / cloud
    "Vercel": {"provider": "greenhouse", "slug": "vercel"},
    "Airtable": {"provider": "greenhouse", "slug": "airtable"},
    "GitLab": {"provider": "greenhouse", "slug": "gitlab"},
    "Asana": {"provider": "greenhouse", "slug": "asana"},
    "Dropbox": {"provider": "greenhouse", "slug": "dropbox"},
    "Twilio": {"provider": "greenhouse", "slug": "twilio"},
    "Okta": {"provider": "greenhouse", "slug": "okta"},
    "Datadog": {"provider": "greenhouse", "slug": "datadog"},
    "PagerDuty": {"provider": "greenhouse", "slug": "pagerduty"},
    "New Relic": {"provider": "greenhouse", "slug": "newrelic"},
    "Cloudflare": {"provider": "greenhouse", "slug": "cloudflare"},
    "Fastly": {"provider": "greenhouse", "slug": "fastly"},
    "Netlify": {"provider": "greenhouse", "slug": "netlify"},
    "PlanetScale": {"provider": "greenhouse", "slug": "planetscale"},
    "Temporal": {"provider": "greenhouse", "slug": "temporaltechnologies"},
    "MongoDB": {"provider": "greenhouse", "slug": "mongodb"},
    "Elastic": {"provider": "greenhouse", "slug": "elastic"},
    "Webflow": {"provider": "greenhouse", "slug": "webflow"},
    "Warp": {"provider": "greenhouse", "slug": "warp"},
    "Make": {"provider": "greenhouse", "slug": "make"},
    "Workato": {"provider": "greenhouse", "slug": "workato"},
    "Turing": {"provider": "greenhouse", "slug": "turing"},
    # Security
    "Netskope": {"provider": "greenhouse", "slug": "netskope"},
    "Zscaler": {"provider": "greenhouse", "slug": "zscaler"},
    "Tanium": {"provider": "greenhouse", "slug": "tanium"},
    "Abnormal Security": {"provider": "greenhouse", "slug": "abnormalsecurity"},
    "OneTrust": {"provider": "greenhouse", "slug": "onetrust"},
    "Secureframe": {"provider": "lever", "slug": "secureframe"},
    # AI / ML
    "SambaNova Systems": {"provider": "greenhouse", "slug": "sambanovasystems"},
    "Glean": {"provider": "greenhouse", "slug": "gleanwork"},
    # Fintech / crypto
    "Brex": {"provider": "greenhouse", "slug": "brex"},
    "Gusto": {"provider": "greenhouse", "slug": "gusto"},
    "Chime": {"provider": "greenhouse", "slug": "chime"},
    "Robinhood": {"provider": "greenhouse", "slug": "robinhood"},
    "Coinbase": {"provider": "greenhouse", "slug": "coinbase"},
    "Gemini": {"provider": "greenhouse", "slug": "gemini"},
    "Fireblocks": {"provider": "greenhouse", "slug": "fireblocks"},
    "Consensys": {"provider": "greenhouse", "slug": "consensys"},
    "Anchorage Digital": {"provider": "lever", "slug": "anchorage"},
    "1inch": {"provider": "lever", "slug": "1inch"},
    "ZoomInfo": {"provider": "greenhouse", "slug": "zoominfo"},
    "Outreach": {"provider": "lever", "slug": "outreach"},
    "Salesloft": {"provider": "greenhouse", "slug": "salesloft"},
    # Consumer / marketplace
    "Discord": {"provider": "greenhouse", "slug": "discord"},
    "Reddit": {"provider": "greenhouse", "slug": "reddit"},
    "Pinterest": {"provider": "greenhouse", "slug": "pinterest"},
    "Roblox": {"provider": "greenhouse", "slug": "roblox"},
    "Instacart": {"provider": "greenhouse", "slug": "instacart"},
    "Lyft": {"provider": "greenhouse", "slug": "lyft"},
    "Faire": {"provider": "greenhouse", "slug": "faire"},
    "Flexport": {"provider": "greenhouse", "slug": "flexport"},
    "Gopuff": {"provider": "lever", "slug": "gopuff"},
    "Amplitude": {"provider": "greenhouse", "slug": "amplitude"},
    "Mixpanel": {"provider": "greenhouse", "slug": "mixpanel"},
    "Braze": {"provider": "greenhouse", "slug": "braze"},
    "Customer.io": {"provider": "greenhouse", "slug": "customerio"},
    "Intercom": {"provider": "greenhouse", "slug": "intercom"},
    "Lattice": {"provider": "greenhouse", "slug": "lattice"},
    "Greenhouse Software": {"provider": "greenhouse", "slug": "greenhouse"},
    # Robotics / frontier hardware
    "Samsara": {"provider": "greenhouse", "slug": "samsara"},
    "Nuro": {"provider": "greenhouse", "slug": "nuro"},
    "Zoox": {"provider": "lever", "slug": "zoox"},
    "SpaceX": {"provider": "greenhouse", "slug": "spacex"},
    "Komodo Health": {"provider": "greenhouse", "slug": "komodohealth"},
}


class JobBoardProvider:
    """Interface: any provider must implement fetch_raw_jobs()."""

    def fetch_raw_jobs(self, slug: str) -> List[Dict[str, Any]]:
        raise NotImplementedError


_PLACEHOLDER_LOCATIONS = {"", "n/a", "na", "none", "null", "tbd", "unknown", "multiple", "various", "-"}
_COARSE_LOCATIONS = {"us", "usa", "united states", "global", "americas", "north america", "emea", "apac"}
_OFFICE_LOC_RE = re.compile(
    r"Office locations?\s+([A-Z][^.\n]{2,140}?)(?=\s+(?:Remote locations?|Employment type|Team|Department|Apply|Full time|Part time|About|$))",
    re.I,
)
_REMOTE_LOC_RE = re.compile(
    r"Remote locations?\s+([A-Z][^.\n]{2,120}?)(?=\s+(?:Office locations?|Employment type|Team|Department|Apply|Full time|Part time|About|$))",
    re.I,
)
_PAGE_ENRICH_USER_AGENT = "Mozilla/5.0 (compatible; LivePathJobBot/1.0; +https://getlivepath.com)"
_PAGE_ENRICH_CAP_PER_COMPANY = 60


def _is_placeholder_location(loc: str) -> bool:
    return (loc or "").strip().lower() in _PLACEHOLDER_LOCATIONS


def _needs_location_enrichment(loc: str) -> bool:
    low = (loc or "").strip().lower()
    return low in _PLACEHOLDER_LOCATIONS or low in _COARSE_LOCATIONS


def _greenhouse_location(job: Dict[str, Any]) -> str:
    """Reads Greenhouse's location.name, falling back to offices[] when the board puts
    'N/A' or blank in location.name (e.g. Stripe)."""
    raw = ((job.get("location") or {}).get("name") or "").strip()
    if not _is_placeholder_location(raw):
        return raw
    offices = job.get("offices") or []
    parts: List[str] = []
    for off in offices:
        if not isinstance(off, dict):
            continue
        val = (off.get("location") or off.get("name") or "").strip()
        if val and not _is_placeholder_location(val) and val not in parts:
            parts.append(val)
    return "; ".join(parts[:3])


def parse_public_posting_page(page_html: str) -> Dict[str, Any]:
    """Extracts disclosed compensation range and office/remote locations from a company's
    public job posting HTML when its ATS API omitted them (e.g. Stripe's custom careers page).
    Strictly reads what is openly printed on the page — never fabricates or guesses."""
    if not page_html:
        return {}
    out: Dict[str, Any] = {}
    posting = SitemapProvider.job_posting(page_html)
    if posting:
        loc = SitemapProvider._location(posting)
        if loc and not _is_placeholder_location(loc):
            out["location"] = loc
        base_sal = posting.get("baseSalary") or {}
        if isinstance(base_sal, dict):
            val = base_sal.get("value") or {}
            if isinstance(val, dict) and val.get("minValue") and val.get("maxValue"):
                try:
                    lo, hi = int(float(val["minValue"])), int(float(val["maxValue"]))
                    if lo > hi:
                        lo, hi = hi, lo
                    if COMP_MIN_PLAUSIBLE <= lo <= COMP_MAX_PLAUSIBLE and COMP_MIN_PLAUSIBLE <= hi <= COMP_MAX_PLAUSIBLE:
                        out["comp_range"] = {"min": lo, "max": hi}
                except (TypeError, ValueError):
                    pass

    soup = BeautifulSoup(page_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text(" ", strip=True)
    if "comp_range" not in out:
        comp = extract_comp_range(text)
        if comp:
            out["comp_range"] = comp
    if "location" not in out:
        loc_parts: List[str] = []
        m_off = _OFFICE_LOC_RE.search(text)
        if m_off:
            cleaned = re.sub(r"\s+HQ\b", "", m_off.group(1)).strip(" ,;")
            if cleaned:
                loc_parts.append(cleaned)
        m_rem = _REMOTE_LOC_RE.search(text)
        if m_rem:
            cleaned_r = m_rem.group(1).strip(" ,;")
            if cleaned_r and "remote" not in cleaned_r.lower():
                loc_parts.append(f"Remote ({cleaned_r})")
            elif cleaned_r:
                loc_parts.append(cleaned_r)
        if loc_parts:
            out["location"] = "; ".join(loc_parts)[:180]
    return out


def enrich_jobs_from_public_pages(jobs: List[Dict[str, Any]], max_fetches: int = _PAGE_ENRICH_CAP_PER_COMPANY) -> int:
    """For boards whose public ATS API leaves location or comp_range blank (e.g. Stripe on
    Greenhouse), fetches the posting's own public URL to fill missing disclosed facts.
    Bounded to `max_fetches` per company; any network error is silently ignored."""
    from concurrent.futures import ThreadPoolExecutor

    candidates = [
        j for j in jobs
        if j.get("url")
        and j.get("provider") in ("greenhouse", "lever", "ashby")
        and (not j.get("comp_range") or _needs_location_enrichment(j.get("location", "")))
    ]
    if not candidates:
        return 0
    # Only enrich custom-hosted company pages (e.g. stripe.com/jobs/...) or when location is
    # missing/coarse — avoids hammering generic Greenhouse/Lever hosted pages that already
    # gave us their full HTML in the API response.
    def _worth_fetching(j: Dict[str, Any]) -> bool:
        url = (j.get("url") or "").lower()
        is_generic_ats = any(host in url for host in ("boards.greenhouse.io", "job-boards.greenhouse.io", "jobs.lever.co", "jobs.ashbyhq.com"))
        if _needs_location_enrichment(j.get("location", "")):
            return True
        return not is_generic_ats

    targets = [j for j in candidates if _worth_fetching(j)][:max_fetches]
    if not targets:
        return 0

    def _fetch_one(job: Dict[str, Any]) -> bool:
        try:
            r = requests.get(job["url"], headers={"User-Agent": _PAGE_ENRICH_USER_AGENT}, timeout=5)
            if not r.ok or not r.text:
                return False
            parsed = parse_public_posting_page(r.text)
            changed = False
            if parsed.get("comp_range") and not job.get("comp_range"):
                job["comp_range"] = parsed["comp_range"]
                changed = True
            if parsed.get("location") and _needs_location_enrichment(job.get("location", "")):
                job["location"] = parsed["location"]
                changed = True
            return changed
        except Exception:
            return False

    with ThreadPoolExecutor(max_workers=5) as ex:
        return sum(1 for ok in ex.map(_fetch_one, targets) if ok)


class GreenhouseProvider(JobBoardProvider):
    def fetch_raw_jobs(self, slug: str) -> List[Dict[str, Any]]:
        resp = requests.get(
            GREENHOUSE_JOBS_URL.format(slug=slug),
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        return resp.json().get("jobs", [])

    def normalize(self, company: str, raw_jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        results = []
        for job in raw_jobs:
            title = job.get("title", "")
            # Greenhouse's content field is HTML-entity-escaped HTML (e.g. "&lt;div&gt;"), not
            # raw markup — unescape it first or BeautifulSoup sees no real tags to strip and
            # the literal escaped markup leaks straight into the "plain text" description.
            content_html = html.unescape(job.get("content", "") or "")
            description_text = BeautifulSoup(content_html, "html.parser").get_text(separator=" ", strip=True)
            departments = job.get("departments") or []
            location = _greenhouse_location(job)
            results.append({
                "job_id": str(job.get("id", "")),
                "company": company,
                "title": title,
                "location": location,
                "department": departments[0].get("name", "") if departments else "",
                "description_text": description_text[:DESCRIPTION_TEXT_LIMIT],
                "url": job.get("absolute_url", ""),
                "posted_at": job.get("updated_at"),
                "provider": "greenhouse",
                "role_track": classify_role_track(title),
                "comp_range": extract_comp_range(description_text),
                "seniority_years_min": extract_seniority_years_min(description_text),
            })
        return results


class LeverProvider(JobBoardProvider):
    def fetch_raw_jobs(self, slug: str) -> List[Dict[str, Any]]:
        resp = requests.get(
            LEVER_JOBS_URL.format(slug=slug),
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
        return data if isinstance(data, list) else []

    def normalize(self, company: str, raw_jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        results = []
        for job in raw_jobs:
            categories = job.get("categories") or {}
            title = job.get("text", "")
            full_desc = job.get("descriptionPlain") or ""
            extra_text = " ".join(
                str(x) for x in (
                    job.get("salaryDescriptionPlain") or "",
                    job.get("additionalPlain") or "",
                ) if x
            )
            sr = job.get("salaryRange") or {}
            structured_comp = None
            if isinstance(sr, dict) and sr.get("min") and sr.get("max"):
                try:
                    lo, hi = int(sr["min"]), int(sr["max"])
                    if lo > hi:
                        lo, hi = hi, lo
                    if COMP_MIN_PLAUSIBLE <= lo <= COMP_MAX_PLAUSIBLE and COMP_MIN_PLAUSIBLE <= hi <= COMP_MAX_PLAUSIBLE:
                        structured_comp = {"min": lo, "max": hi}
                except (TypeError, ValueError):
                    structured_comp = None
            comp_source = f"{extra_text} {full_desc}".strip()
            results.append({
                "job_id": str(job.get("id", "")),
                "company": company,
                "title": title,
                "location": categories.get("location", ""),
                "department": categories.get("team", ""),
                "description_text": full_desc[:DESCRIPTION_TEXT_LIMIT],
                "url": job.get("hostedUrl", ""),
                "posted_at": job.get("createdAt"),
                "provider": "lever",
                "role_track": classify_role_track(title),
                "comp_range": structured_comp or extract_comp_range(comp_source),
                "seniority_years_min": extract_seniority_years_min(full_desc),
            })
        return results


class AshbyProvider(JobBoardProvider):
    """Ashby's public posting API (used by OpenAI, Perplexity, Cohere and others)."""

    def fetch_raw_jobs(self, slug: str) -> List[Dict[str, Any]]:
        resp = requests.get(
            ASHBY_JOBS_URL.format(slug=slug),
            headers={"User-Agent": USER_AGENT},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        return [j for j in resp.json().get("jobs", []) if j.get("isListed", True)]

    def normalize(self, company: str, raw_jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        results = []
        for job in raw_jobs:
            title = job.get("title", "")
            full_desc = job.get("descriptionPlain") or ""
            location = job.get("location", "") or ""
            workplace = job.get("workplaceType") or ""
            if workplace and workplace.lower() not in location.lower():
                location = f"{location} ({workplace})" if location else workplace
            comp_obj = job.get("compensation") or {}
            comp_summary = (
                comp_obj.get("scrapeableCompensationSalarySummary")
                or comp_obj.get("compensationTierSummary")
                or ""
            )
            results.append({
                "job_id": str(job.get("id", "")),
                "company": company,
                "title": title,
                "location": location,
                "department": job.get("department", "") or job.get("team", "") or "",
                "description_text": full_desc[:DESCRIPTION_TEXT_LIMIT],
                "url": job.get("jobUrl", ""),
                "posted_at": job.get("publishedAt"),
                "provider": "ashby",
                "role_track": classify_role_track(title),
                "comp_range": extract_comp_range(comp_summary) or extract_comp_range(full_desc),
                "seniority_years_min": extract_seniority_years_min(full_desc),
            })
        return results


class WorkdayProvider(JobBoardProvider):
    """Workday's public job-search endpoint, the one each company's own careers site calls
    (used by most large pharma, manufacturing, retail and finance companies). The slug is
    "<tenant>.wd<N>/<site>", e.g. "bristolmyerssquibb.wd5/BMS". Workday rate-limits quickly,
    so every request goes through one shared pacer and backs off on HTTP 429."""

    SEARCHES = ("director", "vice president", "head of", "chief")
    PAGE = 20
    MAX_PAGES_PER_SEARCH = 5
    MAX_DETAILS = 8
    MIN_INTERVAL = 0.6
    _lock = __import__("threading").Lock()
    _last = [0.0]

    @staticmethod
    def parts(slug: str):
        host, site = slug.split("/", 1)
        return f"https://{host}.myworkdayjobs.com", host.split(".")[0], site

    def _request(self, method: str, url: str, **kw):
        import time
        for wait in (0, 3, 8, 20):
            if wait:
                time.sleep(wait)
            with self._lock:
                gap = self.MIN_INTERVAL - (time.monotonic() - self._last[0])
                if gap > 0:
                    time.sleep(gap)
                self._last[0] = time.monotonic()
            headers = {"User-Agent": "Mozilla/5.0 (compatible; LivePathCollector/1.0)", "Accept": "application/json"}
            if method == "POST":
                headers["Content-Type"] = "application/json"
            resp = requests.request(method, url, headers=headers, timeout=REQUEST_TIMEOUT, **kw)
            if resp.status_code != 429:
                resp.raise_for_status()
                return resp.json()
        resp.raise_for_status()

    def probe_jobs(self, slug: str) -> List[Dict[str, Any]]:
        """One page of one search, no detail pages: enough to tell a live board from a dead one."""
        return self.fetch_raw_jobs(slug, searches=self.SEARCHES[:1], pages=1, details=0)

    def fetch_raw_jobs(self, slug: str, searches=None, pages=None, details=None) -> List[Dict[str, Any]]:
        base, tenant, site = self.parts(slug)
        api = f"{base}/wday/cxs/{tenant}/{site}"
        seen: Dict[str, Dict[str, Any]] = {}
        for term in searches or self.SEARCHES:
            for page in range(self.MAX_PAGES_PER_SEARCH if pages is None else pages):
                data = self._request("POST", f"{api}/jobs", json={"appliedFacets": {}, "limit": self.PAGE,
                                                                  "offset": page * self.PAGE, "searchText": term})
                posts = data.get("jobPostings") or []
                for j in posts:
                    if j.get("externalPath") and LEADERSHIP_TITLE_PATTERN.search(j.get("title") or ""):
                        seen.setdefault(j["externalPath"], j)
                if len(posts) < self.PAGE:
                    break
        jobs = sorted(seen.values(), key=lambda j: classify_function(j.get("title", "")) != "engineering")
        for j in jobs[:self.MAX_DETAILS if details is None else details]:
            try:
                info = self._request("GET", f"{api}{j['externalPath']}").get("jobPostingInfo") or {}
                j["_description_html"] = info.get("jobDescription") or ""
                j["_start_date"] = info.get("startDate")
            except Exception:
                pass
        for j in jobs:
            j["_base"], j["_site"] = base, site
        return jobs

    @staticmethod
    def posted_date(posted_on: str, start_date: Optional[str]) -> Optional[str]:
        """The posting date: Workday's own start date when the detail page gave it, else
        "Posted Today / Yesterday / N Days Ago" counted back from today. "30+ Days Ago" is not
        a date, so it gives None."""
        from datetime import datetime, timedelta, timezone
        if start_date:
            return f"{start_date[:10]}T00:00:00Z"
        t = (posted_on or "").lower()
        days = 0 if "today" in t else 1 if "yesterday" in t else None
        m = re.search(r"posted (\d+) days? ago", t)
        if m:
            days = int(m.group(1))
        if days is None:
            return None
        return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00Z")

    def normalize(self, company: str, raw_jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        results = []
        for job in raw_jobs:
            title = job.get("title", "")
            description_text = BeautifulSoup(job.get("_description_html", ""), "html.parser").get_text(" ", strip=True)[:DESCRIPTION_TEXT_LIMIT]
            path = job.get("externalPath", "")
            results.append({
                "job_id": (job.get("bulletFields") or [path])[0],
                "company": company,
                "title": title,
                "location": job.get("locationsText", "") or "",
                "department": "",
                "description_text": description_text,
                "url": f"{job.get('_base', '')}/{job.get('_site', '')}{path}",
                "posted_at": self.posted_date(job.get("postedOn", ""), job.get("_start_date")),
                "provider": "workday",
                "role_track": classify_role_track(title),
                "comp_range": extract_comp_range(description_text),
                "seniority_years_min": extract_seniority_years_min(description_text),
            })
        return results


class SitemapProvider(JobBoardProvider):
    """Any careers site that lists its job pages in a sitemap and marks each page up as a
    schema.org JobPosting (what Google for Jobs reads): most custom careers sites, including
    ones built on Radancy, Phenom or SAP SuccessFactors. The slug is the sitemap URL. Job
    pages are picked by the title words in their address, so only leadership pages are read."""

    JOB_PATH = re.compile(r"/(?:jobs?|job-details|position|vacanc(?:y|ies)|careers?/job)/", re.I)
    MAX_PAGES = 40
    MAX_SITEMAPS = 6
    PAUSE = 0.5

    def _get(self, url: str) -> Optional[requests.Response]:
        try:
            r = requests.get(url, headers={"User-Agent": "Mozilla/5.0 (compatible; LivePathCollector/1.0)"}, timeout=REQUEST_TIMEOUT * 2)
            return r if r.status_code == 200 else None
        except Exception:
            return None

    def job_urls(self, sitemap_url: str) -> List[str]:
        """Job page addresses from a sitemap, following a sitemap index a level down."""
        r = self._get(sitemap_url)
        if r is None:
            return []
        locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", r.text)
        if "<sitemapindex" in r.text:
            subs = [u for u in locs if re.search(r"job|career|position|vacanc", u, re.I)] or locs
            locs = []
            for sub in subs[:self.MAX_SITEMAPS]:
                sr = self._get(html.unescape(sub))
                locs += re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", sr.text) if sr is not None else []
        return [html.unescape(u) for u in locs if self.JOB_PATH.search(u)]

    @staticmethod
    def leadership_url(url: str) -> bool:
        words = re.sub(r"[-_/+%20]+", " ", url.lower())
        return LEADERSHIP_TITLE_PATTERN.search(words) is not None

    @staticmethod
    def job_posting(page_html: str) -> Optional[Dict[str, Any]]:
        """The schema.org JobPosting on a page, or None."""
        import json as _json
        for block in re.findall(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', page_html, re.S | re.I):
            try:
                data = _json.loads(block.strip())
            except Exception:
                continue
            stack = [data]
            while stack:
                item = stack.pop()
                if isinstance(item, list):
                    stack.extend(item)
                elif isinstance(item, dict):
                    kind = item.get("@type")
                    if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                        return item
                    stack.extend(v for k, v in item.items() if k == "@graph")
        return None

    def fetch_raw_jobs(self, slug: str, max_pages: Optional[int] = None) -> List[Dict[str, Any]]:
        import time
        urls = [u for u in dict.fromkeys(self.job_urls(slug)) if self.leadership_url(u)]
        words = lambda u: re.sub(r"[-_/+]+", " ", u.rsplit("/", 2)[-2] if u.count("/") > 3 else u)
        urls.sort(key=lambda u: classify_function(words(u)) != "engineering")
        today = __import__("datetime").date.today().isoformat()
        jobs = []
        for url in urls[:self.MAX_PAGES if max_pages is None else max_pages]:
            r = self._get(url)
            time.sleep(self.PAUSE)
            posting = self.job_posting(r.text) if r is not None else None
            if posting and posting.get("title") and str(posting.get("validThrough") or "9999")[:10] >= today:
                jobs.append({**posting, "_url": url})
        return jobs

    def probe_jobs(self, slug: str) -> List[Dict[str, Any]]:
        return self.fetch_raw_jobs(slug, max_pages=3)

    @staticmethod
    def _location(posting: Dict[str, Any]) -> str:
        locs = posting.get("jobLocation") or []
        locs = locs if isinstance(locs, list) else [locs]
        out = []
        for loc in locs:
            addr = (loc or {}).get("address") or {} if isinstance(loc, dict) else {}
            if isinstance(addr, dict):
                country = addr.get("addressCountry")
                country = country.get("name") if isinstance(country, dict) else country
                part = ", ".join(x for x in (addr.get("addressLocality"), addr.get("addressRegion"), country) if isinstance(x, str) and x)
                if part and part not in out:
                    out.append(part)
        if str(posting.get("jobLocationType", "")).upper() == "TELECOMMUTE":
            out.append("Remote")
        return "; ".join(out[:3])

    def normalize(self, company: str, raw_jobs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        results = []
        for job in raw_jobs:
            title = html.unescape(str(job.get("title", ""))).strip()
            description_text = BeautifulSoup(html.unescape(str(job.get("description") or "")), "html.parser").get_text(" ", strip=True)[:DESCRIPTION_TEXT_LIMIT]
            posted = str(job.get("datePosted") or "")[:10]
            results.append({
                "job_id": str((job.get("identifier") or {}).get("value", "") if isinstance(job.get("identifier"), dict) else job.get("identifier") or job["_url"]),
                "company": company,
                "title": title,
                "location": self._location(job),
                "department": "",
                "description_text": description_text,
                "url": job["_url"],
                "posted_at": f"{posted}T00:00:00Z" if re.fullmatch(r"\d{4}-\d{2}-\d{2}", posted) else None,
                "provider": "sitemap",
                "role_track": classify_role_track(title),
                "comp_range": extract_comp_range(description_text),
                "seniority_years_min": extract_seniority_years_min(description_text),
                "_employer": ((job.get("hiringOrganization") or {}).get("name", "") if isinstance(job.get("hiringOrganization"), dict) else ""),
            })
        return results


_PROVIDERS = {"greenhouse": GreenhouseProvider(), "lever": LeverProvider(), "ashby": AshbyProvider(), "workday": WorkdayProvider(),
              "sitemap": SitemapProvider()}


def fetch_company_jobs(company: str, limit: int = MAX_JOBS_PER_COMPANY, meta: Dict[str, str] = None) -> List[Dict[str, Any]]:
    """Fetches and normalizes live leadership-tier job postings for a company. Never raises —
    any failure (unknown company, network error, bad JSON, empty board) returns [] so callers
    can render an honest 'no live job data' state instead of crashing or fabricating postings.

    `meta` (optional): explicit {"provider":..., "slug":...} override — used by the refresher
    so it operates on whatever registry it was given rather than being implicitly coupled to
    the JOB_BOARD_COMPANIES module global. Falls back to looking the company up there when
    not provided, for simple one-off calls."""
    if meta is None:
        meta = JOB_BOARD_COMPANIES.get(company)
    if not meta:
        return []

    provider = _PROVIDERS.get(meta.get("provider"))
    if not provider:
        return []

    try:
        raw_jobs = provider.fetch_raw_jobs(meta["slug"])
        normalized = provider.normalize(company, raw_jobs)
    except Exception:
        return []

    leadership_jobs = [j for j in normalized if j["title"] and LEADERSHIP_TITLE_PATTERN.search(j["title"])]
    return leadership_jobs[:limit]


def fetch_company_jobs_with_total(company: str, limit: int = MAX_JOBS_PER_COMPANY, meta: Dict[str, str] = None):
    """Like fetch_company_jobs, but also returns how many leadership postings the board had
    before the storage limit, so counts shown to users are real. Returns ([], 0) on failure."""
    jobs = fetch_company_jobs(company, limit=10_000, meta=meta)
    # When the limit bites, keep engineering roles first; the board's own order is arbitrary.
    jobs.sort(key=lambda j: classify_function(j.get("title", "")) != "engineering")
    selected = jobs[:limit]
    enrich_jobs_from_public_pages(selected)
    return selected, len(jobs)


_FUNCTION_RULES = [('product', '\\bproduct (manager|management|lead|owner|director)\\b|\\bgroup product\\b|\\bhead of product\\b|\\bvp,? product\\b|\\bvice president,? product\\b|\\bchief product\\b'), ('program', '\\b(technical )?program (manager|management)\\b|\\btpm\\b'), ('design', '\\b(product |ux |ui )?design(er)?\\b(?! (system|engineer))'), ('science', '\\b(data|research|applied) scien(ce|tist)\\b|\\bscientist\\b|\\bchief science\\b'), ('business', '\\b(sales|account executive|account manager|solutions? (consultant|architect)|customer success|marketing|recruit(er|ing)|talent|finance|legal|counsel|people partner|hrbp|business development|partnerships)\\b'), ('engineering', '\\b(engineer|engineering|developer|sre|site reliability|architect|devops|infrastructure|platform|cto|chief technology|technical lead|tech lead|technology)\\b')]


def classify_function(title: str) -> str:
    t = (title or "").lower()
    for name, pattern in _FUNCTION_RULES:
        if re.search(pattern, t):
            return name
    return "unknown"
