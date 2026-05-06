"""W2 LangGraph state machine.

Topology:

    START
      |
      v
    supervisor ----+----> intake_extractor ---+
                   |                          |
                   +----> evidence_retriever -+--+
                   |                             |
                   +----> qa --------------------+--> finalizer --> END
                   |                             |
                   +-----------------------------+

Workers loop back to the supervisor so a single turn can chain extraction
followed by retrieval (e.g., upload a lab PDF and ask "what does USPSTF
recommend for an A1C this high?"). The supervisor terminates the loop by
routing to "final" when extracted facts and/or evidence are sufficient to
compose an answer.

Coexists with the W1 graph (`run_agent` in `graph.py`). The W1 `/chat`
endpoint never hits this state machine — its system prompt cache key stays
unchanged. The W2 `/answer` endpoint owns this graph.
"""
from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.agent.finalizer import finalizer_node
from app.agent.state import W2State
from app.agent.supervisor import supervisor_node, supervisor_route_selector
from app.agent.workers import (
    evidence_retriever_worker,
    intake_extractor_worker,
    qa_worker,
)
from app.logging_setup import get_logger

log = get_logger("agent.w2_graph")

# Hard cap on supervisor loops to prevent runaway routing if a worker fails
# to make progress (e.g., persistence repeatedly fails and intake_extractor
# keeps re-entering pending_documents). 4 covers extract -> retrieve ->
# (re-extract on missing) -> retrieve -> finalize.
MAX_SUPERVISOR_LOOPS = 4


def build_w2_graph() -> Any:
    """Build the compiled LangGraph state machine for the W2 supervisor.

    The compiled graph is invoked via `await graph.ainvoke(state)`.
    """
    builder = StateGraph(W2State)

    builder.add_node("supervisor", supervisor_node)
    builder.add_node("intake_extractor", intake_extractor_worker)
    builder.add_node("evidence_retriever", evidence_retriever_worker)
    builder.add_node("qa", qa_worker)
    builder.add_node("finalizer", finalizer_node)

    builder.add_edge(START, "supervisor")

    builder.add_conditional_edges(
        "supervisor",
        supervisor_route_selector,
        {
            "intake_extractor": "intake_extractor",
            "evidence_retriever": "evidence_retriever",
            "qa": "qa",
            "final": "finalizer",
        },
    )

    # Workers loop back to supervisor — supervisor decides if more routing is
    # needed or to advance to the finalizer.
    builder.add_edge("intake_extractor", "supervisor")
    builder.add_edge("evidence_retriever", "supervisor")
    builder.add_edge("qa", "finalizer")  # qa already produced a reply; just compose+verify
    builder.add_edge("finalizer", END)

    return builder.compile()


_compiled_graph: Any | None = None


def get_w2_graph() -> Any:
    """Process-wide compiled graph singleton. Compilation is non-trivial so
    we only do it once.
    """
    global _compiled_graph
    if _compiled_graph is None:
        _compiled_graph = build_w2_graph()
    return _compiled_graph
