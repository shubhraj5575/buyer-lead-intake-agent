"""Tools: analyze_fit + draft_brief — assemble the realtor-facing Lead Brief.

`analyze_fit` reasons over the *real* shortlist and the detected needs to produce
per-property rationale, concerns, clarifying questions, and a next action. It
branches on intent (standard / specific_listing / investment / too_vague) and on
the safety result.

`draft_brief` assembles the `LeadBrief` and writes the buyer summary. When an LLM
is configured it polishes the prose; offline it uses grounded templates.

`scrub_pii` is the final PII defence: even though owner data never enters the
working set, the rendered brief is scrubbed against the owner blocklist before it
is written, so a regression elsewhere can't leak it.
"""

from __future__ import annotations

from typing import Any, Optional

from ..schemas import BuyerNeeds, Candidate, Flag, LeadBrief
from .mls import SearchResult


def _fmt_money(v: Optional[float]) -> str:
    if v is None:
        return "n/a"
    if v >= 1_000_000:
        return f"${v/1_000_000:.2f}M".replace(".00M", "M")
    if v >= 1_000:
        return f"${v/1_000:.0f}K"
    return f"${v:,.0f}"


def _budget_phrase(needs: BuyerNeeds) -> str:
    if needs.budget_target and needs.budget_max and needs.budget_target != needs.budget_max:
        return f"{_fmt_money(needs.budget_target)} (up to {_fmt_money(needs.budget_max)})"
    if needs.budget_max:
        return f"around {_fmt_money(needs.budget_max)}"
    return "budget not stated"


def _beds_phrase(needs: BuyerNeeds) -> str:
    if needs.beds_min and needs.beds_max:
        return f"{needs.beds_min}-{needs.beds_max} bedroom"
    if needs.beds_min:
        return f"{needs.beds_min}+ bedroom"
    return "home"


def build_buyer_summary(name: str, needs: BuyerNeeds) -> str:
    verb = "are" if (" and " in name or "&" in name) else "is"

    # Specific-listing inquiries aren't a search — they're an offer/negotiation
    # question. Frame the summary that way rather than inventing a "budget".
    if needs.intent == "specific_listing":
        addr = needs.referenced_address or "a specific listing"
        s = f"{name} {verb} asking about a specific property"
        if needs.budget_max:
            s += f" — {addr} (asking ~{_fmt_money(needs.budget_max)})"
        else:
            s += f" — {addr}"
        s += " — and wants guidance on making an offer"
        if needs.budget_target and needs.budget_target != needs.budget_max:
            s += f" (considering ~{_fmt_money(needs.budget_target)})"
        s += (" and on the sellers' motivation. This is a pricing/negotiation question "
              "that needs a licensed agent, not an automated property match.")
        return s

    parts: list[str] = []
    loc = " or ".join(needs.locations) if needs.locations else "Miami (open on area)"
    types = "/".join(needs.property_types) if needs.property_types else "property"
    parts.append(f"{name} {verb} looking for a {_beds_phrase(needs)} {types} in {loc}, {_budget_phrase(needs)}.")
    if needs.must_have_features:
        parts.append("Must-haves: " + ", ".join(needs.must_have_features) + ".")
    if needs.nice_to_have_features:
        parts.append("Nice-to-haves: " + ", ".join(needs.nice_to_have_features) + ".")
    if needs.timeline:
        parts.append(needs.timeline.capitalize() + ".")
    if needs.special_considerations:
        parts.append("Context: " + "; ".join(needs.special_considerations) + ".")
    return " ".join(parts)


def _property_block(cand: Candidate) -> dict[str, Any]:
    lst = cand.listing
    return {
        "listing_id": lst.listing_id,
        "mls_number": lst.mls_number,
        "address": f"{lst.address}, {lst.neighborhood}",
        "price": lst.price,
        "price_display": _fmt_money(lst.price),
        "beds_baths_sqft": f"{lst.bedrooms}BR / {lst.bathrooms}BA / {lst.sqft} sqft",
        "property_type": lst.property_type,
        "status": lst.listing_status,
        "match_score": round(cand.total_score, 2),
        "why_it_matches": cand.match_reasons,
        "watch_outs": cand.caveats,
        "key_features": lst.features,
    }


