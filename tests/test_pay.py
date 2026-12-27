"""Pay is stored in the posting's own currency, never as if it were US dollars."""
import unittest
from unittest import mock

from collector.shared import db, job_boards, pay


class PayTests(unittest.TestCase):
    def _stored(self, job):
        with mock.patch.object(db, "_upsert_bulk", return_value=1) as write:
            db.record_job_postings_bulk("Acme", [job])
        return write.call_args[0][1][0]

    def test_dollars_go_in_the_columns(self):
        row = self._stored({"description_text": "Great team.", "comp_range": {"min": 180000, "max": 220000, "currency": "USD"}})
        self.assertEqual((row["comp_min"], row["comp_max"], row["description_excerpt"]), (180000, 220000, "Great team."))

    def test_other_currencies_stay_in_the_text(self):
        text = "x" * 3000 + " Pay: £80,000 - £100,000"
        row = self._stored({"description_text": text, "comp_range": job_boards.extract_comp_range(text)})
        self.assertIsNone(row["comp_min"])
        self.assertEqual(pay.parse_range(row["description_excerpt"]), {"min": 80000, "max": 100000, "currency": "GBP"})

    def test_no_pay(self):
        row = self._stored({"description_text": None})
        self.assertEqual((row["comp_min"], row["description_excerpt"]), (None, ""))

    def test_structured_pay_page(self):
        page = ('<script type="application/ld+json">{"@type":"JobPosting","title":"EM","baseSalary":{"currency":"%s",'
                '"value":{"minValue":150000,"maxValue":180000,"unitText":"YEAR"}}}</script>')
        with mock.patch.object(job_boards.SitemapProvider, "_location", return_value=""):
            found = [job_boards.parse_public_posting_page(page % c).get("comp_range") for c in ("CAD", "USD", "")]
        self.assertEqual([c and c["currency"] for c in found], ["CAD", "USD", None])


if __name__ == "__main__":
    unittest.main()
