"""New funding rounds, from funding-news feeds. A company that raised a Series B or later, or
$50M or more, is added as a *suggested* company: collected for, but only shown in the main
list after the owner approves it. Reads company, amount and round from the headline, so it
needs no AI."""
import re
from typing import Dict, List, Optional

from collector import store
from collector.boards import discover_board
from collector.statements import get, parse_date, parse_feed

FEEDS = (
    "https://news.crunchbase.com/sections/venture/feed/",
    "https://techcrunch.com/category/startups/feed/",
    "https://techcrunch.com/category/venture/feed/",
)
MIN_AMOUNT_USD = 50_000_000
VERBS = r"(?:Raises|Raised|Lands|Secures|Corrals|Bags|Nabs|Snags|Closes|Scores|Pulls In|Hauls In|Gets|Grabs|Picks Up|Banks|Locks Up)"
HEADLINE = re.compile(rf"^(?P<company>[A-Z0-9][\w.&'’\- ]{{0,40}}?)\s+{VERBS}\s+\$(?P<amount>[\d.,]+)\s*(?P<unit>[MBK]|Million|Billion)\b(?P<rest>.*)$", re.I)
ROUND = re.compile(r"\b(?:Series\s+(?P<series>[A-H])\b|(?P<seed>pre-seed|seed))", re.I)
NOT_A_STARTUP = re.compile(r"\b(fund|funds|vc|venture firm|investors|backer|backers|capital raise for)\b", re.I)
# Words in the rest of the headline that mean the money is a fund, not a startup's round.
FUND_PURPOSE = re.compile(r"\b(for (?:late-stage |early-stage |growth-stage )?(?:startups|founders|companies)|new fund|funds? (?:for|to)|to back|to invest|fund (?:i{1,3}|iv|v|vi)\b)", re.I)


def parse_headline(title: str) -> Optional[Dict]:
    """{"company", "amount_usd", "round"} for a startup funding headline, else None."""
    title = (title or "").strip()
    if NOT_A_STARTUP.search(title.split("$")[0]):
        return None
    m = HEADLINE.match(title)
    if not m or FUND_PURPOSE.search(m.group("rest") or ""):
        return None
    unit = m.group("unit").lower()
    mult = 1_000_000_000 if unit.startswith("b") else 1_000 if unit == "k" else 1_000_000
    try:
        amount = int(float(m.group("amount").replace(",", "")) * mult)
    except ValueError:
        return None
    r = ROUND.search(m.group("rest") or "")
    rnd = f"Series {r.group('series').upper()}" if r and r.group("series") else (r.group("seed").title() if r and r.group("seed") else None)
    # "AI search startup Exa" -> "Exa": keep what follows the last "startup".
    company = re.split(r"\bstartup\s+", m.group("company").strip(), flags=re.I)[-1].strip()
    return {"company": company, "amount_usd": amount, "round": rnd}


def qualifies(event: Dict) -> bool:
    late = event.get("round", "") or ""
    return event["amount_usd"] >= MIN_AMOUNT_USD or (late.startswith("Series") and late[-1] >= "B")


def prune(dry_run: bool = False) -> int:
    """Re-checks stored funding events against today's rules and removes ones that no longer
    qualify (or now parse to a different company), with the suggested companies they created.
    Keeps the table right when the headline rules improve."""
    events = store.rows("funding_events") or []
    c = store.client()
    removed = 0
    for e in events:
        now = parse_headline(e.get("source_title") or "")
        if now and qualifies(now) and now["company"] == e["company"]:
            continue
        removed += 1
        print(f"[funding] removing {e['company']!r} <{e.get('source_url')}>")
        if not dry_run and c is not None:
            try:
                c.table("funding_events").delete().eq("company", e["company"]).eq("source_url", e["source_url"]).execute()
                c.table("companies").delete().eq("name", e["company"]).eq("source", "funding").eq("status", "suggested").execute()
            except Exception as err:
                print(f"[funding] prune failed: {type(err).__name__}: {str(err)[:120]}")
    return removed


def run(dry_run: bool = False, max_new_companies: int = 10) -> Dict[str, int]:
    pruned = prune(dry_run)
    events: List[Dict] = []
    for url in FEEDS:
        r = get(url)
        for item in parse_feed(r.content) if r is not None else []:
            ev = parse_headline(item["title"])
            if ev and qualifies(ev):
                published = parse_date(item.get("published"))
                events.append({**ev, "announced_at": published.isoformat() if published else None,
                               "source_url": item["url"], "source_title": item["title"][:300]})
    unique = {(e["company"], e["source_url"]): e for e in events}.values()
    events = list(unique)
    known = {c["name"].lower() for c in (store.companies() or [])}
    new_companies = []
    for e in events:
        if e["company"].lower() in known or len(new_companies) >= max_new_companies:
            continue
        known.add(e["company"].lower())
        board = discover_board(e["company"])
        new_companies.append({"name": e["company"], "source": "funding", "status": "suggested",
                              "provider": board["provider"] if board else None, "slug": board["slug"] if board else None,
                              "board_verified": board["verified"] if board else None})
        print(f"[funding] {e['company']}: {e['round'] or ''} ${e['amount_usd']:,} <{e['source_url']}>")
    if not dry_run:
        store.insert_missing("funding_events", events, on_conflict="company,source_url")
        store.insert_missing("companies", new_companies, on_conflict="name")
    return {"funding_events": len(events), "suggested_companies": len(new_companies), "pruned": pruned}