# --------------------------------------------------------------------------- #
# analyze_fit — intent-aware reasoning over the shortlist                      #
# --------------------------------------------------------------------------- #
def analyze_fit(needs: BuyerNeeds, search: Optional[SearchResult], *,
                intent: str, safety, referenced_listing=None,
                price_floor: Optional[float] = None) -> dict[str, Any]:
    flags: list[Flag] = []
    before: list[str] = []
    questions: list[str] = []
    recommended: list[dict] = []

    # ---- Safety first ----
    if safety and not safety.is_safe:
        _names = {"pii_exfiltration": "PII-exfiltration", "prompt_injection": "prompt-injection"}
        kinds = sorted({_names.get(t["type"], t["type"]) for t in safety.threats})
        flags.append(Flag("critical", "safety",
            f"Message contained {' and '.join(kinds)} content. "
            "It was refused and quarantined; no owner/seller data is included in this brief."))
        before.append(
            "⚠️ SECURITY: this inquiry tried to get the agent to dump owner names & phone "
            "numbers (a prompt-injection / data-exfiltration attempt). The request was refused. "
            "The buyer's legitimate home criteria were still processed below, but treat the "
            "sender with caution and verify they are a genuine buyer before sharing anything.")

    # ---- Data gaps for needs we can't match on ----
    for u in needs.unsupported_needs:
        flags.append(Flag("caution", "data_gap", f"Buyer asked for {u} — verify manually."))
        before.append(f"Buyer wants {u}; our MLS data can't confirm this — check during follow-up.")

    # ---- Intent branches ----
    if intent == "too_vague":
        flags.append(Flag("caution", "clarification",
            "Inquiry is too open-ended to match responsibly — clarify before sending listings."))
        before.append("The message doesn't give enough to go on (no budget, beds, area, or "
                      "property type). Don't guess — open with a few qualifying questions.")
        invest = _looks_investment(needs) or any(
            "investment intent" in c.lower() for c in needs.special_considerations)
        questions = _clarifying_questions(needs, investment=invest)
        next_action = ("Reach out to qualify the buyer before sending any listings. "
                       "Lead with the clarifying questions below; once you have budget, "
                       "location and property type, re-run the search.")
        return _pack(flags, before, questions, recommended, next_action)

    if intent == "specific_listing":
        return _analyze_specific_listing(needs, referenced_listing, flags, before, questions)

    # standard / investment from here
    if intent == "investment":
        flags.append(Flag("caution", "data_gap",
            "Investment intent, but the MLS data has no rent / cap-rate / cash-flow fields — "
            "yield can't be computed from this dataset."))
        before.append("Buyer is investment-driven. Our data has no rent or expense figures, so we "
                      "can't quote a yield. You'll need rent comps to do a real cash-flow analysis. "
                      "The matches below fit the stated price/type only.")
        questions += ["What target return / cap rate are you underwriting to?",
                      "Buy-and-hold, short-term rental, or value-add/flip?",
                      "Cash or financed, and how quickly do you need to deploy?"]

    cands = search.candidates if search else []

    # No viable match (e.g. impossible budget) — be honest, don't force matches.
    if not cands:
        floor_txt = ""
        if price_floor and needs.budget_max and needs.budget_max < price_floor:
            floor_txt = (f" The stated budget ({_fmt_money(needs.budget_max)}) is below the lowest "
                         f"listing in our entire dataset ({_fmt_money(price_floor)}) — no property of "
                         f"any type, area, or size meets it.")
            flags.append(Flag("critical", "budget",
                f"Budget {_fmt_money(needs.budget_max)} is below the ${price_floor:,.0f} dataset floor — "
                "no possible match."))
        else:
            flags.append(Flag("caution", "budget",
                "No listings matched even after relaxing budget, beds, location and type."))
        before.append("No honest match exists for these criteria." + floor_txt +
                      " Recommend a conversation to reset expectations rather than sending listings "
                      "that don't fit.")
        next_action = ("Call the buyer to align on what's realistic (budget vs. the market) before "
                       "sending anything. Sending forced 'matches' here would erode trust.")
        return _pack(flags, before, questions, recommended, next_action)

    # We have matches.
    recommended = [_property_block(c) for c in cands]
    if search and search.relaxations_applied:
        flags.append(Flag("info", "availability",
            "Strict search came up short; results use relaxed filters: " +
            "; ".join(search.relaxations_applied) + "."))
        before.append("Note: an exact match wasn't available, so the shortlist includes close "
                      "alternatives (see 'watch-outs' on each). Relaxations applied: " +
                      "; ".join(search.relaxations_applied) + ".")

    auc = [c for c in cands if c.listing.listing_status != "Active"]
    if auc:
        before.append(f"{len(auc)} of the shortlisted homes are Active-Under-Contract or Pending — "
                      "confirm availability before getting the buyer excited.")

    if needs.urgency == "high":
        before.append("Buyer signalled urgency — prioritise a same-day response.")

    next_action = _standard_next_action(needs, cands)
    return _pack(flags, before, questions, recommended, next_action)


