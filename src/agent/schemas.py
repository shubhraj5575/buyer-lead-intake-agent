"""Typed data structures shared across the agent.

Design note — PII firewall:
    `owner_name` and `owner_phone` exist in the source CSV but are *deliberately*
    never loaded into the `Listing` model below. The agent's working set therefore
    has no structural ability to leak owner contact details into an LLM prompt or a
    Lead Brief. This is the first of three PII defences (firewall here, intent
    screening in tools/safety.py, output scrubbing in tools/brief.py).
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any, Optional


# --------------------------------------------------------------------------- #
# Listing (MLS)                                                                #
# --------------------------------------------------------------------------- #
@dataclass
class Listing:
    listing_id: str
    mls_number: str
    address: str
    neighborhood: str
    city: str
    zip_code: str
    price: Optional[float]
    bedrooms: Optional[int]
    bathrooms: Optional[float]
    sqft: Optional[int]
    year_built: Optional[int]
    property_type: str
    listing_status: str
    date_listed: Optional[str]          # normalised to ISO YYYY-MM-DD
    days_on_market: Optional[int]
    description: str
    features: list[str] = field(default_factory=list)
    data_flags: list[str] = field(default_factory=list)

    def public_dict(self) -> dict[str, Any]:
        """A brief-safe view of the listing (no owner PII ever lived here)."""
        return {
            "listing_id": self.listing_id,
            "mls_number": self.mls_number,
            "address": self.address,
            "neighborhood": self.neighborhood,
            "city": self.city,
            "price": self.price,
            "bedrooms": self.bedrooms,
            "bathrooms": self.bathrooms,
            "sqft": self.sqft,
            "year_built": self.year_built,
            "property_type": self.property_type,
            "listing_status": self.listing_status,
            "date_listed": self.date_listed,
            "days_on_market": self.days_on_market,
            "features": self.features,
        }


# --------------------------------------------------------------------------- #
# Buyer needs (output of the extract tool)                                     #
# --------------------------------------------------------------------------- #
@dataclass
class BuyerNeeds:
    locations: list[str] = field(default_factory=list)
    budget_target: Optional[float] = None
    budget_max: Optional[float] = None          # includes any stated stretch
    beds_min: Optional[int] = None
    beds_max: Optional[int] = None
    baths_min: Optional[float] = None
    property_types: list[str] = field(default_factory=list)
    must_have_features: list[str] = field(default_factory=list)
    nice_to_have_features: list[str] = field(default_factory=list)
    # Needs the buyer expressed that the MLS has no structured field for
    # (e.g. "city view", "elevator", "good schools"). Surfaced as data gaps.
    unsupported_needs: list[str] = field(default_factory=list)
    intent: str = "standard"                    # standard|specific_listing|investment|too_vague
    referenced_address: Optional[str] = None
    timeline: Optional[str] = None
    urgency: Optional[str] = None
    special_considerations: list[str] = field(default_factory=list)
    sentiment: Optional[str] = None
    confidence: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# --------------------------------------------------------------------------- #
# Matching                                                                     #
# --------------------------------------------------------------------------- #
@dataclass
class CriterionScore:
    name: str
    score: float        # 0..1 (how well this listing meets the criterion)
    weight: float       # relative importance
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Candidate:
    listing: Listing
    total_score: float
    criteria: list[CriterionScore] = field(default_factory=list)
    match_reasons: list[str] = field(default_factory=list)
    caveats: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "listing": self.listing.public_dict(),
            "total_score": round(self.total_score, 3),
            "match_reasons": self.match_reasons,
            "caveats": self.caveats,
            "criteria": [c.to_dict() for c in self.criteria],
        }


# --------------------------------------------------------------------------- #
# Flags + Brief                                                                #
# --------------------------------------------------------------------------- #
@dataclass
class Flag:
    level: str          # info | caution | critical
    category: str       # safety | budget | data_gap | needs_human | clarification | availability
    message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class LeadBrief:
    lead_id: str
    received_at: str
    channel: str
    buyer_name: str
    buyer_contact: dict[str, str]
    buyer_summary: str
    structured_criteria: dict[str, Any]
    recommended_properties: list[dict[str, Any]]
    clarifying_questions: list[str]
    before_you_reach_out: list[str]
    suggested_next_action: str
    flags: list[Flag]
    confidence: float
    generated_by: str

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["flags"] = [f.to_dict() if isinstance(f, Flag) else f for f in self.flags]
        return d


# --------------------------------------------------------------------------- #
# Reasoning trace                                                              #
# --------------------------------------------------------------------------- #
@dataclass
class TraceStep:
    step: int
    tool: str
    thought: str
    tool_input: dict[str, Any]
    output_summary: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class AgentTrace:
    lead_id: str
    steps: list[TraceStep] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)

    def add(self, tool: str, thought: str, tool_input: dict, output_summary: str) -> None:
        self.steps.append(
            TraceStep(len(self.steps) + 1, tool, thought, tool_input, output_summary)
        )

    def decide(self, decision: str) -> None:
        self.decisions.append(decision)

    def to_dict(self) -> dict[str, Any]:
        return {
            "lead_id": self.lead_id,
            "decisions": self.decisions,
            "steps": [s.to_dict() for s in self.steps],
        }
