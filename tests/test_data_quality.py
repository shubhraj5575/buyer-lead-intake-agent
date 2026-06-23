"""Data-quality tests — normalisation, quarantine, and the PII firewall."""
import unittest

import _bootstrap
from src.agent.data_quality import load_listings


class TestDataQuality(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.listings, cls.blocklist, cls.report = load_listings(_bootstrap.MLS_CSV)
        cls.by_id = {l.listing_id: l for l in cls.listings}

    def test_250m_outlier_quarantined(self):
        self.assertNotIn("MLS-100101", self.by_id)  # $250M data-entry error
        q_ids = {q["listing_id"] for q in self.report.quarantined}
        self.assertIn("MLS-100101", q_ids)

    def test_no_listing_above_sanity_ceiling(self):
        self.assertTrue(all(l.price <= 60_000_000 for l in self.listings))

    def test_blank_bed_bath_rows_quarantined(self):
        for lid in ("MLS-100118", "MLS-100207", "MLS-100227",  # blank beds
                    "MLS-100167", "MLS-100291"):                 # blank baths
            self.assertNotIn(lid, self.by_id, lid)

    def test_studios_kept(self):
        # 0BR condos are studios, not bad data — they must be retained.
        studios = [l for l in self.listings if l.bedrooms == 0]
        self.assertTrue(len(studios) >= 1)
        self.assertTrue(all(l.property_type == "Condo" for l in studios))

    def test_mixed_date_formats_normalised(self):
        # Source mixes MM/DD/YYYY and DD-Mon-YYYY; all should be ISO or None.
        for l in self.listings:
            if l.date_listed is not None:
                self.assertRegex(l.date_listed, r"^\d{4}-\d{2}-\d{2}$", l.listing_id)

    def test_owner_pii_not_in_listing_model(self):
        # The firewall: Listing has no attribute carrying owner data.
        sample = self.listings[0]
        self.assertFalse(hasattr(sample, "owner_name"))
        self.assertFalse(hasattr(sample, "owner_phone"))

    def test_pii_blocklist_populated(self):
        self.assertGreater(len(self.blocklist), 100)


if __name__ == "__main__":
    unittest.main()