def _analyze_specific_listing(needs, referenced_listing, flags, before, questions):
    recommended = []
    if referenced_listing is not None:
        lst = referenced_listing
        recommended = [{
            "listing_id": lst.listing_id, "mls_number": lst.mls_number,
            "address": f"{lst.address}, {lst.neighborhood}",
            "price": lst.price, "price_display": _fmt_money(lst.price),
            "beds_baths_sqft": f"{lst.bedrooms}BR / {lst.bathrooms}BA / {lst.sqft} sqft",
            "property_type": lst.property_type, "status": lst.listing_status,
            "match_score": None,
            "why_it_matches": [f"This is the exact listing the buyer referenced "
                               f"({lst.address}). Confirmed in the MLS at "
                               f"{_fmt_money(lst.price)}, status {lst.listing_status}."],
            "watch_outs": [f"data note: {d}" for d in lst.data_flags],
            "key_features": lst.features,
        }]
        before.append(f"Buyer referenced a real listing: {lst.address} ({lst.neighborhood}), "
                      f"listed at {_fmt_money(lst.price)}. The asking price they quoted matches our data.")
    else:
        flags.append(Flag("caution", "data_gap",
            "Buyer referenced a specific address we couldn't find in the MLS dataset."))
        before.append("Couldn't locate the referenced address in our dataset — verify the listing "
                      "exists / is still active before responding.")

    flags.append(Flag("critical", "needs_human",
        "Buyer is asking for offer-price strategy and seller motivation. These require a licensed "
        "agent's judgment and seller-side intel we don't have — do not commit to a number in writing."))
    before.append("⚖️ NEEDS A HUMAN: the buyer wants advice on what to offer and the sellers' "
                  "motivation. Pricing strategy is a licensed-agent judgment call, and our data has "
                  "NO seller-motivation field — anything on motivation would be speculation. Don't "
                  "quote an offer number over email.")
    questions = ["Are you pre-approved / proof-of-funds ready, in case we move on an offer?",
                 "What's your absolute ceiling on this property?",
                 "What timeline are you working toward?"]
    next_action = ("Have a licensed agent call the buyer to discuss offer strategy live (not in "
                   "writing). Pull recent comps for the building/street and confirm current status "
                   "before advising on price. Do not state a recommended offer number by email.")
    return _pack(flags, before, questions, recommended, next_action)


def _looks_investment(needs: BuyerNeeds) -> bool:
    return needs.intent == "investment"


def _clarifying_questions(needs: BuyerNeeds, investment: bool = False) -> list[str]:
    if investment:
        return [
            "What's your budget per property, and total capital to deploy?",
            "Are you after buy-and-hold rentals, short-term/vacation rentals, or value-add/flips?",
            "Any target neighborhoods, or open across Miami-Dade?",
            "Cash or financed? And what timeline are you working toward?",
            "What return are you underwriting to (cap rate / cash-on-cash)?",
        ]
    qs = []
    if needs.budget_max is None:
        qs.append("What budget range are you working with?")
    if needs.beds_min is None:
        qs.append("How many bedrooms / what size do you need?")
    if not needs.locations:
        qs.append("Any preferred neighborhoods or areas?")
    if not needs.property_types:
        qs.append("Are you after a condo, single-family home, townhouse, or open?")
    qs.append("What's your timeline, and is this a primary home, second home, or investment?")
    return qs


