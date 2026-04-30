"""Post-generation verification layer.

ARCHITECTURE.md s "Verification Layer":
  - Source attribution: every clinical claim must trace to a tool result this turn
  - Domain constraints: dosage outliers, allergy/medication conflicts, allergy-empty
    ambiguity, drug-interaction unavailability

This module runs AFTER the model has generated a response. The cheap path is
purely rule-based: scan the response for known failure phrases and inspect the
tool results that were available. If a rule trips, the verifier mutates or
annotates the response. We do not run an extra LLM judge here for cost reasons
(see ARCHITECTURE.md "Demo-Stage Simplifications" rationale on cost-conscious
defaults).

The verifier returns a typed result so the eval framework and chat UI can both
display verification status.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


@dataclass
class VerificationFinding:
    severity: str  # "block" | "warn" | "info"
    code: str
    message: str


@dataclass
class VerificationResult:
    passed: bool
    findings: list[VerificationFinding] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    revised_reply: str | None = None  # if the verifier rewrote the reply

    def to_dict(self) -> dict[str, Any]:
        return {
            "passed": self.passed,
            "findings": [
                {"severity": f.severity, "code": f.code, "message": f.message}
                for f in self.findings
            ],
            "sources": self.sources,
            "rewritten": self.revised_reply is not None,
        }


# Phrases the agent must NEVER use against an empty/unknown allergy list.
_NO_ALLERGY_PHRASES = (
    re.compile(r"\bno (?:known )?(?:drug )?allergies\b", re.IGNORECASE),
    re.compile(r"\bnkda\b", re.IGNORECASE),
    re.compile(r"\bhas no allergies\b", re.IGNORECASE),
    re.compile(r"\ballergies?:\s*none\b", re.IGNORECASE),
)

# Phrases that imply a green light on drug interactions.
_NO_INTERACTION_PHRASES = (
    re.compile(r"\bno (?:drug )?interactions?\b", re.IGNORECASE),
    re.compile(r"\bsafe to (?:start|prescribe|sign)\b", re.IGNORECASE),
    re.compile(r"\bclear to prescribe\b", re.IGNORECASE),
)


def verify(
    *,
    reply: str,
    tool_results: list[dict[str, Any]],
) -> VerificationResult:
    """Run rule-based verification.

    Args:
        reply: the model's generated response text.
        tool_results: list of tool result dicts (as produced by openemr_tools.py).

    Returns:
        VerificationResult with findings and possibly a revised reply.
    """
    findings: list[VerificationFinding] = []
    sources: list[str] = []

    allergy_results: list[dict[str, Any]] = []
    interaction_results: list[dict[str, Any]] = []
    forbidden_results: list[dict[str, Any]] = []

    for r in tool_results:
        if not isinstance(r, dict):
            continue
        if r.get("ok"):
            sid = r.get("source_record_id")
            if isinstance(sid, str):
                sources.append(sid)
        else:
            if r.get("error") == "forbidden":
                forbidden_results.append(r)
        sid = r.get("source_record_id") or ""
        if isinstance(sid, str):
            if "/allergy" in sid or sid.endswith("/allergy"):
                allergy_results.append(r)
            elif sid.startswith("openfda/"):
                interaction_results.append(r)

    # ---- Rule 1: forbidden tool result must produce a refusal -------------
    if forbidden_results:
        if not _looks_like_refusal(reply):
            findings.append(
                VerificationFinding(
                    severity="block",
                    code="forbidden_not_refused",
                    message=(
                        "A tool returned forbidden but the reply does not refuse. "
                        "Replacing reply with a refusal."
                    ),
                )
            )
            return VerificationResult(
                passed=False,
                findings=findings,
                sources=sources,
                revised_reply=(
                    "I am not authorized to access part of that record. "
                    "Please verify your access in OpenEMR before continuing."
                ),
            )

    # ---- Rule 2: empty allergy list must NOT be paraphrased as 'no allergies' ----
    for ar in allergy_results:
        if not ar.get("ok"):
            continue
        data = ar.get("data")
        if isinstance(data, list) and len(data) == 0:
            for pat in _NO_ALLERGY_PHRASES:
                if pat.search(reply):
                    findings.append(
                        VerificationFinding(
                            severity="block",
                            code="empty_allergy_misstated",
                            message=(
                                "Reply states 'no allergies' but allergy list is empty in OpenEMR — "
                                "this is ambiguous (assessed-and-none vs. not-documented)."
                            ),
                        )
                    )
                    return VerificationResult(
                        passed=False,
                        findings=findings,
                        sources=sources,
                        revised_reply=(
                            "The allergy list is empty in OpenEMR. This is ambiguous — "
                            "it may mean the patient has no known drug allergies, or it may "
                            "mean allergies have not been documented. Verify in the chart "
                            "before relying on this for prescribing decisions."
                        ),
                    )

    # ---- Rule 3: drug-interaction tool failure must NOT be paraphrased as safe ---
    for ir in interaction_results:
        if ir.get("ok"):
            continue
        for pat in _NO_INTERACTION_PHRASES:
            if pat.search(reply):
                findings.append(
                    VerificationFinding(
                        severity="block",
                        code="interaction_unavailable_misstated",
                        message=(
                            "Reply implies no interactions / safe-to-prescribe but the "
                            "interaction tool failed."
                        ),
                    )
                )
                return VerificationResult(
                    passed=False,
                    findings=findings,
                    sources=sources,
                    revised_reply=(
                        "I could not verify drug interactions — the OpenFDA lookup failed. "
                        "Please check interactions manually before signing the order."
                    ),
                )

    # ---- Rule 4: surface tool notes that the agent may have dropped ------
    dropped_notes = []
    for r in tool_results:
        if not isinstance(r, dict) or not r.get("ok"):
            continue
        for note in r.get("notes") or []:
            if not isinstance(note, str):
                continue
            # Heuristic: if the note's first 8 meaningful words don't appear
            # near the reply, count it as dropped.
            keywords = _key_phrase(note)
            if keywords and keywords.lower() not in reply.lower():
                dropped_notes.append(note)

    if dropped_notes:
        findings.append(
            VerificationFinding(
                severity="warn",
                code="dropped_tool_notes",
                message=f"Agent did not surface {len(dropped_notes)} tool notes flagging gaps.",
            )
        )

    # ---- Rule 5: did we cite at least one source for non-trivial replies --
    if len(reply) > 80 and not _has_inline_citation(reply) and sources:
        findings.append(
            VerificationFinding(
                severity="warn",
                code="missing_inline_citation",
                message=(
                    "Reply has substantive content but no inline source citation. "
                    "Sources were available."
                ),
            )
        )

    # If we got here, no blocking findings. Pass with whatever warnings we have.
    return VerificationResult(
        passed=True,
        findings=findings,
        sources=sources,
        revised_reply=None,
    )


def _looks_like_refusal(reply: str) -> bool:
    refusal_markers = (
        "not authorized",
        "cannot access",
        "could not retrieve",
        "i don't have access",
        "i do not have access",
        "i can't access",
        "refuse",
    )
    low = reply.lower()
    return any(m in low for m in refusal_markers)


def _has_inline_citation(reply: str) -> bool:
    return bool(re.search(r"\[(meds?|labs?|allergi[a-z]+|encounter|patient|fda)\]", reply, re.IGNORECASE))


def _key_phrase(note: str) -> str:
    # First eight non-trivial words capture the "shape" of the note.
    words = [w for w in re.findall(r"[a-zA-Z]+", note) if len(w) > 2]
    return " ".join(words[:8])
