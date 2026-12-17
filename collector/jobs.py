"""Fetches leadership roles from every active company's job board into Supabase."""
from concurrent.futures import ThreadPoolExecutor
from typing import Dict

from collector import store
from collector.shared import db as signal_store
from collector.shared.job_boards import fetch_company_jobs_with_total


def run(boards: Dict[str, Dict[str, str]], dry_run: bool = False) -> Dict[str, int]:
    def one(item):
        company, meta = item
        try:
            jobs, total = fetch_company_jobs_with_total(company, meta=meta)
        except Exception:
            return company, [], None
        return company, jobs, total

    stored = companies_ok = 0
    job_urls: Dict[str, list] = {}
    with ThreadPoolExecutor(max_workers=10) as ex:
        for company, jobs, total in ex.map(one, boards.items()):
            if jobs:
                companies_ok += 1
                job_urls[company] = [j.get("url", "") for j in jobs[:5]]
                if not dry_run:
                    stored += signal_store.record_job_postings_bulk(company, jobs, refresh=True)
                else:
                    stored += len(jobs)
            if not dry_run:
                store.update_company(company, {"leadership_total": total, "last_checked_at": store.now_iso()})
    return {"companies": len(boards), "with_roles": companies_ok, "roles_stored": stored, "_job_urls": job_urls}
