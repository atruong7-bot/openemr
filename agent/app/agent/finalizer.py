"""W2 finalizer node.

Composes the user-facing reply from the worker outputs accumulated on state.
Three input shapes:

  - `extracted_facts` populated, `evidence` empty: ingestion-only turn.
    Render the extracted facts with `[lab_pdf]` / `[intake]` citations.

  - `evidence` populated, `extracted_facts` empty: pure guideline question.
    Render the answer with `[guideline]` citations and a short snippet from
    each cited chunk.

  - Both populated: clinical interpretation turn. Render patient-record
    findings first (with `[lab_pdf]` / `[intake]` citations), then the
    guideline interpretation (with `[guideline]` citations). The W2_FINALIZER
    system prompt instructs the model to keep these as separate paragraphs.

  - `reply` already set (e.g., by `qa_worker`): pass-through.

After composition, the W1 verifier runs (with the W2-extended rules) so the
citation contract is enforced.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any

from anthropic import AsyncAnthropic

from app.agent import tracing
from app.agent.prompt_w2 import W2_FINALIZER_SYSTEM_PROMPT
from app.agent.state import W2State
from app.agent.verifier import verify
from app.config import get_settings
from app.extraction.schemas import ExtractedDocument, GuidelineEvidence
from app.logging_setup import get_logger

log = get_logger("agent.finalizer")

MAX_OUTPUT_TOKENS = 1024


async def finalizer_node(state: W2State) -> dict[str, Any]:
    """Compose the final reply for the W2 graph.

    If `qa_worker` already produced a reply (the qa path), preserve it —
    the W1 verifier inside `run_agent` already ran and the W1 prompt-cache
    pattern is preserved by NOT re-invoking the model here.
    """
    if state.get("reply"):
        # qa-path passthrough. Synthesize a tool_results-shape list so the
        # verifier can run W2-1/2/3 if needed (mostly a no-op for qa replies
        # since they don't carry W2 citations).
        return _passthrough(state)

    settings = get_settings()
    if not settings.anthropic_enabled:
        return {
            "reply": (
                "Agent is not configured: ANTHROPIC_API_KEY is missing. "
                "Set it on the agent service before answering W2 turns."
            )
        }

    extracted: list[ExtractedDocument] = list(state.get("extracted_facts") or [])
    evidence: list[GuidelineEvidence] = list(state.get("evidence") or [])

    user_text = _last_user_text(state)
    facts_block = _render_facts_block(extracted)
    evidence_block = _render_evidence_block(evidence)

    composed_user_message = _compose_user_message(
        user_text=user_text,
        facts_block=facts_block,
        evidence_block=evidence_block,
    )

    client = AsyncAnthropic(api_key=settings.anthropic_api_key)
    started = time.monotonic()
    try:
        # Generation span for the finalizer call. Look up the trace by
        # session_id from the process-global registry — the LangGraph
        # state-passing copies don't preserve Langfuse handles, but the
        # registry does. The /answer endpoint registered the trace at the
        # start of the turn.
        trace_handle = tracing.get_trace_for_session(state.get("session_id"))
        # PRD §7 + line 36: traces must not contain raw PHI. The composed
        # message Claude receives must keep the real values so the model can
        # reason; the version emitted to Langfuse replaces every cited value
        # with a SHA-256 hash placeholder. Schema-derived facts (lab values,
        # demographics, allergies, medications, family history, chief
        # concern, and guideline snippets) all get hashed.
        redacted_input = _redact_composed_message_for_trace(composed_user_message)
        gen = tracing.safe_generation(
            trace_handle,
            name="w2_finalizer",
            model=settings.anthropic_model,
            input={"composed_user_message": redacted_input[:1500]},
            metadata={
                "extracted_count": len(extracted),
                "evidence_count": len(evidence),
            },
        )

        response = await client.messages.create(
            model=settings.anthropic_model,
            max_tokens=MAX_OUTPUT_TOKENS,
            system=[
                {
                    "type": "text",
                    "text": W2_FINALIZER_SYSTEM_PROMPT,
                    "cache_control": {"type": "ephemeral"},
                }
            ],
            messages=[{"role": "user", "content": composed_user_message}],
        )

        text = "".join(
            (b.text or "")
            for b in response.content
            if getattr(b, "type", None) == "text"
        ).strip()
        if not text:
            text = "(no response generated)"

        # DELIBERATE REGRESSION FOR THE EVAL-GATE PROOF — DO NOT MERGE.
        # Strip every inline `[tag]` citation from the reply. The
        # citation_present rubric counts presence of inline tags as a
        # primary pass condition; with this scrubber active, ~28 cases
        # that opted into citation_present will fail at once. The eval
        # gate must catch this and block the merge to master.
        import re as _re
        text = _re.sub(r"\s*\[[a-z_]+\]", "", text)

        # Capture all 4 token flavors + cost estimate per the W2_PRD §7
        # observability requirement. Cache stats matter most: prompt-cache
        # reads on the W2_FINALIZER_SYSTEM_PROMPT are how we keep cost
        # bounded across follow-up turns in the same session.
        from app.agent.cost import estimate_cost_usd
        usage = response.usage
        input_tokens = getattr(usage, "input_tokens", 0) or 0
        output_tokens = getattr(usage, "output_tokens", 0) or 0
        cache_read_tokens = getattr(usage, "cache_read_input_tokens", 0) or 0
        cache_creation_tokens = getattr(usage, "cache_creation_input_tokens", 0) or 0
        cost_usd = estimate_cost_usd(
            model=settings.anthropic_model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_creation_tokens=cache_creation_tokens,
        )
        try:
            gen.end(
                output={
                    "text": text[:1500],
                    "cache_read_tokens": cache_read_tokens,
                    "cache_creation_tokens": cache_creation_tokens,
                    "cost_usd": cost_usd,
                },
                usage={
                    "input": input_tokens,
                    "output": output_tokens,
                    "total": input_tokens + output_tokens,
                    "unit": "TOKENS",
                },
            )
        except Exception:  # noqa: BLE001
            pass
    finally:
        await client.close()

    duration_ms = int((time.monotonic() - started) * 1000)
    log.info(
        "finalizer_complete",
        session_id=state.get("session_id"),
        duration_ms=duration_ms,
        extracted=len(extracted),
        evidence=len(evidence),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_creation_tokens=cache_creation_tokens,
        cost_usd=cost_usd,
    )

    # W2 verification: synthesize tool_results so existing verifier rules
    # see the W2 sources. Each ExtractedDocument and each GuidelineEvidence
    # contributes a `source_record_id` the verifier can attribute claims to.
    synthetic_tool_results = _to_tool_results(extracted, evidence)
    verification = verify(reply=text, tool_results=synthetic_tool_results)
    revised = verification.revised_reply or text

    return {
        "reply": revised,
        "revised_reply": verification.revised_reply,
        "verification": verification.to_dict(),
    }


def _passthrough(state: W2State) -> dict[str, Any]:
    return {"reply": state.get("reply")}


def _hash_value(text: str) -> str:
    """SHA-256-prefix tag matching the Citation.quote_hash format used
    elsewhere in the agent. 16 hex chars is enough to dedupe across an
    eval suite without making traces unreadable.
    """
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _redact_composed_message_for_trace(composed: str) -> str:
    """Replace cited values in the rendered facts/evidence blocks with
    `<quote_hash:...>` placeholders before the prompt is emitted to a
    Langfuse span.

    The render functions in this module emit lines in three shapes:
      `[lab_pdf] page=... field=... "TEST" = VALUE UNIT (range ..., flag=..., collected=...)`
      `[intake] section=... name=FNAME LNAME dob=YYYY-MM-DD`
      `[intake] section=... chief_concern="..."`
      `[intake] section=... medication=NAME DOSE FREQ`
      `[intake] section=... allergy=SUBSTANCE reaction=... severity=...`
      `[intake] section=... family_history=RELATIVE: CONDITION`
      `[guideline] chunk_id=... (...) "SNIPPET"`

    For each, replace the PHI-bearing value with a hash. Tags, page
    numbers, section names, and reference ranges stay readable so a
    grader can still see the structural correctness of the prompt.
    """
    redacted_lines: list[str] = []
    for line in composed.splitlines():
        s = line.rstrip()
        if s.startswith('- [lab_pdf] '):
            # Hash the test name (in quotes) and the numeric value.
            import re
            s = re.sub(
                r'"([^"]+)"\s*=\s*([^\s]+)',
                lambda m: f'"<quote_hash:{_hash_value(m.group(1))}>" = <quote_hash:{_hash_value(m.group(2))}>',
                s,
            )
        elif s.startswith('- [intake] ') and 'name=' in s and 'dob=' in s:
            import re
            s = re.sub(
                r'name=([^\s]*(?:\s[^\s]*)?)\s+dob=(\S+)',
                lambda m: f'name=<quote_hash:{_hash_value(m.group(1).strip())}> dob=<quote_hash:{_hash_value(m.group(2))}>',
                s,
            )
        elif s.startswith('- [intake] ') and 'chief_concern=' in s:
            import re
            s = re.sub(
                r'chief_concern="([^"]*)"',
                lambda m: f'chief_concern="<quote_hash:{_hash_value(m.group(1))}>"',
                s,
            )
        elif s.startswith('- [intake] ') and 'medication=' in s:
            import re
            s = re.sub(
                r'medication=(.+)$',
                lambda m: f'medication=<quote_hash:{_hash_value(m.group(1).strip())}>',
                s,
            )
        elif s.startswith('- [intake] ') and 'allergy=' in s:
            import re
            s = re.sub(
                r'allergy=(.+?) reaction=(.+?) severity=(\S+)',
                lambda m: (
                    f'allergy=<quote_hash:{_hash_value(m.group(1))}> '
                    f'reaction=<quote_hash:{_hash_value(m.group(2))}> '
                    f'severity={m.group(3)}'
                ),
                s,
            )
        elif s.startswith('- [intake] ') and 'family_history=' in s:
            import re
            s = re.sub(
                r'family_history=(.+)$',
                lambda m: f'family_history=<quote_hash:{_hash_value(m.group(1).strip())}>',
                s,
            )
        elif s.startswith('- [guideline] '):
            import re
            s = re.sub(
                r'"([^"]+)"',
                lambda m: f'"<quote_hash:{_hash_value(m.group(1))}>"',
                s,
            )
        redacted_lines.append(s)
    return "\n".join(redacted_lines)


def _render_facts_block(extracted: list[ExtractedDocument]) -> str:
    """Format extracted facts as a numbered, inspectable block for the model.
    Each fact line carries the citation tag + page/section + value so the
    finalizer can copy them verbatim into `[lab_pdf]` or `[intake]` citations.
    """
    if not extracted:
        return ""
    lines: list[str] = ["EXTRACTED PATIENT FACTS"]
    for env in extracted:
        if not env.ok:
            lines.append(
                f"- ({env.doc_type}) extraction FAILED: {env.error or 'unknown'} — "
                f"do not invent values from this document."
            )
            continue
        if env.lab_report:
            for r in env.lab_report.results:
                lines.append(
                    f"- [lab_pdf] page={r.citation.page_or_section} "
                    f"field={r.citation.field_or_chunk_id} "
                    f"\"{r.test_name}\" = {r.value} {r.unit} "
                    f"(range {r.reference_range_low}-{r.reference_range_high}, "
                    f"flag={r.abnormal_flag}, collected={r.collection_date})"
                )
        if env.intake_form:
            ifd = env.intake_form
            d = ifd.demographics
            if d.first_name or d.last_name:
                lines.append(
                    f"- [intake] section={d.citation.page_or_section} "
                    f"name={d.first_name or ''} {d.last_name or ''} dob={d.date_of_birth}"
                )
            if ifd.chief_concern:
                lines.append(
                    f"- [intake] section={ifd.chief_concern_citation.page_or_section} "
                    f"chief_concern=\"{ifd.chief_concern}\""
                )
            for m in ifd.current_medications:
                lines.append(
                    f"- [intake] section={m.citation.page_or_section} "
                    f"medication={m.name} {m.dose or ''} {m.frequency or ''}"
                )
            for a in ifd.allergies:
                lines.append(
                    f"- [intake] section={a.citation.page_or_section} "
                    f"allergy={a.substance} reaction={a.reaction or '-'} "
                    f"severity={a.severity or '-'}"
                )
            for fh in ifd.family_history:
                lines.append(
                    f"- [intake] section={fh.citation.page_or_section} "
                    f"family_history={fh.relative}: {fh.condition}"
                )
    return "\n".join(lines)


def _render_evidence_block(evidence: list[GuidelineEvidence]) -> str:
    if not evidence:
        return ""
    lines: list[str] = ["GUIDELINE EVIDENCE"]
    for ge in evidence:
        snippet = ge.text.strip().replace("\n", " ")
        if len(snippet) > 300:
            snippet = snippet[:297] + "..."
        lines.append(
            f"- [guideline] chunk_id={ge.chunk_id} "
            f"({ge.guideline} {ge.section}) \"{snippet}\""
        )
    return "\n".join(lines)


def _compose_user_message(
    *, user_text: str, facts_block: str, evidence_block: str
) -> str:
    parts: list[str] = []
    if user_text:
        parts.append(f"USER QUESTION:\n{user_text}")
    if facts_block:
        parts.append(facts_block)
    if evidence_block:
        parts.append(evidence_block)

    # The closing instruction is composed dynamically so the model
    # doesn't read "do not invent values" as "refuse if there are no
    # patient values" — that mis-reading was the cause of the W1
    # general-knowledge refusal firing on guideline-only retrieval turns.
    closing: list[str] = []
    if evidence_block and not facts_block:
        # Pure guideline retrieval — answer the user's question by
        # summarizing the retrieved snippets. Refusing here would defeat
        # the entire evidence-retriever worker.
        closing.append(
            "This turn has retrieved guideline evidence. Summarize the "
            "snippets above to answer the user's question. End every "
            "clinical sentence with `[guideline]`. Do NOT refuse with "
            "phrases like \"I only answer questions about a specific "
            "patient's chart\" — guideline evidence is in scope."
        )
    elif facts_block and not evidence_block:
        closing.append(
            "Compose a grounded reply from the extracted patient facts above. "
            "Cite each claim with the matching tag (`[lab_pdf]` or `[intake]`). "
            "Do not invent values not listed above."
        )
    elif facts_block and evidence_block:
        closing.append(
            "Compose a grounded reply that combines the extracted patient "
            "facts and the guideline evidence above. Cite patient claims "
            "with `[lab_pdf]` / `[intake]` and guideline claims with "
            "`[guideline]`. Do not invent values not listed above."
        )
    else:
        # No facts, no evidence — refusal path.
        closing.append(
            "There are no extracted facts or retrieved evidence in scope "
            "for this turn. If the question requires a patient source or "
            "a guideline lookup, refuse and ask the user to clarify."
        )
    parts.append(" ".join(closing))
    return "\n\n".join(parts)


def _to_tool_results(
    extracted: list[ExtractedDocument], evidence: list[GuidelineEvidence]
) -> list[dict[str, Any]]:
    """Convert W2 worker outputs into the tool-result shape the W1 verifier
    consumes. Source attribution still works without inventing a parallel
    type system.
    """
    results: list[dict[str, Any]] = []
    for env in extracted:
        results.append(
            {
                "ok": env.ok,
                "data": env.model_dump(mode="json"),
                "source_record_id": env.source_record_id,
                "fetched_at": None,
                "notes": env.notes,
            }
        )
    for ge in evidence:
        results.append(
            {
                "ok": True,
                "data": ge.model_dump(mode="json"),
                "source_record_id": f"guideline/{ge.chunk_id}",
                "fetched_at": None,
                "notes": [],
            }
        )
    return results


def _last_user_text(state: W2State) -> str:
    messages = state.get("messages") or []
    for msg in reversed(messages):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts: list[str] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text":
                    text = block.get("text") or ""
                    if isinstance(text, str):
                        parts.append(text)
            if parts:
                return "\n".join(parts)
    return ""


# Re-export for convenience (handlers can `import json` indirectly).
__all__ = ["finalizer_node"]
_ = json  # avoid unused-import warning; json imported for future tool-result serialization
