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


class PublicationNameTests(unittest.TestCase):
    def test_newspaper_is_not_a_person(self):
        from collector.directors import _valid_name
        self.assertFalse(_valid_name("Die Zeit"))
        self.assertTrue(_valid_name("Ron Drongowski"))


if __name__ == "__main__":
    unittest.main()
