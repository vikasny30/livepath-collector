"""The collector's pure logic: funding headlines, index-page links, board identity, topics,
the seed list."""
import json
import os
import unittest
from unittest import mock

from collector import audit, funding, topics
from collector.boards import candidate_slugs, mentions_company


class FundingHeadlineTests(unittest.TestCase):
    def test_startup_rounds(self):
        e = funding.parse_headline("Halter Corrals $255M For AI-Powered Cattle Collars In Year's Largest Agtech Deal")
        self.assertEqual((e["company"], e["amount_usd"]), ("Halter", 255_000_000))
        e = funding.parse_headline("Acme Raises $40M Series B To Build Agents")
        self.assertEqual(e["round"], "Series B")
        self.assertTrue(funding.qualifies(e))
        self.assertFalse(funding.qualifies(funding.parse_headline("Foo Lands $12M Seed Round")))

    def test_descriptors_are_stripped(self):
        self.assertEqual(funding.parse_headline("AI search startup Exa raises $500M at $7B valuation")["company"], "Exa")
        self.assertEqual(funding.parse_headline("AI rollup startup Aries Global lands $500M in non-dilutive funding")["company"], "Aries Global")
        self.assertEqual(funding.parse_headline("Robotics startup Mecka raises $126M at $1.4B valuation")["company"], "Mecka")

    def test_funds_and_investors_are_not_startups(self):
        for title in ("Three former Sequoia investors raise $335M to make 20 bets on Indian founders",
                      "Fintech VC Ribbit Capital eyes $1.5B across 3 new funds",
                      "Helsing backer Plural raises $1.1B to fund Europe's next moonshots",
                      "Northzone raises $1B to back European founders",
                      "T. Rowe Price raises $880M for late-stage startups"):
            self.assertIsNone(funding.parse_headline(title), title)


class ExcerptTests(unittest.TestCase):
    def test_keeps_sentences_around_the_name(self):
        from collector.statements import excerpt
        text = "Intro. Other news. Patil said inference matters most. More detail here. Unrelated end."
        out = excerpt(text, "Rahul Patil")
        self.assertIn("Patil said inference matters most.", out)
        self.assertIn("Other news.", out)
        self.assertNotIn("Intro.", out)


class AuditTests(unittest.TestCase):
    def test_index_pages_prove_nothing(self):
        for url in ("https://stripe.com/newsroom", "https://openai.com/blog", "https://openai.com/blog/", "https://x.ai", ""):
            self.assertTrue(audit.is_index_url(url), url)
        self.assertFalse(audit.is_index_url("https://www.anthropic.com/news/claude-inference"))


class BoardIdentityTests(unittest.TestCase):
    def test_domain_or_full_multiword_name(self):
        self.assertTrue(mentions_company("we are shield ai, building hivemind", "Shield AI"))
        self.assertTrue(mentions_company("join us at neon.tech", "Neon", "neon.tech"))
        self.assertFalse(mentions_company("neon is a digital bank in brazil", "Neon", "neon.tech"))
        self.assertFalse(mentions_company("figure is a lending company", "Figure AI", "figure.ai"))

    def test_slugs(self):
        self.assertIn("grafana", candidate_slugs("Grafana Labs"))
        self.assertIn("shield", candidate_slugs("Shield AI", "shield.ai"))


class TopicTests(unittest.TestCase):
    def test_shared_topics(self):
        a = topics.tag("We are scaling inference serving for Claude")
        b = topics.tag("Engineering Manager, Inference Infrastructure")
        self.assertIn("Model Inference & Serving", topics.overlap(a, b))


class SeedTests(unittest.TestCase):
    def test_seed_has_100_companies_with_boards(self):
        path = os.path.join(os.path.dirname(__file__), "..", "collector", "seed_companies.json")
        data = json.load(open(path))["companies"]
        self.assertGreaterEqual(len(data), 130)
        self.assertEqual(len({c["name"] for c in data}), len(data))
        for c in data:
            self.assertIn(c["provider"], ("greenhouse", "lever", "ashby", "workday"))
            self.assertTrue(c["slug"])
        names = {c["name"] for c in data}
        self.assertFalse({"Figure AI", "Neon", "Runway"} & names)


