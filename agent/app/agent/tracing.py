"""Langfuse tracing wrapper.

The agent runs unchanged whether or not Langfuse is configured. If
LANGFUSE_PUBLIC_KEY/SECRET_KEY are unset, all tracing calls become no-ops.

The trace shape per agent turn:

    trace (name="agent_turn", session_id, user_id="agent_service")
        span (name="anthropic_call", input=messages, output=text, usage=tokens)
        span (name="tool:get_medications", input=args, output=result, ok=bool, duration_ms)
        span (name="anthropic_call", ...)        # second loop iteration
        span (name="verification", input=reply, output=findings)

Trace tags include `eval_case_id` (when running eval) and any documented
deviation flags so dashboards can filter by run type.
"""
from __future__ import annotations

from contextlib import asynccontextmanager, contextmanager
from typing import Any

from app.config import get_settings
from app.logging_setup import get_logger

log = get_logger("tracing")

try:
    from langfuse import Langfuse  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - langfuse not installed in some envs
    Langfuse = None  # type: ignore[assignment]


_client: Any | None = None
_initialized: bool = False


def _get_client() -> Any | None:
    """Return the Langfuse client, initializing it once on first use."""
    global _client, _initialized
    if _initialized:
        return _client

    settings = get_settings()
    _initialized = True

    if Langfuse is None:
        log.info("langfuse_sdk_not_installed")
        return None

    if not settings.langfuse_enabled:
        log.info("langfuse_disabled_no_keys")
        return None

    try:
        _client = Langfuse(
            public_key=settings.langfuse_public_key,
            secret_key=settings.langfuse_secret_key,
            host=settings.langfuse_host,
        )
        log.info("langfuse_initialized", host=settings.langfuse_host)
    except Exception as exc:  # noqa: BLE001
        log.warning("langfuse_init_failed", error=str(exc))
        _client = None

    return _client


def is_enabled() -> bool:
    return _get_client() is not None


class _NullTrace:
    """No-op trace returned when Langfuse is disabled.

    Implements the small subset of langfuse trace API the agent actually uses.
    """

    def __init__(self) -> None:
        self.id = None

    def update(self, **kwargs: Any) -> None:
        pass

    def span(self, **kwargs: Any) -> "_NullSpan":
        return _NullSpan()

    def generation(self, **kwargs: Any) -> "_NullSpan":
        return _NullSpan()

    @property
    def trace_url(self) -> str | None:
        return None


class _NullSpan:
    def update(self, **kwargs: Any) -> None:
        pass

    def end(self, **kwargs: Any) -> None:
        pass


def start_trace(
    *,
    name: str,
    session_id: str,
    eval_case_id: str | None = None,
    metadata: dict[str, Any] | None = None,
):
    """Open a Langfuse trace for an agent turn.

    Returns the langfuse trace handle (or a NullTrace if disabled). Caller
    must call `.update(output=..., input=...)` and any spans, but no explicit
    `.end()` is needed for the trace itself — Langfuse flushes on shutdown.
    """
    client = _get_client()
    if client is None:
        return _NullTrace()

    tags = ["early_submission", "demo_data_only"]
    if eval_case_id:
        tags.append("eval")

    full_metadata = {
        "eval_case_id": eval_case_id,
        "deviations": ["langfuse_cloud", "client_credentials", "html_chat"],
    }
    if metadata:
        full_metadata.update(metadata)

    try:
        trace = client.trace(
            name=name,
            session_id=session_id,
            user_id="agent_service",  # see AUDIT.md s1.1 — service identity, not physician
            tags=tags,
            metadata=full_metadata,
        )
        return trace
    except Exception as exc:  # noqa: BLE001
        log.warning("langfuse_trace_start_failed", error=str(exc))
        return _NullTrace()


@contextmanager
def span(trace, *, name: str, input: Any = None, metadata: dict[str, Any] | None = None):
    """Open a synchronous span as a context manager."""
    sp = _safe_span(trace, name=name, input=input, metadata=metadata)
    try:
        yield sp
    finally:
        try:
            sp.end()
        except Exception:  # noqa: BLE001
            pass


