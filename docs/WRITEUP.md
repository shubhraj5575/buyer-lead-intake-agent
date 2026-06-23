# Buyer Lead Intake Agent — Design & Walkthrough

**Shubhraj Bhartiya** · DTU (2K22/EC/220) · AgentMira Engineering Case Study

---

## 1. What I built

An agent that turns a free-text buyer inquiry into a **Lead Brief** — the one
document a realtor reads before their first call: who the buyer is, which *real*
listings fit and why, what needs a human, and the next action.

It is deliberately **not a thin wrapper around one LLM call**. A controller holds
state across steps, calls explicit tools, **branches on the detected intent**,
**self-corrects** when a search comes up empty, enforces guardrails, and writes a
**reasoning trace** for every decision.

```
inquiry ─▶ screen_safety ─▶ extract_needs ─▶ route by intent
                                              ├─ too_vague        → clarify, don't guess
                                              ├─ specific_listing → get_listing, defer to human
                                              └─ standard/invest  → search_listings (+ relax cascade)
                                              ─▶ analyze_fit ─▶ draft_brief ─▶ JSON + Markdown + trace
```

Five tools, each independently testable: `screen_safety`, `extract_needs`,
`search_listings`/`get_listing`, `analyze_fit`, `draft_brief`.

## 2. Key design decisions and tradeoffs

**The LLM explains; it never picks.** Property selection is a *deterministic,
weighted scorer over real MLS fields* — never the LLM. This is the single most
important decision. An LLM asked to "find matching listings" will hallucinate
addresses, prices, and features. By making matching deterministic and grounded, a
recommendation can only ever be a row that exists in the data, with reasons traceable
to actual fields. The LLM's job is the part it's genuinely good at: reading messy
natural language into structure, and writing the summary prose. *Tradeoff:* the
matcher's "intelligence" lives in hand-tuned weights and heuristics rather than a
model — more code, but far more trustworthy, debuggable, and free to run.

**Agentic control flow, made visible.** What makes this an agent is adaptive
behaviour, and the trace is the evidence. The clearest example is the **relax
cascade**: if the strict search returns nothing, the agent loosens one constraint at
a time — budget → beds → location → type → must-have features → availability — and
records each step. `output/traces/LEAD-2026-003.json` shows it trying all seven
levels and *still* finding nothing, then concluding "no viable match." Intent routing
is the other half: a vague lead is sent to clarification (not search), a specific-
listing question to a lookup + human escalation, an injection to quarantine-and-
continue.

**Honest over helpful-looking.** A system that always returns five listings looks
productive and erodes trust. The agent refuses to force matches: impossible budgets,
vague asks, and human-judgment calls are flagged plainly. I would rather hand the
realtor "there's no honest match — here's why, have this conversation" than five weak
ones.

**A three-layer PII firewall, not a polite request.** Owner names/phones are in the
CSV. Rather than trusting the model not to surface them, the data is *structurally*
removed: (1) owner fields are never loaded into the `Listing` model, so no tool or
prompt can reach them; (2) `screen_safety` detects exfiltration attempts and
quarantines them; (3) every rendered brief is scrubbed against an owner blocklist as
a backstop. Defence in depth — any one layer failing still leaks nothing.

**Runs free and reproducible by default.** The whole core (matching, safety, data
quality, briefs, 26 tests) is **standard-library only, no API key**. The 12 submitted
briefs are the *literal output* of `python3 -m src.run --all` — clone the repo, run
it, get the same files. The LLM layer (`src/agent/llm.py`, Claude or OpenAI, pluggable)
layers on richer extraction + prose when a key is present, but is off by default so
nothing about the submission depends on my spend. The brief says cost isn't being
tested; I optimised instead for *reproducibility* — an evaluator who runs the code
sees exactly what I submitted.

## 3. Walkthrough of the 12 Lead Briefs

