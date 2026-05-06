"""W2 LangGraph state schema.

Week 1's `run_agent` was a hand-rolled tool loop over a plain message list — no
formal state object. Week 2 introduces a multi-agent graph (supervisor + 2
workers + finalizer + verifier) and with it the first formal state schema.

The state is passed through every node; nodes return a partial dict that the
graph merges (LangGraph's add-style reducers). Only the supervisor and the
finalizer mutate `messages`; workers append to `extracted_facts` /
`evidence` / `routing_history` only.

PHI handling: `messages` is the conversation; we redact for tracing in
`tracing.safe_generation`. State itself is not persisted; in-process per session.
"""
from __future__ import annotations

from typing import Annotated, Any, Literal, TypedDict

from app.extraction.schemas import ExtractedDocument, GuidelineEvidence

Route = Literal["intake_extractor", "evidence_retriever", "qa", "final"]


class PendingDocument(TypedDict):
    """A document the user has uploaded that the supervisor must dispatch to
    `intake_extractor`. The byte fetch happens inside the worker via FHIR Binary.
    """

    document_id: int
    fhir_uuid: str
    doc_type: Literal["lab_pdf", "intake_form"]


class RoutingDecision(TypedDict):
    """One supervisor handoff. Logged to Langfuse and accumulated on state for
    the verifier and the eval `factually_consistent` rubric to inspect.
    """

    from_node: str
    to_node: Route
    reason: str
    state_summary: dict[str, Any]


def _append(prev: list[Any] | None, new: list[Any] | None) -> list[Any]:
    """LangGraph reducer: concatenate-on-merge for list-typed state fields."""
    return list(prev or []) + list(new or [])


class W2State(TypedDict, total=False):
    """Multi-agent state. `total=False` so workers can return partial deltas."""

    # Conversation history. Same shape as the W1 message list (Anthropic content
    # blocks). The finalizer composes the model reply onto this list.
    messages: Annotated[list[dict[str, Any]], _append]

    # Authoritative patient identity (from the verified embed token). NEVER
    # modified by workers — set by the entry node only.
    patient_pid: str | None

    # Documents queued for extraction. Cleared as the supervisor dispatches them.
    pending_documents: Annotated[list[PendingDocument], _append]

    # Worker outputs. Both workers append; verifier reads.
    extracted_facts: Annotated[list[ExtractedDocument], _append]
    evidence: Annotated[list[GuidelineEvidence], _append]

    # Inspectability: every supervisor decision lands here.
    routing_history: Annotated[list[RoutingDecision], _append]

    # Session bookkeeping carried through the graph for tracing/audit.
    session_id: str
    eval_case_id: str | None

    # Embed token forwarded to OpenEMR endpoints (Binary fetch + persist).
    # Set by the entry node from the request header; never derived from the
    # user message body. Stays internal to the graph; never logged or echoed.
    embed_token: str | None

    # Final composed reply (set by the finalizer node, consumed by the
    # endpoint). Verifier may rewrite via `revised_reply`.
    reply: str | None
    revised_reply: str | None

    # Verification result from the W1 verifier (extended with W2 rules).
    # Populated by the finalizer after the model composes the reply.
    verification: dict[str, Any] | None

    # Langfuse trace handle for this turn. Opened by the /answer endpoint
    # before invoking the graph and consumed by every node that issues an
    # Anthropic call (finalizer, qa_worker via run_agent, etc.) so each
    # sub-call attaches a generation/span to the same parent trace. When
    # Langfuse is unconfigured this is a `_NullTrace` and every span call
    # is a no-op.
    trace: Any
