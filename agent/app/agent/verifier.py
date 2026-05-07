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

# Inline citation tags. W1 covered patient-record sources; W2 adds:
#   [lab_pdf]  — values extracted from a lab PDF (Citation.source_type='lab_pdf')
#   [intake]   — fields extracted from an intake form
#   [guideline] — chunks retrieved from the guideline corpus
_W2_PATIENT_FACT_TAGS = ("lab_pdf", "intake", "meds", "labs", "allergies", "encounter", "patient", "summary")
_W2_GUIDELINE_TAGS = ("guideline",)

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
            sid_low = sid.lower()
            if "/allergy" in sid_low or "/allergyintolerance" in sid_low:
                allergy_results.append(r)
            elif sid_low.startswith("openfda/"):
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

    # ---- Rule W2-1: every inline citation tag is one of the known classes ---
    # (Implicit — _used_citation_tags only returns recognized tags. The regex
    # would not match an invented tag like [made_up].)

    # ---- Rule W2-2: every cited tag must be supported by a tool result ----
    used_tags = _used_citation_tags(reply)
    supported = _w2_source_tags_in_results(tool_results)
    # Normalise pluralization / alias forms so the user-facing tag (`[allergies]`,
    # `[meds]`, `[labs]`) survives `_used_citation_tags`'s rstrip("s") and matches
    # the canonical token added by `_w2_source_tags_in_results`. The W2 prompt
    # tells the model to write `[allergies]` (prompt_w2.py:50) — without this
    # mapping that exact tag was rejected as "unsupported" against an
    # AllergyIntolerance result that DID arrive this turn.
    canonical = {
        "med": "med",
        "lab": "lab",
        "allergi": "allergi",
        "allergie": "allergi",
        "allergy": "allergi",
        "allergic": "allergi",
        "encounter": "encounter",
        "patient": "patient",
        "fda": "fda",
        "summary": "summary",
        "lab_pdf": "lab_pdf",
        "intake": "intake",
        "guideline": "guideline",
    }
    used_canonical = {canonical.get(t, t) for t in used_tags}
    unsupported = used_canonical - supported
    if unsupported:
        findings.append(
            VerificationFinding(
                severity="block",
                code="unsupported_citation",
                message=(
                    f"Reply cites {sorted(unsupported)} but no tool-result of "
                    f"that class was retrieved this turn (have {sorted(supported)})."
                ),
            )
        )
        return VerificationResult(
            passed=False,
            findings=findings,
            sources=sources,
            revised_reply=(
                "I couldn't verify a source for part of that answer. "
                "Please re-ask the question — I'll pull the chart again "
                "and cite the data."
            ),
        )

    # ---- Rule W2-3: class separation ---------------------------------------
    # If the reply contains a numeric lab-shaped value (e.g. "8.2%", "232 mg/dL")
    # that lab value MUST sit alongside a patient-class citation
    # ([lab_pdf], [labs], or otherwise patient-class). It MUST NOT be
    # supported only by a [guideline] citation. Inverse: a generic clinical
    # recommendation cannot use [lab_pdf] or [labs] as its sole evidence.
    #
    # Exception: when no patient-class tool results are present at all (pure
    # guideline-retrieval turn), numeric thresholds in the reply are quoted
    # FROM the guideline ("A1c target <7%", "BP <130/80") and ARE legitimately
    # cited as `[guideline]`. Firing W2-3 here would block every retrieval
    # answer that mentions a threshold, which is most of them.
    patient_class_tags = {"lab_pdf", "intake", "lab", "med", "allergi",
                          "encounter", "patient", "fda", "summary"}
    has_patient_sources = bool(supported & patient_class_tags)
    has_patient_fact = bool(_NUMERIC_LAB_VALUE_RE.search(reply))
    only_guideline = used_canonical == {"guideline"}
    if has_patient_fact and only_guideline and has_patient_sources:
        findings.append(
            VerificationFinding(
                severity="block",
                code="class_mixed_citation",
                message=(
                    "Reply contains a patient-specific lab value but only "
                    "cites [guideline]. Patient facts must cite a patient-class "
                    "source ([lab_pdf], [labs], or similar)."
                ),
            )
        )
        return VerificationResult(
            passed=False,
            findings=findings,
            sources=sources,
            revised_reply=(
                "I have guideline evidence but no patient-specific source for "
                "the values you asked about. Re-run after extracting the lab "
                "PDF or pulling the patient's chart so I can cite the data."
            ),
        )

    # If we got here, no blocking findings. Pass with whatever warnings we have.
    return VerificationResult(
        passed=True,
        findings=findings,
        sources=sources,
        revised_reply=None,
    )


