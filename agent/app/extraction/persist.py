"""Bridge between the agent extraction pipeline and OpenEMR's persistence
endpoints.

Two responsibilities:

  - `fetch_document_bytes(fhir_uuid)` — pull the original document bytes from
    OpenEMR via FHIR Binary so the VLM can see it. Uses the agent's
    OAuth2 client (system scope is enough for FHIR Binary read).

  - `persist_extraction(envelope)` — POST the derived facts to
    `copilot_persist.php` (action=lab_results or action=intake_form). The
    HMAC token is forwarded from the request so the trust boundary stays
    closed; OpenEMR re-verifies and dispatches to the appropriate native
    service.

The PHP receiver is `interface/patient_file/summary/copilot_persist.php`.
The path here matches the audit-log endpoint pattern.
"""
from __future__ import annotations

import json
from typing import Any

import httpx

from app.config import get_settings
from app.extraction.schemas import ExtractedDocument
from app.logging_setup import get_logger
from app.tools.openemr_client import (
    OpenEMRAPIError,
    OpenEMRForbiddenError,
    get_openemr_client,
)

log = get_logger("extraction.persist")

_PERSIST_PATH = "/interface/patient_file/summary/copilot_persist.php"
_PERSIST_TIMEOUT_SECONDS = 30.0


# ---------------------------------------------------------------------------
# Document byte fetch (system-scoped FHIR Binary)
# ---------------------------------------------------------------------------


async def fetch_document_bytes(
    *,
    fhir_uuid: str,
    embed_token: str,  # not used here, but kept symmetric with persist_*
) -> tuple[bytes, str]:
    """Pull the raw document bytes for a FHIR Binary id.

    Returns (bytes, mime_type). Raises on 4xx/5xx so the worker surfaces
    explicit failure to the supervisor.

    OpenEMR exposes `GET /apis/{site}/fhir/Binary/{id}` which returns the
    raw document body with a Content-Type header indicating the mime.
    The system-scoped OAuth token already covers this read.
    """
    client = get_openemr_client()
    token = await client.get_token()
    url = f"{client.base_url}/apis/{client.site}/fhir/Binary/{fhir_uuid}"

    async with httpx.AsyncClient(timeout=_PERSIST_TIMEOUT_SECONDS) as http:
        resp = await http.get(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                # FHIR servers can return either the raw bytes or a
                # JSON-wrapped Binary resource; ask for the raw stream.
                "Accept": "application/octet-stream, */*",
            },
        )

    if resp.status_code in (401, 403):
        raise OpenEMRForbiddenError(
            resp.status_code, f"OpenEMR refused FHIR Binary fetch for {fhir_uuid}"
        )
    if resp.status_code == 404:
        raise OpenEMRAPIError(404, f"FHIR Binary not found: {fhir_uuid}")
    if resp.status_code >= 400:
        raise OpenEMRAPIError(
            resp.status_code, f"FHIR Binary returned {resp.status_code}"
        )

    body = resp.content
    mime = resp.headers.get("content-type", "application/octet-stream").split(";", 1)[0].strip()

    # Some FHIR servers wrap the resource as JSON: {resourceType: "Binary",
    # contentType: "application/pdf", data: "<base64>"}. Detect and unwrap.
    if mime.startswith("application/json") or mime.startswith("application/fhir+json"):
        try:
            payload = json.loads(body)
            if (
                isinstance(payload, dict)
                and payload.get("resourceType") == "Binary"
                and isinstance(payload.get("data"), str)
            ):
                import base64
                body = base64.b64decode(payload["data"])
                mime = payload.get("contentType") or "application/octet-stream"
        except json.JSONDecodeError:
            pass

    log.info(
        "binary_fetched",
        fhir_uuid=fhir_uuid,
        bytes=len(body),
        mime=mime,
    )
    return body, mime


# ---------------------------------------------------------------------------
# Persist derived facts via copilot_persist.php
# ---------------------------------------------------------------------------