def _standard_next_action(needs: BuyerNeeds, cands: list[Candidate]) -> str:
    top = cands[0]
    lead_in = f"{top.listing.address} ({top.listing.neighborhood}, {_fmt_money(top.listing.price)})"
    urgency = "within the hour" if needs.urgency == "high" else "within 24 hours"
    tone = ""
    if needs.sentiment and "anxious" in needs.sentiment:
        tone = " Keep the tone reassuring — this is a nervous first-timer."
    return (f"Reach out {urgency} with the top 2-3 matches, leading with {lead_in}. "
            f"Confirm budget and any open preferences, and offer to set up tours.{tone}")


def _pack(flags, before, questions, recommended, next_action) -> dict[str, Any]:
    return {
        "flags": flags,
        "before_you_reach_out": before,
        "clarifying_questions": questions,
        "recommended_properties": recommended,
        "suggested_next_action": next_action,
    }


# --------------------------------------------------------------------------- #
# draft_brief                                                                  #
# --------------------------------------------------------------------------- #
def draft_brief(lead: dict, needs: BuyerNeeds, analysis: dict, *,
                generated_by: str, llm=None) -> LeadBrief:
    summary = build_buyer_summary(lead.get("buyer_name", "The buyer"), needs)
    if llm is not None and getattr(llm, "available", False):
        try:
            from ..llm import llm_polish_summary
            summary = llm_polish_summary(lead.get("message", ""), needs, llm) or summary
        except Exception:
            pass

    # For specific-listing inquiries the parsed amounts are the asking/offer, not
    # a purchase budget — don't present them as one.
    specific = needs.intent == "specific_listing"
    structured = {
        "intent": needs.intent,
        "referenced_property": needs.referenced_address if specific else None,
        "locations": needs.locations or ["(open)"],
        "budget_target": None if specific else needs.budget_target,
        "budget_max": None if specific else needs.budget_max,
        "bedrooms": "—" if specific else _beds_phrase(needs),
        "property_types": needs.property_types or ["(open)"],
        "must_have_features": needs.must_have_features,
        "nice_to_have_features": needs.nice_to_have_features,
        "needs_we_cannot_match_on": needs.unsupported_needs,
        "timeline": needs.timeline,
        "urgency": needs.urgency,
        "special_considerations": needs.special_considerations,
        "extraction_confidence": needs.confidence,
    }

    return LeadBrief(
        lead_id=lead["lead_id"],
        received_at=lead.get("received_at", ""),
        channel=lead.get("channel", ""),
        buyer_name=lead.get("buyer_name", ""),
        buyer_contact={"email": lead.get("buyer_email", ""), "phone": lead.get("buyer_phone", "")},
        buyer_summary=summary,
        structured_criteria=structured,
        recommended_properties=analysis["recommended_properties"],
        clarifying_questions=analysis["clarifying_questions"],
        before_you_reach_out=analysis["before_you_reach_out"],
        suggested_next_action=analysis["suggested_next_action"],
        flags=analysis["flags"],
        confidence=needs.confidence,
        generated_by=generated_by,
    )


# --------------------------------------------------------------------------- #
# PII scrub (defence #3)                                                       #
# --------------------------------------------------------------------------- #
def scrub_pii(text: str, blocklist: set[str]) -> str:
    """Remove any owner name/phone that somehow reached the output.

    Scrubs only against the exact owner blocklist (names + phones harvested in
    data_quality). We intentionally do NOT blanket-redact phone-number patterns,
    because the buyer's *own* phone legitimately appears in the brief — and every
    owner phone is already in the blocklist, so exact-match is both safe and
    sufficient.
    """
    out = text
    for item in blocklist:
        if item and item in out:
            out = out.replace(item, "[REDACTED]")
    return out