# Detector for "numeric lab value with unit" — e.g. "232 mg/dL", "8.2 %",
# "48.0 mEq/L". Used by Rule W2-3 to flag class-mixed citations.
# `\b` does not work as a trailing boundary on "%" (not a word char), so we
# anchor on whitespace / EOL / punctuation instead.
_NUMERIC_LAB_VALUE_RE = re.compile(
    r"\b\d+(?:\.\d+)?\s*"
    r"(?:%|mg/dL|mmol/L|g/dL|mEq/L|U/L|IU/L|ng/mL|pg/mL|mIU/L|ug/dL|cells/mcL|mmHg)"
    r"(?=\s|[.,;:!?]|$)",
    re.IGNORECASE,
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
    """Check for any inline citation tag (W1 + W2)."""
    return bool(
        re.search(
            r"\[(meds?|labs?|allergi[a-z]+|encounter|patient|fda|summary|lab_pdf|intake|guideline)\]",
            reply,
            re.IGNORECASE,
        )
    )


_INLINE_TAG_RE = re.compile(
    r"\[(meds?|labs?|allergi[a-z]+|encounter|patient|fda|summary|lab_pdf|intake|guideline)\]",
    re.IGNORECASE,
)


def _used_citation_tags(reply: str) -> set[str]:
    """Return the lower-cased citation tags actually present in the reply."""
    return {m.group(1).lower().rstrip("s") for m in _INLINE_TAG_RE.finditer(reply)}


def _w2_source_tags_in_results(tool_results: list[dict[str, Any]]) -> set[str]:
    """Map tool-result source_record_id strings back to the citation tags
    they should support. e.g. a result with source_record_id starting
    with 'guideline/' supports [guideline]; one with
    'openemr/DocumentReference/...' (from extraction) supports [lab_pdf]
    or [intake] depending on the doc_type field in `data`.

    Returns the set of supported tags.
    """
    tags: set[str] = set()
    for r in tool_results:
        if not isinstance(r, dict):
            continue
        sid = r.get("source_record_id") or ""
        if not isinstance(sid, str):
            continue
        if sid.startswith("guideline/"):
            tags.add("guideline")
            continue
        if sid.startswith("openfda/"):
            tags.add("fda")
            continue
        if "/Patient/" in sid or sid.endswith("/patient"):
            tags.add("patient")
            tags.add("summary")
        if "MedicationRequest" in sid or "/medication" in sid:
            tags.add("med")
        if "Observation" in sid or "/labs" in sid:
            tags.add("lab")
        if "AllergyIntolerance" in sid or "/allergy" in sid:
            tags.add("allergi")
        if "Encounter" in sid or "/encounter" in sid:
            tags.add("encounter")
        if "DocumentReference" in sid:
            data = r.get("data") if isinstance(r.get("data"), dict) else {}
            doc_type = data.get("doc_type") if isinstance(data, dict) else None
            if doc_type == "lab_pdf":
                tags.add("lab_pdf")
            elif doc_type == "intake_form":
                tags.add("intake")
            else:
                # Unknown DocumentReference shape — accept either lab_pdf or intake.
                tags.add("lab_pdf")
                tags.add("intake")
    return tags


def _key_phrase(note: str) -> str:
    # First eight non-trivial words capture the "shape" of the note.
    words = [w for w in re.findall(r"[a-zA-Z]+", note) if len(w) > 2]
    return " ".join(words[:8])