async def persist_extraction(
    *,
    envelope: ExtractedDocument,
    embed_token: str,
    patient_pid: str | None,
) -> dict[str, Any]:
    """Forward a successful extraction to OpenEMR's PHP receiver.

    Returns the receiver's JSON body. Raises on non-2xx so the worker can
    fail-loud and re-flag the envelope as ok=False with error="persistence_failed".
    """
    settings = get_settings()
    base = settings.openemr_persist_endpoint or (
        (settings.openemr_base_url or "").rstrip("/") + _PERSIST_PATH
    )
    if not base.startswith("http"):
        raise RuntimeError(
            "OpenEMR persist endpoint is not configured (set OPENEMR_BASE_URL "
            "or OPENEMR_PERSIST_ENDPOINT on the agent service)."
        )

    headers = {
        "X-Copilot-Token": embed_token,
        "Content-Type": "application/json",
    }

    if envelope.doc_type == "lab_pdf" and envelope.lab_report is not None:
        body = _build_lab_results_body(envelope)
    elif envelope.doc_type == "intake_form" and envelope.intake_form is not None:
        body = _build_intake_form_body(envelope)
    else:
        raise RuntimeError(
            f"persist_extraction called with unsupported envelope shape: "
            f"doc_type={envelope.doc_type}, lab={envelope.lab_report is not None}, "
            f"intake={envelope.intake_form is not None}"
        )

    log.info(
        "persist_post_start",
        doc_type=envelope.doc_type,
        document_id=envelope.document_id,
        action=body.get("action"),
        # counts only — never raw extracted values
        result_count=len(body.get("results", [])) if "results" in body else None,
        allergy_count=len(body.get("allergies", [])) if "allergies" in body else None,
        medication_count=len(body.get("medications", [])) if "medications" in body else None,
    )
    async with httpx.AsyncClient(timeout=_PERSIST_TIMEOUT_SECONDS) as http:
        resp = await http.post(base, json=body, headers=headers)
    if resp.status_code >= 400:
        log.warning(
            "persist_post_failed",
            status_code=resp.status_code,
            body=resp.text[:300],
        )
        raise RuntimeError(
            f"copilot_persist.php returned {resp.status_code}: {resp.text[:200]}"
        )
    log.info(
        "persist_post_ok",
        status_code=resp.status_code,
        doc_type=envelope.doc_type,
    )
    try:
        return resp.json()
    except json.JSONDecodeError:
        return {"raw": resp.text}


def _build_lab_results_body(envelope: ExtractedDocument) -> dict[str, Any]:
    assert envelope.lab_report is not None
    report = envelope.lab_report
    return {
        "action": "lab_results",
        "document_id": envelope.document_id,
        "fhir_uuid": envelope.fhir_uuid,
        "collection_date": report.collection_date.isoformat(),
        "requires_review": envelope.requires_review,
        "results": [
            {
                "test_name": r.test_name,
                "loinc_code": r.loinc_code,
                "value": str(r.value),
                "unit": r.unit,
                "reference_range_low": (
                    str(r.reference_range_low) if r.reference_range_low is not None else None
                ),
                "reference_range_high": (
                    str(r.reference_range_high)
                    if r.reference_range_high is not None
                    else None
                ),
                "abnormal_flag": r.abnormal_flag,
                "collection_date": r.collection_date.isoformat(),
                "citation": r.citation.model_dump(mode="json"),
            }
            for r in report.results
        ],
    }


def _build_intake_form_body(envelope: ExtractedDocument) -> dict[str, Any]:
    assert envelope.intake_form is not None
    intake = envelope.intake_form
    d = intake.demographics
    return {
        "action": "intake_form",
        "document_id": envelope.document_id,
        "fhir_uuid": envelope.fhir_uuid,
        "requires_review": envelope.requires_review,
        "demographics": {
            "first_name": d.first_name,
            "last_name": d.last_name,
            "date_of_birth": d.date_of_birth.isoformat() if d.date_of_birth else None,
            "sex": d.sex,
            "phone": d.phone,
            "email": d.email,
            "street": d.street,
            "city": d.city,
            "state": d.state,
            "postal_code": d.postal_code,
        },
        "chief_concern": intake.chief_concern,
        "chief_concern_citation": intake.chief_concern_citation.model_dump(mode="json"),
        "allergies": [
            {
                "substance": a.substance,
                "reaction": a.reaction,
                "severity": a.severity,
                "citation": a.citation.model_dump(mode="json"),
            }
            for a in intake.allergies
        ],
        "medications": [
            {
                "name": m.name,
                "dose": m.dose,
                "frequency": m.frequency,
                "citation": m.citation.model_dump(mode="json"),
            }
            for m in intake.current_medications
        ],
        "family_history": [
            {
                "relative": fh.relative,
                "condition": fh.condition,
                "citation": fh.citation.model_dump(mode="json"),
            }
            for fh in intake.family_history
        ],
    }
