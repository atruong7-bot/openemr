"""FastAPI entrypoint for the Clinical Co-Pilot agent.

Exposes:
  GET  /              - the static single-page chat UI
  GET  /healthz       - liveness probe (used by Railway)
  GET  /readyz        - readiness probe (validates env config is present)
  POST /chat          - one agent turn: input message + session_id -> response

The chat handler delegates to the LangGraph agent in `app.agent.graph`. This
file only owns HTTP concerns: parsing, dispatching, error mapping. Actual
orchestration lives downstream.
"""
from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.agent import tracing
from app.agent.graph import run_agent
from app.audit import build_payload as build_audit_payload, schedule as schedule_audit
from app.auth import EmbedPrincipal, require_embed_principal
from app.config import get_settings
from app.logging_setup import configure_logging, get_logger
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
    return FileResponse(index)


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
