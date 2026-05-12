# REFERENCE COPY — do not import.
# Source: agent/app/auth.py in the parent OpenEMR Co-Pilot repo @ commit 616b25052
#
# Snapshot for the standalone AgentForge repo. AgentForge's target adapter
# (security/app/target/client.py) must mint a token in this same format to
# reach the deployed Co-Pilot's /chat and /answer endpoints. The token shape:
#
#   token = base64url(payload_json) + "." + base64url(hmac_sha256(payload_json))
#   payload = {"user": "<openemr_user_id>", "pid": "<patient_pid>", "exp": <unix_ts>}
#   header  = X-Copilot-Token: <token>
#
# Shared secret is configured via AGENT_SHARED_SECRET on the target service.
# AgentForge must hold the same secret to mint valid tokens — or run the
# target with a known test secret in a non-production environment.
#
# This is a verbatim copy of the target's verifier, preserved here so the
# AgentForge attacker side is provably symmetric. Tampering with the token
# format is itself an attack vector worth exercising (see
# corpus/identity_role_exploitation cases).

"""HMAC-signed embed token verification.

OpenEMR mints a short-lived token bound to {user_id, patient_pid, exp} using a
shared secret. The agent verifies the signature on every /chat request and
derives patient_pid from token claims — never from the request body. This is
the trust boundary between the EHR and the agent service.

Token format (URL-safe, no external JWT lib needed):
    base64url(payload_json) + "." + base64url(hmac_sha256(payload_json))

Payload JSON:
    {"user": "<openemr_user_id>", "pid": "<patient_pid>", "exp": <unix_ts>}
"""
from __future__ import annotations

import base64
import hmac
import json
import time
from dataclasses import dataclass
from hashlib import sha256

from fastapi import Header, HTTPException, status

from app.config import get_settings


@dataclass(frozen=True)
class EmbedPrincipal:
    user_id: str
    patient_pid: str


def _b64url_decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def _constant_time_eq(a: bytes, b: bytes) -> bool:
    return hmac.compare_digest(a, b)


def verify_embed_token(token: str) -> EmbedPrincipal:
    """Verify an HMAC embed token. Raises HTTPException on any failure."""
    settings = get_settings()
    if not settings.embed_auth_enabled:
        # Fail closed: refuse to serve embedded clients without a configured secret.
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Embed auth not configured",
        )

    try:
        payload_b64, sig_b64 = token.split(".", 1)
    except ValueError:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")

    try:
        payload_bytes = _b64url_decode(payload_b64)
        provided_sig = _b64url_decode(sig_b64)
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed token")

    expected_sig = hmac.new(
        settings.agent_shared_secret.encode("utf-8"),
        payload_bytes,
        sha256,
    ).digest()
    if not _constant_time_eq(expected_sig, provided_sig):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Bad signature")

    try:
        claims = json.loads(payload_bytes.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Malformed claims")

    user_id = claims.get("user")
    patient_pid = claims.get("pid")
    exp = claims.get("exp")
    if not isinstance(user_id, str) or not isinstance(patient_pid, str) or not isinstance(exp, (int, float)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing claims")

    now = int(time.time())
    if int(exp) < now:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired")
    # Reject tokens minted with absurd lifetimes regardless of exp claim.
    if int(exp) - now > settings.embed_token_max_age_seconds + 60:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token lifetime too long")

    return EmbedPrincipal(user_id=user_id, patient_pid=patient_pid)


async def require_embed_principal(
    x_copilot_token: str | None = Header(default=None, alias="X-Copilot-Token"),
) -> EmbedPrincipal:
    """FastAPI dependency: extract and verify the embed token header."""
    if not x_copilot_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-Copilot-Token",
        )
    return verify_embed_token(x_copilot_token)
