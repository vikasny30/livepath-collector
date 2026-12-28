"""Tests for collector/directors.py (non-LinkedIn Director of Engineering collection)."""
import unittest
from unittest import mock

from collector import directors


class DirectorExtractionTests(unittest.TestCase):
    def test_extracts_director_with_area_from_engineering_blog_bio(self):
        text = (
            "By Maya Lin, Director of Engineering, Storage at Stripe. "
            "Today we are sharing how our object storage control plane scales."
        )
        found = directors.extract_directors_from_text(text, "Stripe")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["name"], "Maya Lin")
        self.assertEqual(found[0]["title"], "Director of Engineering, Storage")
        self.assertEqual(found[0]["focus"], "Storage")

    def test_extracts_senior_director_of_ai_engineering(self):
        text = "In this post, Carlos Rivera is a Senior Director of AI Engineering leading inference."
        found = directors.extract_directors_from_text(text, "Cohere")
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["name"], "Carlos Rivera")
        self.assertEqual(found[0]["title"], "Senior Director of AI Engineering")

    def test_rejects_former_directors_and_non_engineering_directors(self):
        text = (
            "Elena Vance, former Director of Engineering at Stripe, joined us. "
            "Also speaking: Jordan Lee, Creative Director at Stripe, and "
            "Sam Patel, Director of Product Management at Stripe."
        )
        self.assertEqual(directors.extract_directors_from_text(text, "Stripe"), [])

    def test_podcast_extraction_requires_company_match_near_title(self):
        episodes = [
            {
                "title": "Scaling Inference with Priya Nair",
                "url": "https://podcast.example/ep42",
                "published": "2026-11-15T00:00:00Z",
                "notes": "Guest Priya Nair, Director of Engineering, Inference at Databricks joins us to talk about GPU serving.",
                "text": "",
            },
            {
                "title": "Old episode",
                "url": "https://podcast.example/ep1",
                "published": "2021-01-01T00:00:00Z",
                "notes": "Guest Alex Kim, Director of Engineering at Databricks.",
                "text": "",
            },
        ]
        rows = directors.scan_podcasts(["Databricks", "Stripe"], episodes=episodes)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["company"], "Databricks")
        self.assertEqual(rows[0]["name"], "Priya Nair")
        self.assertEqual(rows[0]["title"], "Director of Engineering, Inference")
        self.assertEqual(rows[0]["source"], "https://podcast.example/ep42")

    def test_run_skips_already_known_leaders_and_upserts_new_directors(self):
        companies = [{"name": "Databricks", "domain": "databricks.com"}]
        blog_rows = [
            {"company": "Databricks", "name": "Priya Nair", "title": "Director of Engineering, Inference",
             "focus": "Inference", "source": "https://databricks.com/blog/inference"},
            {"company": "Databricks", "name": "Existing Exec", "title": "Director of Engineering",
             "focus": None, "source": "https://databricks.com/blog/old"},
        ]
        upserted = []
        with mock.patch.object(directors, "scan_company_blog", return_value=blog_rows), \
                mock.patch.object(directors, "scan_podcasts", return_value=[]), \
                mock.patch.object(directors.leaders_mod, "bluesky_handle", return_value=None), \
                mock.patch.object(directors.store, "upsert", side_effect=lambda t, r, on_conflict=None: upserted.extend(r)):
            res = directors.run(companies, {"Databricks": ["Existing Exec"]}, dry_run=False)
        self.assertEqual(res["directors_found"], 1)
        self.assertEqual(len(upserted), 1)
        self.assertEqual(upserted[0]["name"], "Priya Nair")
        self.assertEqual(upserted[0]["source"], "https://databricks.com/blog/inference")


class RuleBasedLeaderExtractionTests(unittest.TestCase):
    def test_extracts_executives_from_leadership_page_without_groq(self):
        from collector import leaders
        page_text = (
            "Executive Leadership\n"
            "Jane Doe, Chief Technology Officer\n"
            "Marcus Vance — Chief Risk Officer\n"
            "Elena Gomez, General Counsel\n"
            "Former Chief Financial Officer Bob Smith left in 2022."
        )
        found = leaders.extract_leaders_rules(page_text)
        names = [p["name"] for p in found]
        self.assertEqual(names, ["Jane Doe", "Marcus Vance", "Elena Gomez"])
        self.assertNotIn("Bob Smith", names)


