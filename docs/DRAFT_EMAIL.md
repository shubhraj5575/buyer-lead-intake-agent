# Draft submission email

> Reply to the recruiter's original case-study email so it stays on the same thread.
> Fill the two placeholders (recruiter name, GitHub URL) before sending. The Loom link
> is optional.

---

**Subject:** Re: AgentMira Engineering Case Study — Buyer Lead Intake Agent (Shubhraj Bhartiya)

Hi [Recruiter name],

Thanks again for the opportunity. Here is my submission for the Buyer Lead Intake Agent.

**1. Source code (GitHub):** https://github.com/shubhraj5575/buyer-lead-intake-agent
The README has run instructions. The core runs with no API key and no installs
(Python standard library only), so you can clone and run it immediately:
`python3 -m src.run --all`.

**2. The 12 Lead Briefs:** in `output/briefs/` — each as Markdown (realtor-facing)
and JSON (structured), plus an `index.md`. They are the literal output of the command
above, and the agent's step-by-step reasoning trace for each lead is in
`output/traces/`.

**3. Written explanation:** `docs/WRITEUP.md` (also attached as PDF) — my approach and
tradeoffs, a per-lead walkthrough, how I used AI coding tools and where I corrected
them, and what I'd build next.

A few things I was deliberate about: the agent makes grounded recommendations (an LLM
never picks listings, so nothing is hallucinated), it self-corrects when a search
comes up empty, it refuses the prompt-injection / data-exfiltration attempt hidden in
one of the leads, and it's honest when a buyer's request can't be met rather than
forcing weak matches. The writeup walks through each of these.

[Optional: I also recorded a short (~4 min) walkthrough: [LOOM_URL]]

Happy to walk through any part of it live. Thank you for your time.

Best,
Shubhraj Bhartiya
DTU · 2K22/EC/220
[phone / email]
