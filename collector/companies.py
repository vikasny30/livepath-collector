"""The company list: the top-100 seed, companies users add, and funding suggestions."""
import json
import os
import time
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
    """Adds seed companies that aren't in the table yet. Never overwrites a company that
    already has a board, so the owner's later edits (status, slug) win; does activate rows
    sitting in pending_discovery/no_board with no board yet when seed has a verified one."""
    rows = seed_rows()
    added = store.insert_missing("companies", rows, on_conflict="name")
    existing = {c["name"]: c for c in (store.companies() or [])}
    for r in rows:
        cur = existing.get(r["name"])
        if not cur:
            continue
        updates = {}
        if r["domain"] and not cur.get("domain"):
            updates["domain"] = r["domain"]
        if (r.get("board_verified") and r.get("provider") and r.get("slug")
                and not cur.get("provider") and cur.get("status") in ("pending_discovery", "no_board", None)):
            updates.update({
                "provider": r["provider"],
                "slug": r["slug"],
                "board_verified": True,
                "status": "active",
            })
        if updates:
            store.update_company(r["name"], updates)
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


# Discovery tries about 15 board addresses and a few careers pages per company, so each run
# takes a batch: companies users added first, then the oldest additions. The time budget keeps
# a run with many slow careers sites inside the workflow's 5 hours; the rest wait for the next run.
DISCOVER_PER_RUN = 300
DISCOVER_MINUTES = 90


def discover_pending(dry_run: bool = False, limit: int = DISCOVER_PER_RUN,
                     minutes: float = DISCOVER_MINUTES) -> Dict[str, int]:
    """Finds job boards for companies waiting for discovery (status pending_discovery)."""
    deadline = time.monotonic() + minutes * 60
    waiting = store.companies(["pending_discovery"]) or []
    # never checked first; a company retried after a rate limit goes behind them
    rows = sorted(waiting, key=lambda c: (c.get("source") != "user", c.get("last_checked_at") or "", c.get("created_at") or ""))[:limit]
    found = checked = 0
    for c in rows:
        if time.monotonic() > deadline:
            break
        checked += 1
        board = discover_board(c["name"], c.get("domain") or "")
        if board and board.get("retry"):
            if not dry_run:
                store.update_company(c["name"], {"last_checked_at": store.now_iso()})
            continue
        if board:
            found += 1
        fields = ({"provider": board["provider"], "slug": board["slug"], "board_verified": board["verified"],
                   "status": "active" if board["verified"] else "proposed"} if board else {"status": "no_board"})
        fields["last_checked_at"] = store.now_iso()
        if not dry_run:
            store.update_company(c["name"], fields)
    return {"checked": checked, "found": found, "still_waiting": len(waiting) - checked}


def active_boards() -> Dict[str, Dict[str, str]]:
    """{company: {"provider", "slug"}} for every active company. Falls back to the boards
    built into the app when the companies table isn't available yet."""
    rows = store.companies(["active"])
    if rows:
        return {c["name"]: {"provider": c["provider"], "slug": c["slug"], "last_checked_at": c.get("last_checked_at") or ""}
                for c in rows if c.get("provider") and c.get("slug")}
    from collector.shared.job_boards import JOB_BOARD_COMPANIES
    return dict(JOB_BOARD_COMPANIES)
