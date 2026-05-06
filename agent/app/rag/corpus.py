"""Corpus loader for the W2 evidence-retriever worker.

Reads markdown files from a single root directory, splits them into chunks
with a paragraph-aware splitter, and yields `Chunk` records suitable for
indexing.

Two invariants this loader enforces:

  1. **No PHI in the corpus.** The path must not contain "patient", "phi",
     "intake", "lab", or look like an MRN/integer pid. We use a fixed
     known-safe set of subdirectory names that the loader recognizes
     (USPSTF, ADA, AHA/ACC, JNC8, CDC). Anything else is rejected with a
     clear error so a misconfigured corpus directory doesn't accidentally
     ingest a patient document.

  2. **Frontmatter is required.** Each .md file must start with a YAML
     frontmatter block declaring `guideline:` and `section:`. These power
     the citation that the retriever returns and the verifier validates.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.logging_setup import get_logger

log = get_logger("rag.corpus")

# Allowed subdirectory names. New guideline sources are added here; anything
# outside this allowlist is rejected by the loader.
_ALLOWED_SUBDIRS = frozenset(
    {"uspstf", "ada", "aha-acc", "jnc8", "cdc", "test"}
)

# Tokens that indicate the path is a patient document, not a guideline.
_PHI_PATH_TOKENS = (
    "patient",
    "phi",
    "intake",
    "lab-results",
    "lab_results",
    "labreport",
    "p01",
    "p02",
    "p03",
    "p04",
)

# Paragraph-aware chunker target sizes. Chunks aim for 400-800 tokens
# (English text averages ~0.75 token/word; targets are word counts).
_CHUNK_MIN_WORDS = 80
_CHUNK_MAX_WORDS = 600


@dataclass(frozen=True)
class Chunk:
    """One indexed unit. `chunk_id` is stable across rebuilds for the same
    `(source_path, paragraph_idx)`.
    """

    chunk_id: str
    guideline: str
    section: str
    text: str
    source_path: str  # relative to the corpus root


def load_corpus(corpus_root: str | Path) -> list[Chunk]:
    """Load every guideline file under `corpus_root` and yield chunks.

    Raises ValueError if the directory contains anything unexpected (PHI-shaped
    filename or unrecognized subdirectory).
    """
    root = Path(corpus_root)
    if not root.exists():
        raise FileNotFoundError(f"Corpus root not found: {root}")
    if not root.is_dir():
        raise NotADirectoryError(f"Corpus root is not a directory: {root}")

    chunks: list[Chunk] = []
    seen_files = 0
    for md_path in sorted(root.rglob("*.md")):
        rel = md_path.relative_to(root).as_posix()
        if rel == "README.md":
            continue
        _reject_phi_paths(rel)
        # Top-level subdir must be allow-listed.
        first_segment = rel.split("/", 1)[0]
        if first_segment not in _ALLOWED_SUBDIRS:
            raise ValueError(
                f"Corpus contains unexpected subdirectory {first_segment!r}: {rel}. "
                f"Add it to _ALLOWED_SUBDIRS in corpus.py if it is a known guideline source."
            )
        seen_files += 1
        text = md_path.read_text(encoding="utf-8")
        front, body = _parse_frontmatter(text, source_path=rel)
        for i, paragraph in enumerate(_chunk_paragraphs(body)):
            chunk_id = _slugify(rel) + f"#{i:02d}"
            chunks.append(
                Chunk(
                    chunk_id=chunk_id,
                    guideline=front["guideline"],
                    section=front["section"],
                    text=paragraph.strip(),
                    source_path=rel,
                )
            )
    log.info("corpus_loaded", files=seen_files, chunks=len(chunks), root=str(root))
    return chunks


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _reject_phi_paths(rel_path: str) -> None:
    low = rel_path.lower()
    for tok in _PHI_PATH_TOKENS:
        if tok in low:
            raise ValueError(
                f"Corpus path looks like a patient document (matched {tok!r}): {rel_path}. "
                f"Patient data must not enter the corpus."
            )
    if re.search(r"\b\d{6,}\b", low):
        raise ValueError(
            f"Corpus path contains digit-heavy token (looks like an MRN): {rel_path}. "
            f"Patient identifiers must not enter the corpus."
        )


def _parse_frontmatter(text: str, *, source_path: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---\n"):
        raise ValueError(f"{source_path} is missing required frontmatter")
    end = text.find("\n---\n", 4)
    if end < 0:
        raise ValueError(f"{source_path} has unterminated frontmatter")
    front_block = text[4:end]
    body = text[end + 5 :].strip()
    front: dict[str, str] = {}
    for line in front_block.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        front[k.strip()] = v.strip()
    if "guideline" not in front or "section" not in front:
        raise ValueError(
            f"{source_path} frontmatter missing 'guideline' and/or 'section' fields"
        )
    return front, body


def _chunk_paragraphs(body: str) -> list[str]:
    """Split the body into chunks. Paragraph-aware: prefer paragraph
    boundaries; merge short paragraphs and split runaway paragraphs.
    """
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
    chunks: list[str] = []
    buf: list[str] = []
    buf_words = 0
    for p in paragraphs:
        words = len(p.split())
        # If this paragraph alone is too big, hard-split on sentence boundaries.
        if words > _CHUNK_MAX_WORDS:
            if buf:
                chunks.append("\n\n".join(buf))
                buf, buf_words = [], 0
            for piece in _split_long_paragraph(p):
                chunks.append(piece)
            continue
        # Flush if adding this paragraph would exceed max.
        if buf_words + words > _CHUNK_MAX_WORDS and buf_words >= _CHUNK_MIN_WORDS:
            chunks.append("\n\n".join(buf))
            buf, buf_words = [], 0
        buf.append(p)
        buf_words += words
    if buf:
        chunks.append("\n\n".join(buf))
    return chunks


def _split_long_paragraph(p: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", p)
    out: list[str] = []
    cur: list[str] = []
    cur_words = 0
    for s in sentences:
        w = len(s.split())
        if cur_words + w > _CHUNK_MAX_WORDS and cur_words >= _CHUNK_MIN_WORDS:
            out.append(" ".join(cur))
            cur, cur_words = [], 0
        cur.append(s)
        cur_words += w
    if cur:
        out.append(" ".join(cur))
    return out


def _slugify(path: str) -> str:
    s = path.lower()
    s = re.sub(r"[^a-z0-9]+", "-", s)
    return s.strip("-")