class LeadersFromPageTests(unittest.TestCase):
    CARD = "<div class=card><h3>{}</h3><p>{}</p></div>"

    def _page(self, *people):
        return "<main>" + "".join(self.CARD.format(*p) for p in people) + "</main>"

    def _names(self, html, company="Acme"):
        from collector import leaders
        return [(p["name"], p["title"]) for p in leaders.leaders_from_html(html, company)]

    def test_technology_leaders_first(self):
        html = self._page(("Mina Mitry", "Co-Founder & CEO"), ("Diederik van Liere", "Chief Technology Officer"),
                          ("Ray O\u2019Brien", "Chief Financial Officer"))
        self.assertEqual(self._names(html)[0], ("Diederik van Liere", "Chief Technology Officer"))
        self.assertEqual(len(self._names(html)), 3)

    def test_flat_list_uses_the_heading_above(self):
        html = ("<div><h3>Ann Lee</h3><p>CEO</p><h3>Bo Chan</h3><p>Chief Technology Officer</p>"
                "<h3>Cy Diaz</h3><p>VP, Product</p></div>")
        self.assertEqual(self._names(html), [("Bo Chan", "Chief Technology Officer"), ("Cy Diaz", "VP, Product")])

    def test_unclear_pairing_is_skipped(self):
        # No headings and one shared parent: the title could belong to either neighbour.
        html = "<div>" + "".join(f"<p>{x}</p>" for x in ("Chief Technology Officer", "Ann Lee", "Chief Product Officer",
                                                          "Bo Chan", "Chief Risk Officer", "Cy Diaz")) + "</div>"
        self.assertEqual(self._names(html), [])

    def test_people_from_other_companies_are_skipped(self):
        html = self._page(("Ann Lee", "Chief Product Officer, Chime"), ("Bo Chan", "CTO at Sauce Labs"),
                          ("Cy Diaz", "Co-Founder & CTO, Acme"), ("Di Evans", "Former VP Engineering"), ("Ed Fox", "Non-Executive Director & Co-Founder"))
        self.assertEqual(self._names(html), [("Cy Diaz", "Co-Founder & CTO, Acme")])

    def test_customer_quotes_are_not_the_team(self):
        quote = "<div><p>\u201cThis product changed how our whole team ships software.\u201d</p><h4>{}</h4><p>VP Engineering</p></div>"
        self.assertEqual(self._names("".join(quote.format(n) for n in ("Ann Lee", "Bo Chan", "Cy Diaz"))), [])

    def test_country_domains(self):
        from collector import leaders
        self.assertEqual(leaders.registrable("www.oaknorth.co.uk"), "oaknorth.co.uk")
        self.assertEqual(leaders.registrable("jobs.acme.com"), "acme.com")

    def test_leaves_ai_calls_for_the_quotes_step(self):
        from collector import leaders
        from collector.shared import llm_client
        used = []
        page = {"url": "https://a.example/about", "text": "Our CTO", "html": "<p>Our CTO</p>"}
        with mock.patch.object(leaders, "company_domain", return_value="a.example"), \
                mock.patch.object(leaders, "leadership_page", return_value=page), \
                mock.patch.object(leaders.time, "sleep"), \
                mock.patch.object(llm_client, "calls_today", side_effect=lambda: 7 + len(used)), \
                mock.patch.object(llm_client, "chat", side_effect=lambda *a, **k: used.append(1) or "{}"):
            leaders.run([{"name": f"C{i}"} for i in range(30)], {}, {}, dry_run=True)
        self.assertEqual(len(used), leaders.MAX_AI_CALLS)

    def test_new_companies_are_scanned_first(self):
        from collector import leaders
        now = leaders.store.now_iso()
        companies = [{"name": f"Old{i}", "created_at": "2026-01-01"} for i in range(50)] + [{"name": "New", "created_at": now}]
        order = []
        with mock.patch.object(leaders, "company_domain", side_effect=lambda c, u: order.append(c["name"]) or ""):
            leaders.run(companies, {"Old0": ["Directors Dave Wessinger"]}, {}, dry_run=True, max_companies=9)
        self.assertEqual(order[0], "New")


class PublicationNameTests(unittest.TestCase):
    def test_newspaper_is_not_a_person(self):
        from collector.directors import _valid_name
        self.assertFalse(_valid_name("Die Zeit"))
        self.assertTrue(_valid_name("Ron Drongowski"))


if __name__ == "__main__":
    unittest.main()