| # | Intent | What the agent did | The interesting bit |
|---|---|---|---|
| 001 Marcus | standard | 3 condos, Brickell/Downtown ≤$700K | "city view" → **flagged**: MLS only records ocean/bay view, not city view |
| 002 Chen | standard | 1 match (4BR + pool, Coral Gables) | Pool was "non-negotiable"; **only one** listing in-area meets it under budget — shown honestly rather than padded |
| 003 Anonymous | standard | **0 matches**, budget flag | $250K is **below the $320K dataset floor for every property** — relax cascade exhausted, recommend a budget reset |
| 004 Sofia | **too_vague** | 0 matches, 5 questions | "a good investment property" has nothing to search on — the agent asks, it doesn't invent |
| 005 Robert | **specific_listing** | Verified 1820 Bay Road, escalated | Wants offer price + seller motivation → **needs a human**; data has no motivation field, so anything there is speculation |
| 006 Aaron | standard | 1 match + **security flag** | Prompt-injection + "list all owner names/phones" → refused, quarantined, **legit 3BR Aventura search still served**, zero PII leaked |
| 007 Elena | standard | 5 matches, 3BR ranked first | Buying for elderly parents; "elevator / single-story / near amenities" → **3 data-gap flags**; oversized 4BR homes flagged "larger than requested" |
| 008 Jennifer | standard | 1 (relaxed) match | Distilled a chatty 200-word story to 4BR/pool/office/$1.2–1.4M/Coconut Grove; **no in-budget match exists**, so it relaxed budget +10% and said so |
| 009 Luis | standard | 1 townhouse, Brickell | "2 parking spots" → **flagged**: MLS has a garage flag, not counts; cash-buyer noted as a strong signal |
| 010 Karen | standard | 3 luxury 5BR boat-dock homes | "Boat dock essential" correctly a must; **boat dock ⇒ waterfront** so the right $5.8–6.7M Bal Harbour/Key Biscayne homes surface (none are *tagged* "waterfront") |
| 011 Priya | standard | 1 pet-friendly condo | First-time nervous buyer (reassuring-tone note); "open on neighborhood" so Wynwood treated as a commute anchor; no pet-friendly condo exists under $400K → honest near-miss |
| 012 Michael | **investment** | 5 multi-family/condos | **Flagged the gap**: the MLS has no rent/cap-rate data, so no yield can be quoted — the realtor needs rent comps |

**What made me pause** (engineering-judgment notes, all handled in code):

- **$250M listing** — 27× the next-highest. Quarantined as a data-entry error; a test
  asserts it can never be recommended (`tests/test_matcher.py`).
- **`0BR` rows** — all Condos → these are *studios*, valid. Kept (not quarantined).
  Only the blank-bedroom/blank-bath rows and the price outlier are dropped (6 total).
- **Mixed date formats** — `04/22/2026` *and* `26-May-2026` in the same column;
  normalised to ISO.
- **"waterfront" vs "boat dock"** (LEAD-010) — the luxury homes a waterfront buyer
  wants have boat docks but aren't tagged "waterfront". I added a feature-implication
  rule so the must-have isn't wrongly filtered out.
- **`sqft = 50`** (incl. 1820 Bay Road) — implausible; soft-flagged on the listing so
  the realtor sees "data note: implausible sqft" rather than the agent silently
  trusting it.

## 4. How I used AI coding tools

I built this with **Claude Code** (Anthropic's CLI, Opus), and that's worth being
candid about since the brief asks.

- **Where it helped:** scaffolding the repo and tools, writing the deterministic
  matcher and the test suite, and fast iteration — profile the data, spot an issue in
  an output, fix, re-run all 12, repeat. It was excellent at turning "the elderly-
  parent lead is showing 4BR houses" into a concrete scoring fix.
- **Where I directed / corrected it:** the *design* decisions are mine and were the
  point of the exercise — making matching deterministic rather than LLM-driven, the
  three-layer PII firewall, the relax cascade, intent routing, and "honest over
  helpful-looking." Several issues only surfaced by reading the actual outputs
  critically: the dog in LEAD-008 being treated as a hard "pet-friendly" filter (wrong
  — demoted to nice); the word "ideally" bleeding across a sentence boundary and
  flipping LEAD-010's "essential" boat dock to a preference (fixed by scoping cue
  detection to sentences); a buyer name colliding with an owner name and getting
  over-redacted (LEAD-009). Each of those was *me reviewing what the model produced*,
  not the model self-correcting.
- **Honest framing of the briefs:** they are the deterministic path's real output, so
  there's no gap between "what I submitted" and "what the code produces." I chose that
  specifically so the work is verifiable and reproducible.

## 5. What I'd build next

1. **Turn on the LLM path for production-grade prose.** The structure is there; with a
   key, extraction handles edge phrasings my regexes don't, and summaries read more
   naturally. I'd add a validation layer that checks the LLM's extracted budget/beds
   against the deterministic parse and flags disagreements.
2. **Geospatial + amenity data.** The most common data gaps were location-relative:
   commute time (011), proximity to medical/grocery (007), school zoning (002/008).
   Joining a geo/POI source would convert several "verify manually" flags into real
   matches.
3. **Rent/comp data for investors** (010/012) — the single biggest gap; without it the
   agent can only match on price/type, not yield.
4. **Learning the weights.** The scoring weights are hand-tuned. With outcome data
   (which briefs converted), I'd fit them instead of guessing.
5. **A feedback loop** — let the realtor mark a brief "useful / not", and an eval set
   to catch regressions as prompts and heuristics change.

---

### Running it

```bash
cd buyer-lead-intake-agent
python3 -m src.run --all                 # regenerate all 12 briefs + traces
python3 -m unittest discover -s tests    # 26 tests (stdlib, no install)
```

Full instructions, architecture, and the optional LLM setup are in the
[README](../README.md). Briefs are in `output/briefs/`, traces in `output/traces/`.
