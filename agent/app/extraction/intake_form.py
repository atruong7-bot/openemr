"""Intake-form extraction pipeline.

Mirrors `lab_pdf.py` for intake forms: rasterize -> VLM -> validate ->
enrich citations -> return ExtractedDocument.

Intake forms in the wild are often handwritten. The VLM does what it can;
when confidence is low we mark requires_review=true so the UI can surface
that to the physician (and downstream persistence sets the allergy/med
rows with a "preliminary" flag in their notes).
"""
from __future__ import annotations

from app.extraction.pdf_utils import find_word_bbox, rasterize_pages
from app.extraction.schemas import (
    Citation,
    ExtractedDocument,
    IntakeForm,
)
from app.extraction.vlm import extract_with_schema
from app.logging_setup import get_logger

log = get_logger("extraction.intake_form")


_INTAKE_SCHEMA_HINT = """\
{
  "demographics": {
    "first_name": "string|null",
    "last_name": "string|null",
    "date_of_birth": "YYYY-MM-DD|null",
    "sex": "male|female|other|unknown|null",
    "phone": "string|null",
    "email": "string|null",
    "street": "string|null",
    "city": "string|null",
    "state": "string|null",
    "postal_code": "string|null",
    "citation": { "source_type": "intake_form", "source_id": "pending",
      "page_or_section": "Demographics", "field_or_chunk_id": "demographics",
      "quote_or_value": "literal text from the demographics section", "bbox": null }
  },
  "chief_concern": "string (required, non-empty)",
  "chief_concern_citation": { "source_type": "intake_form", "source_id": "pending",
    "page_or_section": "Chief Concern", "field_or_chunk_id": "chief_concern",
    "quote_or_value": "literal text", "bbox": null },
  "current_medications": [
    { "name": "string", "dose": "string|null", "frequency": "string|null",
      "citation": { "source_type": "intake_form", "source_id": "pending",
        "page_or_section": "Medications", "field_or_chunk_id": "med[N]",
        "quote_or_value": "literal medication line", "bbox": null } }
  ],
  "allergies": [
    { "substance": "string", "reaction": "string|null",
      "severity": "mild|moderate|severe|unknown|null",
      "citation": { "source_type": "intake_form", "source_id": "pending",
        "page_or_section": "Allergies", "field_or_chunk_id": "allergy[N]",
        "quote_or_value": "literal text", "bbox": null } }
  ],
  "family_history": [
    { "relative": "string (e.g. 'mother', 'father')", "condition": "string",
      "citation": { "source_type": "intake_form", "source_id": "pending",
        "page_or_section": "Family History", "field_or_chunk_id": "family[N]",
        "quote_or_value": "literal text", "bbox": null } }
  ],
  "requires_review": false,
  "confidence": "high|medium|low"
}

NOTE: Set every citation.source_id to the literal string "pending" — the
agent will overwrite it with the canonical DocumentReference UUID after
validation.
"""


_INTAKE_USER_INSTRUCTIONS = """\
Extract patient-intake fields from this scanned form into the schema below.

Rules specific to intake forms:
  - Demographics: only fill fields you can clearly read. Use null otherwise.
  - For Chief Concern: capture the patient's stated reason for the visit
    verbatim (one or two sentences). This is required.
  - Allergies: each row in the allergies section becomes one entry. Common
    "no known drug allergies" / "NKDA" entries: omit them entirely (do NOT
    fabricate an allergy named 'NKDA').
  - Medications: capture name + dose + frequency where present. Skip "n/a"
    or "none" entries.
  - Family history: capture relative + condition pairs (e.g. mother:
    diabetes, father: heart disease). Skip "no family history" / blank.
  - Set requires_review=true when handwriting is partially illegible OR
    fields are ambiguous. The schema requires citation on every fact —
    if you can't cite a section, omit the fact rather than guessing.
"""


