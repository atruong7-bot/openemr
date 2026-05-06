"""`attach_and_extract` tool — Week 2 contract from the PRD.

The PRD requires a tool with this exact signature:

    attach_and_extract(patient_id, file_path, doc_type)

In our wiring the file is already in OpenEMR by the time the tool runs (the
upload happens browser-side via copilot_persist.php action=doc_upload, which
returns the document_id and FHIR uuid). The agent then invokes
`attach_and_extract` with the OpenEMR-assigned identifiers — `patient_id`
maps to the FHIR patient uuid (already on the embed token), `file_path`
maps to the FHIR uuid of the uploaded document, and `doc_type` is one of
{lab_pdf, intake_form}.

This tool is exposed via the supervisor + worker graph but is also
registered for direct tool-loop invocation so a "please re-extract this
document" follow-up turn is a one-tool-call flow.

The tool's return shape mirrors the W1 tool envelope (ok / data /
source_record_id / fetched_at / notes) so the verifier consumes it
uniformly. The extracted document detail is `data["extracted"]`.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.extraction.intake_form import extract_intake_form
from app.extraction.lab_pdf import extract_lab_pdf
from app.extraction.persist import fetch_document_bytes, persist_extraction
from app.logging_setup import get_logger

log = get_logger("tools.document")


async def attach_and_extract(
    patient_id: str,
    file_path: str,
    doc_type: str,
    *,
    embed_token: str | None = None,
    document_id: int | None = None,
) -> dict[str, Any]:
    """Extract structured facts from a document already uploaded to OpenEMR.

    Args:
      patient_id: FHIR patient uuid (informational; auth is via embed_token).
      file_path: FHIR uuid of the uploaded DocumentReference (the receiver
        returned this from the doc_upload action).
      doc_type: 'lab_pdf' or 'intake_form'.
      embed_token: HMAC token that gates this turn. Without it we can't
        fetch the bytes from FHIR Binary (technically the system-scoped
        OAuth covers that, but persistence to copilot_persist.php still
        needs the embed token).

    Returns: W1-shaped tool envelope. `data` carries the ExtractedDocument
    JSON dump.
    """
    if doc_type not in ("lab_pdf", "intake_form"):
        return {
            "ok": False,
            "error": "unavailable",
            "message": f"Unknown doc_type {doc_type!r}",
            "source_record_id": None,
        }
    if not embed_token:
        return {
            "ok": False,
            "error": "config",
            "message": "embed_token missing; agent cannot fetch or persist the document.",
            "source_record_id": None,
        }

    # 1. Pull bytes from OpenEMR FHIR Binary.
    try:
        doc_bytes, mime_type = await fetch_document_bytes(
            fhir_uuid=file_path, embed_token=embed_token
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "attach_and_extract_fetch_failed",
            patient_id=patient_id,
            fhir_uuid=file_path,
            error=str(exc),
        )
        return {
            "ok": False,
            "error": "network",
            "message": "Could not fetch the uploaded document from OpenEMR.",
            "source_record_id": f"openemr/DocumentReference/{file_path}",
        }

    # 2. Extract with the doc-type-specific pipeline.
    if doc_type == "lab_pdf":
        envelope = await extract_lab_pdf(
            doc_bytes,
            mime_type=mime_type,
            document_id=document_id,  # threaded through so persist links rows to docs.id
            fhir_uuid=file_path,
        )
    else:
        envelope = await extract_intake_form(
            doc_bytes,
            mime_type=mime_type,
            document_id=document_id,
            fhir_uuid=file_path,
        )

    if not envelope.ok:
        return {
            "ok": False,
            "error": envelope.error or "unavailable",
            "message": envelope.message
            or "Extraction failed. The original document remains in OpenEMR.",
            "source_record_id": envelope.source_record_id,
            "notes": envelope.notes,
        }

    # 3. Persist derived facts.
    try:
        persisted = await persist_extraction(
            envelope=envelope,
            embed_token=embed_token,
            patient_pid=patient_id,
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "attach_and_extract_persist_failed",
            patient_id=patient_id,
            fhir_uuid=file_path,
            error=str(exc),
        )
        return {
            "ok": False,
            "error": "unavailable",
            "message": (
                "Extraction succeeded but persistence to OpenEMR failed. "
                "The agent will not surface unverified facts — please retry."
            ),
            "source_record_id": envelope.source_record_id,
            "notes": envelope.notes,
        }

    return {
        "ok": True,
        "data": {
            "extracted": envelope.model_dump(mode="json"),
            "persisted": persisted,
        },
        "source_record_id": envelope.source_record_id,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "notes": envelope.notes,
    }
