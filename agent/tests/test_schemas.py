"""Validation tests for Week 2 extraction schemas.

These run as plain pytest (`cd agent && pytest tests/`). They cover the
load-bearing invariants — citation required on every fact, bbox normalized
to [0,1], extra fields rejected — so a downstream extractor that drifts from
the contract trips a test, not a runtime parse failure on prod.
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.extraction.schemas import (
    Allergy,
    Citation,
    Demographics,
    ExtractedDocument,
    FamilyHistoryItem,
    GuidelineEvidence,
    IntakeForm,
    LabReport,
    LabResult,
    Medication,
)


def _lab_pdf_citation(field_id: str = "row[0].value", quote: str = "8.2") -> Citation:
    return Citation(
        source_type="lab_pdf",
        source_id="DocumentReference/abc-123",
        page_or_section="p.1",
        field_or_chunk_id=field_id,
        quote_or_value=quote,
        bbox=(0.10, 0.20, 0.30, 0.24),
    )


def _intake_citation(field_id: str = "demographics.first_name") -> Citation:
    return Citation(
        source_type="intake_form",
        source_id="DocumentReference/def-456",
        page_or_section="§Demographics",
        field_or_chunk_id=field_id,
        quote_or_value="Jane",
        bbox=(0.05, 0.10, 0.25, 0.13),
    )


def _guideline_citation() -> Citation:
    return Citation(
        source_type="guideline",
        source_id="uspstf-diabetes-2021",
        page_or_section="§Recommendations",
        field_or_chunk_id="chunk_07",
        quote_or_value="Screen for prediabetes and type 2 diabetes in adults 35–70 with overweight/obesity.",
    )


# ---------------------------------------------------------------------------
# Citation
# ---------------------------------------------------------------------------


class TestCitation:
    def test_lab_pdf_citation_round_trips(self) -> None:
        c = _lab_pdf_citation()
        assert c.source_type == "lab_pdf"
        assert c.bbox == (0.10, 0.20, 0.30, 0.24)

    def test_guideline_citation_allows_null_bbox(self) -> None:
        c = _guideline_citation()
        assert c.bbox is None

    def test_bbox_outside_unit_square_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Citation(
                source_type="lab_pdf",
                source_id="x",
                page_or_section="p.1",
                field_or_chunk_id="row[0].value",
                quote_or_value="8.2",
                bbox=(0.0, 0.0, 1.5, 1.0),
            )

    def test_bbox_inverted_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Citation(
                source_type="lab_pdf",
                source_id="x",
                page_or_section="p.1",
                field_or_chunk_id="row[0].value",
                quote_or_value="8.2",
                bbox=(0.5, 0.5, 0.4, 0.6),
            )

    def test_quote_capped_at_500_chars(self) -> None:
        c = Citation(
            source_type="lab_pdf",
            source_id="x",
            page_or_section="p.1",
            field_or_chunk_id="row[0].value",
            quote_or_value="x" * 1000,
        )
        assert len(c.quote_or_value) == 500
        assert c.quote_or_value.endswith("...")

    def test_unknown_source_type_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Citation.model_validate(
                {
                    "source_type": "unknown",
                    "source_id": "x",
                    "page_or_section": "p.1",
                    "field_or_chunk_id": "row[0].value",
                    "quote_or_value": "8.2",
                }
            )

    def test_extra_fields_rejected(self) -> None:
        with pytest.raises(ValidationError):
            Citation.model_validate(
                {
                    "source_type": "lab_pdf",
                    "source_id": "x",
                    "page_or_section": "p.1",
                    "field_or_chunk_id": "row[0].value",
                    "quote_or_value": "8.2",
                    "page": 1,  # extra
                }
            )


# ---------------------------------------------------------------------------
# Lab report
# ---------------------------------------------------------------------------


class TestLabReport:
    def test_minimal_lab_report_validates(self) -> None:
        report = LabReport(
            ordering_provider="Dr. Smith",
            collection_date=date(2026, 4, 21),
            results=[
                LabResult(
                    test_name="Hemoglobin A1c",
                    loinc_code="4548-4",
                    value=Decimal("8.2"),
                    unit="%",
                    reference_range_low=Decimal("4.0"),
                    reference_range_high=Decimal("5.6"),
                    abnormal_flag="high",
                    collection_date=date(2026, 4, 21),
                    citation=_lab_pdf_citation(),
                )
            ],
            requires_review=False,
            confidence="high",
        )
        assert report.results[0].abnormal_flag == "high"

    def test_lab_result_requires_citation(self) -> None:
        with pytest.raises(ValidationError):
            LabResult.model_validate(
                {
                    "test_name": "A1C",
                    "value": "8.2",
                    "unit": "%",
                    "abnormal_flag": "high",
                    "collection_date": "2026-04-21",
                }
            )

    def test_empty_results_list_rejected(self) -> None:
        with pytest.raises(ValidationError):
            LabReport(
                collection_date=date(2026, 4, 21),
                results=[],
                confidence="high",
            )

    def test_unknown_abnormal_flag_rejected(self) -> None:
        with pytest.raises(ValidationError):
            LabResult.model_validate(
                {
                    "test_name": "A1C",
                    "value": "8.2",
                    "unit": "%",
                    "abnormal_flag": "borderline",
                    "collection_date": "2026-04-21",
                    "citation": _lab_pdf_citation().model_dump(),
                }
            )


# ---------------------------------------------------------------------------
# Intake form
# ---------------------------------------------------------------------------


class TestIntakeForm:
    def _minimal_intake(self) -> IntakeForm:
        return IntakeForm(
            demographics=Demographics(
                first_name="Jane",
                last_name="Doe",
                date_of_birth=date(1965, 7, 14),
                sex="female",
                citation=_intake_citation(),
            ),
            chief_concern="Follow-up for diabetes management",
            chief_concern_citation=_intake_citation("chief_concern"),
            current_medications=[
                Medication(
                    name="Metformin", dose="1000 mg", frequency="bid", citation=_intake_citation("med[0]")
                )
            ],
            allergies=[
                Allergy(
                    substance="Penicillin",
                    reaction="rash",
                    severity="moderate",
                    citation=_intake_citation("allergy[0]"),
                )
            ],
            family_history=[
                FamilyHistoryItem(
                    relative="mother",
                    condition="type 2 diabetes",
                    citation=_intake_citation("family[0]"),
                )
            ],
            confidence="high",
        )

    def test_minimal_intake_form_validates(self) -> None:
        intake = self._minimal_intake()
        assert intake.demographics.first_name == "Jane"
        assert len(intake.allergies) == 1

    def test_chief_concern_required(self) -> None:
        with pytest.raises(ValidationError):
            IntakeForm.model_validate(
                {
                    "demographics": Demographics(citation=_intake_citation()).model_dump(),
                    "chief_concern": "",
                    "chief_concern_citation": _intake_citation("cc").model_dump(),
                    "confidence": "high",
                }
            )

    def test_demographics_citation_required(self) -> None:
        with pytest.raises(ValidationError):
            Demographics.model_validate({"first_name": "Jane"})

    def test_medication_requires_citation(self) -> None:
        with pytest.raises(ValidationError):
            Medication.model_validate({"name": "Metformin", "dose": "1000 mg"})


# ---------------------------------------------------------------------------
# ExtractedDocument envelope
# ---------------------------------------------------------------------------


class TestExtractedDocument:
    def test_lab_pdf_envelope_validates(self) -> None:
        env = ExtractedDocument(
            ok=True,
            doc_type="lab_pdf",
            source_record_id="openemr/DocumentReference/abc-123",
            document_id=42,
            fhir_uuid="abc-123",
            confidence="high",
            requires_review=False,
            lab_report=LabReport(
                collection_date=date(2026, 4, 21),
                results=[
                    LabResult(
                        test_name="A1C",
                        value=Decimal("8.2"),
                        unit="%",
                        abnormal_flag="high",
                        collection_date=date(2026, 4, 21),
                        citation=_lab_pdf_citation(),
                    )
                ],
                confidence="high",
            ),
            fields_extracted_count=1,
        )
        assert env.ok is True
        assert env.lab_report is not None
        assert env.intake_form is None

    def test_failed_envelope_carries_error(self) -> None:
        env = ExtractedDocument(
            ok=False,
            doc_type="lab_pdf",
            source_record_id="openemr/DocumentReference/abc-123",
            error="schema_invalid",
            message="VLM output failed Pydantic validation after one retry.",
            requires_review=True,
        )
        assert env.ok is False
        assert env.error == "schema_invalid"


# ---------------------------------------------------------------------------
# Guideline evidence
# ---------------------------------------------------------------------------


class TestGuidelineEvidence:
    def test_guideline_evidence_validates(self) -> None:
        ge = GuidelineEvidence(
            chunk_id="uspstf-diabetes-07",
            guideline="USPSTF",
            section="Recommendations",
            text="Screen for prediabetes and type 2 diabetes in adults 35–70.",
            citation=_guideline_citation(),
            rrf_score=0.0162,
        )
        assert ge.rerank_score is None
        assert ge.guideline == "USPSTF"
