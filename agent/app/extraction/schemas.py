"""Strict-schema Pydantic models for Week 2 extraction + retrieval.

The shape of a `Citation` is the contract that the verifier (`agent/app/agent/verifier.py`)
and the UI both depend on. Every extracted fact carries a citation; a fact
without a citation cannot be persisted. See W2_ARCHITECTURE.md s "Citation Contract".

Why citation is required, not optional: a field whose source cannot be located
in the document is `None`, not "best guess." Forcing citation at the schema
level means the VLM cannot accidentally produce an unsourced claim.
"""
from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# ---------------------------------------------------------------------------
# Citation — the load-bearing primitive
# ---------------------------------------------------------------------------

SourceType = Literal["lab_pdf", "intake_form", "guideline", "openemr_resource"]


class Citation(BaseModel):
    """Machine-readable provenance for a single clinical fact.

    Required across every source class so the verifier can enforce existence
    of `source_id` in the turn's tool-result set without special-casing.
    """

    model_config = ConfigDict(extra="forbid")

    source_type: SourceType
    source_id: str = Field(min_length=1)
    page_or_section: str = Field(
        min_length=1,
        description='e.g. "p.2", "§3.1", "Allergies".',
    )
    field_or_chunk_id: str = Field(
        min_length=1,
        description='Path inside the document/chunk, e.g. "row[3].value" or "chunk_44".',
    )
    quote_or_value: str = Field(
        min_length=1,
        description="The literal extracted text or value (capped to 500 chars by validator).",
    )
    bbox: tuple[float, float, float, float] | None = Field(
        default=None,
        description=(
            "Page-normalized bbox (x0, y0, x1, y1) in [0.0, 1.0] for PDF sources. "
            "Captured tonight; rendered Thursday. None for guideline/openemr_resource."
        ),
    )
    quote_hash: str | None = Field(
        default=None,
        description=(
            "SHA-256 prefix (16 hex chars) of `quote_or_value`. Auto-populated "
            "by validator. The trace-redaction layer in graph.py replaces "
            "`quote_or_value` with `<quote_hash:{hash}>` before any payload "
            "leaves the agent for Langfuse, so PHI in document quotes never "
            "lands in third-party observability."
        ),
    )

    @field_validator("quote_or_value")
    @classmethod
    def _cap_quote(cls, v: str) -> str:
        return v if len(v) <= 500 else v[:497] + "..."

    @model_validator(mode="after")
    def _autopopulate_quote_hash(self) -> "Citation":
        if not self.quote_hash and self.quote_or_value:
            object.__setattr__(
                self,
                "quote_hash",
                hashlib.sha256(self.quote_or_value.encode("utf-8")).hexdigest()[:16],
            )
        return self

    @field_validator("bbox")
    @classmethod
    def _bbox_in_unit_square(
        cls, v: tuple[float, float, float, float] | None
    ) -> tuple[float, float, float, float] | None:
        if v is None:
            return None
        x0, y0, x1, y1 = v
        for n in (x0, y0, x1, y1):
            if not (0.0 <= n <= 1.0):
                raise ValueError("bbox coordinates must be normalized to [0.0, 1.0]")
        if x1 < x0 or y1 < y0:
            raise ValueError("bbox must satisfy x1 >= x0 and y1 >= y0")
        return v


# ---------------------------------------------------------------------------
# Lab PDF
# ---------------------------------------------------------------------------

AbnormalFlag = Literal[
    "normal", "high", "low", "critical_high", "critical_low", "unknown"
]
ExtractionConfidence = Literal["high", "medium", "low"]


class LabResult(BaseModel):
    """One row of a `LabReport` — a single test value with its citation."""

    model_config = ConfigDict(extra="forbid")

    test_name: str = Field(min_length=1)
    loinc_code: str | None = None
    value: Decimal
    unit: str = Field(min_length=1)
    reference_range_low: Decimal | None = None
    reference_range_high: Decimal | None = None
    abnormal_flag: AbnormalFlag = "unknown"
    collection_date: date
    citation: Citation


class LabReport(BaseModel):
    """A lab PDF parsed end-to-end — one report containing N results."""

    model_config = ConfigDict(extra="forbid")

    ordering_provider: str | None = None
    collection_date: date
    results: list[LabResult] = Field(min_length=1)
    requires_review: bool = False
    confidence: ExtractionConfidence


# ---------------------------------------------------------------------------
# Intake form
# ---------------------------------------------------------------------------

Sex = Literal["male", "female", "other", "unknown"]
AllergySeverity = Literal["mild", "moderate", "severe", "unknown"]


class Demographics(BaseModel):
    """Patient demographics. Every populated field carries its own citation."""

    model_config = ConfigDict(extra="forbid")

    first_name: str | None = None
    last_name: str | None = None
    date_of_birth: date | None = None
    sex: Sex | None = None
    phone: str | None = None
    email: str | None = None
    street: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    citation: Citation


class Medication(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    dose: str | None = None
    frequency: str | None = None
    citation: Citation


class Allergy(BaseModel):
    model_config = ConfigDict(extra="forbid")

    substance: str = Field(min_length=1)
    reaction: str | None = None
    severity: AllergySeverity | None = None
    citation: Citation


class FamilyHistoryItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relative: str = Field(min_length=1, description='e.g. "mother", "father".')
    condition: str = Field(min_length=1)
    citation: Citation


class IntakeForm(BaseModel):
    """A patient intake form parsed end-to-end."""

    model_config = ConfigDict(extra="forbid")

    demographics: Demographics
    chief_concern: str = Field(min_length=1)
    chief_concern_citation: Citation
    current_medications: list[Medication] = Field(default_factory=list)
    allergies: list[Allergy] = Field(default_factory=list)
    family_history: list[FamilyHistoryItem] = Field(default_factory=list)
    requires_review: bool = False
    confidence: ExtractionConfidence


# ---------------------------------------------------------------------------
# Tool-result envelope (matches W1 convention from openemr_tools.py)
# ---------------------------------------------------------------------------


class ExtractedDocument(BaseModel):
    """Envelope returned by `attach_and_extract`. Mirrors the W1 tool-result shape
    so the verifier can read `source_record_id` and `notes` uniformly.
    """

    model_config = ConfigDict(extra="forbid")

    ok: bool
    doc_type: Literal["lab_pdf", "intake_form"]
    source_record_id: str  # e.g. "openemr/DocumentReference/<uuid>"
    document_id: int | None = None
    fhir_uuid: str | None = None
    confidence: ExtractionConfidence | None = None
    requires_review: bool = False
    # Discriminated by `doc_type`. Exactly one of these is populated when ok=True.
    lab_report: LabReport | None = None
    intake_form: IntakeForm | None = None
    notes: list[str] = Field(default_factory=list)
    error: str | None = None
    message: str | None = None
    fields_extracted_count: int = 0


# ---------------------------------------------------------------------------
# Guideline retrieval
# ---------------------------------------------------------------------------


class GuidelineEvidence(BaseModel):
    """One guideline chunk surfaced by the evidence-retriever worker."""

    model_config = ConfigDict(extra="forbid")

    chunk_id: str = Field(min_length=1)
    guideline: str = Field(min_length=1, description="e.g. 'USPSTF', 'ADA', 'AHA/ACC'.")
    section: str = Field(min_length=1)
    text: str = Field(min_length=1)
    citation: Citation
    rrf_score: float = 0.0
    rerank_score: float | None = None  # populated Thursday when Cohere lands
