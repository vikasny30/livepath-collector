"""Removes stored quotes and statements that can't be verified.

A statement stays only if its exact words still appear at its source link. A link to a
site's front page or index ("stripe.com/newsroom", "openai.com/blog") can't prove anything,
so statements pointing at one are removed outright. A page that fails to load is kept and
checked again next run.
"""
from typing import Dict, List, Optional
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from collector import store

USER_AGENT = "LivePathCollector/1.0 (+https://getlivepath.com)"
INDEX_PATHS = {"", "/", "/blog", "/news", "/newsroom", "/press", "/about", "/careers", "/hub/blog", "/index", "/index.html"}


def is_index_url(url: str) -> bool:
    """True for a missing link or one that points at a home, blog or news index page."""
    if not url or not url.startswith("http"):
        return True
    path = urlparse(url).path.rstrip("/").lower()
    return path in INDEX_PATHS or path.count("/") < 1


def normalize(text: str) -> str:
    import re
    text = (text or "").lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip()


MSN_ARTICLE = "https://assets.msn.com/content/view/v2/Detail/en-us/{}"


def readable_url(url: str) -> str:
    """Where a page's text can be fetched. MSN article pages build their text in the browser,
    so their text comes from MSN's own article endpoint instead."""
    import re
    m = re.search(r"msn\.com/.*/ar-([A-Za-z0-9]+)", url or "")
    return MSN_ARTICLE.format(m.group(1)) if m else url


def html_of(response) -> str:
    """The article HTML in a response: the page itself, or the body of an MSN article."""
    if "assets.msn.com/content/view" in response.url:
        try:
            return response.json().get("body", "")
        except Exception:
            return ""
    return response.text


def page_text(url: str) -> Optional[str]:
    try:
        r = requests.get(readable_url(url), headers={"User-Agent": USER_AGENT}, timeout=12)
        if r.status_code != 200:
            return "" if r.status_code in (404, 410) else None
        return BeautifulSoup(html_of(r), "html.parser").get_text(" ", strip=True)
    except Exception:
        return None


def verify(text: str, url: str) -> Optional[bool]:
    """True/False when checked; None when the page couldn't be loaded."""
    if is_index_url(url):
        return False
    body = page_text(url)
    if body is None:
        return None
    return normalize(text)[:200] in normalize(body)


def run(dry_run: bool = False, limit: int = 200) -> Dict[str, int]:
    removed = checked = kept = unreachable = 0
    c = store.client()
    for table, text_col, url_col, name_col in (("executive_quotes", "quote_text", "quote_source_url", "executive_name"),
                                                ("leader_statements", "text", "source_url", "leader_name")):
        rows = store.rows(table) or []
        for row in rows[:limit]:
            checked += 1
            ok = verify(row.get(text_col) or "", row.get(url_col) or "")
            if ok is None:
                unreachable += 1
                continue
            if ok:
                kept += 1
                continue
            removed += 1
            print(f"[audit] removing {table}: {row.get(name_col)} <{row.get(url_col)}>")
            if not dry_run and c is not None:
                try:
                    c.table(table).delete().eq(name_col, row.get(name_col)).eq(url_col, row.get(url_col)).execute()
                except Exception as e:
                    print(f"[audit] delete failed: {type(e).__name__}: {str(e)[:120]}")
    return {"checked": checked, "kept": kept, "removed": removed, "unreachable": unreachable}