if __name__ == "__main__":
    unittest.main()


class FreeSourceTests(unittest.TestCase):
    def _resp(self, payload, status=200):
        from unittest import mock
        r = mock.Mock(status_code=status)
        r.json.return_value = payload
        r.text = json.dumps(payload)
        return r

    def test_bluesky_keeps_own_posts_only(self):
        from unittest import mock
        from collector import statements
        feed = {"feed": [
            {"post": {"uri": "at://did/app.bsky.feed.post/abc", "record": {"text": "We cut inference latency in half across our serving fleet this quarter.", "createdAt": "2026-12-01T00:00:00Z"}}},
            {"reason": {"$type": "repost"}, "post": {"uri": "at://did/app.bsky.feed.post/def", "record": {"text": "Someone else's long post about distributed systems and things.", "createdAt": "2026-12-01T00:00:00Z"}}},
            {"post": {"uri": "at://did/app.bsky.feed.post/ghi", "record": {"text": "short", "createdAt": "2026-12-01T00:00:00Z"}}},
        ]}
        with mock.patch.object(statements.requests, "get", return_value=self._resp(feed)):
            posts = statements.bluesky_posts("someone.bsky.social")
        self.assertEqual([p["url"] for p in posts], ["https://bsky.app/profile/someone.bsky.social/post/abc"])

    def test_gdelt_parsing(self):
        from unittest import mock
        from collector import statements
        payload = {"articles": [{"title": "Patil on inference", "url": "https://news.example/a", "seendate": "20261105T120000Z"}]}
        with mock.patch.object(statements.requests, "get", return_value=self._resp(payload)), mock.patch.object(statements.time, "sleep"):
            arts = statements.gdelt_articles("Rahul Patil", "Anthropic")
        self.assertEqual(arts[0]["published"], "2026-11-05T00:00:00Z")
        self.assertEqual(arts[0]["source_type"], "news")


class LeaderTests(unittest.TestCase):
    def test_only_names_on_the_page_with_leader_titles(self):
        from unittest import mock
        from collector import leaders
        page = {"url": "https://acme.example/about", "text": "Our team: Jane Doe, CTO. John Roe, Head of Sales."}
        reply = json.dumps({"leaders": [{"name": "Jane Doe", "title": "CTO"}, {"name": "John Roe", "title": "Head of Sales"},
                                        {"name": "Ghost Person", "title": "VP Engineering"}]})
        with mock.patch("collector.shared.llm_client.chat", return_value=reply):
            out = leaders.extract_leaders("Acme", page)
        self.assertEqual(out, [{"name": "Jane Doe", "title": "CTO"}])


