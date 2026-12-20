"""Runs the collector: python -m collector [--steps a,b] [--dry-run]. See docs/data-pipeline.md."""
import argparse
import json

STEPS = ("seed", "industries", "verify", "discover", "jobs", "leaders", "directors", "audit", "statements", "funding")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", default=",".join(STEPS))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    steps = [s.strip() for s in args.steps.split(",") if s.strip()]
    report = {}

    from collector import companies
    if "seed" in steps:
        report["seed"] = companies.load_seed() if not args.dry_run else len(companies.seed_rows())
    if "industries" in steps:
        from collector import wikidata
        report["industries"] = wikidata.run(args.dry_run)
    if "verify" in steps:
        report["verify"] = companies.verify_proposed(args.dry_run)
    if "discover" in steps:
        report["discover"] = companies.discover_pending(args.dry_run)
    job_urls = {}
    if "jobs" in steps:
        from collector import jobs
        report["jobs"] = jobs.run(companies.active_boards(), args.dry_run)
        job_urls = report["jobs"].pop("_job_urls", {})

    from collector import store
    from collector.shared.roster import TARGET_ROSTER
    roster = {c: [e["name"] for e in ex] for c, ex in TARGET_ROSTER.items()}
    collected = store.rows("leaders") or []
    if "leaders" in steps:
        from collector import leaders
        known = {c: list(n) for c, n in roster.items()}
        for row in collected:
            known.setdefault(row["company"], []).append(row["name"])
        report["leaders"] = leaders.run(store.companies(["active"]) or [], known, job_urls, args.dry_run)
        collected = store.rows("leaders") or collected

    if "directors" in steps:
        from collector import directors
        known = {c: list(n) for c, n in roster.items()}
        for row in collected:
            known.setdefault(row["company"], []).append(row["name"])
        report["directors"] = directors.run(store.companies(["active"]) or [], known, args.dry_run)
        collected = store.rows("leaders") or collected

    if "audit" in steps:
        from collector import audit
        report["audit"] = audit.run(args.dry_run)

    if "statements" in steps:
        from datetime import datetime, timedelta, timezone
        from collector import leaders as leaders_mod, statements
        people = [{"name": e["name"], "company": c} for c, ex in TARGET_ROSTER.items() for e in ex]
        for row in collected:
            if not row.get("departed_at") and all(p["name"] != row["name"] for p in people):
                bsky = (row.get("profile_url") or "").split("bsky.app/profile/")[-1] if "bsky.app/profile/" in (row.get("profile_url") or "") else None
                people.append({"name": row["name"], "company": row["company"], "bsky": bsky})
        for p in people:
            if "bsky" not in p:
                p["bsky"] = leaders_mod.bluesky_handle(p["name"], p["company"])
        info = {c["name"]: {"domain": c.get("domain")} for c in (store.companies() or [])}
        for c, ex in TARGET_ROSTER.items():
            info.setdefault(c, {})["careers_url"] = ex[0].get("job_req_url", "") if ex else ""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
        recent = {r["leader_name"] for r in (store.rows("leader_statements") or []) if (r.get("discovered_at") or "") >= cutoff}
        report["statements"] = statements.run(people, info, args.dry_run, max_articles=400, max_gdelt=len(people), recent_leaders=recent)

    if "funding" in steps:
        from collector import funding
        report["funding"] = funding.run(args.dry_run)
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
