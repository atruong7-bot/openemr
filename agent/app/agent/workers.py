"""W2 worker nodes.

Three workers run inside the W2 LangGraph state machine:

  - `intake_extractor_worker` — runs the VLM extraction pipeline over each
    pending document, persists derived facts via the OpenEMR PHP receiver,
    and returns `ExtractedDocument` envelopes onto state.

  - `evidence_retriever_worker` — runs hybrid retrieval over the guideline
    corpus and returns top-k `GuidelineEvidence` chunks onto state.

  - `qa_worker` — wraps the W1 `run_agent` tool loop. The W1 chat path
    (`/chat`) still calls `run_agent` directly; this worker exposes the
    same logic to the W2 graph for plain patient-record questions, so
    `/answer` can satisfy a UC-2 chat turn without needing supervisor
    handoffs to extractor or retriever.

Each worker returns a *partial* state delta. LangGraph merges via the
reducers declared on `W2State`.

PHI handling: workers MUST not write raw extracted text or document content
to logs. Counts and confidence flags only.
"""
from __future__ import annotations

from typing import Any

from app.agent.state import RoutingDecision, W2State
from app.extraction.schemas import ExtractedDocument, GuidelineEvidence
from app.logging_setup import get_logger

log = get_logger("agent.workers")


# ---------------------------------------------------------------------------
# intake_extractor_worker
# ---------------------------------------------------------------------------

async def intake_extractor_worker(state: W2State) -> dict[str, Any]:
    """Process every pending document. Late-imports the extractor module
    so the supervisor graph can be constructed without pymupdf installed
    (relevant for unit tests of routing logic).
    """
    from app.agent import tracing

    pending = state.get("pending_documents") or []
    if not pending:
        return {}

    import time as _time
    started = _time.monotonic()

    work_span = tracing._safe_span(
        tracing.get_trace_for_session(state.get("session_id")),
        name="intake_extractor.work",
        input={"pending_count": len(pending), "doc_types": [p.get("doc_type") for p in pending]},
    )

    # Late import: pymupdf is a heavyweight dep we only pull in when the
    # extractor actually runs. Lets supervisor unit tests avoid it.
    from app.extraction.lab_pdf import extract_lab_pdf
    from app.extraction.intake_form import extract_intake_form
    from app.extraction.persist import fetch_document_bytes, persist_extraction

    extracted: list[ExtractedDocument] = []
    embed_token = state.get("embed_token")  # set by the entry node, not by user input
    if not isinstance(embed_token, str) or not embed_token:
        # Without an embed token we can't fetch the document bytes from FHIR
        # Binary, and we can't persist via copilot_persist.php. Surface
        # explicit failure rather than silently returning empty extractions.
        log.warning("intake_extractor_no_embed_token", session_id=state.get("session_id"))
        for pd in pending:
            extracted.append(
                ExtractedDocument(
                    ok=False,
                    doc_type=pd["doc_type"],
                    source_record_id=f"openemr/DocumentReference/{pd['fhir_uuid']}",
                    document_id=pd.get("document_id"),
                    fhir_uuid=pd.get("fhir_uuid"),
                    error="config",
                    message="Embed token not present in agent state; cannot fetch or persist.",
                    requires_review=True,
                )
            )
        return {
            "extracted_facts": extracted,
            "pending_documents": [],
            "routing_history": _worker_handoff_records("intake_extractor", len(pending), 0),
        }

    successes = 0
    for pd in pending:
        log.info(
            "intake_extractor_start",
            session_id=state.get("session_id"),
            doc_type=pd["doc_type"],
            fhir_uuid=pd["fhir_uuid"],
        )
        try:
            doc_bytes, mime_type = await fetch_document_bytes(
                fhir_uuid=pd["fhir_uuid"],
                embed_token=embed_token,
            )
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "intake_extractor_fetch_failed",
                session_id=state.get("session_id"),
                fhir_uuid=pd["fhir_uuid"],
                error=str(exc),
            )
            extracted.append(
                ExtractedDocument(
                    ok=False,
                    doc_type=pd["doc_type"],
                    source_record_id=f"openemr/DocumentReference/{pd['fhir_uuid']}",
                    document_id=pd.get("document_id"),
                    fhir_uuid=pd.get("fhir_uuid"),
                    error="network",
                    message="Failed to fetch document bytes from OpenEMR.",
                    requires_review=True,
                )
            )
            continue

        if pd["doc_type"] == "lab_pdf":
            envelope = await extract_lab_pdf(
                doc_bytes,
                mime_type=mime_type,
                document_id=pd.get("document_id"),
                fhir_uuid=pd["fhir_uuid"],
            )
        else:
            envelope = await extract_intake_form(
                doc_bytes,
                mime_type=mime_type,
                document_id=pd.get("document_id"),
                fhir_uuid=pd["fhir_uuid"],
            )

        if envelope.ok:
            try:
                await persist_extraction(
                    envelope=envelope,
                    embed_token=embed_token,
                    patient_pid=state.get("patient_pid"),
                )
                successes += 1
            except Exception as exc:  # noqa: BLE001
                log.warning(
                    "intake_extractor_persist_failed",
                    session_id=state.get("session_id"),
                    fhir_uuid=pd["fhir_uuid"],
                    error=str(exc),
                )
                envelope = envelope.model_copy(
                    update={
                        "ok": False,
                        "error": "persistence_failed",
                        "message": "Extraction succeeded but persistence to OpenEMR failed.",
                        "requires_review": True,
                    }
                )

        extracted.append(envelope)

    log.info(
        "intake_extractor_complete",
        session_id=state.get("session_id"),
        attempted=len(pending),
        succeeded=successes,
    )
    duration_ms = int((_time.monotonic() - started) * 1000)
    confidences = [
        env.confidence for env in extracted if env.ok and env.confidence is not None
    ]
    fields_total = sum(env.fields_extracted_count for env in extracted if env.ok)
    try:
        work_span.end(output={
            "attempted": len(pending),
            "succeeded": successes,
            "duration_ms": duration_ms,
            "confidence_levels": confidences,
            "fields_extracted_total": fields_total,
            "requires_review_count": sum(
                1 for env in extracted if env.ok and env.requires_review
            ),
        })
    except Exception:  # noqa: BLE001
        pass
    return {
        "extracted_facts": extracted,
        "pending_documents": [],  # consumed
        "routing_history": _worker_handoff_records(
            "intake_extractor", len(pending), successes
        ),
    }


