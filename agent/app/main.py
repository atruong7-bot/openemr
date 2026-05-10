"""FastAPI entrypoint for the Clinical Co-Pilot agent.

Exposes:
  GET  /              - the static single-page chat UI
  GET  /healthz       - liveness probe (used by Railway)
  GET  /readyz        - readiness probe (validates env config is present)
  POST /chat          - W1 path: one agent turn (input message + session_id -> response)
  POST /extract       - W2: extract a single uploaded document (lab_pdf or intake_form)
  POST /answer        - W2: full supervisor + workers + finalizer + verifier

The W1 chat handler delegates to the hand-rolled tool loop in
`app.agent.graph` (unchanged so the prompt-cache key is preserved). The W2
handlers run the LangGraph state machine in `app.agent.w2_graph`. Both
share the same trust boundary (HMAC embed token).

This file only owns HTTP concerns: parsing, dispatching, error mapping.
Actual orchestration lives downstream.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent import tracing
from app.agent.graph import run_agent
from app.audit import build_payload as build_audit_payload, schedule as schedule_audit
from app.auth import EmbedPrincipal, require_embed_principal
from app.config import get_settings
from app.logging_setup import configure_logging, get_logger
from app.tools.document_tools import attach_and_extract
from app.tools.openemr_client import OpenEMRAuthError, get_openemr_client

STATIC_DIR = Path(__file__).parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    configure_logging(settings.log_level)
    log = get_logger("startup")
    log.info(
        "agent_service_starting",
        anthropic_enabled=settings.anthropic_enabled,
        langfuse_enabled=settings.langfuse_enabled,
        openemr_enabled=settings.openemr_enabled,
        model=settings.anthropic_model,
    )
    yield
    log.info("agent_service_stopping")
    tracing.flush()


app = FastAPI(
    title="Clinical Co-Pilot Agent",
    description="OpenEMR Clinical Co-Pilot - Early Submission build",
    version="0.1.0",
    lifespan=lifespan,
)

_settings = get_settings()
if _settings.allowed_embed_origin_list:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_settings.allowed_embed_origin_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "X-Copilot-Token"],
    )

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=8000)
    session_id: str | None = Field(
        default=None,
        description="Conversation session ID. If omitted a new one is generated.",
    )
    # patient_pid is NOT accepted from the client. It is derived from the
    # verified embed token so the agent cannot be tricked into pulling a
    # different patient's chart by a malicious request body.


class ToolCallTrace(BaseModel):
    name: str
    duration_ms: int
    ok: bool
    error: str | None = None


class ChatResponse(BaseModel):
    session_id: str
    reply: str
    tool_calls: list[ToolCallTrace] = []
    verification: dict[str, Any] = {}
    trace_url: str | None = None


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
async def readyz() -> JSONResponse:
    """Readiness probe.

    `openemr_enabled` only reports config presence. The deploy where the agent
    most often *looks* ready but isn't is one where the env vars are set but
    the OAuth client is disabled / unregistered / missing scopes — the token
    endpoint rejects every request and every chat answers "no record found."
    Probe the token endpoint here so the deploy fails readiness loudly when
    that happens. The token client caches the bearer until it expires, so the
    actual HTTP call only happens on cold start or after expiry.
    """
    settings = get_settings()
    components: dict[str, Any] = {
        "anthropic": settings.anthropic_enabled,
        "langfuse": settings.langfuse_enabled,
        "openemr_configured": settings.openemr_enabled,
        "embed_auth_configured": settings.embed_auth_enabled,
    }

    openemr_status: dict[str, Any] = {"reachable": None, "error": None}
    if settings.openemr_enabled:
        try:
            client = get_openemr_client()
            await client.get_token()
            openemr_status["reachable"] = True
        except OpenEMRAuthError as exc:
            # Token endpoint refused us. The reason is either invalid_scope,
            # client disabled/not_trusted, or unknown_client. Surface verbatim
            # so the operator can match the message to DEPLOY.md troubleshooting.
            openemr_status["reachable"] = False
            openemr_status["error"] = str(exc)[:300]
        except Exception as exc:  # noqa: BLE001
            openemr_status["reachable"] = False
            openemr_status["error"] = f"unexpected: {type(exc).__name__}: {str(exc)[:200]}"

    components["openemr_token_endpoint"] = openemr_status

    # W2 components — reported but NOT gating. Operators can deploy with no
    # OpenAI/Cohere keys and the agent stays "ready" — RAG is degraded but
    # /chat and /extract still work. This is the lowest-risk way to add new
    # subsystems to a deployed service.
    components["w2"] = {
        "openai_embedding_configured": settings.openai_embedding_enabled,
        "cohere_configured": settings.cohere_enabled,  # Thursday work; advisory only
        "rag_corpus_path": settings.rag_corpus_path,
    }

    ready = (
        components["anthropic"]
        and components["openemr_configured"]
        and components["embed_auth_configured"]
        and openemr_status["reachable"] is True
    )
    return JSONResponse(
        status_code=200 if ready else 503,
        content={"ready": ready, "components": components},
    )


@app.get("/")
async def root() -> FileResponse:
    index = STATIC_DIR / "index.html"
    if not index.exists():
        raise HTTPException(status_code=503, detail="UI not yet built")
    # Cache-disable: the iframe is bundled with the agent service and the
    # browser otherwise caches index.html across deploys, so a fresh build
    # of /upload_and_extract handler logic doesn't reach the user without
    # a cache-bust. The HTML payload is tiny (one file, ~25 KB), so the
    # bandwidth cost is negligible.
    return FileResponse(
        index,
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.post("/chat", response_model=ChatResponse)
async def chat(
    req: ChatRequest,
    principal: EmbedPrincipal = Depends(require_embed_principal),
    x_copilot_token: str | None = Header(default=None, alias="X-Copilot-Token"),
) -> ChatResponse:
    log = get_logger("chat")
    session_id = req.session_id or str(uuid.uuid4())
    log.info(
        "chat_request_received",
        session_id=session_id,
        user_id=principal.user_id,
        patient_pid=principal.patient_pid,
        message_length=len(req.message),
    )

    result = await run_agent(
        message=req.message,
        session_id=session_id,
        patient_pid=principal.patient_pid,
    )

    # Schedule audit POST AFTER the response payload is built so any failure
    # in the audit path cannot affect the physician's reply. The audit
    # endpoint re-verifies the embed token; we forward the same one we
    # received. Skipped when the token isn't present (eval / test paths).
    if x_copilot_token and result.verification is not None:
        verification_dict = result.verification.to_dict()
        schedule_audit(
            embed_token=x_copilot_token,
            payload=build_audit_payload(
                session_id=result.session_id,
                prompt=req.message,
                reply=result.reply,
                tool_call_names=[t.name for t in result.tool_calls],
                verification_passed=verification_dict.get("passed"),
                verification_rewritten=verification_dict.get("rewritten"),
                trace_url=result.trace_url,
                model=result.model,
                input_tokens=result.input_tokens,
                output_tokens=result.output_tokens,
                cache_read_tokens=result.cache_read_tokens,
                cache_creation_tokens=result.cache_creation_tokens,
                total_duration_ms=result.total_duration_ms,
            ),
        )

    return ChatResponse(
        session_id=result.session_id,
        reply=result.reply,
        tool_calls=[
            ToolCallTrace(
                name=t.name,
                duration_ms=t.duration_ms,
                ok=t.ok,
                error=t.error,
            )
            for t in result.tool_calls
        ],
        verification=result.verification.to_dict() if result.verification else {"status": "skipped"},
        trace_url=result.trace_url,
    )


# ---------------------------------------------------------------------------
# Week 2 endpoints — extract + answer
# ---------------------------------------------------------------------------


class ExtractRequest(BaseModel):
    """One document to extract.

    The browser uploads the file via /interface/patient_file/summary/copilot_persist.php
    (action=doc_upload) — that endpoint returns `document_id` and `fhir_uuid`.
    The browser then calls this endpoint with those identifiers; we fetch
    the bytes from FHIR Binary and run the extraction.
    """

    fhir_uuid: str = Field(..., min_length=8, max_length=64)
    doc_type: str = Field(..., pattern="^(lab_pdf|intake_form)$")


class ExtractResponse(BaseModel):
    ok: bool
    extracted: dict[str, Any] | None = None
    persisted: dict[str, Any] | None = None
    error: str | None = None
    message: str | None = None
    source_record_id: str | None = None
    document_id: int | None = None
    fhir_uuid: str | None = None


@app.post("/extract", response_model=ExtractResponse)
async def extract(
    req: ExtractRequest,
    principal: EmbedPrincipal = Depends(require_embed_principal),
    x_copilot_token: str | None = Header(default=None, alias="X-Copilot-Token"),
) -> ExtractResponse:
    """Extract structured facts from a document already uploaded to OpenEMR.

    Use this endpoint when the document already lives in OpenEMR (e.g. a
    follow-up "re-extract this lab" turn). Use `/upload_and_extract` for the
    common case where the browser is uploading a fresh file.
    """
    log = get_logger("extract")
    log.info(
        "extract_request",
        user_id=principal.user_id,
        patient_pid=principal.patient_pid,
        doc_type=req.doc_type,
        fhir_uuid=req.fhir_uuid,
    )

    result = await attach_and_extract(
        patient_id=principal.patient_pid,
        file_path=req.fhir_uuid,
        doc_type=req.doc_type,
        embed_token=x_copilot_token,
    )

    return ExtractResponse(
        ok=bool(result.get("ok")),
        extracted=(result.get("data") or {}).get("extracted"),
        persisted=(result.get("data") or {}).get("persisted"),
        error=result.get("error"),
        message=result.get("message"),
        source_record_id=result.get("source_record_id"),
    )


@app.get("/pdf/{fhir_uuid}")
async def pdf_proxy(
    fhir_uuid: str,
    page: int = 1,
    raw: int = 0,
    width: int = 0,
    principal: EmbedPrincipal = Depends(require_embed_principal),
    x_copilot_token: str | None = Header(default=None, alias="X-Copilot-Token"),
) -> Response:
    """Stream a document by FHIR Binary id for the citation bbox overlay.

    Default behavior renders the requested ``page`` of the source PDF to a
    PNG via PyMuPDF and returns the rasterized image. This sidesteps PDF.js
    color-rendering issues (some lab PDFs use color spaces PDF.js doesn't
    handle correctly, producing tinted output in the browser even though the
    source PDF is normal white-on-black). PyMuPDF rasterization is the same
    code path the bbox extractor uses, so the rendered image is pixel-aligned
    with the bbox coordinates by construction.

    Pass ``?raw=1`` to bypass rasterization and stream the raw bytes (used
    for downloads or for clients that want to render the PDF themselves).

    Image inputs (PNG/JPG, e.g. scanned intake forms) are streamed unchanged
    regardless of ``raw``.

    The token's ``patient_pid`` claim is verified, but we cannot enforce that
    ``fhir_uuid`` belongs to that patient without an extra FHIR lookup; the
    upstream OpenEMR scope check is the authority on read access. This is
    the same trust posture as ``/extract``.
    """
    from app.extraction.persist import (
        OpenEMRAPIError,
        OpenEMRForbiddenError,
        fetch_document_bytes,
    )

    log = get_logger("pdf_proxy")
    log.info(
        "pdf_proxy_request",
        user_id=principal.user_id,
        patient_pid=principal.patient_pid,
        fhir_uuid=fhir_uuid,
        page=page,
        raw=raw,
    )

    try:
        body, mime = await fetch_document_bytes(
            fhir_uuid=fhir_uuid,
            embed_token=x_copilot_token or "",
        )
    except OpenEMRForbiddenError as exc:
        raise HTTPException(status_code=403, detail="forbidden") from exc
    except OpenEMRAPIError as exc:
        raise HTTPException(status_code=exc.status, detail="upstream_error") from exc

    is_pdf = mime.startswith("application/pdf") or mime.startswith("application/octet-stream")
    if not is_pdf or raw:
        # Image input or explicit raw request — stream untouched.
        return Response(
            content=body,
            media_type=mime,
            headers={"Cache-Control": "private, max-age=300"},
        )

    # Rasterize the requested page to PNG via PyMuPDF.
    #
    # When the client passes ?width=N, render at the exact pixel width N
    # (computed from the page's native size). The browser then displays
    # the PNG 1:1 with no CSS scaling → razor-sharp text at the user's
    # actual viewport size. This sidesteps every browser interpolation
    # algorithm — quality is whatever PyMuPDF produces at the requested
    # resolution, which is print-quality at typical viewport widths.
    #
    # Without ?width, fall back to 200 DPI (~1700px wide for letter
    # pages) — a sensible default for clients that haven't measured
    # their viewport.
    try:
        import fitz  # PyMuPDF

        doc = fitz.open(stream=body, filetype="pdf")
        try:
            n_pages = doc.page_count
            page_idx = max(0, min(page - 1, n_pages - 1))
            pdf_page = doc[page_idx]
            if width and width > 0:
                # Bound width to a sane range so a malicious / typo'd
                # query can't make the agent rasterize a 50000px image.
                target_width = max(400, min(width, 4000))
                page_width_pt = pdf_page.rect.width or 612.0
                # PyMuPDF uses a transformation matrix; scale = pixels / pts.
                scale = target_width / page_width_pt
                matrix = fitz.Matrix(scale, scale)
                pix = pdf_page.get_pixmap(matrix=matrix, alpha=False)
            else:
                pix = pdf_page.get_pixmap(dpi=200, alpha=False)
            png_bytes = pix.tobytes("png")
        finally:
            doc.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("pdf_rasterize_failed", error=str(exc))
        # Fall back to the raw PDF if rasterization fails — the browser
        # might still render it acceptably.
        return Response(
            content=body,
            media_type=mime,
            headers={"Cache-Control": "private, max-age=300"},
        )

    return Response(
        content=png_bytes,
        media_type="image/png",
        headers={
            "Cache-Control": "private, max-age=300",
            "X-PDF-Page": str(page_idx + 1),
            "X-PDF-Total-Pages": str(n_pages),
        },
    )


@app.post("/upload_and_extract", response_model=ExtractResponse)
async def upload_and_extract(
    doc_type: str = Form(...),
    document: UploadFile = File(...),
    principal: EmbedPrincipal = Depends(require_embed_principal),
    x_copilot_token: str | None = Header(default=None, alias="X-Copilot-Token"),
) -> ExtractResponse:
    """End-to-end: browser uploads a file -> agent forwards to copilot_persist.php
    (action=doc_upload) to land it in OpenEMR -> agent extracts -> agent
    persists derived facts via copilot_persist.php (action=lab_results /
    action=intake_form).

    This avoids needing CORS on the OpenEMR-side persist endpoint — all
    cross-service POSTs originate from the agent server, not the browser.
    """
    log = get_logger("upload_and_extract")
    if doc_type not in ("lab_pdf", "intake_form"):
        raise HTTPException(status_code=400, detail="bad_doc_type")
    if x_copilot_token is None:
        raise HTTPException(status_code=401, detail="missing_token")

    file_bytes = await document.read()
    filename = document.filename or "document"
    mime = document.content_type or "application/octet-stream"

    log.info(
        "upload_and_extract_start",
        user_id=principal.user_id,
        patient_pid=principal.patient_pid,
        doc_type=doc_type,
        filename=filename,
        mime=mime,
        size=len(file_bytes),
    )

    # 1. Forward the multipart upload to copilot_persist.php (action=doc_upload).
    import httpx

    settings = get_settings()
    persist_base = settings.openemr_persist_endpoint or (
        (settings.openemr_base_url or "").rstrip("/")
        + "/interface/patient_file/summary/copilot_persist.php"
    )
    if not persist_base.startswith("http"):
        raise HTTPException(status_code=503, detail="persist_endpoint_not_configured")

    try:
        async with httpx.AsyncClient(timeout=30.0) as http:
            upload_resp = await http.post(
                persist_base,
                headers={"X-Copilot-Token": x_copilot_token},
                data={"action": "doc_upload", "doc_type": doc_type},
                files={"document": (filename, file_bytes, mime)},
            )
    except httpx.HTTPError as exc:
        log.warning("upload_forward_network_error", error=str(exc))
        return ExtractResponse(
            ok=False, error="network", message="Failed to upload to OpenEMR."
        )
    if upload_resp.status_code != 200:
        log.warning(
            "upload_forward_http_error",
            status_code=upload_resp.status_code,
            body=upload_resp.text[:200],
        )
        return ExtractResponse(
            ok=False,
            error="upload_failed",
            message=f"OpenEMR returned {upload_resp.status_code} on upload.",
        )

    upload_payload = upload_resp.json()
    document_id = upload_payload.get("document_id")
    fhir_uuid = upload_payload.get("fhir_uuid")
    if not fhir_uuid:
        return ExtractResponse(
            ok=False,
            error="upload_failed",
            message="OpenEMR did not return a FHIR uuid for the upload.",
        )

    # 2. Run extraction + persistence using the now-stored document.
    result = await attach_and_extract(
        patient_id=principal.patient_pid,
        file_path=fhir_uuid,
        doc_type=doc_type,
        embed_token=x_copilot_token,
        document_id=document_id,
    )
    return ExtractResponse(
        ok=bool(result.get("ok")),
        extracted=(result.get("data") or {}).get("extracted"),
        persisted=(result.get("data") or {}).get("persisted"),
        error=result.get("error"),
        message=result.get("message"),
        source_record_id=result.get("source_record_id"),
        document_id=document_id,
        fhir_uuid=fhir_uuid,
    )


class AnswerRequest(BaseModel):
    """One W2 supervisor turn.

    Two ways to put document context on state:

      - `attachments`: list of `{fhir_uuid, doc_type}` pairs. The supervisor
        routes these to the `intake_extractor` worker which fetches +
        extracts + persists fresh. Use this when the document was just
        uploaded but not yet extracted in this session.

      - `extracted_facts`: list of already-extracted `ExtractedDocument`
        envelopes (the same shape the `/upload_and_extract` endpoint
        returns). Use this on a follow-up turn so the model can answer
        from the prior extraction without re-paying for VLM tokens. The
        server still validates each envelope through the Pydantic model.
    """

    message: str = Field(..., min_length=1, max_length=8000)
    session_id: str | None = None
    attachments: list[dict[str, Any]] = Field(default_factory=list)
    extracted_facts: list[dict[str, Any]] = Field(default_factory=list)


class AnswerResponse(BaseModel):
    session_id: str
    reply: str
    routing_history: list[dict[str, Any]] = Field(default_factory=list)
    extracted_count: int = 0
    evidence_count: int = 0
    extracted_facts: list[dict[str, Any]] = Field(default_factory=list)
    evidence: list[dict[str, Any]] = Field(default_factory=list)
    verification: dict[str, Any] = Field(default_factory=dict)
    trace_url: str | None = None


@app.post("/answer", response_model=AnswerResponse)
async def answer(
    req: AnswerRequest,
    principal: EmbedPrincipal = Depends(require_embed_principal),
    x_copilot_token: str | None = Header(default=None, alias="X-Copilot-Token"),
) -> AnswerResponse:
    """Run the W2 supervisor + workers + finalizer + verifier graph."""
    from app.agent.w2_graph import get_w2_graph

    log = get_logger("answer")
    session_id = req.session_id or str(uuid.uuid4())

    # Build initial state. patient_pid comes from the embed token (not from
    # any client field) — same trust posture as /chat.
    pending: list[dict[str, Any]] = []
    for att in req.attachments:
        if (
            isinstance(att, dict)
            and isinstance(att.get("fhir_uuid"), str)
            and att.get("doc_type") in ("lab_pdf", "intake_form")
        ):
            pending.append(
                {
                    "fhir_uuid": att["fhir_uuid"],
                    "doc_type": att["doc_type"],
                    "document_id": att.get("document_id"),
                }
            )

    # Re-hydrate previously-extracted facts (sent by the client from a
    # prior /upload_and_extract turn). Validate each envelope so a
    # malformed payload doesn't poison the supervisor.
    from app.extraction.schemas import ExtractedDocument
    seed_facts: list[ExtractedDocument] = []
    for raw in req.extracted_facts or []:
        try:
            seed_facts.append(ExtractedDocument.model_validate(raw))
        except Exception as exc:  # noqa: BLE001
            get_logger("answer").warning(
                "answer_seed_fact_invalid", error=str(exc)
            )

    # Open a Langfuse trace for this W2 turn so finalizer + workers can
    # attach generation spans. Without this every Anthropic call inside
    # the graph runs untraced and the operator dashboard is empty.
    #
    # The trace is registered in a process-global session_id -> trace
    # registry rather than passed through LangGraph state, because the
    # state-passing semantics don't reliably preserve Langfuse's
    # StatefulTraceClient handles across node boundaries (the handle's
    # underlying queue connection gets lost in the dict copy).
    trace = tracing.start_trace(
        name="w2_answer_turn",
        session_id=session_id,
        eval_case_id=None,
        metadata={
            "patient_pid": principal.patient_pid,
            "attachments": len(pending),
            "seed_extracted_facts": len(seed_facts),
            "endpoint": "/answer",
        },
    )
    tracing.register_trace(session_id, trace)

    initial_state: dict[str, Any] = {
        "messages": [{"role": "user", "content": req.message}],
        "patient_pid": principal.patient_pid,
        "pending_documents": pending,
        "extracted_facts": seed_facts,
        "evidence": [],
        "routing_history": [],
        "session_id": session_id,
        "eval_case_id": None,
        "embed_token": x_copilot_token,
        "reply": None,
        "revised_reply": None,
        "trace": trace,
    }

    log.info(
        "answer_request_seed",
        raw_extracted_facts_in_body=len(req.extracted_facts or []),
        seeded_facts_after_validation=len(seed_facts),
        attachments_in_body=len(req.attachments or []),
    )
    log.info(
        "answer_request",
        user_id=principal.user_id,
        patient_pid=principal.patient_pid,
        attachments=len(pending),
        message_length=len(req.message),
    )

    graph = get_w2_graph()
    final_state = await graph.ainvoke(
        initial_state,
        config={"recursion_limit": 16},
    )

    # Serialize Pydantic objects to JSON-friendly dicts. The state mixes
    # plain dicts (RoutingDecision) and Pydantic models (ExtractedDocument,
    # GuidelineEvidence) — only the latter need .model_dump().
    def _maybe_dump(obj: Any) -> dict[str, Any]:
        if hasattr(obj, "model_dump"):
            return obj.model_dump(mode="json")
        return obj

    # Close out the trace with the final reply summary so operators can
    # see end-to-end input/output in Langfuse without exporting raw PHI.
    try:
        trace.update(
            output={
                "reply_length": len((final_state.get("reply") or "")),
                "extracted_facts_count": len(final_state.get("extracted_facts") or []),
                "evidence_count": len(final_state.get("evidence") or []),
                "verification_passed": (
                    (final_state.get("verification") or {}).get("passed")
                ),
                "route_path": "→".join(
                    rd.get("to_node", "?")
                    for rd in (final_state.get("routing_history") or [])
                ),
            }
        )
    except Exception:  # noqa: BLE001
        pass
    try:
        tracing.flush()
    except Exception:  # noqa: BLE001
        pass
    tracing.unregister_trace(session_id)

    return AnswerResponse(
        session_id=session_id,
        reply=final_state.get("reply") or "(no response)",
        routing_history=final_state.get("routing_history") or [],
        extracted_count=len(final_state.get("extracted_facts") or []),
        evidence_count=len(final_state.get("evidence") or []),
        extracted_facts=[_maybe_dump(e) for e in (final_state.get("extracted_facts") or [])],
        evidence=[_maybe_dump(e) for e in (final_state.get("evidence") or [])],
        verification=final_state.get("verification") or {},
        trace_url=tracing.trace_url(trace),
    )
