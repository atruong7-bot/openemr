"""PyMuPDF helpers for the W2 extraction pipeline.

Two responsibilities:

  1. **Rasterize** PDF/PNG/JPG into page images that the VLM can see.
     Page images are 200 DPI for PDFs (good balance of legibility for
     scanned reports vs. token cost) and the original resolution for
     pre-rasterized inputs (PNG/JPG).

  2. **Word positions** for PDF inputs — used to estimate `Citation.bbox`
     for each extracted field. The estimator is intentionally simple
     tonight (substring match against page text); good-enough for typed
     PDFs, falls back to None for handwritten / scanned inputs where word
     positions don't exist.

Outputs are normalized to [0,1] so the agent UI can overlay them on any
pixel-resolution preview Thursday without re-extraction.

PHI: this module never logs raw text from documents. Word counts only.
"""
from __future__ import annotations

from dataclasses import dataclass

import fitz  # pymupdf

DEFAULT_DPI = 200


@dataclass(frozen=True)
class PageImage:
    """One page rasterized for VLM consumption."""

    page_number: int  # 1-based
    png_bytes: bytes
    width_pt: float  # pdf points (1/72 inch)
    height_pt: float


@dataclass(frozen=True)
class WordHit:
    """Approximate bbox of an extracted field, normalized to [0,1] of the page.

    `score` is the rough match-confidence (1.0 = exact substring match,
    0.5 = partial token overlap). Used by the lab/intake extractors to
    decide whether to populate `Citation.bbox` or leave it None.
    """

    page_number: int
    bbox: tuple[float, float, float, float]
    score: float


def open_document(file_bytes: bytes, *, mime_type: str | None) -> fitz.Document:
    """Open a PDF / PNG / JPG / TIFF as a pymupdf Document.

    PyMuPDF auto-detects format from header magic, but we hand it an explicit
    `filetype` for image inputs so it does the right thing on byte streams
    without filenames.
    """
    if mime_type and mime_type.startswith("image/"):
        # Map common image MIMEs to pymupdf's filetype hints.
        suffix = mime_type.split("/", 1)[1].lower()
        if suffix in {"jpeg", "jpg"}:
            filetype = "jpg"
        elif suffix == "png":
            filetype = "png"
        elif suffix in {"tif", "tiff"}:
            filetype = "tif"
        else:
            filetype = "png"  # last-resort
        return fitz.open(stream=file_bytes, filetype=filetype)
    # Default: treat as PDF.
    return fitz.open(stream=file_bytes, filetype="pdf")


def rasterize_pages(
    file_bytes: bytes,
    *,
    mime_type: str | None,
    dpi: int = DEFAULT_DPI,
    max_pages: int = 6,
) -> list[PageImage]:
    """Render each page to a PNG byte string. Capped at `max_pages` so a
    careless multi-hundred-page upload doesn't burn the VLM token budget.
    """
    doc = open_document(file_bytes, mime_type=mime_type)
    try:
        pages: list[PageImage] = []
        for i in range(min(doc.page_count, max_pages)):
            page = doc[i]
            pix = page.get_pixmap(dpi=dpi)
            pages.append(
                PageImage(
                    page_number=i + 1,
                    png_bytes=pix.tobytes("png"),
                    width_pt=page.rect.width,
                    height_pt=page.rect.height,
                )
            )
        return pages
    finally:
        doc.close()


def find_word_bbox(
    file_bytes: bytes,
    *,
    mime_type: str | None,
    quote: str,
    page_number: int | None = None,
) -> WordHit | None:
    """Estimate the bbox of `quote` on its page.

    For image inputs (PNG/JPG with no embedded text), returns None — the
    caller leaves `Citation.bbox` null for those fields. PDF inputs with
    embedded text get a real bbox.

    The matching strategy is: find the longest contiguous run of words on
    the target page that, when joined, equals `quote` (case-insensitively,
    ignoring punctuation). Take the union of those words' bounding boxes
    and normalize to [0,1] of the page rect. Score 1.0 for exact, 0.5 for
    partial-token coverage, None for no match.
    """
    if not quote.strip():
        return None
    needle = _normalize(quote)
    needle_tokens = needle.split()
    if not needle_tokens:
        return None

    doc = open_document(file_bytes, mime_type=mime_type)
    try:
        page_indices = (
            [page_number - 1]
            if page_number is not None and 0 < page_number <= doc.page_count
            else range(doc.page_count)
        )
        best: WordHit | None = None
        for idx in page_indices:
            page = doc[idx]
            words = page.get_text("words")  # (x0,y0,x1,y1,word,block,line,no)
            if not words:
                continue
            hit = _find_run(
                words,
                needle_tokens=needle_tokens,
                page_rect=(page.rect.width, page.rect.height),
                page_number=idx + 1,
            )
            if hit is None:
                continue
            if best is None or hit.score > best.score:
                best = hit
        return best
    finally:
        doc.close()


def _normalize(text: str) -> str:
    return "".join(c.lower() if c.isalnum() or c.isspace() else " " for c in text).strip()


def _find_run(
    words: list[tuple],
    *,
    needle_tokens: list[str],
    page_rect: tuple[float, float],
    page_number: int,
) -> WordHit | None:
    """Sliding-window match of `needle_tokens` against the page's words."""
    page_w, page_h = page_rect
    if page_w <= 0 or page_h <= 0:
        return None

    n = len(needle_tokens)
    page_words = [(w[0], w[1], w[2], w[3], _normalize(w[4])) for w in words]

    best_score = 0.0
    best_box: tuple[float, float, float, float] | None = None

    for start in range(len(page_words) - n + 1):
        run = page_words[start : start + n]
        run_tokens = [w[4] for w in run]
        if run_tokens == needle_tokens:
            score = 1.0
        else:
            overlap = sum(1 for a, b in zip(run_tokens, needle_tokens) if a == b)
            score = overlap / n
            if score < 0.5:
                continue
        x0 = min(w[0] for w in run)
        y0 = min(w[1] for w in run)
        x1 = max(w[2] for w in run)
        y1 = max(w[3] for w in run)
        if score > best_score:
            best_score = score
            best_box = (x0 / page_w, y0 / page_h, x1 / page_w, y1 / page_h)
            if score >= 1.0:
                break  # exact — stop searching this page

    if best_box is None:
        return None
    # Clamp to [0,1] in case of floating-point drift.
    bbox = tuple(min(1.0, max(0.0, c)) for c in best_box)  # type: ignore[assignment]
    return WordHit(page_number=page_number, bbox=bbox, score=best_score)


__all__ = [
    "PageImage",
    "WordHit",
    "open_document",
    "rasterize_pages",
    "find_word_bbox",
]
