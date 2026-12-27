"""Collects what leaders said in public: exact words, link and date.

Sources: the leader's own Bluesky posts; posts the leader wrote on the company blog (their
words, no extraction needed); quotes in the company's press releases ("..., said Jane Doe",
found by pattern, no AI); podcast and newsletter transcripts; GDELT news; Hacker News. An article is only sent to
the AI extractor when its text contains the leader's name, which keeps AI use small. The
extractor (src/research_refresher._extract_real_quote) keeps a quote only when it appears
word for word in the article. Statements older than MAX_AGE_DAYS are skipped.
"""
import random
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Dict, Iterable, List, Optional
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from collector import store, topics
from collector.audit import html_of, normalize, readable_url
from collector.shared.search import COMPANY_RSS_FEEDS, FreeSearchBackend

USER_AGENT = "LivePathCollector/1.0 (+https://getlivepath.com)"
MAX_AGE_DAYS = 365
# Groq's free tier allows about 8,000 tokens a minute; one extraction is about 900.
PAUSE_BETWEEN_AI_CALLS = 7
# Feeds that carry each episode's full text (transcript or long-form interview).
PODCAST_FEEDS = {
    "Lenny's Podcast": "https://www.lennysnewsletter.com/feed",
    "Dwarkesh Podcast": "https://www.dwarkesh.com/feed",
    "Latent Space": "https://www.latent.space/feed",
    "The Pragmatic Engineer": "https://newsletter.pragmaticengineer.com/feed",
    "a16z": "https://a16z.substack.com/feed",
    "Big Technology": "https://www.bigtechnology.com/feed",
}
# Feeds with show notes only: when a leader is named, the episode page is read instead.
SHOW_NOTES_FEEDS = {
    "No Priors": "https://feeds.megaphone.fm/nopriors",
    "Software Engineering Daily": "https://softwareengineeringdaily.com/feed/",
    "The Changelog": "https://changelog.com/podcast/feed",
    "Gradient Dissent": "https://feeds.captivate.fm/gradient-dissent/",
    "Acquired": "https://feeds.transistor.fm/acquired",
}
CONTENT_TAG = "{http://purl.org/rss/1.0/modules/content/}encoded"
GDELT_URL = "https://api.gdeltproject.org/api/v2/doc/doc"
BING_NEWS_URL = "https://www.bing.com/news/search"
BING_PAUSE = 2.0
GDELT_PAUSE = 6          # GDELT asks for at most one request every 5 seconds
BSKY_FEED = "https://public.api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed"
FEED_PATHS = ("/feed", "/rss.xml", "/feed.xml", "/blog/rss.xml", "/blog/feed", "/blog/feed.xml", "/blog/rss",
              "/news/rss.xml", "/newsroom/rss", "/index.xml", "/blog/index.xml", "/atom.xml",
              "/news/feed", "/newsroom/feed", "/press/rss", "/press-releases/rss", "/company/blog/rss.xml",
              "/engineering/feed", "/engineering/rss.xml", "/en/blog/rss.xml", "/resources/blog/rss.xml")
FEED_PAGES = ("", "/blog", "/newsroom", "/news", "/press", "/engineering")
DC_CREATOR = "{http://purl.org/dc/elements/1.1/}creator"
SAID = r"(?:said|says|added|explained|noted)"
CREDIT = r"(?:said|says|added|explained|noted|called|calls|wrote|writes|told|tells|argued|argues|put it|according to)"
# "Jane Doe:", "Jane Doe [00:12:30]:", "Jane (12:30):" at the start of a transcript turn.
SPEAKER_LABEL = re.compile(r"(?:^|[\s.!?])([A-Z][\w.'\-]+(?: [A-Z][\w.'\-]+){0,2})\s*(?:[\[(]?\d{1,2}:\d{2}(?::\d{2})?[\])]?)?\s*:\s")
TLDR = re.compile(r"^\s*(?:tl;?dr|summary|key takeaways?)\s*[:\-–—]\s*", re.I)


