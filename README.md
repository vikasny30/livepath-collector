# LivePath collector

Collects public information about companies and their leaders for [LivePath](https://getlivepath.com):
open leadership roles, who leads what, what leaders have said in public, and funding news.
It runs on GitHub Actions four times a day and writes to LivePath's Supabase database.

Every statement it keeps is word for word from a public page, with the link and date, and
credited to that person by the page itself. Each run re-checks stored statements against
their links and removes any that no longer match.

## Sources

Free, public sources only: company job boards (Greenhouse, Ashby, Lever, Workday), Wikidata for companies in every industry, company blogs and
newsrooms, press releases, podcast transcripts, GDELT, Bing News, Hacker News and Bluesky.
Never LinkedIn. See [docs/data-pipeline.md](docs/data-pipeline.md) for each step.

## Run it

```
pip install -r requirements.txt
python -m collector --dry-run            # all steps, writes nothing
python -m collector --steps jobs,audit   # some steps
python -m pytest -q
```

Writing needs `SUPABASE_URL` and `SUPABASE_SERVICE_KEY`. The AI quote extractor needs a free
Groq key in `GROQ_API_KEY` and `LIVEPATH_AI_FEATURES=quotes`; without it, only pattern-matched
quotes are kept.
