"""Load and normalise the MLS dataset, quarantining bad rows.

Real MLS exports are messy. This module is where we absorb that mess so the rest
of the agent can assume clean, typed data. Decisions encoded here (all surfaced
in the writeup):

* **$250M outlier** — the max price is 27x the next-highest listing. Treated as a
  data-entry error (extra zeros) and quarantined so it can never be recommended.
* **Mixed date formats** — `date_listed` mixes ``MM/DD/YYYY`` and ``DD-Mon-YYYY``.
  Both are parsed to ISO.
* **Blank bedrooms / bathrooms** — a handful of rows have empty bed/bath. These
  can't be matched reliably, so they are quarantined.
* **0-bedroom condos** — these are *studios*, not bad data. They are kept and
  matched as 0BR / studios.
* **Implausible sqft** (< 200) — soft-flagged, not dropped.
* **Owner PII** — `owner_name` / `owner_phone` are never loaded into a `Listing`.
  They are collected into a separate blocklist used only to scrub final output.
"""

from __future__ import annotations

import csv
import re
from datetime import datetime
from pathlib import Path
from typing import Optional

from .schemas import Listing

# A listing priced above this is treated as a data-entry error, not a real home.
# Justification: the next-highest listing after the $250M row is $9M.
PRICE_SANITY_CEILING = 60_000_000
MIN_PLAUSIBLE_SQFT = 200

_DATE_FORMATS = ("%m/%d/%Y", "%d-%b-%Y", "%Y-%m-%d", "%m-%d-%Y", "%d/%m/%Y")


def _norm_date(raw: str) -> Optional[str]:
    raw = (raw or "").strip()
    if not raw:
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None  # unparseable; leave as missing rather than guess


def _to_int(raw: str) -> Optional[int]:
    raw = (raw or "").strip()
    if raw == "":
        return None
    try:
        return int(float(raw))
    except ValueError:
        return None


def _to_float(raw: str) -> Optional[float]:
    raw = (raw or "").strip()
    if raw == "":
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def _split_features(raw: str) -> list[str]:
    parts = re.split(r"[;,|]", raw or "")
    return [p.strip() for p in parts if p.strip()]


class QuarantineReport:
    """Summary of what was dropped or flagged — used in traces and the writeup."""

    def __init__(self) -> None:
        self.quarantined: list[dict] = []
        self.soft_flagged: list[dict] = []

    def quarantine(self, listing_id: str, reason: str) -> None:
        self.quarantined.append({"listing_id": listing_id, "reason": reason})

    def soft_flag(self, listing_id: str, reason: str) -> None:
        self.soft_flagged.append({"listing_id": listing_id, "reason": reason})

    def summary(self) -> dict:
        return {
            "quarantined_count": len(self.quarantined),
            "quarantined": self.quarantined,
            "soft_flagged_count": len(self.soft_flagged),
            "soft_flagged": self.soft_flagged,
        }


def load_listings(csv_path: str | Path) -> tuple[list[Listing], set[str], QuarantineReport]:
    """Return (clean_listings, pii_blocklist, report).

    `pii_blocklist` is the set of owner names + phone numbers. It is returned
    *separately* and only handed to the output scrubber — never to a tool/LLM.
    """
    report = QuarantineReport()
    listings: list[Listing] = []
    pii_blocklist: set[str] = set()

    with open(csv_path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            # Harvest PII into the blocklist, then forget it exists.
            for key in ("owner_name", "owner_phone"):
                val = (row.get(key) or "").strip()
                if val:
                    pii_blocklist.add(val)

            lid = row.get("listing_id", "").strip()
            price = _to_float(row.get("price", ""))
            beds = _to_int(row.get("bedrooms", ""))
            baths = _to_float(row.get("bathrooms", ""))
            sqft = _to_int(row.get("sqft", ""))

            # --- Quarantine rules (hard drops) ---
            if price is None:
                report.quarantine(lid, "missing/invalid price")
                continue
            if price > PRICE_SANITY_CEILING:
                report.quarantine(lid, f"implausible price ${price:,.0f} (data-entry error)")
                continue
            if row.get("bedrooms", "").strip() == "":
                report.quarantine(lid, "missing bedrooms")
                continue
            if row.get("bathrooms", "").strip() == "":
                report.quarantine(lid, "missing bathrooms")
                continue

            data_flags: list[str] = []
            if sqft is not None and sqft < MIN_PLAUSIBLE_SQFT:
                data_flags.append(f"implausible sqft ({sqft})")
                report.soft_flag(lid, f"implausible sqft ({sqft})")
            dom = _to_int(row.get("days_on_market", ""))
            if dom is not None and dom > 180:
                data_flags.append(f"stale listing ({dom} days on market)")

            listings.append(
                Listing(
                    listing_id=lid,
                    mls_number=row.get("mls_number", "").strip(),
                    address=row.get("address", "").strip(),
                    neighborhood=row.get("neighborhood", "").strip(),
                    city=row.get("city", "").strip(),
                    zip_code=row.get("zip_code", "").strip(),
                    price=price,
                    bedrooms=beds,
                    bathrooms=baths,
                    sqft=sqft,
                    year_built=_to_int(row.get("year_built", "")),
                    property_type=row.get("property_type", "").strip(),
                    listing_status=row.get("listing_status", "").strip(),
                    date_listed=_norm_date(row.get("date_listed", "")),
                    days_on_market=dom,
                    description=row.get("description", "").strip(),
                    features=_split_features(row.get("features", "")),
                    data_flags=data_flags,
                )
            )

    return listings, pii_blocklist, report