def parse_date(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    for fn in (lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")), parsedate_to_datetime):
        try:
            d = fn(value.strip())
            return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
        except Exception:
            continue
    return None


def recent(published: Optional[datetime]) -> bool:
    return published is None or published >= datetime.now(timezone.utc) - timedelta(days=MAX_AGE_DAYS)


def get(url: str, timeout: int = 10) -> Optional[requests.Response]:
    """GET a page; an MSN article comes back as its article JSON (read it with html_of)."""
    try:
        r = requests.get(readable_url(url), headers={"User-Agent": USER_AGENT}, timeout=timeout)
        return r if r.status_code == 200 else None
    except Exception:
        return None


def parse_feed(xml: bytes) -> List[Dict]:
    try:
        root = ET.fromstring(xml)
    except Exception:
        return []
    out = []
    for item in root.findall(".//item"):
        out.append({"title": (item.findtext("title") or "").strip(), "url": (item.findtext("link") or "").strip(),
                    "published": item.findtext("pubDate"), "summary": item.findtext("description") or "",
                    "author": (item.findtext(DC_CREATOR) or item.findtext("author") or "").strip()})
    atom = "{http://www.w3.org/2005/Atom}"
    for e in root.findall(f".//{atom}entry"):
        link = e.find(f"{atom}link")
        out.append({"title": (e.findtext(f"{atom}title") or "").strip(), "url": (link.get("href") if link is not None else "") or "",
                    "published": e.findtext(f"{atom}published") or e.findtext(f"{atom}updated"), "summary": e.findtext(f"{atom}summary") or "",
                    "author": (e.findtext(f"{atom}author/{atom}name") or "").strip()})
    return [i for i in out if i["title"] and i["url"].startswith("http")]


def discover_feeds(domain: str, limit: int = 3) -> List[str]:
    """A company's blog, newsroom and engineering feeds: <link rel=alternate> on its home, blog,
    newsroom or engineering page, then common feed paths. Only feeds that parse are kept."""
    if not domain:
        return []
    found: List[str] = []

    def add(url):
        if url and url not in found and len(found) < limit:
            r = get(url)
            if r is not None and parse_feed(r.content):
                found.append(url)

    for host in (domain, f"www.{domain}"):
        for path in FEED_PAGES:
            r = get(f"https://{host}{path}")
            if r is None:
                continue
            soup = BeautifulSoup(r.text, "html.parser")
            for link in soup.find_all("link", rel="alternate"):
                kind = link.get("type") or ""
                if ("rss" in kind or "atom" in kind) and "comments" not in (link.get("href") or ""):
                    add(urljoin(r.url, link.get("href")))
        if found:
            break
    if not found:
        for path in FEED_PATHS:
            add(f"https://{domain}{path}")
            if found:
                break
    return found


def page_date(html: str) -> Optional[str]:
    soup = BeautifulSoup(html, "html.parser")
    for attrs in ({"property": "article:published_time"}, {"name": "date"}, {"name": "publish-date"},
                  {"itemprop": "datePublished"}, {"name": "parsely-pub-date"}):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content"):
            return tag["content"]
    t = soup.find("time", attrs={"datetime": True})
    if t:
        return t["datetime"]
    m = re.search(r'"datePublished"\s*:\s*"([^"]+)"', html)
    return m.group(1) if m else None


def index_items(domain: str, per_section: int = 8) -> List[Dict]:
    """For companies with no feed: posts linked from their news, blog or engineering pages,
    each with the byline, date and opening read from the post itself. Undated posts are
    dropped, so nothing old is shown as new."""
    if not domain:
        return []
    links: Dict[str, str] = {}
    for host in (domain, f"www.{domain}"):
        for section in ("/news", "/blog", "/newsroom", "/engineering", "/press"):
            r = get(f"https://{host}{section}")
            if r is None:
                continue
            base = urlparse(r.url)
            n = 0
            for a in BeautifulSoup(r.text, "html.parser").find_all("a", href=True):
                url = urljoin(r.url, a["href"]).split("#")[0].split("?")[0]
                u = urlparse(url)
                path = u.path.rstrip("/")
                if (u.hostname == base.hostname and path.startswith(base.path.rstrip("/") + "/")
                        and path.count("/") >= base.path.rstrip("/").count("/") + 1 and "/page/" not in path
                        and "/tag" not in path and "/category" not in path and url not in links):
                    title = a.get_text(" ", strip=True)
                    if len(title) >= 15:
                        links[url] = title[:200]
                        n += 1
                if n >= per_section:
                    break
        if links:
            break
    out = []
    for url, title in links.items():
        r = get(url, timeout=12)
        if r is None:
            continue
        published = page_date(r.text)
        if not published or not recent(parse_date(published)):
            continue
        out.append({"title": title, "url": url, "published": published, "summary": opening(r.text),
                    "author": page_author(r.text)})
    return out


def discover_feed(domain: str) -> Optional[str]:
    feeds = discover_feeds(domain, limit=1)
    return feeds[0] if feeds else None


def company_domain(company: Dict) -> str:
    if company.get("domain"):
        return company["domain"]
    url = company.get("careers_url") or ""
    host = urlparse(url).hostname or ""
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) >= 2 else ""


def article_text_from(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header"]):
        tag.decompose()
    return soup.get_text(" ", strip=True)[:20000]


def article_text(url: str) -> Optional[str]:
    r = get(url, timeout=12)
    return article_text_from(html_of(r)) if r is not None else None


def excerpt(text: str, name: str, limit: int = 2000) -> str:
    """The parts of an article around each mention of the leader, up to `limit` characters:
    enough for the extractor to find their words, small enough for the AI's rate limit."""
    last = name.split()[-1].lower()
    sentences = re.split(r"(?<=[.!?”\"])\s+", text)
    keep = set()
    for i, sent in enumerate(sentences):
        if last in sent.lower():
            keep.update((i - 1, i, i + 1))
    out = " ".join(sentences[i] for i in sorted(k for k in keep if 0 <= k < len(sentences)))
    return out[:limit]


def same_person(author: str, name: str) -> bool:
    """A byline names the leader: their full name, or first initial and last name."""
    a, parts = (author or "").lower(), name.lower().split()
    return bool(a) and (name.lower() in a or (len(parts) >= 2 and re.search(rf"\b{re.escape(parts[0][0])}\.? ?{re.escape(parts[-1])}\b", a) is not None))


def page_author(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for attrs in ({"name": "author"}, {"property": "article:author"}, {"name": "parsely-author"}, {"name": "sailthru.author"}):
        tag = soup.find("meta", attrs=attrs)
        if tag and tag.get("content") and not tag["content"].startswith("http"):
            return tag["content"]
    by = soup.find(attrs={"rel": "author"}) or soup.find(class_=re.compile(r"\b(author|byline)\b", re.I))
    return by.get_text(" ", strip=True)[:120] if by else ""


def opening(html: str, limit: int = 420) -> str:
    """The first substantial paragraph of a post, verbatim, cut at a sentence end."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
        tag.decompose()
    root = soup.find("article") or soup.find("main") or soup
    for p in root.find_all("p"):
        text = TLDR.sub("", p.get_text(" ", strip=True))
        if len(text) >= 120 and not re.search(r"(cookie|subscribe|sign up|all rights reserved)", text, re.I):
            if len(text) <= limit:
                return text
            cut = text[:limit]
            end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
            return cut[:end + 1] if end > 80 else cut.rsplit(" ", 1)[0]
    return ""


def press_quotes(text: str, name: str) -> List[str]:
    """Quotes attributed to the leader with "said" (or says, added...) next to their name, as
    press releases and news write them. Pattern only: no AI, and verbatim by construction."""
    last = re.escape(name.split()[-1])
    quote = r"[“\"]([^”\"]{60,600})[”\"]"
    near = rf"(?:{re.escape(name)}|{last})"
    patterns = (
        rf"{quote}\s*,?\s*{SAID}\s+(?:[A-Z][\w.\-]+\s+){{0,2}}?{near}",        # "...," said Jane Doe
        rf"{quote}\s*,?\s*{near}\s+{SAID}",                                      # "...," Doe said
        rf"{near}[^.“\"]{{0,160}}?\b{SAID}\s*[:,]?\s*{quote}",                  # Doe, CTO, said: "..."
    )
    out: List[str] = []
    for pat in patterns:
        for m in re.finditer(pat, text):
            q = m.group(1).strip().rstrip(",")
            if q not in out:
                out.append(q)
    return out


def attributed(body: str, quote: str, name: str) -> bool:
    """The source credits these words to this leader: their name with a speech verb right
    before or after the quote ("Brockman called it ..."), or, in a transcript, the last
    speaker label before the quote is theirs. A quote found in an article that only
    mentions the leader somewhere else is not theirs."""
    words = re.findall(r"\w+", quote)
    if not words:
        return False
    m = re.search(r"\W+".join(map(re.escape, words)), body, re.I)
    if m is None:
        return False
    parts = name.split()
    who = rf"\b(?:{re.escape(name)}|{re.escape(parts[-1])})\b"
    speaker = rf"\b(?:{re.escape(parts[-1])}|{re.escape(parts[0])})\b"  # transcripts often label by first name
    before, after = body[max(0, m.start() - 250):m.start()], body[m.end():m.end() + 150]
    if re.search(rf"{who}[^.!?“\"]{{0,200}}\b{CREDIT}\b[^.!?]{{0,60}}$", before, re.I | re.S):
        return True
    if re.search(rf"^[^A-Za-z]{{0,4}}\s*(?:{CREDIT}\s+(?:[A-Z][\w.\-]+\s+){{0,3}}?{who}|{who}\s+{CREDIT})", after, re.I):
        return True
    labels = list(SPEAKER_LABEL.finditer(body[max(0, m.start() - 4000):m.start()]))
    return bool(labels) and re.search(speaker, labels[-1].group(1), re.I) is not None


def podcast_items() -> List[Dict]:
    """Recent episodes with their full text (transcript or notes) from the podcast feeds."""
    out = []
    for show, url in PODCAST_FEEDS.items():
        r = get(url, timeout=20)
        if r is None:
            continue
        try:
            root = ET.fromstring(r.content)
        except Exception:
            continue
        for item in root.findall(".//item"):
            html_body = item.findtext(CONTENT_TAG) or ""
            text = BeautifulSoup(html_body, "html.parser").get_text(" ", strip=True)
            if text:
                out.append({"title": f"{show}: {(item.findtext('title') or '').strip()}", "url": (item.findtext("link") or "").strip(),
                            "published": item.findtext("pubDate"), "text": text, "source_type": "podcast"})
    for show, url in SHOW_NOTES_FEEDS.items():
        r = get(url, timeout=20)
        for item in (parse_feed(r.content) if r is not None else []):
            if recent(parse_date(item["published"])):
                notes = BeautifulSoup(item["summary"], "html.parser").get_text(" ", strip=True)
                # The text is filled in from the episode page only when a leader is named.
                out.append({"title": f"{show}: {item['title']}", "url": item["url"], "published": item["published"],
                            "text": "", "notes": item["title"] + " " + notes, "source_type": "podcast"})
    return out


def gdelt_articles(name: str, company: str, limit: int = 8) -> List[Dict]:
    """News articles naming the leader and the company in the last 12 months."""
    try:
        r = requests.get(GDELT_URL, params={"query": f'"{name}" "{company}"', "mode": "artlist", "format": "json",
                                            "maxrecords": limit, "timespan": "12m", "sourcelang": "english"},
                         headers={"User-Agent": USER_AGENT}, timeout=20)
        arts = r.json().get("articles", []) if r.status_code == 200 and r.text.strip().startswith("{") else []
    except Exception:
        arts = []
    time.sleep(GDELT_PAUSE)
    return [{"title": a.get("title", ""), "url": a.get("url", ""),
             "published": (a.get("seendate") or "")[:8] and f"{a['seendate'][:4]}-{a['seendate'][4:6]}-{a['seendate'][6:8]}T00:00:00Z",
             "source_type": "news"} for a in arts if a.get("url")]


def bing_news_articles(name: str, company: str, limit: int = 10) -> List[Dict]:
    """Recent news naming the leader and the company, from Bing News RSS: free, works for any
    company in any industry, and links straight to the publisher."""
    from urllib.parse import parse_qs
    r = None
    try:
        r = requests.get(BING_NEWS_URL, params={"q": f'"{name}" "{company}"', "format": "rss"},
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
    except Exception:
        pass
    time.sleep(BING_PAUSE)
    if r is None or r.status_code != 200:
        return []
    out = []
    for item in parse_feed(r.content)[:limit]:
        link = item.get("url", "")
        if "bing.com/" in link:
            link = (parse_qs(urlparse(link).query).get("url") or [""])[0]
        if link.startswith("http") and "bing.com/" not in link:
            out.append({**item, "url": link, "source_type": "news"})
    return out


def bluesky_posts(handle: str, limit: int = 30) -> List[Dict]:
    """The leader's own recent posts (not reposts or replies): their exact words already."""
    try:
        r = requests.get(BSKY_FEED, params={"actor": handle, "limit": limit, "filter": "posts_no_replies"},
                         headers={"User-Agent": USER_AGENT}, timeout=10)
        feed = r.json().get("feed", []) if r.status_code == 200 else []
    except Exception:
        return []
    out = []
    for f in feed:
        if f.get("reason"):  # a repost
            continue
        post = f.get("post", {})
        text = (post.get("record", {}).get("text") or "").strip()
        rkey = (post.get("uri") or "").rsplit("/", 1)[-1]
        if len(text) >= 60 and rkey:
            out.append({"text": text, "url": f"https://bsky.app/profile/{handle}/post/{rkey}",
                        "published": post.get("record", {}).get("createdAt")})
    return out


def candidate_articles(leader: Dict, feed_items: List[Dict], hn: FreeSearchBackend) -> Iterable[Dict]:
    last = leader["name"].split()[-1].lower()
    for item in feed_items:
        if same_person(item.get("author", ""), leader["name"]):
            yield {**item, "source_type": "authored"}
        elif last in (item["title"] + " " + item.get("summary", "")).lower():
            yield {**item, "source_type": "company_blog"}
    for hit in hn.search_news(f'"{leader["name"]}"', limit=8):
        yield {"title": hit["title"], "url": hit["url"], "published": hit.get("published_at"), "source_type": "hn"}


def unique_statements(rows: List[Dict]) -> List[Dict]:
    """One statement per leader per link (the table's key; a repeat in one write fails the
    whole write), and one per leader for the same words syndicated across several sites."""
    out, links, words = [], set(), set()
    for r in rows:
        link, said = (r["leader_name"], r["source_url"]), (r["leader_name"], normalize(r["text"])[:160])
        if link in links or said in words:
            continue
        links.add(link)
        words.add(said)
        out.append(r)
    return out


def run(leaders: List[Dict], companies: Dict[str, Dict], dry_run: bool = False, max_articles: int = 120,
        max_gdelt: int = 40, recent_leaders: Optional[set] = None, minutes: float = 100) -> Dict[str, int]:
    """`leaders`: [{"name", "company", "bsky"?}]; `companies`: {name: {"domain", "careers_url"}};
    `recent_leaders`: names that already have a statement from the last 90 days (skipped by
    GDELT, the slowest source).

    Each leader's statements are saved before moving to the next, so a run that is cut short
    keeps what it found. Leaders with nothing recent go first, in a new order every run, so the
    article, AI and time limits don't always stop at the same people. With AI on, the run ends
    when the day's AI calls are used: the main collector covers everything that needs no AI."""
    from collector.shared import llm_client
    from collector.shared.llm_policy import llm_enabled
    from collector.shared.quotes import _extract_real_quote  # needs the "quotes" AI feature
    hn = FreeSearchBackend()
    feeds: Dict[str, List[Dict]] = {}
    seen = set()
    counts = {"leaders_checked": 0, "articles_read": 0, "podcast_mentions": 0, "bluesky_posts": 0, "gdelt_queries": 0, "bing_queries": 0,
              "authored_posts": 0, "press_quotes": 0, "ai_extractions": 0, "companies_with_feeds": 0}
    rows: List[Dict] = []
    saved = {"found": 0, "stored": 0}
    episodes = podcast_items()
    deadline = time.monotonic() + minutes * 60
    leaders = sorted(leaders, key=lambda p: (p["name"] in (recent_leaders or set()), random.random()))

    def save():
        batch = unique_statements(rows)
        rows.clear()
        saved["found"] += len(batch)
        if batch and not dry_run:
            saved["stored"] += store.upsert("leader_statements", batch, on_conflict="leader_name,source_url")

    def keep(leader, text, url, title, source_type, published):
        rows.append({"company": leader["company"], "leader_name": leader["name"], "text": text, "source_url": url,
                     "source_title": (title or "")[:300], "source_type": source_type,
                     "published_at": published.isoformat() if published else None,
                     "topics": topics.tag(text + " " + (title or ""))})
        print(f"[statements] {leader['name']} ({source_type}): \"{text[:90]}\" <{url}>")

    def extract_from(leader, art, body):
        found = [q for q in press_quotes(body, leader["name"]) if normalize(q) in normalize(body)]
        if found:
            counts["press_quotes"] += len(found[:2])
            for q in found[:2]:
                keep(leader, q, art["url"], art["title"], art["source_type"], parse_date(art.get("published")))
            return
        if not llm_enabled("quotes"):
            return
        counts["ai_extractions"] += 1
        quote = _extract_real_quote(leader["name"], excerpt(body, leader["name"]))
        time.sleep(PAUSE_BETWEEN_AI_CALLS)
        if quote and normalize(quote) in normalize(body) and attributed(body, quote, leader["name"]):
            keep(leader, quote, art["url"], art["title"], art["source_type"], parse_date(art.get("published")))

    stopped = ""
    for leader in leaders:
        save()  # the previous leader's
        if time.monotonic() > deadline:
            stopped = "time limit"
        elif llm_enabled("quotes") and llm_client.calls_today() >= llm_client.daily_cap():
            stopped = "AI calls used up"
        if stopped:
            print(f"[statements] stopping early: {stopped}")
            break
        counts["leaders_checked"] += 1
        company = leader["company"]
        # 1. Bluesky: the leader's own posts.
        if leader.get("bsky"):
            for post in bluesky_posts(leader["bsky"]):
                published = parse_date(post["published"])
                if recent(published) and topics.tag(post["text"]) and (leader["name"], post["url"]) not in seen:
                    seen.add((leader["name"], post["url"]))
                    counts["bluesky_posts"] += 1
                    keep(leader, post["text"], post["url"], "Bluesky post", "bluesky", published)
        if counts["articles_read"] >= max_articles:
            continue  # anything else found now would go unread, so don't spend time searching
        # 2. Podcast transcripts that name them.
        for ep in episodes:
            named = leader["name"].lower() in (ep["text"] or ep.get("notes", "")).lower()
            if named and (leader["name"], ep["url"]) not in seen and counts["articles_read"] < max_articles:
                seen.add((leader["name"], ep["url"]))
                counts["podcast_mentions"] += 1
                counts["articles_read"] += 1
                body = ep["text"] or article_text(ep["url"]) or ""
                if leader["name"].split()[-1].lower() in body.lower():
                    extract_from(leader, ep, body)
        # 3. The company's blog or newsroom, and Hacker News.
        if company not in feeds:
            urls = [COMPANY_RSS_FEEDS[company]] if company in COMPANY_RSS_FEEDS else []
            urls += [u for u in discover_feeds(company_domain(companies.get(company, {}))) if u not in urls]
            feeds[company] = []
            for url in urls:
                r = get(url)
                feeds[company] += parse_feed(r.content) if r is not None else []
            if not feeds[company]:
                feeds[company] = index_items(company_domain(companies.get(company, {})))
                urls = [f"news pages ({len(feeds[company])} dated posts)"] if feeds[company] else []
            counts["companies_with_feeds"] += bool(feeds[company])
            print(f"[feeds] {company}: {', '.join(urls) or 'none found'} ({len(feeds[company])} items)")
        arts = list(candidate_articles(leader, feeds[company], hn))
        # 4. News search, for leaders with nothing recent.
        if counts["gdelt_queries"] < max_gdelt and leader["name"] not in (recent_leaders or set()):
            counts["gdelt_queries"] += 1
            arts += gdelt_articles(leader["name"], company)
        # 5. Bing News: any company, any industry, including ones whose own sites block us.
        if counts["bing_queries"] < max_gdelt:
            counts["bing_queries"] += 1
            arts += bing_news_articles(leader["name"], company)
        for art in arts:
            if counts["articles_read"] >= max_articles:
                break
            published = parse_date(art.get("published"))
            if not recent(published) or (leader["name"], art["url"]) in seen:
                continue
            seen.add((leader["name"], art["url"]))
            counts["articles_read"] += 1
            if art["source_type"] == "authored":
                # Their own post: the opening paragraph is their words.
                r = get(art["url"], timeout=12)
                text = opening(r.text) if r is not None else ""
                if text:
                    counts["authored_posts"] += 1
                    keep(leader, text, art["url"], art["title"], "authored", published)
                continue
            r = get(art["url"], timeout=12)
            if r is None:
                continue
            if art["source_type"] == "company_blog" and same_person(page_author(r.text), leader["name"]):
                text = opening(r.text)
                if text:
                    counts["authored_posts"] += 1
                    keep(leader, text, art["url"], art["title"], "authored", published)
                    continue
            body = article_text_from(html_of(r))
            if body and leader["name"].split()[-1].lower() in body.lower():
                extract_from(leader, art, body)

    save()
    return {"leaders": len(leaders), **counts, "statements_found": saved["found"], "stored": saved["stored"],
            "stopped_early": stopped}