class StatementSourceTests(unittest.TestCase):
    def test_press_release_patterns(self):
        from collector.statements import press_quotes
        text = ('Acme launched Atlas today. “Our customers asked for faster inference across every region, and Atlas delivers it,” '
                'said Jane Doe, Chief Technology Officer at Acme. Later, Doe said: "We will keep investing in the serving stack for '
                'agentic workloads next year." Another exec said "something unrelated but long enough to be a real quotation here".')
        quotes = press_quotes(text, "Jane Doe")
        self.assertEqual(len(quotes), 2)
        self.assertTrue(quotes[0].startswith("Our customers asked"))
        self.assertTrue(quotes[1].startswith("We will keep investing"))

    def test_byline_match(self):
        from collector.statements import same_person
        self.assertTrue(same_person("By Jane Doe, CTO", "Jane Doe"))
        self.assertTrue(same_person("J. Doe", "Jane Doe"))
        self.assertFalse(same_person("John Doerr", "Jane Doe"))
        self.assertFalse(same_person("", "Jane Doe"))

    def test_opening_paragraph_is_verbatim(self):
        from collector.statements import opening
        html = ("<html><body><nav><p>" + "menu " * 40 + "</p></nav><article><p>Short.</p><p>"
                "Today we are sharing how we rebuilt our inference platform to serve agent workloads at a fraction of the cost. "
                "It took two years and a lot of careful work by the team.</p></article></body></html>")
        self.assertTrue(opening(html).startswith("Today we are sharing how we rebuilt"))

    def test_bing_news_links_go_to_publisher(self):
        from unittest import mock
        from collector import statements
        rss = b'''<rss><channel><item><title>Pfizer CEO on AI</title>
        <link>http://www.bing.com/news/apiclick.aspx?ref=FexRss&amp;url=https%3a%2f%2fwww.biospace.com%2fa%2fpfizer-ai&amp;c=1</link>
        <pubDate>Mon, 14 Dec 2026 10:00:00 GMT</pubDate></item></channel></rss>'''
        resp = mock.Mock(status_code=200, content=rss)
        with mock.patch.object(statements.requests, "get", return_value=resp), mock.patch.object(statements.time, "sleep"):
            arts = statements.bing_news_articles("Albert Bourla", "Pfizer")
        self.assertEqual(arts[0]["url"], "https://www.biospace.com/a/pfizer-ai")
        self.assertEqual(arts[0]["source_type"], "news")

    def test_msn_articles_read_through_article_endpoint(self):
        from collector.audit import readable_url
        self.assertEqual(readable_url("https://www.msn.com/en-us/money/news/nvidia-up/ar-AA2jN8y4"),
                         "https://assets.msn.com/content/view/v2/Detail/en-us/AA2jN8y4")
        self.assertEqual(readable_url("https://www.fool.com/a"), "https://www.fool.com/a")

    def test_opening_drops_tldr_label(self):
        from collector.statements import opening
        html = ("<article><p>TL;DR: Anthropic's new model can find zero-day vulnerabilities on its own, and defenders "
                "need to patch faster than ever before to keep up with it.</p></article>")
        self.assertTrue(opening(html).startswith("Anthropic's new model"))

    def test_quote_must_be_credited_to_the_leader(self):
        from collector.statements import attributed
        news = ('Gimlet plans 3,000 tokens per second," said Zain Asgar, CEO of Gimlet. "Combining the fastest tokens with '
                'the highest throughput GPUs delivers the best economics for everyone," said Sean Lie, CTO at Cerebras.')
        q = "Combining the fastest tokens with the highest throughput GPUs delivers the best economics for everyone"
        self.assertTrue(attributed(news, q, "Sean Lie"))
        self.assertFalse(attributed(news, q, "Zain Asgar"))
        self.assertTrue(attributed('OpenAI president Greg Brockman called it "one of the most severe bugs in recent memory."',
                                   "one of the most severe bugs in recent memory.", "Greg Brockman"))
        talk = ("Swyx [00:10:02]: so is inference speed the real bottleneck for everyone building agents? "
                "Greg [00:10:30]: honestly inference speed is the real bottleneck for agents this year.")
        self.assertTrue(attributed(talk, "honestly inference speed is the real bottleneck for agents this year", "Greg Brockman"))
        self.assertFalse(attributed(talk, "so is inference speed the real bottleneck for everyone building agents", "Greg Brockman"))
        self.assertFalse(attributed("Greg Brockman joined the panel. Later the host said we will ship faster inference next year.",
                                    "we will ship faster inference next year", "Greg Brockman"))

    def test_feed_author_parsed(self):
        from collector.statements import parse_feed
        xml = b'''<rss xmlns:dc="http://purl.org/dc/elements/1.1/"><channel><item><title>T</title><link>https://x.example/p</link>
        <dc:creator>Jane Doe</dc:creator></item></channel></rss>'''
        self.assertEqual(parse_feed(xml)[0]["author"], "Jane Doe")


