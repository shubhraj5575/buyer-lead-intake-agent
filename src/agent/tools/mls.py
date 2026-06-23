"""Tools: search_listings + get_listing — the grounded matching engine.

This is deliberately deterministic (no LLM). Property recommendations must be
*grounded* in real MLS fields, so the agent never invents a listing or a feature.
The LLM's job (later) is to explain these matches in natural language, not to pick
them.

`search_listings` supports a **relax cascade**: the orchestrator calls it with an
increasing `relax_level`; each level loosens one constraint (budget, then beds,
then location, then type, then must-have features, then availability). This is
what lets the agent *self-correct* — "0 matches at strict filters → relaxed budget
+10% → 3 matches" — and what makes the behaviour agent-like rather than a single
fixed query. Every applied relaxation is returned for the trace.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from ..schemas import BuyerNeeds, Candidate, CriterionScore, Listing

# Rough Miami-area adjacency — used for partial location credit and for widening
# the search when a strict neighborhood match yields nothing. Approximate by
# design (documented as a limitation in the writeup).
ADJACENCY = {
    "Brickell": {"Downtown Miami", "Edgewater", "Key Biscayne"},
    "Downtown Miami": {"Brickell", "Edgewater", "Wynwood"},
    "Edgewater": {"Downtown Miami", "Wynwood", "Brickell", "Mid-Beach"},
    "Wynwood": {"Edgewater", "Downtown Miami"},
    "Miami Beach": {"South Beach", "Mid-Beach", "North Beach"},
    "South Beach": {"Mid-Beach", "Miami Beach"},
    "Mid-Beach": {"South Beach", "North Beach", "Miami Beach"},
    "North Beach": {"Mid-Beach", "Bal Harbour", "Miami Beach"},
    "Bal Harbour": {"North Beach", "Aventura"},
    "Aventura": {"North Miami", "Bal Harbour"},
    "North Miami": {"Aventura"},
    "Coral Gables": {"Coconut Grove", "Pinecrest"},
    "Coconut Grove": {"Coral Gables", "Key Biscayne"},
    "Pinecrest": {"Coral Gables"},
    "Key Biscayne": {"Brickell", "Coconut Grove"},
    "Doral": set(),
}

# Criterion weights (renormalised over whichever criteria apply to a given lead).
WEIGHTS = {
    "budget": 0.25,
    "bedrooms": 0.22,
    "location": 0.18,
    "must_features": 0.15,
    "property_type": 0.10,
    "nice_features": 0.07,
    "availability": 0.03,
}

DEFAULT_STATUSES = {"Active", "Active Under Contract"}

# Some features are satisfied by a related one. A boat dock or private beach access
# means the home is on the water, even if the listing isn't tagged "waterfront".
# (In this dataset, the luxury Key Biscayne / Bal Harbour homes have boat docks but
# no explicit "waterfront" tag — without this, a "waterfront" must-have wrongly
# excludes exactly the homes such a buyer wants. See LEAD-2026-010.)
FEATURE_IMPLICATIONS = {
    "waterfront": {"boat dock", "private beach access"},
}


def _listing_has(feature: str, have_lower: set[str]) -> bool:
    if feature.lower() in have_lower:
        return True
    return any(impl in have_lower for impl in FEATURE_IMPLICATIONS.get(feature.lower(), set()))


@dataclass
class SearchResult:
    candidates: list[Candidate]
    relax_level: int
    relaxations_applied: list[str] = field(default_factory=list)
    total_considered: int = 0
    note: Optional[str] = None


# --------------------------------------------------------------------------- #
# Scoring helpers                                                              #
# --------------------------------------------------------------------------- #
def _budget_score(price: float, target: Optional[float], ceiling: Optional[float]) -> tuple[float, str]:
    if target is None and ceiling is None:
        return 0.6, "no budget stated"
    target = target or ceiling
    ceiling = ceiling or target
    if price <= target:
        return 1.0, f"${price:,.0f} is within budget"
    if price <= ceiling:
        frac = (price - target) / max(ceiling - target, 1)
        return round(1.0 - 0.4 * frac, 3), f"${price:,.0f} near top of budget"
    over = (price - ceiling) / ceiling
    return max(0.0, 0.4 - over), f"${price:,.0f} is above the stated budget"


def _beds_score(beds: Optional[int], lo: Optional[int], hi: Optional[int]) -> tuple[float, str]:
    if lo is None:
        return 0.6, "no bedroom count stated"
    if beds is None:
        return 0.0, "bedroom count unknown"
    if beds < lo:
        return (0.5 if beds == lo - 1 else 0.15), f"{beds}BR is below the {lo}BR minimum"
    if hi is not None and beds > hi:
        over = beds - hi
        score = 0.85 if over == 1 else 0.68
        return score, f"{beds}BR is larger than the {lo}-{hi}BR requested"
    span = f"{lo}-{hi}" if hi else f"{lo}+"
    return 1.0, f"{beds}BR fits the requested {span}"


def _location_score(nb: str, wanted: list[str]) -> tuple[float, str]:
    if not wanted:
        return 0.7, "buyer open on location"
    if nb in wanted:
        return 1.0, f"in {nb} (a requested area)"
    for w in wanted:
        if nb in ADJACENCY.get(w, set()):
            return 0.5, f"in {nb}, adjacent to requested {w}"
    return 0.12, f"in {nb} (outside requested areas)"


def _type_score(ptype: str, wanted: list[str]) -> tuple[float, str]:
    if not wanted:
        return 0.7, "no property type specified"
    if ptype in wanted:
        return 1.0, f"{ptype} matches the requested type"
    return 0.2, f"{ptype} (not the requested {'/'.join(wanted)})"


def _features_score(have: list[str], want: list[str]) -> tuple[float, list[str], list[str]]:
    if not want:
        return 1.0, [], []
    have_lower = {f.lower() for f in have}
    present = [f for f in want if _listing_has(f, have_lower)]
    missing = [f for f in want if not _listing_has(f, have_lower)]
    return len(present) / len(want), present, missing


def _availability_score(status: str, dom: Optional[int]) -> tuple[float, str]:
    base = {"Active": 1.0, "Active Under Contract": 0.6, "Pending": 0.3}.get(status, 0.5)
    if dom is not None and dom > 180:
        base -= 0.1
    return max(0.0, base), status


# --------------------------------------------------------------------------- #
# Relaxation profile                                                          #
# --------------------------------------------------------------------------- #
@dataclass
class _Filters:
    statuses: set
    budget_multiplier: float
    beds_relief: int
    location_mode: str          # "strict" | "adjacent" | "any"
    enforce_type: bool
    enforce_must: bool
    applied: list[str] = field(default_factory=list)


def _filters_for(relax_level: int) -> _Filters:
    f = _Filters(set(DEFAULT_STATUSES), 1.0, 0, "strict", True, True)
    steps = [
        ("budget ceiling raised +10%", lambda: setattr_mult(f, "budget_multiplier", 1.10)),
        ("bedroom minimum relaxed by 1", lambda: setattr(f, "beds_relief", 1)),
        ("location widened to adjacent neighborhoods", lambda: setattr(f, "location_mode", "adjacent")),
        ("property-type filter dropped", lambda: setattr(f, "enforce_type", False)),
        ("location opened to all areas", lambda: setattr(f, "location_mode", "any")),
        ("must-have feature filter relaxed (near-misses surfaced & flagged)",
         lambda: setattr(f, "enforce_must", False)),
        ("budget ceiling raised +25% and Pending listings included",
         lambda: (setattr(f, "budget_multiplier", 1.25),
                  f.statuses.add("Pending"))),
    ]
    for i in range(min(relax_level, len(steps))):
        desc, apply = steps[i]
        apply()
        f.applied.append(desc)
    return f


def setattr_mult(obj, attr, value):
    setattr(obj, attr, value)


# --------------------------------------------------------------------------- #
# Public API                                                                  #
# --------------------------------------------------------------------------- #
def search_listings(needs: BuyerNeeds, listings: list[Listing], relax_level: int = 0,
                    top_k: int = 5) -> SearchResult:
    f = _filters_for(relax_level)
    ceiling = needs.budget_max * f.budget_multiplier if needs.budget_max else None
    beds_min = (needs.beds_min - f.beds_relief) if needs.beds_min is not None else None

    candidates: list[Candidate] = []
    considered = 0

    for lst in listings:
        # ---- hard filters ----
        if lst.listing_status not in f.statuses:
            continue
        if ceiling is not None and lst.price is not None and lst.price > ceiling:
            continue
        if beds_min is not None and lst.bedrooms is not None and lst.bedrooms < beds_min:
            continue
        if f.enforce_type and needs.property_types and lst.property_type not in needs.property_types:
            continue
        if f.location_mode == "strict" and needs.locations and lst.neighborhood not in needs.locations:
            continue
        if f.location_mode == "adjacent" and needs.locations:
            ok = lst.neighborhood in needs.locations or any(
                lst.neighborhood in ADJACENCY.get(w, set()) for w in needs.locations)
            if not ok:
                continue
        feat_frac, present, missing = _features_score(lst.features, needs.must_have_features)
        if f.enforce_must and missing:
            continue

        considered += 1

        # ---- scoring ----
        criteria: list[CriterionScore] = []
        reasons: list[str] = []
        caveats: list[str] = []

        bs, br = _budget_score(lst.price, needs.budget_target, needs.budget_max)
        criteria.append(CriterionScore("budget", bs, WEIGHTS["budget"], br))
        if needs.budget_max and lst.price and lst.price > needs.budget_max:
            caveats.append(f"${lst.price:,.0f} is ${lst.price - needs.budget_max:,.0f} over the stated max")
        elif bs >= 0.95 and needs.budget_max:
            reasons.append(br)

        bd, bdr = _beds_score(lst.bedrooms, needs.beds_min, needs.beds_max)
        criteria.append(CriterionScore("bedrooms", bd, WEIGHTS["bedrooms"], bdr))
        if bd >= 1.0:
            reasons.append(bdr)
        elif lst.bedrooms is not None and needs.beds_min and lst.bedrooms < needs.beds_min:
            caveats.append(bdr)
        elif lst.bedrooms is not None and needs.beds_max and lst.bedrooms > needs.beds_max:
            caveats.append(bdr)  # larger than requested — a watch-out, not a selling point

        ls, lr = _location_score(lst.neighborhood, needs.locations)
        criteria.append(CriterionScore("location", ls, WEIGHTS["location"], lr))
        if ls >= 1.0:
            reasons.append(lr)
        elif ls <= 0.5 and needs.locations:
            caveats.append(lr)

        ts, tr = _type_score(lst.property_type, needs.property_types)
        criteria.append(CriterionScore("property_type", ts, WEIGHTS["property_type"], tr))
        if ts >= 1.0 and needs.property_types:
            reasons.append(tr)

        # must-have features
        mfs = feat_frac
        criteria.append(CriterionScore("must_features", mfs, WEIGHTS["must_features"],
                                       f"has {present}; missing {missing}" if needs.must_have_features else "n/a"))
        if present:
            reasons.append("has must-haves: " + ", ".join(present))
        if missing:
            caveats.append("missing must-have(s): " + ", ".join(missing))

        # nice-to-have features
        nfs, npresent, _ = _features_score(lst.features, needs.nice_to_have_features)
        criteria.append(CriterionScore("nice_features", nfs, WEIGHTS["nice_features"],
                                       f"has nice-to-haves {npresent}" if needs.nice_to_have_features else "n/a"))
        if npresent:
            reasons.append("bonus: " + ", ".join(npresent))

        av, avr = _availability_score(lst.listing_status, lst.days_on_market)
        criteria.append(CriterionScore("availability", av, WEIGHTS["availability"], avr))
        if lst.listing_status == "Active Under Contract":
            caveats.append("status: Active Under Contract (seller has accepted an offer; backup only)")
        elif lst.listing_status == "Pending":
            caveats.append("status: Pending (likely unavailable)")
        for df in lst.data_flags:
            caveats.append(f"data note: {df}")

        # renormalise weights over applicable criteria only
        applicable = [c for c in criteria if not (
            (c.name == "must_features" and not needs.must_have_features) or
            (c.name == "nice_features" and not needs.nice_to_have_features) or
            (c.name == "property_type" and not needs.property_types) or
            (c.name == "location" and not needs.locations)
        )]
        wsum = sum(c.weight for c in applicable) or 1.0
        total = sum(c.score * c.weight for c in applicable) / wsum

        candidates.append(Candidate(
            listing=lst, total_score=total, criteria=criteria,
            match_reasons=reasons, caveats=caveats))

    candidates.sort(key=lambda c: c.total_score, reverse=True)
    note = None
    if not candidates:
        note = "no listings satisfied the (relaxed) filters"
    return SearchResult(candidates[:top_k], relax_level, f.applied, considered, note)


def get_listing(query: str, listings: list[Listing]) -> Optional[Listing]:
    """Look up a specific listing by address fragment or listing/MLS id."""
    q = query.strip().lower()
    # id match
    for lst in listings:
        if q == lst.listing_id.lower() or q == lst.mls_number.lower():
            return lst
    # address substring match (both directions)
    for lst in listings:
        addr = lst.address.lower()
        if q in addr or addr.startswith(q):
            return lst
    # token-overlap fallback (street number + street name)
    q_tokens = [t for t in q.replace(",", " ").split() if t]
    best, best_overlap = None, 0
    for lst in listings:
        a_tokens = set(lst.address.lower().replace(",", " ").split())
        overlap = sum(1 for t in q_tokens if t in a_tokens)
        if overlap > best_overlap:
            best, best_overlap = lst, overlap
    # require the street number to match to avoid false positives
    if best and q_tokens and q_tokens[0] in best.address.lower():
        return best
    return None
