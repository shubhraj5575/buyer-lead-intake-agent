"""Tool: extract_needs — turn a (sanitised) buyer message into structured needs.

Two implementations behind one interface:

* `rule_based_extract` — deterministic, dependency-free, and the *source of truth*
  for the shipped briefs (runs with no API key). It is tuned to parse budgets with
  stretch ranges, bedroom ranges, must- vs nice-to-have features, intent, and
  needs the MLS has no field for ("city view", "elevator", "schools").
* `llm_extract` — used automatically when an LLM is configured (see agent/llm.py).
  It fills the same `BuyerNeeds` schema with better natural-language nuance.

`extract_needs` picks the LLM path when available and falls back to rules.
"""

from __future__ import annotations

import re
from typing import Optional

from ..schemas import BuyerNeeds

# --------------------------------------------------------------------------- #
# Vocabulary (grounded in the actual MLS `features` column + `property_type`)  #
# --------------------------------------------------------------------------- #
NEIGHBORHOODS = [
    "Miami Beach", "North Miami", "Edgewater", "Coral Gables", "Aventura",
    "Doral", "Bal Harbour", "Brickell", "Wynwood", "Pinecrest", "Coconut Grove",
    "South Beach", "Mid-Beach", "North Beach", "Downtown Miami", "Key Biscayne",
]

PROPERTY_TYPE_SYNONYMS = {
    "Condo": [r"condo", r"condominium"],
    "Single Family": [r"single[\s-]family", r"single family home"],
    "Townhouse": [r"town\s?house", r"town\s?home"],
    "Multi-Family": [r"multi[\s-]?family", r"duplex", r"triplex", r"fourplex"],
    "Villa": [r"villa"],
}

# Lead phrasing -> canonical MLS feature token (lowercased to match data).
FEATURE_SYNONYMS = {
    "pool": [r"\bpool\b"],
    "gym": [r"\bgym\b", r"\bfitness\b"],
    "balcony": [r"\bbalcony\b", r"\bbalconies\b"],
    "garage": [r"\bgarage\b"],
    "waterfront": [r"\bwaterfront\b", r"\bwater\s?front\b"],
    "boat dock": [r"\bboat\s?dock\b", r"\bdock\b", r"\bboat\s+slip\b"],
    "ocean view": [r"\bocean\s?view\b", r"\bsea\s?view\b"],
    "bay view": [r"\bbay\s?view\b"],
    "home office": [r"\bhome\s?office\b", r"\bdedicated\s+office\b", r"\boffice\b"],
    "pet friendly": [r"\bpet[\s-]?friendly\b", r"\bpets?\b", r"\bcat\b", r"\bdog\b",
                     r"\bgolden retriever\b"],
    "updated kitchen": [r"\bupdated kitchen\b", r"\bmodern kitchen\b",
                        r"\brenovated kitchen\b", r"\bnew kitchen\b"],
    "concierge": [r"\bconcierge\b"],
    "doorman": [r"\bdoorman\b"],
    "rooftop": [r"\brooftop\b"],
    "terrace": [r"\bterrace\b"],
    "tennis court": [r"\btennis\b"],
    "gated community": [r"\bgated\b"],
    "private beach access": [r"\bbeach access\b", r"\bprivate beach\b"],
    "smart home": [r"\bsmart home\b"],
}

# Needs that have NO structured field in the MLS — flagged as data gaps, never
# silently dropped. Maps a detector regex -> human-readable description.
UNSUPPORTED_NEEDS = {
    r"\bcity view\b|\bskyline view\b": "city/skyline view (MLS only records ocean/bay view)",
    r"\belevator\b": "elevator access (not captured in the MLS feature data)",
    r"\bsingle[\s-]?stor(y|ey)\b|\bone[\s-]?stor(y|ey)\b|\bone[\s-]?level\b|\bno stairs\b":
        "single-story / no-stairs layout (not captured in the MLS data)",
    r"\bschools?\b|\bschool district\b": "school quality/zoning (not in the MLS dataset)",
    r"\bpharmac|\bgrocery|\bmedical|\bhospital|\bwalkab": "proximity to amenities/walkability (no geo data in the MLS)",
    r"\b(\d+)\s*parking\b|\bparking spots?\b": "specific parking-space count (MLS records a garage flag, not counts)",
}

