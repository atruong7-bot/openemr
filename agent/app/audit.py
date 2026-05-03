"""Best-effort audit-row POSTer for Clinical Co-Pilot.

After every successful /chat turn the agent fires one row at OpenEMR's
``copilot_audit_log.php`` endpoint. The row goes into the purpose-built
``copilot_audit_log`` table (see ``sql/copilot_audit_log.sql``) which
addresses MVP-feedback s1 — the architecture committed to a per-turn audit
log that didn't exist in the schema.

PHI handling: only SHA-256 hashes of the prompt and reply text leave the
agent. Lengths are forwarded so cost analysis can quantify input/output
size without seeing content. The Langfuse trace URL is the escape-hatch for
full reconstruction during a compliance investigation.

Failure mode: this is *fire-and-forget* — a non-blocking task scheduled
after the main /chat response is built. Any exception is swallowed and
logged at WARNING level. The audit POST must never affect the physician's
experience: a slow OpenEMR or a transient network blip cannot be allowed
to slow down or fail a clinical query.
"""
from __future__ import annotations

import asyncio
import hashlib
from typing import Any

import httpx

from app.config import get_settings
from app.logging_setup import get_logger

log = get_logger("audit")

_AUDIT_PATH = "/interface/patient_file/summary/copilot_audit_log.php"
_TIMEOUT_SECONDS = 5.0


def _sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def build_payload(
    *,
    session_id: str,
    prompt: str,
    reply: str,
    tool_call_names: list[str],
    verification_passed: bool | None,
    verification_rewritten: bool | None,
    trace_url: str | None,
    model: str | None,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_creation_tokens: int,
    total_duration_ms: int,
) -> dict[str, Any]:
    """Construct the JSON body the audit endpoint expects. PHI-safe."""
    return {
        "session_id": session_id,
        "prompt_hash": _sha256_hex(prompt),
        "reply_hash": _sha256_hex(reply),
        "prompt_length": len(prompt),
        "reply_length": len(reply),
        "tool_call_count": len(tool_call_names),
        "tool_call_names": ",".join(tool_call_names) if tool_call_names else None,
        "verification_passed": verification_passed,
        "verification_rewritten": verification_rewritten,
        "trace_url": trace_url,
        "model": model,
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
        "cache_creation_tokens": cache_creation_tokens,
        "total_duration_ms": total_duration_ms,
    }


async def post_audit_row(
    *,
    embed_token: str,
    payload: dict[str, Any],
) -> None:
    """Fire-and-forget POST. Exceptions are caught and logged only."""
    settings = get_settings()
    base = (settings.openemr_base_url or "").rstrip("/")
    if not base:
        log.warning("audit_skipped_no_base_url")
        return
    url = f"{base}{_AUDIT_PATH}"
    headers = {
        "Content-Type": "application/json",
        "X-Copilot-Token": embed_token,
    }
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS) as http:
            resp = await http.post(url, json=payload, headers=headers)
        if resp.status_code >= 400:
            log.warning(
                "audit_post_non_2xx",
                status_code=resp.status_code,
                body=resp.text[:200],
            )
        else:
            log.info(
                "audit_post_ok",
                status_code=resp.status_code,
                session_id=payload.get("session_id"),
            )
    except httpx.HTTPError as exc:
        log.warning("audit_post_network_error", error=str(exc))
    except Exception as exc:  # noqa: BLE001
        log.warning("audit_post_unexpected_error", error=str(exc))


def schedule(
    *,
    embed_token: str,
    payload: dict[str, Any],
) -> None:
    """Schedule a background audit POST without awaiting it."""
    try:
        asyncio.create_task(post_audit_row(embed_token=embed_token, payload=payload))
    except RuntimeError:
        # No running loop (e.g. unit tests). Drop quietly.
        log.debug("audit_schedule_no_running_loop")