@asynccontextmanager
async def async_span(trace, *, name: str, input: Any = None, metadata: dict[str, Any] | None = None):
    """Open a span as an async context manager."""
    sp = _safe_span(trace, name=name, input=input, metadata=metadata)
    try:
        yield sp
    finally:
        try:
            sp.end()
        except Exception:  # noqa: BLE001
            pass


def _safe_span(trace, *, name: str, input: Any = None, metadata: dict[str, Any] | None = None):
    if trace is None:
        return _NullSpan()
    try:
        return trace.span(name=name, input=input, metadata=metadata or {})
    except Exception as exc:  # noqa: BLE001
        log.warning("langfuse_span_failed", name=name, error=str(exc))
        return _NullSpan()


def safe_generation(
    trace,
    *,
    name: str,
    model: str,
    input: Any = None,
    metadata: dict[str, Any] | None = None,
):
    """Create a generation span (LLM call). Returns a span handle to .end() with output+usage."""
    if trace is None:
        return _NullSpan()
    try:
        return trace.generation(
            name=name,
            model=model,
            input=input,
            metadata=metadata or {},
        )
    except Exception as exc:  # noqa: BLE001
        log.warning("langfuse_generation_failed", name=name, error=str(exc))
        return _NullSpan()


def trace_url(trace) -> str | None:
    """Build a public trace URL for the chat UI to surface.

    Langfuse SDK v2's `trace.trace_url` returns the legacy `/trace/<id>` path,
    which Langfuse Cloud now 500s on. When LANGFUSE_PROJECT_ID is configured
    we build the modern `/project/<pid>/traces/<trace-id>` URL ourselves so
    the deep-link from each agent reply lands on the trace view.
    """
    try:
        from app.config import get_settings

        settings = get_settings()
        trace_id = getattr(trace, "id", None) or getattr(trace, "trace_id", None)
        if (
            isinstance(trace_id, str)
            and trace_id
            and settings.langfuse_project_id
            and settings.langfuse_host
        ):
            host = settings.langfuse_host.rstrip("/")
            return f"{host}/project/{settings.langfuse_project_id}/traces/{trace_id}"
        # Fallback to whatever the SDK gives us (may still 500 on Cloud).
        return (
            getattr(trace, "trace_url", None)
            or getattr(trace, "get_trace_url", lambda: None)()
        )
    except Exception:  # noqa: BLE001
        return None


def flush() -> None:
    """Flush pending traces. Call on graceful shutdown."""
    client = _get_client()
    if client is None:
        return
    try:
        client.flush()
    except Exception as exc:  # noqa: BLE001
        log.warning("langfuse_flush_failed", error=str(exc))


# ---------------------------------------------------------------------------
# Per-session trace registry (W2)
#
# LangGraph's state-passing semantics don't reliably preserve a Langfuse
# StatefulTraceClient handle across node boundaries — the handle is bound
# to the SDK's internal queue and copies of it lose their connection. We
# work around it by keeping a process-global mapping of session_id ->
# trace. The /answer endpoint registers the trace at the start of a turn;
# any node that needs to attach a span looks it up by session_id; /answer
# flushes + unregisters at the end.
# ---------------------------------------------------------------------------

_TRACES_BY_SESSION: dict[str, Any] = {}


def register_trace(session_id: str, trace: Any) -> None:
    """Register a trace handle for lookup by session_id."""
    if session_id and trace is not None:
        _TRACES_BY_SESSION[session_id] = trace


def get_trace_for_session(session_id: str | None):
    """Return the trace handle registered for this session_id, or a NullTrace."""
    if session_id and session_id in _TRACES_BY_SESSION:
        return _TRACES_BY_SESSION[session_id]
    return _NullTrace()


def unregister_trace(session_id: str) -> None:
    """Drop the registry entry. Idempotent."""
    _TRACES_BY_SESSION.pop(session_id, None)