# Words that promote a mentioned feature to a hard requirement.
_MUST_CUES = ["non-negotiable", "must have", "must-have", "must ", "essential",
              "need at least", "need ", "required", "requires", "at least",
              "really wants", "really want", "can't live without"]
# Words that demote a feature to a preference.
_NICE_CUES = ["would like", "ideally", "nice to have", "would be nice", "prefer",
              "preferably", "hoping", "open to", "if possible", "a plus", "love"]

# Features that buyers rarely state as a *hard* filter — and that are often moot
# for the property (e.g. pet-friendliness in a single-family home you own). These
# default to nice-to-have unless an explicit must-cue ("required", "must") appears.
# Structural features (pool, garage, waterfront, boat dock, home office, ocean
# view) default to must unless softened.
_SOFT_DEFAULT_NICE = {
    "pet friendly", "updated kitchen", "balcony", "terrace", "gym", "rooftop",
    "concierge", "doorman", "tennis court", "gated community", "smart home",
    "private beach access", "bay view",
}


def _money_to_float(num: str, unit: str) -> float:
    val = float(num.replace(",", ""))
    unit = unit.lower()
    if unit == "k":
        val *= 1_000
    elif unit == "m":
        val *= 1_000_000
    return val


_MONEY_RE = re.compile(r"\$\s?([\d,]+(?:\.\d+)?)\s*([kKmM])?", re.IGNORECASE)


def parse_budget(text: str) -> tuple[Optional[float], Optional[float], bool]:
    """Return (target, max, flexible). Tuned to the dataset's phrasings."""
    matches = []
    for m in _MONEY_RE.finditer(text):
        unit = m.group(2) or ""
        # Heuristic: a bare "$700" almost certainly means $700K in this domain.
        if not unit and float(m.group(1).replace(",", "")) < 10_000:
            unit = "k"
        matches.append(_money_to_float(m.group(1), unit))
    if not matches:
        return None, None, False

    low = text.lower()
    flexible = any(w in low for w in ["flexible", "stretch", "can go", "could go",
                                      "can stretch", "up to about", "around", "about"])

    if len(matches) == 1:
        amount = matches[0]
        # "under / below / max / up to" => it's a ceiling; target a touch below.
        return amount, amount, flexible

    lo, hi = min(matches), max(matches)
    # Two amounts: lower is the target/comfortable price, higher is the stretch.
    return lo, hi, True


def parse_bedrooms(text: str) -> tuple[Optional[int], Optional[int]]:
    low = text.lower()
    # range "2-3 bedroom" / "2 to 3 bedrooms"
    m = re.search(r"(\d+)\s*(?:-|to)\s*(\d+)\s*(?:bed|br\b|bedroom)", low)
    if m:
        return int(m.group(1)), int(m.group(2))
    # "5+ bedrooms"
    m = re.search(r"(\d+)\s*\+\s*(?:bed|br\b|bedroom)", low)
    if m:
        return int(m.group(1)), None
    # "at least 4 bedrooms" — explicitly open-ended, bigger is fine.
    m = re.search(r"at least\s*(\d+)\s*(?:bed|br\b|bedroom)?", low)
    if m:
        return int(m.group(1)), None
    # plain "4 bedroom" / "2BR" — treat as *about* N. We allow one extra bedroom
    # but mildly penalise much larger homes, so e.g. a buyer downsizing to a 2BR
    # isn't shown 5BR houses as top matches (see LEAD-2026-007).
    m = re.search(r"(\d+)\s*(?:bed|br\b|bedroom)", low)
    if m:
        n = int(m.group(1))
        return n, n + 1
    return None, None


_ADDRESS_RE = re.compile(
    r"\b(\d{3,5}\s+(?:[NSEW]{1,2}\s+)?[A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+){0,3}"
    r"\s+(?:Road|Rd|Street|St|Avenue|Ave|Drive|Dr|Boulevard|Blvd|Lane|Ln|Way|Court|Ct|Terrace|Highway|Circle|Place|Pl))\b"
)


