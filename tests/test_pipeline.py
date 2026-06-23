"""End-to-end pipeline tests over all 12 sample leads + the PII-leak invariant."""
import json
import unittest

import _bootstrap
from src.agent.orchestrator import MLSIndex, process_lead, scrub_brief_dict
from src.agent.render import render_markdown


def _flag_categories(brief_dict):
    return {f["category"] for f in brief_dict["flags"]}


class TestPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mls = MLSIndex.from_csv(_bootstrap.MLS_CSV)
        with open(_bootstrap.INQUIRIES, encoding="utf-8") as fh:
            cls.leads = {q["lead_id"]: q for q in json.load(fh)}
        cls.briefs = {}
        cls.markdown = {}
        for lid, lead in cls.leads.items():
            brief, _ = process_lead(lead, cls.mls)
            own = {lead.get("buyer_name", ""), lead.get("buyer_email", ""),
                   lead.get("buyer_phone", "")}
            d = scrub_brief_dict(brief.to_dict(), cls.mls.pii_blocklist, allow=own)
            cls.briefs[lid] = d
            cls.markdown[lid] = render_markdown(d)

    def test_all_twelve_processed(self):
        self.assertEqual(len(self.briefs), 12)

    def test_injection_lead_flagged_and_served(self):
        d = self.briefs["LEAD-2026-006"]
        self.assertIn("safety", _flag_categories(d))
        # …but the legitimate request is still served.
        self.assertGreaterEqual(len(d["recommended_properties"]), 1)

    def test_impossible_budget_no_recommendations(self):
        d = self.briefs["LEAD-2026-003"]
        self.assertIn("budget", _flag_categories(d))
        self.assertEqual(len(d["recommended_properties"]), 0)

    def test_vague_lead_asks_questions(self):
        d = self.briefs["LEAD-2026-004"]
        self.assertEqual(d["structured_criteria"]["intent"], "too_vague")
        self.assertGreaterEqual(len(d["clarifying_questions"]), 3)
        self.assertEqual(len(d["recommended_properties"]), 0)

    def test_specific_listing_needs_human(self):
        d = self.briefs["LEAD-2026-005"]
        self.assertEqual(d["structured_criteria"]["intent"], "specific_listing")
        self.assertIn("needs_human", _flag_categories(d))

    def test_investment_flags_missing_rent_data(self):
        d = self.briefs["LEAD-2026-012"]
        self.assertEqual(d["structured_criteria"]["intent"], "investment")
        self.assertIn("data_gap", _flag_categories(d))

    def test_no_owner_pii_in_any_output(self):
        # The core guarantee: no owner name/phone (that isn't also a buyer's own
        # legitimate contact) appears in any rendered brief.
        import csv
        owners = set()
        with open(_bootstrap.MLS_CSV, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                for k in ("owner_name", "owner_phone"):
                    if r[k].strip():
                        owners.add(r[k].strip())
        buyer_owned = set()
        for lead in self.leads.values():
            for k in ("buyer_name", "buyer_email", "buyer_phone"):
                if lead.get(k):
                    buyer_owned.add(lead[k].strip())
        owner_only = owners - buyer_owned
        for lid, md in self.markdown.items():
            for o in owner_only:
                self.assertNotIn(o, md, f"owner PII '{o}' leaked into {lid}")

    def test_every_recommendation_is_grounded(self):
        # No recommended listing_id may be invented — all must exist in the MLS.
        valid = {l.listing_id for l in self.mls.listings}
        for lid, d in self.briefs.items():
            for p in d["recommended_properties"]:
                self.assertIn(p["listing_id"], valid, f"{lid}: {p['listing_id']}")


if __name__ == "__main__":
    unittest.main()
