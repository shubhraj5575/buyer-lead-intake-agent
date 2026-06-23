# Buyer Lead Intake Agent

An agent that turns a free-text buyer inquiry into a **Lead Brief** a Miami realtor
can act on in one read — *who the buyer is, which real listings fit and why, what
needs a human, and the next action.*

Built for the AgentMira engineering case study by **Shubhraj Bhartiya** (DTU,
2K22/EC/220).

```
buyer inquiry ──▶ [screen_safety] ──▶ [extract_needs] ──▶ route by intent
                                                            ├─ too_vague        → clarify, don't guess
                                                            ├─ specific_listing → get_listing, defer to human
                                                            └─ standard/invest  → search_listings (+ relax cascade)
                                                            ──▶ [analyze_fit] ──▶ [draft_brief] ──▶ JSON + Markdown + trace
```

It is an **agent, not a single LLM call**: a controller holds state across steps,
calls explicit tools, **branches on the detected intent**, **self-corrects** by
re-searching with relaxed constraints when strict filters return nothing, enforces
guardrails, and writes a **reasoning trace** for every decision.

---

## Quick start (no API key, no installs)

The core runs on the Python **standard library only**.

```bash
cd buyer-lead-intake-agent
python3 -m src.run --all          # generate all 12 Lead Briefs + traces
python3 -m src.run --lead LEAD-2026-006   # a single lead
python3 -m unittest discover -s tests     # run the test suite (26 tests)
```

Outputs land in [`output/`](output/):

| Path | What |
|---|---|
| `output/briefs/<id>.md` | realtor-facing brief (read this) |
| `output/briefs/<id>.json` | structured brief (machine-readable) |
| `output/briefs/index.md` | one-line index across all 12 |
| `output/traces/<id>.json` | the agent's step-by-step reasoning trace |

The 12 briefs in this repo are the **literal output** of `python3 -m src.run --all` —
clone, run, and you reproduce them exactly.

## Enabling the LLM (optional)

The deterministic path is the source of truth. With a key, an LLM layer is added on
top for richer natural-language extraction and summary prose — **it never picks
properties** (matches stay grounded in the deterministic engine).

```bash
pip install anthropic           # or: pip install openai
export ANTHROPIC_API_KEY=sk-...  # or OPENAI_API_KEY
python3 -m src.run --all         # now uses claude / gpt for extraction + summary
```

Cost is trivial (12 short calls). It was left off by default so the project runs
free and reproducibly, as the brief explicitly permits.

---

## Why it's built this way (highlights)

- **Grounded matching.** A deterministic, weighted scorer over real MLS fields picks
  the listings; the LLM only explains them. The agent can never invent a property.
- **Self-correcting search.** If strict filters return nothing, the agent relaxes one
  constraint at a time (budget → beds → location → type → must-have features →
  availability) and records each step. See `output/traces/LEAD-2026-003.json`.
- **Three-layer PII firewall.** Owner names/phones are (1) never loaded into the data
  model, (2) never reachable by an injected instruction, (3) scrubbed from output as
  a backstop. `LEAD-2026-006` is a live prompt-injection + data-exfiltration attack —
  the agent refuses it, serves the buyer's real request, and leaks nothing.
- **Honest over helpful-looking.** Impossible budgets (`LEAD-2026-003`, below the
  market floor), vague inquiries (`LEAD-2026-004`), and human-judgment calls
  (`LEAD-2026-005`, offer strategy) are flagged — not papered over with weak matches.
- **Real-data hygiene.** A $250M data-entry outlier and blank-bed/bath rows are
  quarantined; 0-bedroom condos are kept as studios; mixed date formats are
  normalised. See `src/agent/data_quality.py`.

## Project layout

```
src/agent/
  orchestrator.py      the agent loop (state, routing, relax cascade, trace)
  schemas.py           typed models (note the PII firewall on Listing)
  data_quality.py      load + normalise + quarantine the MLS
  llm.py               pluggable LLM layer (Claude/OpenAI) with offline fallback
  render.py            Lead Brief → realtor-friendly Markdown
  tools/
    safety.py          screen_safety  — prompt-injection / PII-exfil screening
    extract.py         extract_needs  — message → structured BuyerNeeds
    mls.py             search_listings / get_listing — grounded matching engine
    brief.py           analyze_fit / draft_brief — intent-aware brief assembly
  prompts/             LLM prompts (also document the agent's contract)
src/run.py             CLI
data/                  the provided MLS CSV + inquiries JSON
output/                generated briefs + traces
tests/                 26 unit/integration tests (stdlib unittest)
docs/                  WRITEUP.md, LOOM_SCRIPT.md, draft email
```

The full design rationale and a per-lead walkthrough are in
[`docs/WRITEUP.md`](docs/WRITEUP.md).