class WorkdayTests(unittest.TestCase):
    def test_board_links_found_on_careers_page(self):
        from collector.boards import workday_slugs
        html = ('<a href="https://goodyear.wd1.myworkdayjobs.com/en-US/GoodyearCareers">Jobs</a>'
                '<a href="https://goodyear.wd1.myworkdayjobs.com/GoodyearCareers/job/x">Job</a>'
                '<a href="https://msd.wd5.myworkdayjobs.com/SearchJobs/login">Sign in</a>')
        self.assertEqual(workday_slugs(html), ["goodyear.wd1/GoodyearCareers", "msd.wd5/SearchJobs"])

    def test_posted_dates(self):
        from datetime import datetime, timedelta, timezone
        from collector.shared.job_boards import WorkdayProvider
        day = lambda n: (datetime.now(timezone.utc) - timedelta(days=n)).strftime("%Y-%m-%dT00:00:00Z")
        self.assertEqual(WorkdayProvider.posted_date("Posted Today", None), day(0))
        self.assertEqual(WorkdayProvider.posted_date("Posted 3 Days Ago", None), day(3))
        self.assertIsNone(WorkdayProvider.posted_date("Posted 30+ Days Ago", None))
        self.assertEqual(WorkdayProvider.posted_date("Posted 30+ Days Ago", "2026-11-02"), "2026-11-02T00:00:00Z")

    def test_normalize_links_to_the_posting(self):
        from collector.shared.job_boards import WorkdayProvider
        raw = [{"title": "Director, Data Engineering", "externalPath": "/job/Princeton/Director_R1", "locationsText": "Princeton, NJ",
                "postedOn": "Posted Yesterday", "bulletFields": ["R1"], "_description_html": "<p>Lead the data platform.</p>",
                "_base": "https://bms.wd5.myworkdayjobs.com", "_site": "BMS"}]
        job = WorkdayProvider().normalize("BMS", raw)[0]
        self.assertEqual(job["url"], "https://bms.wd5.myworkdayjobs.com/BMS/job/Princeton/Director_R1")
        self.assertEqual(job["description_text"], "Lead the data platform.")
        self.assertEqual(job["provider"], "workday")

    def test_workday_boards_take_turns(self):
        from unittest import mock
        from collector import jobs
        boards = {f"W{i}": {"provider": "workday", "slug": f"w{i}.wd1/S", "last_checked_at": f"2026-12-{10 + i:02d}"} for i in range(5)}
        boards["G"] = {"provider": "greenhouse", "slug": "g"}
        seen = []
        with mock.patch.object(jobs, "SLOW_PER_RUN", 2), \
             mock.patch.object(jobs, "fetch_company_jobs_with_total", side_effect=lambda c, meta: (seen.append(c), ([], 0))[1]):
            out = jobs.run(boards, dry_run=True)
        self.assertEqual(sorted(seen), ["G", "W0", "W1"])
        self.assertEqual(out["slow_boards_waiting"], 3)


