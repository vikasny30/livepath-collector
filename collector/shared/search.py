"""
Pluggable Search Backend for the Research Refresher
Default is a free, no-API-key backend (Hacker News Algolia API + verified company RSS
feeds + verified free newsletter RSS feeds). A paid backend (e.g. Google Custom Search)
can be dropped in later by implementing the same SearchBackend interface — no
calling-code changes required.
"""

import os
import requests
import xml.etree.ElementTree as ET
from typing import Dict, List, Any
from bs4 import BeautifulSoup

HN_ALGOLIA_SEARCH_URL = "https://hn.algolia.com/api/v1/search"
REQUEST_TIMEOUT = 10
USER_AGENT = "AthenisResearchBot/1.0 (executive intelligence research refresh)"

# Best-effort list of company RSS feeds, verified reachable at implementation time.
# Companies without a known stable public RSS feed are simply absent here — the
# refresher treats a missing entry as "no company_rss signal available", not an error.
COMPANY_RSS_FEEDS: Dict[str, str] = {
    "OpenAI": "https://openai.com/news/rss.xml",
    "Meta": "https://about.fb.com/news/feed/",
    "Google": "https://blog.google/rss/",
    "YouTube": "https://blog.youtube/rss/",
    "Mistral AI": "https://mistral.ai/news/rss",
    "Netflix": "https://netflixtechblog.com/feed",
    "Amazon": "https://www.aboutamazon.com/rss/feed.rss",
    "Salesforce": "https://www.salesforce.com/news/feed/",
    "Airbnb": "https://news.airbnb.com/feed/",
    "AMD": "https://ir.amd.com/news-events/press-releases/rss",
    "Hugging Face": "https://huggingface.co/blog/feed.xml",
    "Spotify": "https://newsroom.spotify.com/feed/",
}

# Free, publicly-accessible (no login, no paywall) newsletter RSS feeds, each individually
# curl-verified to return real posts with full content in <content:encoded> — not a curated
# "best newsletters" list, just the ones actually confirmed reachable. Newsletters that turned
# out to be non-Substack-hosted or without a confirmed public feed (TLDR, The Batch, Techmeme,
# CB Insights, The Rundown) are deliberately absent rather than guessed at.
NEWSLETTER_FEEDS: Dict[str, str] = {
    "Import AI": "https://importai.substack.com/feed",
    "Ben's Bites": "https://bensbites.com/feed",
}

CONTENT_ENCODED_TAG = "{http://purl.org/rss/1.0/modules/content/}encoded"


class SearchBackend:
    """Interface: any backend must implement search_news() and company_rss()."""

    def search_news(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def company_rss(self, company: str, limit: int = 5) -> List[Dict[str, Any]]:
        return []

    def newsletter_posts(self, limit_per_newsletter: int = 5) -> List[Dict[str, Any]]:
        return []


class FreeSearchBackend(SearchBackend):
    """Zero-cost backend: Hacker News Algolia API + known company RSS feeds."""

    def search_news(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        try:
            resp = requests.get(
                HN_ALGOLIA_SEARCH_URL,
                params={"query": query, "tags": "story", "hitsPerPage": limit},
                headers={"User-Agent": USER_AGENT},
                timeout=REQUEST_TIMEOUT
            )
            resp.raise_for_status()
            hits = resp.json().get("hits", [])
        except Exception:
            return []

        results = []
        for hit in hits:
            title = hit.get("title") or hit.get("story_title")
            url = hit.get("url") or hit.get("story_url")
            if not title or not url:
                continue
            object_id = hit.get("objectID")
            results.append({
                "title": title,
                "url": url,
                "source": "Hacker News",
                "published_at": hit.get("created_at"),
                "discussion_url": f"https://news.ycombinator.com/item?id={object_id}" if object_id else None
            })
        return results

    def company_rss(self, company: str, limit: int = 5) -> List[Dict[str, Any]]:
        feed_url = COMPANY_RSS_FEEDS.get(company)
        if not feed_url:
            return []

        try:
            resp = requests.get(feed_url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            root = ET.fromstring(resp.content)
        except Exception:
            return []

        results = []
        items = root.findall(".//item")
        if not items:
            atom_items = root.findall(".//{http://www.w3.org/2005/Atom}entry") or root.findall(".//entry")
            for item in atom_items[:limit]:
                title = (item.findtext("{http://www.w3.org/2005/Atom}title") or item.findtext("title") or "").strip()
                link_el = item.find("{http://www.w3.org/2005/Atom}link") or item.find("link")
                link = ""
                if link_el is not None:
                    link = link_el.get("href") or link_el.text or ""
                link = link.strip()
                if not title or not link:
                    continue
                pub_date = (
                    item.findtext("{http://www.w3.org/2005/Atom}published")
                    or item.findtext("{http://www.w3.org/2005/Atom}updated")
                    or item.findtext("published")
                    or item.findtext("updated")
                )
                results.append({
                    "title": title,
                    "url": link,
                    "source": f"{company} Official Blog",
                    "published_at": pub_date
                })
        else:
            for item in items[:limit]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                if not title or not link:
                    continue
                results.append({
                    "title": title,
                    "url": link,
                    "source": f"{company} Official Blog",
                    "published_at": item.findtext("pubDate")
                })
        return results

    def newsletter_posts(self, limit_per_newsletter: int = 5) -> List[Dict[str, Any]]:
        """Fetches the most recent posts from each configured free newsletter feed, with full
        plain-text content extracted from <content:encoded> — needed so callers can search for
        company mentions within the actual post body, not just a short teaser. One newsletter's
        fetch failure never blocks the others."""
        results = []
        for newsletter_name, feed_url in NEWSLETTER_FEEDS.items():
            try:
                resp = requests.get(feed_url, headers={"User-Agent": USER_AGENT}, timeout=REQUEST_TIMEOUT)
                resp.raise_for_status()
                root = ET.fromstring(resp.content)
            except Exception:
                continue

            for item in root.findall(".//item")[:limit_per_newsletter]:
                title = (item.findtext("title") or "").strip()
                link = (item.findtext("link") or "").strip()
                if not title or not link:
                    continue
                html_content = item.findtext(CONTENT_ENCODED_TAG) or ""
                try:
                    plain_text = BeautifulSoup(html_content, "html.parser").get_text(separator=" ", strip=True)
                except Exception:
                    plain_text = ""
                results.append({
                    "newsletter": newsletter_name,
                    "title": title,
                    "url": link,
                    "published_at": item.findtext("pubDate"),
                    "full_text": plain_text,
                })
        return results


class GoogleCSEBackend(SearchBackend):
    """Stub for a future paid backend — implement when GOOGLE_CSE_KEY/GOOGLE_CSE_ID are set."""

    def __init__(self):
        self.api_key = os.environ.get("GOOGLE_CSE_KEY", "")
        self.cse_id = os.environ.get("GOOGLE_CSE_ID", "")

    def search_news(self, query: str, limit: int = 5) -> List[Dict[str, Any]]:
        raise NotImplementedError("GoogleCSEBackend not yet implemented — set SEARCH_BACKEND=free")

    def company_rss(self, company: str, limit: int = 5) -> List[Dict[str, Any]]:
        return []


def get_search_backend() -> SearchBackend:
    """Factory: selects the search backend via SEARCH_BACKEND env var, defaults to free."""
    backend_name = os.environ.get("SEARCH_BACKEND", "free").lower()
    if backend_name == "google":
        return GoogleCSEBackend()
    return FreeSearchBackend()
