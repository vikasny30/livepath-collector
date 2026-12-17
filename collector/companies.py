"""The company list: the top-100 seed, companies users add, and funding suggestions."""
import json
import os
from typing import Dict, List

from collector import store
from collector.boards import discover_board, mentions_company, probe

SEED_PATH = os.path.join(os.path.dirname(__file__), "seed_companies.json")


def seed_rows() -> List[Dict]:
    with open(SEED_PATH, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for c in data["companies"]:
        out.append({
            "name": c["name"], "domain": c.get("domain") or None, "category": c.get("category"),
            "provider": c["provider"], "slug": c["slug"], "board_verified": c.get("board_verified"),
            "source": "seed",
            # Boards already in use are active; ones found by discovery wait for a check.
            "status": "active" if c.get("board_verified") else "proposed",
        })
    return out


def load_seed() -> int:
    """Adds seed companies that aren't in the table yet. Never changes an existing row, so
    the owner's later edits (status, slug) win."""
    rows = seed_rows()
    added = store.insert_missing("companies", rows, on_conflict="name")
    # Fill in a website only where the stored row has none; never replace the owner's value.
    have = {c["name"]: c.get("domain") for c in (store.companies() or [])}
    for r in rows:
        if r["domain"] and r["name"] in have and not have[r["name"]]:
            store.update_company(r["name"], {"domain": r["domain"]})
    return added


def verify_proposed(dry_run: bool = False) -> Dict[str, int]:
    """Promotes a proposed board to active when its postings name the company or its domain.
    The rest stay proposed for the owner to confirm."""
    rows = store.companies(["proposed"]) or []
    promoted = 0
    for c in rows:
        hit = probe(c["provider"], c["slug"]) if c.get("provider") and c.get("slug") else None
        if hit and mentions_company(hit.get("sample", ""), c["name"], c.get("domain") or ""):
            promoted += 1
            if not dry_run:
                store.update_company(c["name"], {"status": "active", "board_verified": True})
    return {"proposed": len(rows), "promoted": promoted}


def discover_pending(dry_run: bool = False) -> Dict[str, int]:
    """Finds boards for companies users added (status pending_discovery)."""
    rows = store.companies(["pending_discovery"]) or []
    found = 0
    for c in rows:
        board = discover_board(c["name"], c.get("domain") or "")
        if board:
            found += 1
        fields = ({"provider": board["provider"], "slug": board["slug"], "board_verified": board["verified"],
                   "status": "active" if board["verified"] else "proposed"} if board else {"status": "no_board"})
        fields["last_checked_at"] = store.now_iso()
        if not dry_run:
            store.update_company(c["name"], fields)
    return {"pending": len(rows), "found": found}


def active_boards() -> Dict[str, Dict[str, str]]:
    """{company: {"provider", "slug"}} for every active company. Falls back to the boards
    built into the app when the companies table isn't available yet."""
    rows = store.companies(["active"])
    if rows:
        return {c["name"]: {"provider": c["provider"], "slug": c["slug"]} for c in rows if c.get("provider") and c.get("slug")}
    from collector.shared.job_boards import JOB_BOARD_COMPANIES
    return dict(JOB_BOARD_COMPANIES)
