"""Supervisor node for the W2 multi-agent graph.

Behavior (W2_ARCHITECTURE.md s "Multi-Agent Graph -> Supervisor"):

  1. **Default behavior is deterministic.** No LLM call when the route is
     obvious from state shape and message text. Cost stays bounded; trace
     stays inspectable; the supervisor cannot hallucinate a route.
  2. LLM is invoked only on ambiguous turns — kept as a future hook; not
     used in the MVP path (see `_llm_route`, currently unreachable).
  3. Every routing decision is appended to `state["routing_history"]` so
     the verifier and the eval `factually_consistent` rubric can inspect
     the full path through the graph.

The supervisor itself is a pure function over state. It produces the routing
delta; LangGraph dispatches to the named worker.
"""
from __future__ import annotations

import re
from typing import Any

from app.agent.state import RoutingDecision, Route, W2State
from app.logging_setup import get_logger

log = get_logger("agent.supervisor")


# Phrasing that signals "I want guideline-backed advice" rather than "I want
# a patient-record fact." Kept narrow on purpose — false-positive routes to
# the retriever are cheap (the worker can return zero hits) but false-positive
# routes to qa are expensive (the model answers without the evidence it needs).
_EVIDENCE_PATTERNS = (
    re.compile(r"\b(recommend|recommendation|recommended)\b", re.IGNORECASE),
    re.compile(r"\b(screen(?:ing)?|standard of care|guideline|guidelines)\b", re.IGNORECASE),
    re.compile(r"\b(uspstf|usptf|ada|jnc[-]?8|aha|acc|cdc)\b", re.IGNORECASE),
    re.compile(r"\bwhen (?:should|do you|to)\b", re.IGNORECASE),
)


def _looks_like_evidence_question(text: str) -> bool:
    return any(p.search(text) for p in _EVIDENCE_PATTERNS)


def _last_user_text(state: W2State) -> str:
    """Pull the most recent user-authored text from messages.

    Messages can be plain strings or Anthropic-style content-block lists.
    Keep this defensive so a malformed message doesn't crash the supervisor.
    """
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


def _state_summary(state: W2State) -> dict[str, Any]:
    """A tiny dict suitable for Langfuse — counts only, never raw content."""
    return {
        "pending_documents_count": len(state.get("pending_documents") or []),
        "extracted_facts_count": len(state.get("extracted_facts") or []),
        "evidence_count": len(state.get("evidence") or []),
        "messages_count": len(state.get("messages") or []),
        "has_patient": bool(state.get("patient_pid")),
    }


def decide_route(state: W2State) -> tuple[Route, str]:
    """Pure routing function. Returns (route, reason).

    Ordered checks; first match wins.

    Routing priorities:
      1. Pending documents must be extracted first.
      2. If the user is asking a guideline-shaped question AND the evidence
         retriever hasn't run yet this turn, route to it — even when
         extracted patient facts are already in state. Mixed questions
         (patient context + guideline lookup) need BOTH classes of source.
      3. Otherwise, if material is already on state (extracted facts or
         retrieved evidence), compose the final answer.
      4. Pure guideline question with empty state → retriever (existing
         cold path).
      5. Default → W1 qa worker.
    """
    pending = state.get("pending_documents") or []
    extracted = state.get("extracted_facts") or []
    evidence = state.get("evidence") or []
    history = state.get("routing_history") or []
    user_text = _last_user_text(state)

    if pending:
        return ("intake_extractor", f"{len(pending)} pending document(s) to extract before answering")

    # Has the evidence retriever already run this turn? If yes, we must
    # NOT re-route to it (we'd loop). We detect prior retrieval by the
    # presence of an `evidence_retriever` `to_node` in routing_history.
    retriever_ran = any(
        isinstance(h, dict) and h.get("to_node") == "evidence_retriever"
        for h in history
    )

    # The user is asking for guideline-backed advice and the retriever
    # hasn't run yet. Run it now, even if extracted_facts is non-empty.
    # This handles mixed questions like "Given his CBC, what does ADA
    # recommend?" — the supervisor needs both patient-class and
    # guideline-class sources before composing the final answer.
    if _looks_like_evidence_question(user_text) and not retriever_ran:
        return ("evidence_retriever", "user message references guideline/recommendation phrasing")

    # We have material to compose a grounded answer (either retrieved
    # evidence, extracted facts, or both). Finalize.
    if extracted or evidence:
        return ("final", "have extracted facts and/or guideline evidence; composing answer")

    return ("qa", "plain patient-record question; routing to W1 chat-loop worker")


def supervisor_node(state: W2State) -> dict[str, Any]:
    """LangGraph node. Annotates state with the routing decision.

    The actual dispatch is handled by LangGraph's conditional edges (see
    `graph.py s build_w2_graph`). This node only writes the decision into
    `routing_history` so the trace + verifier can inspect it.

    The supervisor's decision is logged as a Langfuse span on the parent
    turn trace (when configured) so dashboards show the route path
    alongside extraction + evidence-retrieval timing.
    """
    from app.agent import tracing

    route, reason = decide_route(state)
    summary = _state_summary(state)
    decision: RoutingDecision = {
        "from_node": "supervisor",
        "to_node": route,
        "reason": reason,
        "state_summary": summary,
    }
    log.info(
        "supervisor_route",
        session_id=state.get("session_id"),
        route=route,
        reason=reason,
        **summary,
    )
    span = tracing._safe_span(
        tracing.get_trace_for_session(state.get("session_id")),
        name="supervisor.route",
        input=summary,
        metadata={"route_to": route, "reason": reason},
    )
    try:
        span.end(output={"route_to": route})
    except Exception:  # noqa: BLE001
        pass
    return {"routing_history": [decision]}


def supervisor_route_selector(state: W2State) -> Route:
    """Edge selector: returns the route name for `add_conditional_edges`.

    Reads the most recent routing decision instead of recomputing — keeps the
    decision and the dispatch in sync if the supervisor's state-summary
    changes (e.g., a worker extends `pending_documents` mid-graph).
    """
    history = state.get("routing_history") or []
    if not history:
        # Defensive: should never hit if supervisor_node ran first.
        return "qa"
    return history[-1]["to_node"]
