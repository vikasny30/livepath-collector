"""Supabase access for the collector. Without SUPABASE_URL and SUPABASE_SERVICE_KEY every
call is a no-op, so a dry run needs no credentials."""
import os
from datetime import datetime, timezone
from typing import Any, Dict, List

from collector.shared import pay

SUPABASE_PAGE_SIZE = 1000
_warned_missing_config = False
_client = None


def _get_client():
    """Returns a Supabase client, or None if not configured — every function below treats
    None as an honest no-op rather than raising, so a missing/misconfigured credential never
    takes down a refresh pass that would otherwise succeed. Missing config prints exactly once
    per process (not on every call, which would flood the logs) — silently no-op'ing this case
    with zero log signal made "secret isn't actually set" indistinguishable from "everything's
    fine, just nothing new to record" when debugging from the Space's Logs tab."""
    global _warned_missing_config, _client
    if _client is not None:
        return _client
    url = os.environ.get("SUPABASE_URL", "")
    key = os.environ.get("SUPABASE_SERVICE_KEY", "")
    if not url or not key:
        if not _warned_missing_config:
            missing = [n for n, v in (("SUPABASE_URL", url), ("SUPABASE_SERVICE_KEY", key)) if not v]
            print(f"[db] Not configured — missing env var(s): {', '.join(missing)}. Signal persistence is a no-op until these are set as repository secrets.")
            _warned_missing_config = True
        return None
    try:
        from supabase import create_client, ClientOptions
        # Explicit timeout — without this, a stalled connection to Supabase can hang a
        # write indefinitely (observed live: a job-board refresh writing ~1000 postings
        # via one upsert call per row never returned). Every write path in this module
        # must fail fast rather than block a request thread forever.
        _client = create_client(url, key, options=ClientOptions(postgrest_client_timeout=10))
        return _client
    except Exception as e:
        print(f"[db] Supabase client init failed: {type(e).__name__}: {e}")
        return None


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _upsert_bulk(table: str, rows: List[Dict[str, Any]], on_conflict: str, context: str,
                 ignore_duplicates: bool = True) -> int:
    """One round trip for many rows, instead of one call per row — a company with 15 job
    postings previously meant 15 sequential HTTP calls inside a single worker thread.
    Returns the number of rows attempted (not confirmed per-row) on success, 0 on failure
    or an empty input."""
    if not rows:
        return 0
    client = _get_client()
    if client is None:
        return 0
    try:
        client.table(table).upsert(rows, on_conflict=on_conflict, ignore_duplicates=ignore_duplicates).execute()
        return len(rows)
    except Exception as e:
        # Deploying before the first_seen migration runs must not break
        # writes: retry once without the new columns.
        if any("first_seen_at" in r or "last_seen_at" in r for r in rows):
            stripped = [{k: v for k, v in r.items()
                         if k not in ("first_seen_at", "last_seen_at")} for r in rows]
            try:
                client.table(table).upsert(stripped, on_conflict=on_conflict,
                                           ignore_duplicates=ignore_duplicates).execute()
                return len(rows)
            except Exception:
                pass
        print(f"[db] bulk write to {table} failed for {context}: {type(e).__name__}: {e}")
        return 0


def record_job_postings_bulk(company: str, jobs: List[Dict[str, Any]], refresh: bool = False) -> int:
    """Same fields/shape as record_job_posting, for every job discovered for one company in a
    single Supabase round trip. `jobs` is the raw normalized job-dict list from
    job_boards.fetch_company_jobs — this function maps each into the job_postings row
    shape itself, so callers don't duplicate that mapping."""
    rows = []
    for job in jobs:
        # The table has no currency column: only US dollars go in comp_min/max, and pay in another
        # currency is kept at the end of the excerpt, where the app reads it.
        comp_range = job.get("comp_range") if pay.is_usd(job.get("comp_range")) else {}
        excerpt = (job.get("description_text", "") or "")[:2000]
        rows.append({
            "company": company, "title": job.get("title", "") or "", "url": job.get("url", "") or "",
            "location": job.get("location"), "department": job.get("department"),
            "role_track": job.get("role_track"), "posted_at": job.get("posted_at"),
            "provider": job.get("provider"),
            "description_excerpt": excerpt + pay.stored_note(job.get("comp_range"), excerpt),
            "comp_min": comp_range.get("min"), "comp_max": comp_range.get("max"),
            "seniority_years_min": job.get("seniority_years_min"),
            "discovered_at": now_iso(),
            "first_seen_at": now_iso(),
            "last_seen_at": now_iso(),
        })
    # refresh=True (the collector) rewrites rows that already exist, so discovered_at says when
    # a role was last seen open; the app treats roles not seen recently as closed.
    # first_seen_at is preserved across refreshes by the DB trigger in livepath-web
    # supabase/migrations/20270102_job_postings_first_seen.sql, so role age survives
    # even when the board supplies no posted_at.
    return _upsert_bulk("job_postings", rows, on_conflict="url,company", context=company, ignore_duplicates=not refresh)


def _select_all(build_query) -> List[Dict[str, Any]]:
    """Every row of a select, read in pages. Supabase returns at most 1,000 rows per request,
    so an unpaged read silently drops the rest. `build_query` returns a fresh query builder."""
    rows: List[Dict[str, Any]] = []
    page = 0
    while True:
        batch = build_query().range(page * SUPABASE_PAGE_SIZE, (page + 1) * SUPABASE_PAGE_SIZE - 1).execute().data or []
        rows.extend(batch)
        if len(batch) < SUPABASE_PAGE_SIZE:
            return rows
        page += 1