async def extract_intake_form(
    file_bytes: bytes,
    *,
    mime_type: str | None,
    document_id: int | None,
    fhir_uuid: str | None,
) -> ExtractedDocument:
    """Run the intake-form extraction pipeline."""
    source_record_id = (
        f"openemr/DocumentReference/{fhir_uuid}"
        if fhir_uuid
        else "openemr/DocumentReference/unknown"
    )

    try:
        pages = rasterize_pages(file_bytes, mime_type=mime_type)
    except Exception as exc:  # noqa: BLE001
        log.warning("intake_form_rasterize_failed", error=str(exc))
        return ExtractedDocument(
            ok=False,
            doc_type="intake_form",
            source_record_id=source_record_id,
            document_id=document_id,
            fhir_uuid=fhir_uuid,
            error="rasterize_failed",
            message="Could not open the document with pymupdf.",
            requires_review=True,
        )

    if not pages:
        return ExtractedDocument(
            ok=False,
            doc_type="intake_form",
            source_record_id=source_record_id,
            document_id=document_id,
            fhir_uuid=fhir_uuid,
            error="empty_document",
            message="Document has zero pages.",
            requires_review=True,
        )

    intake = await extract_with_schema(
        pages=pages,
        schema_cls=IntakeForm,
        user_instructions=_INTAKE_USER_INSTRUCTIONS,
        schema_hint=_INTAKE_SCHEMA_HINT,
    )
    if intake is None:
        return ExtractedDocument(
            ok=False,
            doc_type="intake_form",
            source_record_id=source_record_id,
            document_id=document_id,
            fhir_uuid=fhir_uuid,
            error="schema_invalid",
            message="VLM output failed Pydantic validation after one retry.",
            requires_review=True,
        )

    enriched = _enrich_intake_bboxes(
        intake=intake,
        file_bytes=file_bytes,
        mime_type=mime_type,
        source_id=fhir_uuid or "",
    )

    fields_extracted_count = (
        sum(
            1
            for f in (
                enriched.demographics.first_name,
                enriched.demographics.last_name,
                enriched.demographics.date_of_birth,
                enriched.demographics.sex,
                enriched.demographics.phone,
                enriched.demographics.email,
            )
            if f
        )
        + (1 if enriched.chief_concern else 0)
        + len(enriched.current_medications)
        + len(enriched.allergies)
        + len(enriched.family_history)
    )

    log.info(
        "intake_form_extracted",
        meds=len(enriched.current_medications),
        allergies=len(enriched.allergies),
        family_history=len(enriched.family_history),
        confidence=enriched.confidence,
        requires_review=enriched.requires_review,
        fhir_uuid=fhir_uuid,
    )

    return ExtractedDocument(
        ok=True,
        doc_type="intake_form",
        source_record_id=source_record_id,
        document_id=document_id,
        fhir_uuid=fhir_uuid,
        confidence=enriched.confidence,
        requires_review=enriched.requires_review,
        intake_form=enriched,
        fields_extracted_count=fields_extracted_count,
    )


def _enrich_intake_bboxes(
    *,
    intake: IntakeForm,
    file_bytes: bytes,
    mime_type: str | None,
    source_id: str,
) -> IntakeForm:
    """Populate Citation.source_id and (when text-positioned) Citation.bbox.

    Same logic as the lab pipeline: VLM returns a placeholder source_id, we
    overwrite with the canonical FHIR DocumentReference uuid; bbox lookup
    works for typed PDFs and falls back to None for handwritten / scanned
    image inputs.
    """
    src_id = (
        f"DocumentReference/{source_id}" if source_id else "DocumentReference/unknown"
    )

    def _enrich(citation: Citation) -> Citation:
        bbox: tuple[float, float, float, float] | None = None
        page_number: int | None = None
        try:
            hit = find_word_bbox(
                file_bytes,
                mime_type=mime_type,
                quote=citation.quote_or_value,
                page_number=None,  # intake forms can be 1+ pages, scan all
            )
            if hit is not None and hit.score >= 0.6:
                bbox = hit.bbox
                page_number = hit.page_number
        except Exception as exc:  # noqa: BLE001
            log.warning("intake_bbox_lookup_failed", error=str(exc))

        # Append the resolved page number to the section label so the UI's
        # PDF.js modal opens to the right page. Intake citations come in as
        # section labels ("Medications", "Allergies"); without a parseable
        # `p.<n>` token the modal defaulted to page 1, which is wrong for
        # any field that lives on page 2+ of a multi-page form.
        section = citation.page_or_section
        if page_number is not None and "p." not in section.lower():
            section = f"{section} (p.{page_number})"

        return Citation(
            source_type="intake_form",
            source_id=src_id,
            page_or_section=section,
            field_or_chunk_id=citation.field_or_chunk_id,
            quote_or_value=citation.quote_or_value,
            bbox=bbox,
        )

    enriched_demo = intake.demographics.model_copy(
        update={"citation": _enrich(intake.demographics.citation)}
    )
    enriched_cc_citation = _enrich(intake.chief_concern_citation)
    enriched_meds = [
        m.model_copy(update={"citation": _enrich(m.citation)})
        for m in intake.current_medications
    ]
    enriched_allergies = [
        a.model_copy(update={"citation": _enrich(a.citation)}) for a in intake.allergies
    ]
    enriched_fh = [
        fh.model_copy(update={"citation": _enrich(fh.citation)})
        for fh in intake.family_history
    ]
    return intake.model_copy(
        update={
            "demographics": enriched_demo,
            "chief_concern_citation": enriched_cc_citation,
            "current_medications": enriched_meds,
            "allergies": enriched_allergies,
            "family_history": enriched_fh,
        }
    )
