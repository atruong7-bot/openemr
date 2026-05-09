"""Source-tracing reliability tests — Final-week PDF bbox guard.

The PRD §5 citation contract requires a "visual PDF bounding-box overlay" and
the channel feedback explicitly calls out that "bbox and source tracing are
reliable" matters for Final. This file is the regression guard:

* Every shipped lab/intake PDF fixture must produce a populated, normalized
  bbox for its representative content (so the UI's PDF.js overlay has
  something to draw).
* Every shipped PNG fixture must NOT produce a bbox — the UI fallback
  ("scanned image — no overlay" badge) is the contracted behavior, and a
  hallucinated bbox would mislead a clinician.

Pure-Python: no VLM call, no Anthropic spend, no Cohere quota — runs in
milliseconds via PyMuPDF's `page.get_text("words")`. Run with::

    cd agent && PYTHONPATH=. .venv/bin/python -m pytest tests/test_source_tracing.py -v
"""
from __future__ import annotations

import pathlib

import pytest

from app.extraction.pdf_utils import find_word_bbox


_FIXTURES_DIR = pathlib.Path(__file__).resolve().parent.parent / "eval" / "fixtures" / "example-documents"


def _read(path: pathlib.Path) -> bytes:
    assert path.exists(), f"fixture missing: {path}"
    return path.read_bytes()


# ---------------------------------------------------------------------------
# Typed PDFs — bbox MUST be populated and normalized
# ---------------------------------------------------------------------------

# (fixture_path, mime, search_text_known_to_be_in_doc)
_TYPED_PDFS = [
    pytest.param(
        _FIXTURES_DIR / "lab-results" / "p01-chen-lipid-panel.pdf",
        "application/pdf",
        "cholesterol",
        id="chen-lipid-panel",
    ),
    pytest.param(
        _FIXTURES_DIR / "lab-results" / "p02-whitaker-cbc.pdf",
        "application/pdf",
        "hemoglobin",
        id="whitaker-cbc",
    ),
    pytest.param(
        _FIXTURES_DIR / "lab-results" / "p04-kowalski-cmp.pdf",
        "application/pdf",
        "glucose",
        id="kowalski-cmp",
    ),
    pytest.param(
        _FIXTURES_DIR / "intake-forms" / "p01-chen-intake-typed.pdf",
        "application/pdf",
        "name",
        id="chen-intake-typed",
    ),
    pytest.param(
        _FIXTURES_DIR / "intake-forms" / "p02-whitaker-intake.pdf",
        "application/pdf",
        "name",
        id="whitaker-intake",
    ),
]


@pytest.mark.parametrize("path,mime,quote", _TYPED_PDFS)
def test_typed_pdfs_yield_normalized_bbox(
    path: pathlib.Path, mime: str, quote: str
) -> None:
    bytes_ = _read(path)
    hit = find_word_bbox(bytes_, mime_type=mime, quote=quote)
    assert hit is not None, (
        f"{path.name}: expected a bbox match for {quote!r}; got None. "
        f"This breaks the PRD §5 bbox-overlay contract."
    )
    x0, y0, x1, y1 = hit.bbox
    # Unit-square normalization is the schema contract (Citation._bbox_in_unit_square).
    for n in (x0, y0, x1, y1):
        assert 0.0 <= n <= 1.0, f"{path.name}: bbox coord {n} not in [0,1]"
    assert x1 > x0, f"{path.name}: bbox width must be positive ({x0}, {x1})"
    assert y1 > y0, f"{path.name}: bbox height must be positive ({y0}, {y1})"
    assert hit.page_number >= 1


# ---------------------------------------------------------------------------
# Scanned PNG fixtures — bbox MUST be None (graceful fallback contract)
# ---------------------------------------------------------------------------

_SCANNED_IMAGES = [
    pytest.param(
        _FIXTURES_DIR / "lab-results" / "p03-reyes-hba1c.png",
        "image/png",
        id="reyes-hba1c",
    ),
    pytest.param(
        _FIXTURES_DIR / "intake-forms" / "p03-reyes-intake.png",
        "image/png",
        id="reyes-intake",
    ),
    pytest.param(
        _FIXTURES_DIR / "intake-forms" / "p04-kowalski-intake.png",
        "image/png",
        id="kowalski-intake",
    ),
]


@pytest.mark.parametrize("path,mime", _SCANNED_IMAGES)
def test_scanned_images_yield_no_bbox(path: pathlib.Path, mime: str) -> None:
    """Image inputs have no embedded text — bbox MUST be None so the UI
    renders the 'scanned image — no overlay' badge instead of drawing a
    misleading rectangle on top of OCR'd content."""
    bytes_ = _read(path)
    hit = find_word_bbox(bytes_, mime_type=mime, quote="anything")
    assert hit is None, (
        f"{path.name}: expected None for image input; got {hit}. "
        f"A hallucinated bbox on a scanned image breaks the UI fallback contract."
    )


# ---------------------------------------------------------------------------
# Coverage sanity — every shipped fixture is in one of the two test groups
# ---------------------------------------------------------------------------


def test_every_shipped_fixture_is_tested() -> None:
    """Guard against drift: if someone adds a new fixture under
    eval/fixtures/example-documents/ it must be added to one of the two
    parametrized lists above. This test fails until the catalogue is
    updated, which is the right forcing function."""
    catalogued: set[pathlib.Path] = set()
    for p in _TYPED_PDFS:
        catalogued.add(p.values[0])  # type: ignore[attr-defined]
    for p in _SCANNED_IMAGES:
        catalogued.add(p.values[0])  # type: ignore[attr-defined]

    actual: set[pathlib.Path] = set()
    for sub in ("lab-results", "intake-forms"):
        for fp in (_FIXTURES_DIR / sub).iterdir():
            if fp.suffix.lower() in {".pdf", ".png", ".jpg", ".jpeg"}:
                actual.add(fp)

    missing = actual - catalogued
    assert not missing, (
        f"New fixtures added but not catalogued in test_source_tracing.py: "
        f"{sorted(p.name for p in missing)}. Add them to _TYPED_PDFS (PDFs) "
        f"or _SCANNED_IMAGES (PNG/JPG)."
    )
