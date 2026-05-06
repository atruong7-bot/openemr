"""Lab-PDF extraction pipeline.

Inputs: raw bytes of a PDF or image (PNG/JPG). The OpenEMR FHIR Binary
endpoint returns either format depending on what was uploaded.

Pipeline:

    bytes
      |
      v
    rasterize_pages(...)   -> list[PageImage]
      |
      v
    vlm.extract_with_schema(LabReport schema_hint)
      |
      v
    enrich_bboxes(...)     -> populate Citation.bbox via word-position lookup
      |
      v
    return ExtractedDocument(ok=True, doc_type="lab_pdf", lab_report=...)

On any failure: returns ExtractedDocument(ok=False, ...) with a structured
error code so the supervisor / verifier can refuse cleanly.
"""
from __future__ import annotations

from app.extraction.pdf_utils import find_word_bbox, rasterize_pages
from app.extraction.schemas import (
    Citation,
    ExtractedDocument,
    LabReport,
    LabResult,
)
from app.extraction.vlm import extract_with_schema
from app.logging_setup import get_logger

log = get_logger("extraction.lab_pdf")


# Schema-hint string the VLM sees. Kept compact and aligned with the
# Pydantic class. If schemas.LabReport drifts, update this verbatim.
_LAB_SCHEMA_HINT = """\
{
  "ordering_provider": "string|null",
  "collection_date": "YYYY-MM-DD",
  "results": [
    {
      "test_name": "string (required)",
      "loinc_code": "string|null",
      "value": "decimal as string (e.g. '8.2')",
      "unit": "string (required, e.g. 'mg/dL', '%')",
      "reference_range_low": "decimal as string|null",
      "reference_range_high": "decimal as string|null",
      "abnormal_flag": "normal|high|low|critical_high|critical_low|unknown",
      "collection_date": "YYYY-MM-DD",
      "citation": {
        "source_type": "lab_pdf",
        "source_id": "pending",
        "page_or_section": "p.1",
        "field_or_chunk_id": "row[N].value",
        "quote_or_value": "the literal value as it appears, e.g. '8.2 %'",
        "bbox": null
      }
    }
  ],
  "requires_review": false,
  "confidence": "high|medium|low"
}

NOTE: Set citation.source_id to the literal string "pending" — the agent
will overwrite it with the canonical DocumentReference UUID after validation.
"""


_LAB_USER_INSTRUCTIONS = """\
Extract every test result from this lab report into the schema below.

Rules specific to lab reports:
  - Skip header/footer text that is not a test result.
  - For each result row, capture: test name, value, unit, reference range
    (low and high if present), abnormal flag, and the collection date.
  - For abnormal_flag: 'high'/'low' if value is outside reference range,
    'critical_high'/'critical_low' if marked HH/LL or critical, 'normal'
    if marked WNL or within range, 'unknown' if no range is given.
  - LOINC codes are usually printed near the test name. If absent, set to null.
  - In each citation, set field_or_chunk_id to "row[N].value" using the
    1-based row index of the result.
  - Set requires_review=true if the document is illegible, has handwritten
    overrides, or has obvious OCR ambiguity. Otherwise false.
"""


async def extract_lab_pdf(
    file_bytes: bytes,
    *,
    mime_type: str | None,
    document_id: int | None,
    fhir_uuid: str | None,
) -> ExtractedDocument:
    """Run the full lab-PDF extraction pipeline. Always returns an envelope
    (never raises) — failures are surfaced as ok=False with an error code.
    """
    source_record_id = (
        f"openemr/DocumentReference/{fhir_uuid}"
        if fhir_uuid
        else "openemr/DocumentReference/unknown"
    )

    try:
        pages = rasterize_pages(file_bytes, mime_type=mime_type)
    except Exception as exc:  # noqa: BLE001
        log.warning("lab_pdf_rasterize_failed", error=str(exc))
        return ExtractedDocument(
            ok=False,
            doc_type="lab_pdf",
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
            doc_type="lab_pdf",
            source_record_id=source_record_id,
            document_id=document_id,
            fhir_uuid=fhir_uuid,
            error="empty_document",
            message="Document has zero pages.",
            requires_review=True,
        )

    report = await extract_with_schema(
        pages=pages,
        schema_cls=LabReport,
        user_instructions=_LAB_USER_INSTRUCTIONS,
        schema_hint=_LAB_SCHEMA_HINT,
    )
    if report is None:
        return ExtractedDocument(
            ok=False,
            doc_type="lab_pdf",
            source_record_id=source_record_id,
            document_id=document_id,
            fhir_uuid=fhir_uuid,
            error="schema_invalid",
            message="VLM output failed Pydantic validation after one retry.",
            requires_review=True,
        )

    enriched = _enrich_bboxes(
        report=report,
        file_bytes=file_bytes,
        mime_type=mime_type,
        source_id=fhir_uuid or "",
    )

    log.info(
        "lab_pdf_extracted",
        results_count=len(enriched.results),
        confidence=enriched.confidence,
        requires_review=enriched.requires_review,
        fhir_uuid=fhir_uuid,
    )

    return ExtractedDocument(
        ok=True,
        doc_type="lab_pdf",
        source_record_id=source_record_id,
        document_id=document_id,
        fhir_uuid=fhir_uuid,
        confidence=enriched.confidence,
        requires_review=enriched.requires_review,
        lab_report=enriched,
        fields_extracted_count=len(enriched.results),
    )


def _enrich_bboxes(
    *,
    report: LabReport,
    file_bytes: bytes,
    mime_type: str | None,
    source_id: str,
) -> LabReport:
    """Populate Citation.bbox + source_id for each result's citation.

    The VLM returns citation.source_id="" or a placeholder; we overwrite with
    the canonical FHIR DocumentReference UUID so the verifier can validate
    cross-references. Bbox is filled in from word-position lookup when the
    document has embedded text (PDF); image inputs leave bbox=None.
    """
    enriched_results = []
    for idx, r in enumerate(report.results):
        original_citation = r.citation
        page_label = original_citation.page_or_section or "p.1"
        # Parse "p.<n>" to a page number for find_word_bbox; otherwise scan all.
        page_num = _parse_page_number(page_label)
        bbox: tuple[float, float, float, float] | None = None
        try:
            hit = find_word_bbox(
                file_bytes,
                mime_type=mime_type,
                quote=original_citation.quote_or_value,
                page_number=page_num,
            )
            if hit is not None and hit.score >= 0.6:
                bbox = hit.bbox
        except Exception as exc:  # noqa: BLE001
            log.warning("lab_pdf_bbox_lookup_failed", error=str(exc))

        new_citation = Citation(
            source_type="lab_pdf",
            source_id=f"DocumentReference/{source_id}" if source_id else "DocumentReference/unknown",
            page_or_section=page_label,
            field_or_chunk_id=original_citation.field_or_chunk_id or f"row[{idx}].value",
            quote_or_value=original_citation.quote_or_value,
            bbox=bbox,
        )
        enriched_results.append(r.model_copy(update={"citation": new_citation}))

    return report.model_copy(update={"results": enriched_results})


def _parse_page_number(label: str) -> int | None:
    """Pull an integer out of "p.3", "page 3", "Page 3 of 5", etc.

    Returns None for section labels that don't contain a page number.
    """
    import re

    m = re.search(r"\b(?:p\.?|page)\s*(\d+)", label, re.IGNORECASE)
    if not m:
        m = re.search(r"^\s*(\d+)\s*$", label)
    if m:
        try:
            n = int(m.group(1))
            if 1 <= n <= 1000:
                return n
        except ValueError:
            pass
    return None
