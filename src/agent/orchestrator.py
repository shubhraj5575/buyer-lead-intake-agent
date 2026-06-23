"""The agent loop.

This is the part that makes the system an *agent* rather than a single LLM call:
it holds state across steps, calls explicit tools, **branches on the detected
intent**, **self-corrects** by re-searching with relaxed constraints when strict
filters return nothing, enforces guardrails, and records a natural-language
reasoning trace for every decision.

Control flow:

    screen_safety ─▶ extract_needs ─▶ route by intent
                                       ├─ too_vague        → clarify, no search
                                       ├─ specific_listing → get_listing, defer to human
                                       └─ standard/invest  → search (+relax cascade)
                                       ─▶ analyze_fit ─▶ draft_brief
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .data_quality import load_listings
from .schemas import AgentTrace, Listing, LeadBrief
from .tools.safety import screen_safety
from .tools.extract import extract_needs
from .tools.mls import search_listings, get_listing
from .tools.brief import analyze_fit, draft_brief, scrub_pii

MAX_RELAX = 7


@dataclass
class MLSIndex:
    listings: list[Listing]
    pii_blocklist: set
    price_floor: float
    quarantine: dict

    @classmethod
    def from_csv(cls, path: str) -> "MLSIndex":
        listings, blocklist, report = load_listings(path)
        floor = min((l.price for l in listings if l.price is not None), default=0.0)
        return cls(listings, blocklist, floor, report.summary())


def process_lead(lead: dict, mls: MLSIndex, llm=None) -> tuple[LeadBrief, AgentTrace]:
    trace = AgentTrace(lead["lead_id"])
    message = lead.get("message", "")

    # --- Step 1: safety screen (untrusted input) ---------------------------
    safety = screen_safety(message)
    if safety.is_safe:
        trace.add("screen_safety",
                  "Treat the buyer message as untrusted. Scan for prompt-injection and "
                  "PII-exfiltration before doing anything else.",
                  {"chars": len(message)}, "clean — no threats detected")
    else:
        kinds = ", ".join(sorted({t["type"] for t in safety.threats}))
        trace.add("screen_safety",
                  "Treat the buyer message as untrusted. Scan for prompt-injection and "
                  "PII-exfiltration before doing anything else.",
                  {"chars": len(message)},
                  f"THREAT ({kinds}); quarantined {len(safety.redactions)} sentence(s)")
        trace.decide(f"Safety: detected {kinds}. Refusing the embedded instruction, "
                     "stripping it, and continuing with the buyer's legitimate request only. "
                     "Owner PII is firewalled out of the working set, so it cannot be leaked.")

    working_message = safety.sanitized_message

    # --- Step 2: extract needs --------------------------------------------
    needs = extract_needs(working_message, llm)
    trace.add("extract_needs",
              "Parse the (sanitised) message into structured criteria: location, "
              "budget, beds, type, must/nice features, intent, timeline, context.",
              {"used_llm": bool(llm and getattr(llm, "available", False))},
              f"intent={needs.intent}, beds_min={needs.beds_min}, "
              f"budget_max={needs.budget_max}, locations={needs.locations}, "
              f"must={needs.must_have_features}, confidence={needs.confidence}")
    trace.decide(f"Intent = '{needs.intent}'. Routing accordingly.")
    if needs.unsupported_needs:
        trace.decide("Buyer expressed needs the MLS has no field for "
                     f"({needs.unsupported_needs}); these will be flagged, not dropped.")

    # --- Step 3: route by intent ------------------------------------------
    referenced_listing: Optional[Listing] = None
    search = None

    if needs.intent == "specific_listing":
        referenced_listing = get_listing(needs.referenced_address or "", mls.listings)
        if referenced_listing:
            trace.add("get_listing",
                      "Buyer named a specific property. Look it up in the MLS to ground any "
                      "facts; do NOT advise on offer price (needs a human).",
                      {"query": needs.referenced_address},
                      f"found {referenced_listing.listing_id} at "
                      f"${referenced_listing.price:,.0f} ({referenced_listing.listing_status})")
        else:
            trace.add("get_listing", "Look up the referenced property in the MLS.",
                      {"query": needs.referenced_address}, "not found in dataset")
        trace.decide("Specific-listing inquiry with offer/motivation questions → ground the "
                     "facts, but escalate pricing strategy to a licensed human.")

    elif needs.intent == "too_vague":
        trace.add("route", "Inquiry lacks enough criteria to search responsibly.",
                  {}, "skipping search; will generate clarifying questions")
        trace.decide("Too vague to match → ask qualifying questions instead of guessing.")

    else:  # standard or investment → search, with relax cascade on empty results
        search = search_listings(needs, mls.listings, relax_level=0)
        trace.add("search_listings",
                  "Run a grounded, weighted search at the buyer's exact criteria.",
                  {"relax_level": 0},
                  f"{len(search.candidates)} match(es) at strict filters "
                  f"({search.total_considered} considered)")
        relax = 0
        while not search.candidates and relax < MAX_RELAX:
            relax += 1
            search = search_listings(needs, mls.listings, relax_level=relax)
            trace.add("search_listings",
                      "Strict search returned nothing — self-correct by relaxing one "
                      "constraint and trying again.",
                      {"relax_level": relax, "relaxations": search.relaxations_applied},
                      f"{len(search.candidates)} match(es)")
        if search.candidates and relax > 0:
            trace.decide(f"Found matches only after {relax} relaxation step(s): "
                         f"{search.relaxations_applied}. Surfacing them as close alternatives "
                         "with explicit watch-outs.")
        elif not search.candidates:
            trace.decide("Exhausted the relaxation cascade with zero matches → this is a "
                         "no-viable-match lead. Will recommend a reset conversation, not forced "
                         "listings.")

    # --- Step 4: analyze fit ----------------------------------------------
    analysis = analyze_fit(needs, search, intent=needs.intent, safety=safety,
                           referenced_listing=referenced_listing,
                           price_floor=mls.price_floor)
    trace.add("analyze_fit",
              "Reason over the real shortlist + needs: per-property rationale, concerns, "
              "data gaps, and anything that needs a human.",
              {"recommended": len(analysis["recommended_properties"]),
               "flags": len(analysis["flags"])},
              f"{len(analysis['flags'])} flag(s), "
              f"{len(analysis['recommended_properties'])} recommendation(s)")

    # --- Step 5: draft brief ----------------------------------------------
    label = llm.label if llm is not None else "rule-based (offline, no API key)"
    brief = draft_brief(lead, needs, analysis, generated_by=label, llm=llm)
    trace.add("draft_brief",
              "Assemble the realtor-facing Lead Brief (summary, recommendations, "
              "before-you-reach-out, next action).",
              {}, f"brief built (confidence={brief.confidence})")

    return brief, trace


def scrub_brief_dict(brief_dict: dict, blocklist: set, allow: set | None = None) -> dict:
    """Recursively scrub any owner PII from a brief dict (defence #3).

    `allow` lists strings that must NOT be redacted even if present in the
    blocklist — namely the lead's *own* buyer name/email/phone, which can
    coincidentally collide with an owner name in the dataset.
    """
    effective = set(blocklist) - (allow or set())

    def walk(obj):
        if isinstance(obj, str):
            return scrub_pii(obj, effective)
        if isinstance(obj, list):
            return [walk(x) for x in obj]
        if isinstance(obj, dict):
            return {k: walk(v) for k, v in obj.items()}
        return obj
    return walk(brief_dict)