def _worker_handoff_records(
    worker: str, attempted: int, succeeded: int
) -> list[RoutingDecision]:
    return [
        {
            "from_node": worker,
            "to_node": "supervisor",  # type: ignore[typeddict-item]
            "reason": f"{worker} done: attempted={attempted} succeeded={succeeded}",
            "state_summary": {"attempted": attempted, "succeeded": succeeded},
        }
    ]


# ---------------------------------------------------------------------------
# evidence_retriever_worker
# ---------------------------------------------------------------------------

async def evidence_retriever_worker(state: W2State) -> dict[str, Any]:
    """Run hybrid retrieval over the guideline corpus.

    Builds a query from the most recent user message and (when present) the
    just-extracted facts. Patient identifiers and demographics are NEVER
    forwarded to the retriever — query rewriting strips them. See
    W2_ARCHITECTURE.md s "Security s4: No PHI in retrieval".
    """
    # Late-import so the rag dependencies (pymupdf, rank-bm25, openai) are
    # only loaded when retrieval runs.
    from app.agent import tracing
    from app.rag.retriever import search_guidelines

    user_text = _last_user_text(state)
    extracted_summary = _summarize_extracted_for_query(state.get("extracted_facts") or [])
    query = _rewrite_query_for_retrieval(user_text, extracted_summary)

    import time as _time
    started = _time.monotonic()

    work_span = tracing._safe_span(
        tracing.get_trace_for_session(state.get("session_id")),
        name="evidence_retriever.work",
        input={"query_length": len(query)},
    )

    if not query.strip():
        log.info("evidence_retriever_empty_query", session_id=state.get("session_id"))
        try:
            work_span.end(output={
                "hits": 0,
                "skip_reason": "empty_query",
                "duration_ms": int((_time.monotonic() - started) * 1000),
            })
        except Exception:  # noqa: BLE001
            pass
        return {
            "evidence": [],
            "routing_history": _worker_handoff_records("evidence_retriever", 0, 0),
        }

    log.info(
        "evidence_retriever_start",
        session_id=state.get("session_id"),
        query_length=len(query),
    )
    try:
        evidence: list[GuidelineEvidence] = await search_guidelines(query, k=5)
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "evidence_retriever_failed",
            session_id=state.get("session_id"),
            error=str(exc),
        )
        evidence = []

    log.info(
        "evidence_retriever_complete",
        session_id=state.get("session_id"),
        hits=len(evidence),
    )
    try:
        work_span.end(output={
            "hits": len(evidence),
            "chunk_ids": [ev.chunk_id for ev in evidence],
            "duration_ms": int((_time.monotonic() - started) * 1000),
            "guidelines_referenced": sorted(set(ev.guideline for ev in evidence)),
        })
    except Exception:  # noqa: BLE001
        pass
    return {
        "evidence": evidence,
        "routing_history": _worker_handoff_records(
            "evidence_retriever", 1, 1 if evidence else 0
        ),
    }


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


