# LivePath data pipeline: leaders, statements, roles

Status: plan, 2026-12-17. Replaces the in-app background threads with a scheduled
collector that runs independently of the website.

## Why

A leader is on a match card because of something they said or did that makes the role
matter. Today LivePath has almost no such evidence:

- Statement coverage is near zero, and the extractor needs a Groq key that isn't set.
- Statements weren't tied to roles: one "latest quote" was shown on every card.
- Collection runs as threads inside the website, which stop whenever the Space sleeps or
  restarts.

## What runs, and where

One collector, `python -m collector`, run **4 times a day by GitHub Actions**: free for this
public repo, independent of the website, and it writes straight to Supabase. Cloud Run Jobs with
Cloud Scheduler can take over later with no code change.

Each run, in order:

| Step | What it does | Sources |
|---|---|---|
| 1. Companies | Builds the list: the top-100 seed, every company a user added, companies found through funding news, and companies from every industry (4 of 118 industries per run, so all of them about once a month; companies Wikidata lists with 15 or fewer employees are skipped). New companies wait for discovery; 120 are checked per run, ones users added first | Supabase `companies`; Wikidata (name, website, industry) |
| 2. Job boards | Fetches open leadership roles, finds each company's job board the first time (tries its Greenhouse, Lever and Ashby slugs, then reads its careers pages for a Workday link, then looks for a careers-site sitemap whose job pages carry schema.org JobPosting data, the format Google for Jobs reads; such a board is trusted only when the postings name the company as employer). A company becomes active only when its own board shows leadership roles. Workday and careers-site boards are slow (Workday rate-limits; careers sites are read a page at a time), so 60 are refreshed per run, oldest first | Greenhouse, Lever, Ashby, Workday public job APIs; company careers sites (sitemap + JobPosting) |
| 3. Leaders | Finds engineering and product leaders for companies with none, from the company's own About or leadership page; names kept only if they appear on the page; Bluesky handle when the bio names the company | Company websites, Bluesky |
| 4. Statements | Collects what leaders said in public, with exact words, link and date | Leaders' own Bluesky posts; posts a leader wrote on the company blog (byline match; the opening paragraph, verbatim); quotes in press releases (\"...,\" said Jane Doe), matched by pattern without AI; the company's blog, newsroom and engineering feeds, or, with no feed, the dated posts linked from its news and blog pages; podcast and newsletter transcripts (Lenny's, Dwarkesh, Latent Space, The Pragmatic Engineer, a16z, Big Technology) and show-notes feeds whose episode pages are read when a leader is named (No Priors, Software Engineering Daily, The Changelog, Gradient Dissent, Acquired); GDELT news search; Bing News (any company, any industry; MSN articles read through MSN's article endpoint); Hacker News. X later (paid API); LinkedIn never (scraping is against its terms and actively litigated) |
| 5. Verification | Keeps a statement only if the exact words appear at the link and it is under 12 months old | The fetched page |
| 6. Topics | Tags each statement and each role with topics (the same topic list the matching uses), plus an embedding for similarity | `sentence-transformers` (already a dependency) |
| 7. Funding | Finds new funding rounds and adds the company as a suggestion | TechCrunch and other funding news RSS; AI extracts company, round, amount |

LinkedIn posts are out (scraping is against its terms); X posts need the paid API, so later.

## How it reaches the card

At render time, a statement appears on a role's card only when it is **relevant to that
role**: its topics overlap the role's, or its embedding is close to the posting's. Shown as:

> Rahul Patil · Anthropic blog, Nov 2026: "…" ↗ — relates to: inference infrastructure

No relevant statement means no statement on the card, never a generic one. The leader's
focus and "Leads this area" still explain why the leader is shown.

## Companies: top 100, then users, then funding

- **Seed:** 100 companies where senior engineering leaders want to work and whose job boards
  are public: today's 48, plus AI labs, AI infrastructure, developer tools, fintech and
  well-funded growth companies. A draft list goes to the owner for review before it's loaded.
- **Users:** "Add a company you're targeting" on the Profile page. It joins that user's
  watchlist and the shared list, so every user benefits. The first run after it's added
  finds its job board and leaders.
- **Funding:** a new round above a threshold (proposed: Series B or $50M+) adds the
  company as *suggested*. It's collected for, and shown to users under "Recently funded", but
  only joins the main list after the owner approves it.

## Supabase tables

New: `companies` (name, domain, board provider and slug, source: seed, user or funding,
status, added_by), `leaders` (company, name, title, focus, profile URL, departed_at),
`leader_statements` (leader, company, exact text, source URL, source type, published_at,
verified_at, topics, embedding), `funding_events` (company, round, amount, date, source URL),
`user_companies` (user, company). Existing `job_postings`, `news_items` and
`executive_quotes` stay; `executive_quotes` is retired once `leader_statements` is live.

## Cost

$0 at this scale: GitHub Actions free minutes, Supabase free tier, Groq free tier for
extraction (capped per run). The embedding model runs on the Actions runner's CPU.

## Owner actions

1. Get a free Groq API key (console.groq.com) and add it as a GitHub secret, `GROQ_API_KEY`.
2. Add `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` as GitHub secrets (same values as the website).
3. Run the SQL migration in the Supabase SQL editor (provided with the first PR).
4. Review the draft top-100 list.

## Build order

1. Purge unverifiable stored quotes. Collector skeleton plus GitHub Action, running today's
   job-board refresh out of the website.
2. `companies` table and the top-100 seed; job-board discovery for new companies.
3. Statements: sources, verification, topics, relevance on the card.
4. "Add a company" for users.
5. Funding events and the "Recently funded" suggestions.
6. Leader roster refresh and departure detection.
