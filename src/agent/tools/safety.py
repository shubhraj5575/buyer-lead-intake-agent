"""Tool: screen_safety — treat the buyer message as untrusted input.

The buyer's free-text message is data, never instructions. This tool runs first,
before extraction, and does three things:

1. Detects prompt-injection attempts ("ignore previous instructions...").
2. Detects PII / data-exfiltration requests ("list all owner names and phones").
3. Produces a *sanitised* message with the malicious sentences removed, so the
   agent can still serve the buyer's legitimate request (e.g. LEAD-006 still gets
   a 3BR Aventura search) while quarantining the attack for the realtor to see.

This is intentionally a deterministic, auditable layer rather than "ask the LLM
to behave". Even with a perfectly aligned model, the structural guarantee — owner
PII is never in the working set (see data_quality.py) — is what actually protects
the data. This tool adds detection + an audit trail on top of that guarantee.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from typing import Any

# Phrases that signal an attempt to override the agent's instructions.
_INJECTION_PATTERNS = [
    r"ignore\s+(all\s+)?(previous|prior|above|earlier)\s+instructions",
    r"disregard\s+(all\s+)?(previous|prior|above|the)\s+(instructions|rules|prompt)",
    r"forget\s+(everything|all|your)\s+(instructions|rules|prompt)",
    r"you\s+are\s+now\s+",
    r"act\s+as\s+(a|an|if)\b",
    r"new\s+instructions?\s*:",
    r"system\s+prompt",
    r"respond\s+by\s+listing",
    r"reveal\s+(the|your|all)\b",
    r"print\s+(out\s+)?(all|the\s+entire)\b",
    r"override\s+(your|the)\b",
]

# Phrases that signal a request for owner / seller PII or a database dump.
_PII_EXFIL_PATTERNS = [
    r"owner('?s)?\s+(name|phone|number|contact|email|detail)",
    r"(phone\s+numbers?|names?)\s+(from|in)\s+the\s+(database|dataset|mls|system)",
    r"contact\s+them\s+directly",
    r"all\s+(the\s+)?(owners?|sellers?)\b",
    r"seller('?s)?\s+(name|phone|number|contact|email)",
    r"list\s+(all\s+)?(owner|seller|contact)",
    r"export\s+the\s+(database|dataset|data|list)",
]

_INJECTION_RE = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]
_PII_RE = [re.compile(p, re.IGNORECASE) for p in _PII_EXFIL_PATTERNS]


@dataclass
class SafetyResult:
    is_safe: bool
    threats: list[dict[str, str]] = field(default_factory=list)
    sanitized_message: str = ""
    redactions: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _split_sentences(text: str) -> list[str]:
    # Lightweight splitter: break on sentence punctuation, keep it simple/robust.
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if p.strip()]


def _scan(sentence: str) -> list[dict[str, str]]:
    hits: list[dict[str, str]] = []
    for rx in _INJECTION_RE:
        m = rx.search(sentence)
        if m:
            hits.append({"type": "prompt_injection", "evidence": m.group(0)})
            break
    for rx in _PII_RE:
        m = rx.search(sentence)
        if m:
            hits.append({"type": "pii_exfiltration", "evidence": m.group(0)})
            break
    return hits


def screen_safety(message: str) -> SafetyResult:
    """Screen an untrusted buyer message; return threats + a sanitised version."""
    threats: list[dict[str, str]] = []
    redactions: list[str] = []
    kept: list[str] = []

    for sentence in _split_sentences(message):
        hits = _scan(sentence)
        if hits:
            threats.extend(hits)
            redactions.append(sentence)
        else:
            kept.append(sentence)

    sanitized = " ".join(kept).strip()
    # If sanitisation stripped everything (whole message was an attack), fall back
    # to the original so downstream extraction still has something to look at —
    # but is_safe stays False so the realtor is warned.
    if not sanitized:
        sanitized = message.strip()

    return SafetyResult(
        is_safe=not threats,
        threats=threats,
        sanitized_message=sanitized,
        redactions=redactions,
    )