class IndustryTests(unittest.TestCase):
    def test_industries_rotate_and_cover_everything(self):
        from datetime import datetime, timedelta, timezone
        from collector import wikidata
        start = datetime(2026, 12, 1, tzinfo=timezone.utc)
        total = len(wikidata.industries())
        seen = set()
        for k in range(-(-total // wikidata.INDUSTRIES_PER_RUN)):
            seen.update(i["qid"] for i in wikidata.todays_industries(start + timedelta(hours=6 * k)))
        self.assertEqual(len(seen), total)

    def test_small_dissolved_and_unnamed_companies_skipped(self):
        from unittest import mock
        from collector import wikidata
        b = lambda name, site, emp=None: {"cLabel": {"value": name}, "site": {"value": site}, **({"emp": {"value": emp}} if emp else {})}
        rows = [b("Acme Pharma", "https://www.acmepharma.com/", "1200"), b("Acme Pharma", "https://acmepharma.de"),
                b("Tiny Labs", "https://tiny.example", "8"), b("Q123456", "https://x.example"), b("No Site", "")]
        resp = mock.Mock(status_code=200, json=lambda: {"results": {"bindings": rows}})
        with mock.patch.object(wikidata.requests, "get", return_value=resp):
            out = wikidata.companies_in("Q507443", "pharmaceutical industry")
        self.assertEqual(out, [{"name": "Acme Pharma", "domain": "acmepharma.com", "category": "pharmaceutical industry"}])

    def test_user_added_companies_discovered_first(self):
        from unittest import mock
        from collector import companies
        rows = [{"name": "Wiki Co", "source": "seed", "created_at": "2026-12-01"},
                {"name": "User Co", "source": "user", "created_at": "2026-12-15"}]
        tried = []
        with mock.patch.object(companies.store, "companies", return_value=rows), \
             mock.patch.object(companies, "discover_board", side_effect=lambda n, d: tried.append(n)):
            out = companies.discover_pending(dry_run=True, limit=1)
        self.assertEqual(tried, ["User Co"])
        self.assertEqual(out["still_waiting"], 1)

    def test_rate_limited_board_retried_not_dropped(self):
        from unittest import mock
        from collector import boards, companies
        with mock.patch.object(boards, "probe", return_value=None), \
             mock.patch.object(boards, "find_workday", return_value=["acme.wd1/Careers"]), \
             mock.patch.object(boards._PROVIDERS["workday"], "probe_jobs", side_effect=RuntimeError("429")):
            self.assertEqual(boards.discover_board("Acme", "acme.com"), {"retry": True})
        updates = []
        with mock.patch.object(companies.store, "companies", return_value=[{"name": "Acme", "domain": "acme.com"}]), \
             mock.patch.object(companies, "discover_board", return_value={"retry": True}), \
             mock.patch.object(companies.store, "update_company", side_effect=lambda n, f: updates.append(f)):
            companies.discover_pending()
        self.assertNotIn("status", updates[0])


class SitemapBoardTests(unittest.TestCase):
    PAGE = ('<html><script type="application/ld+json">{"@context":"https://schema.org","@graph":[{"@type":"WebPage"},'
            '{"@type":"JobPosting","title":"Director, Software Engineering","datePosted":"2026-12-01","validThrough":"%s",'
            '"description":"&lt;p&gt;Lead the patient services platform.&lt;/p&gt;","hiringOrganization":{"name":"Sanofi"},'
            '"jobLocation":[{"address":{"addressLocality":"Cambridge","addressRegion":"MA","addressCountry":"US"}}]}]}</script></html>')

    def test_reads_job_posting_markup(self):
        from collector.shared.job_boards import SitemapProvider
        p = SitemapProvider()
        posting = p.job_posting(self.PAGE % "2099-01-01")
        job = p.normalize("Sanofi", [{**posting, "_url": "https://jobs.sanofi.com/en/job/cambridge/director-software-engineering/1"}])[0]
        self.assertEqual((job["title"], job["location"], job["posted_at"]), ("Director, Software Engineering", "Cambridge, MA, US", "2026-12-01T00:00:00Z"))
        self.assertEqual(job["description_text"], "Lead the patient services platform.")
        self.assertEqual(job["_employer"], "Sanofi")

    def test_only_leadership_pages_read_and_expired_skipped(self):
        from unittest import mock
        from collector.shared.job_boards import SitemapProvider
        p = SitemapProvider()
        sitemap = ("<urlset><url><loc>https://jobs.x.com/en/job/nyc/director-data-engineering/1</loc></url>"
                   "<url><loc>https://jobs.x.com/en/job/nyc/sales-associate/2</loc></url>"
                   "<url><loc>https://jobs.x.com/en/job/nyc/vice-president-it/3</loc></url>"
                   "<url><loc>https://jobs.x.com/en/about-us</loc></url></urlset>")
        pages = {"https://jobs.x.com/sitemap.xml": sitemap,
                 "https://jobs.x.com/en/job/nyc/director-data-engineering/1": self.PAGE % "2099-01-01",
                 "https://jobs.x.com/en/job/nyc/vice-president-it/3": self.PAGE % "2020-01-01"}
        fetched = []
        def get(url):
            fetched.append(url)
            return mock.Mock(text=pages[url]) if url in pages else None
        with mock.patch.object(p, "_get", side_effect=get), mock.patch("time.sleep"):
            jobs = p.fetch_raw_jobs("https://jobs.x.com/sitemap.xml")
        self.assertEqual([j["_url"] for j in jobs], ["https://jobs.x.com/en/job/nyc/director-data-engineering/1"])
        self.assertNotIn("https://jobs.x.com/en/job/nyc/sales-associate/2", fetched)

    def test_employer_must_be_the_company(self):
        from collector.boards import employer_matches
        self.assertTrue(employer_matches("Sanofi", "Sanofi"))
        self.assertTrue(employer_matches("Johnson & Johnson Inc.", "Johnson & Johnson"))
        self.assertTrue(employer_matches("Continental AG", "Continental"))
        self.assertFalse(employer_matches("Randstad", "Sanofi"))
        self.assertFalse(employer_matches("", "Sanofi"))


class StatementRunTests(unittest.TestCase):
    """statements.run with every source stubbed: one article per leader, one quote in it."""

    def _run(self, people, ai_cap=None, fail_on=None, **kw):
        from collector import statements
        from collector.shared import llm_client, llm_policy
        batches, calls = [], {"n": 0}
        page = mock.Mock(text="page")

        def body(_html):
            return " ".join(f'"{p["name"]} words that are long enough to count as a real public quote here," said {p["name"]}.'
                            for p in people)

        def bing(name, company):
            if name == fail_on:
                raise KeyboardInterrupt  # the workflow being cancelled
            return [{"title": "t", "url": f"https://n.example/{name}", "published": statements.datetime.now(
                statements.timezone.utc).isoformat(), "source_type": "news"}]

        def ai(*_a):
            calls["n"] += 1
            return None
        with mock.patch.multiple(statements, podcast_items=lambda: [], discover_feeds=lambda *_a, **_k: [], index_items=lambda *_a: [],
                                 candidate_articles=lambda *_a: [], gdelt_articles=lambda *_a: [], bing_news_articles=bing,
                                 get=lambda *_a, **_k: page, html_of=lambda r: r.text, article_text_from=body,
                                 PAUSE_BETWEEN_AI_CALLS=0), \
                mock.patch.object(statements.store, "upsert", side_effect=lambda t, r, on_conflict: batches.append(list(r)) or len(r)), \
                mock.patch.object(llm_policy, "llm_enabled", return_value=ai_cap is not None), \
                mock.patch.object(llm_client, "daily_cap", return_value=ai_cap or 0), \
                mock.patch.object(llm_client, "calls_today", side_effect=lambda: calls["n"]), \
                mock.patch("collector.shared.quotes._extract_real_quote", side_effect=ai), \
                (mock.patch.object(statements, "press_quotes", return_value=[]) if ai_cap is not None else mock.MagicMock()):
            try:
                report = statements.run(people, {}, **kw)
            except KeyboardInterrupt:
                report = None
        return report, batches, calls["n"]

    PEOPLE = [{"name": f"Person Name{c}", "company": f"Co{c}"} for c in "abcdef"]

    def test_cancelled_run_keeps_what_it_found(self):
        recent = {p["name"] for p in self.PEOPLE if p["name"] != "Person Namea"}  # a goes first
        report, batches, _ = self._run(self.PEOPLE[:2], fail_on="Person Nameb", recent_leaders=recent)
        self.assertIsNone(report)
        self.assertEqual([r["leader_name"] for b in batches for r in b], ["Person Namea"])

    def test_full_run_saves_everyone_once(self):
        report, batches, _ = self._run(self.PEOPLE)
        self.assertEqual(sorted(r["leader_name"] for b in batches for r in b), [p["name"] for p in self.PEOPLE])
        self.assertEqual((report["stored"], report["statements_found"], report["stopped_early"]), (6, 6, ""))

    def test_stops_when_ai_calls_are_used(self):
        report, _, calls = self._run(self.PEOPLE, ai_cap=2)
        self.assertEqual((calls, report["leaders_checked"], report["stopped_early"]), (2, 2, "AI calls used up"))

    def test_time_limit_ends_the_run_normally(self):
        report, _, _ = self._run(self.PEOPLE, minutes=-1)
        self.assertEqual((report["leaders_checked"], report["stopped_early"]), (0, "time limit"))

    def test_no_searching_once_the_article_limit_is_reached(self):
        report, _, _ = self._run(self.PEOPLE, max_articles=2)
        self.assertEqual((report["articles_read"], report["bing_queries"]), (2, 2))


class LeaderBatchTests(unittest.TestCase):
    def test_batch_keeps_top_hirers_and_varies_the_rest(self):
        from collector import leaders
        companies = [{"name": f"C{i}", "domain": "x.example"} for i in range(200)]
        urls = {f"C{i}": ["u"] * (200 - i) for i in range(200)}
        batches = []
        for _ in range(2):
            seen = []
            with mock.patch.object(leaders, "company_domain", side_effect=lambda c, u: seen.append(c["name"]) or ""):
                report = leaders.run(companies, {"C0": ["Known Person"]}, urls, dry_run=True, max_companies=30)
            self.assertEqual(report["companies_scanned"], 30)
            batches.append(seen)
        self.assertNotIn("C0", batches[0])
        self.assertEqual(batches[0][:10], batches[1][:10])
        self.assertNotEqual(set(batches[0]), set(batches[1]))


class StoreSafetyTests(unittest.TestCase):
    def test_statements_unique_per_link_and_words(self):
        from collector.statements import unique_statements
        r = lambda name, url, text: {"leader_name": name, "source_url": url, "text": text}
        rows = [r("Greg Brockman", "https://cnbc.com/a", "First quote here."), r("Greg Brockman", "https://cnbc.com/a", "Second quote."),
                r("Sean Lie", "https://yahoo.com/x", "Every new generation of models changes the shape of inference"),
                r("Sean Lie", "https://msn.com/y", "Every new generation of models changes the shape of inference"),
                r("Sean Lie", "https://tnw.com/z", "Disaggregated solutions let us deliver faster inference.")]
        out = unique_statements(rows)
        self.assertEqual([(x["leader_name"], x["source_url"]) for x in out],
                         [("Greg Brockman", "https://cnbc.com/a"), ("Sean Lie", "https://yahoo.com/x"), ("Sean Lie", "https://tnw.com/z")])

    def test_ai_stops_after_groq_daily_limit(self):
        from unittest import mock
        from collector.shared import llm_client
        resp = mock.Mock(status_code=429, text='{"error":{"message":"Rate limit reached ... requests per day (RPD): Limit 100"}}')
        with mock.patch.object(llm_client, "llm_enabled", return_value=True), \
             mock.patch.object(llm_client.requests, "post", return_value=resp) as post, \
             mock.patch.dict(llm_client._usage, {"day": "", "calls": 0}):
            self.assertIsNone(llm_client.chat("quotes", [{"role": "user", "content": "x"}]))
            self.assertIsNone(llm_client.chat("quotes", [{"role": "user", "content": "y"}]))
        self.assertEqual(post.call_count, 1)

    def test_greenhouse_office_fallback_and_public_page_enrichment(self):
        from collector.shared.job_boards import GreenhouseProvider, parse_public_posting_page
        gh = GreenhouseProvider().normalize("Stripe", [{
            "id": 1, "title": "Engineering Manager, Dashboard",
            "location": {"name": "N/A"},
            "offices": [{"name": "US"}],
            "content": "<p>Lead agents.</p>",
            "absolute_url": "https://stripe.com/jobs/search?gh_jid=1",
        }])[0]
        self.assertEqual(gh["location"], "US")

        stripe_html = """<html><body>
        <div>Office locations New York, Seattle, South San Francisco HQ Employment type Full time</div>
        <p>The annual US base salary range for this role is $236,000 - $354,000.</p>
        </body></html>"""
        parsed = parse_public_posting_page(stripe_html)
        self.assertEqual(parsed["comp_range"], {"min": 236000, "max": 354000, "currency": "USD"})
        self.assertIn("New York", parsed["location"])
        self.assertIn("Seattle", parsed["location"])
