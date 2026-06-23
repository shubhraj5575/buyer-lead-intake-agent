"""Matching-engine tests — grounding, the impossible-budget case, lookups."""
import unittest

import _bootstrap
from src.agent.data_quality import load_listings
from src.agent.schemas import BuyerNeeds
from src.agent.tools.mls import search_listings, get_listing


class TestMatcher(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.listings, _, _ = load_listings(_bootstrap.MLS_CSV)

    def test_lead003_impossible_budget_yields_nothing(self):
        # 4BR + pool + ocean view in Brickell/Downtown for $250K (floor is $320K).
        needs = BuyerNeeds(locations=["Brickell", "Downtown Miami"], budget_max=250_000,
                           beds_min=4, must_have_features=["pool", "ocean view"],
                           intent="standard")
        for relax in range(8):  # even fully relaxed
            res = search_listings(needs, self.listings, relax_level=relax)
            self.assertEqual(len(res.candidates), 0, f"relax={relax}")

    def test_outlier_never_recommended(self):
        # Wide-open search must never surface the quarantined $250M listing.
        needs = BuyerNeeds(budget_max=300_000_000, intent="standard")
        res = search_listings(needs, self.listings, relax_level=0, top_k=50)
        ids = {c.listing.listing_id for c in res.candidates}
        self.assertNotIn("MLS-100101", ids)

    def test_matches_respect_budget(self):
        needs = BuyerNeeds(locations=["Coral Gables"], budget_max=2_000_000,
                           beds_min=4, must_have_features=["pool"], intent="standard")
        res = search_listings(needs, self.listings, relax_level=0)
        self.assertTrue(res.candidates)
        for c in res.candidates:
            self.assertLessEqual(c.listing.price, 2_000_000)
            self.assertGreaterEqual(c.listing.bedrooms, 4)
            self.assertIn("pool", [f.lower() for f in c.listing.features])

    def test_relaxation_recorded(self):
        # A search that needs relaxing should report which constraints it loosened.
        needs = BuyerNeeds(locations=["Brickell"], budget_max=250_000, beds_min=4,
                           must_have_features=["pool", "ocean view"], intent="standard")
        res = search_listings(needs, self.listings, relax_level=3)
        self.assertEqual(len(res.relaxations_applied), 3)

    def test_get_listing_finds_referenced_address(self):
        lst = get_listing("1820 Bay Road", self.listings)
        self.assertIsNotNone(lst)
        self.assertIn("1820 Bay Road", lst.address)
        self.assertEqual(lst.price, 1_250_000)

    def test_get_listing_missing_returns_none(self):
        self.assertIsNone(get_listing("9999 Nonexistent Parkway", self.listings))


if __name__ == "__main__":
    unittest.main()