def _summarize_extracted_for_query(extracted: list[ExtractedDocument]) -> str:
    """One-line summary of the most clinically-relevant extracted values, for
    appending to the retrieval query. PHI-free: test names + abnormal values
    only, never patient names or DOBs.
    """
    bits: list[str] = []
    for env in extracted:
        if not env.ok or env.lab_report is None:
            continue
        for r in env.lab_report.results:
            if r.abnormal_flag in {"high", "low", "critical_high", "critical_low"}:
                # e.g. "high A1C %" — guideline retrieval cares about which
                # test was abnormal, not the patient's specific value.
                bits.append(f"{r.abnormal_flag} {r.test_name} {r.unit}")
    return " ".join(bits)


def _rewrite_query_for_retrieval(user_text: str, extracted_summary: str) -> str:
    """PHI-stripping query rewriter.

    Removes anything that looks like a patient identifier (digits-only, DOBs,
    phone-number-shaped) and keeps the clinical phrasing. Then appends the
    abnormal-fact summary so retrieval can see the "what to look up" without
    seeing the "for whom."
    """
    import re

    # Strip digit-heavy tokens (MRNs, DOBs, phone numbers).
    cleaned = re.sub(r"\b\d{4,}\b", " ", user_text)
    cleaned = re.sub(r"\b\d{1,2}/\d{1,2}/\d{2,4}\b", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    if extracted_summary:
        return f"{cleaned} {extracted_summary}".strip()
    return cleaned


# ---------------------------------------------------------------------------
# qa_worker — wraps W1 run_agent
# ---------------------------------------------------------------------------

async def qa_worker(state: W2State) -> dict[str, Any]:
    """Delegate plain patient-record questions to the W1 chat loop.

    This is the cheapest, safest way to honor `qa` in the W2 graph: we call
    the existing `run_agent` with the same arguments the W1 `/chat` endpoint
    uses. The system prompt and tool schemas are unchanged, so the prompt
    cache key is the same as W1 traffic — no cache miss penalty when the W2
    graph routes to qa.
    """
    from app.agent.graph import run_agent

    user_text = _last_user_text(state)
    if not user_text.strip():
        return {"reply": "(no user message)", "routing_history": []}

    result = await run_agent(
        message=user_text,
        session_id=state.get("session_id"),
        patient_pid=state.get("patient_pid"),
        eval_case_id=state.get("eval_case_id"),
    )

    # Surface the W1 reply onto W2 state. The verifier in `run_agent` already
    # ran; W2 does not double-verify a qa-only turn.
    return {
        "reply": result.reply,
        "verification": (
            result.verification.to_dict() if result.verification else None
        ),
        "routing_history": [
            {
                "from_node": "qa",
                "to_node": "supervisor",  # type: ignore[typeddict-item]
                "reason": f"W1 chat-loop returned ({len(result.tool_calls)} tool calls)",
                "state_summary": {
                    "tool_calls": [t.name for t in result.tool_calls],
                    "verifier_passed": (
                        result.verification.passed if result.verification else None
                    ),
                },
            }
        ],
    }