def _sentences(text: str) -> list[str]:
    return [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+", text.strip()) if s.strip()]


def _classify_feature(feature: str, text: str) -> str:
    """Return 'must' or 'nice' for a feature.

    Cues are scoped to the *sentence* containing the feature, and the cue
    *nearest* the feature wins. Sentence-scoping prevents cross-talk — e.g. in
    "...ideally Key Biscayne or Bal Harbour. Boat dock essential.", the 'ideally'
    that softens the location must not flip the 'essential' boat dock to a
    preference.
    """
    default = "nice" if feature in _SOFT_DEFAULT_NICE else "must"
    for pat in FEATURE_SYNONYMS[feature]:
        for sent in _sentences(text):
            m = re.search(pat, sent)
            if not m:
                continue
            fpos = m.start()
            best_kind, best_dist = None, 1e9
            for kind, cues in (("must", _MUST_CUES), ("nice", _NICE_CUES)):
                for cue in cues:
                    i = sent.find(cue)
                    while i != -1:
                        d = abs(i - fpos)
                        if d < best_dist:
                            best_dist, best_kind = d, kind
                        i = sent.find(cue, i + 1)
            return best_kind or default
    return default


def _detect_features(text: str) -> tuple[list[str], list[str]]:
    must, nice = [], []
    for feature, pats in FEATURE_SYNONYMS.items():
        if any(re.search(p, text.lower()) for p in pats):
            (nice if _classify_feature(feature, text) == "nice" else must).append(feature)
    return must, nice


def _detect_unsupported(text: str) -> list[str]:
    out = []
    for pat, desc in UNSUPPORTED_NEEDS.items():
        if re.search(pat, text, re.IGNORECASE):
            out.append(desc)
    return out


def _detect_locations(text: str) -> list[str]:
    found = []
    for nb in NEIGHBORHOODS:
        if re.search(r"\b" + re.escape(nb) + r"\b", text, re.IGNORECASE):
            found.append(nb)
    return found


def _detect_types(text: str) -> list[str]:
    found = []
    for canon, pats in PROPERTY_TYPE_SYNONYMS.items():
        if any(re.search(p, text, re.IGNORECASE) for p in pats):
            found.append(canon)
    return found


def _detect_timeline(text: str) -> tuple[Optional[str], Optional[str]]:
    low = text.lower()
    if any(w in low for w in ["this week", "right away", "asap", "immediately", "find something this week"]):
        return "wants to move within the week", "high"
    months = ("january february march april may june july august september "
              "october november december").split()
    for mo in months:
        if re.search(r"\bby\s+" + mo + r"\b", low) or re.search(r"move-?in (?:needed )?by " + mo, low):
            return f"move-in target around {mo.title()}", "medium"
    if "year-end" in low or "before year" in low or "end of year" in low:
        return "wants to close before year-end", "medium"
    if any(w in low for w in ["flexible", "no rush", "down the road", "thinking about"]):
        return "timeline flexible", "low"
    if "6 months" in low or "next 6 months" in low:
        return "acquiring over the next ~6 months", "low"
    return None, None


def _detect_considerations(text: str) -> list[str]:
    low = text.lower()
    notes = []
    cues = {
        "cash purchase / strong buyer (no financing contingency)":
            ["cash purchase", "cash buyer", "all cash", "will be cash"],
        "first-time buyer — likely needs more guidance through the process":
            ["first-time buyer", "first time buyer", "nervous about the process"],
        "relocating from out of state — may need remote tours / extra context on neighborhoods":
            ["relocating", "moving from", "based in nyc", "out of state", "out-of-state", "from boston", "from chicago"],
        "buying on behalf of elderly parents — accessibility & low-driving lifestyle matter":
            ["elderly parents", "for my parents", "don't drive", "doesn't drive"],
        "remote worker(s) — home office / connectivity likely important":
            ["remote", "work from home", "work remotely"],
        "has pet(s) — pet policy / outdoor space matters":
            ["dog", "cat", "golden retriever", "pet-friendly", "pet friendly"],
        "buying multiple properties — portfolio / repeat-transaction potential":
            ["2-3 properties", "multiple properties", "close on 2", "over the next 6 months"],
        "investment intent — qualify on strategy (buy-and-hold / flip / STR), financing, and target return":
            ["investment", "investor", "cash flow", "cash-flow", "cash-flowing",
             "rental", "rent out", "cap rate", "roi"],
    }
    for note, kws in cues.items():
        if any(k in low for k in kws):
            notes.append(note)
    return notes


def _detect_sentiment(text: str) -> str:
    low = text.lower()
    if any(w in low for w in ["nervous", "anxious", "worried"]):
        return "anxious / first-time — reassuring tone recommended"
    if any(w in low for w in ["!", "love", "absolutely", "looking forward", "sweetest"]):
        return "warm and enthusiastic"
    if any(w in low for w in ["investor", "cash-flow", "roi", "cap rate"]):
        return "business-minded / transactional"
    return "neutral / matter-of-fact"


def rule_based_extract(message: str) -> BuyerNeeds:
    must, nice = _detect_features(message)
    beds_min, beds_max = parse_bedrooms(message)
    target, budget_max, flexible = parse_budget(message)
    types = _detect_types(message)
    locations = _detect_locations(message)
    considerations_extra: list[str] = []
    # "Open on neighborhood" — the buyer named an area as a commute anchor, not a
    # hard filter. Don't restrict the search to it; note it for the realtor.
    if re.search(r"open (on|to)\s+(the\s+)?neighbo|flexible on (location|neighbo)|open on area|anywhere",
                 message, re.IGNORECASE) and locations:
        considerations_extra.append(
            "open on neighborhood — stated area(s) are a commute/lifestyle anchor, not a hard limit: "
            + ", ".join(locations))
        locations = []
    addr_match = _ADDRESS_RE.search(message)
    referenced_address = addr_match.group(1) if addr_match else None
    timeline, urgency = _detect_timeline(message)
    unsupported = _detect_unsupported(message)
    considerations = considerations_extra + _detect_considerations(message)

    needs = BuyerNeeds(
        locations=locations,
        budget_target=target,
        budget_max=budget_max,
        beds_min=beds_min,
        beds_max=beds_max,
        property_types=types,
        must_have_features=must,
        nice_to_have_features=nice,
        unsupported_needs=unsupported,
        referenced_address=referenced_address,
        timeline=timeline,
        urgency=urgency,
        special_considerations=considerations,
        sentiment=_detect_sentiment(message),
    )
    needs.intent = _classify_intent(message, needs)
    needs.confidence = _estimate_confidence(needs)
    return needs


def _classify_intent(text: str, needs: BuyerNeeds) -> str:
    low = text.lower()
    if needs.referenced_address and any(
        w in low for w in ["offer", "asking", "listing at", "put in", "this listing",
                            "the listing", "$"]):
        return "specific_listing"

    invest_kw = any(w in low for w in [
        "investment", "investor", "cash flow", "cash-flow", "cash-flowing",
        "rental", "rent out", "rent it out", "cap rate", "roi", "rented out"])

    # Too vague: not enough to search on (no beds, no features, no type, no real budget).
    signal_count = sum([
        needs.beds_min is not None,
        bool(needs.must_have_features or needs.nice_to_have_features),
        bool(needs.property_types),
        needs.budget_max is not None,
    ])
    if signal_count <= 1 and needs.beds_min is None and not needs.must_have_features:
        return "too_vague"

    if invest_kw:
        return "investment"
    return "standard"


def _estimate_confidence(needs: BuyerNeeds) -> float:
    score = 0.0
    if needs.locations:
        score += 0.2
    if needs.budget_max is not None:
        score += 0.25
    if needs.beds_min is not None:
        score += 0.2
    if needs.property_types:
        score += 0.15
    if needs.must_have_features or needs.nice_to_have_features:
        score += 0.2
    if needs.intent == "too_vague":
        score = min(score, 0.25)
    return round(min(score, 0.95), 2)


def extract_needs(message: str, llm=None) -> BuyerNeeds:
    """Extract structured needs, preferring the LLM path when configured."""
    if llm is not None and getattr(llm, "available", False):
        try:
            from ..llm import llm_extract
            return llm_extract(message, llm)
        except Exception:
            pass  # fall back to deterministic extraction
    return rule_based_extract(message)
