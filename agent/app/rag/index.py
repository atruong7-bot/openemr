"""Build and load the W2 retrieval indexes.

Two indexes per corpus:
  - BM25 (rank_bm25.BM25Okapi) over tokenized chunk text.
  - Dense (OpenAI text-embedding-3-small, 1536-dim float32 ndarray).

On-disk layout under `corpus/.index/`:
  - bm25.pkl         — pickled (BM25Okapi, tokenized_chunks)
  - embeddings.npy   — float32 (N, 1536)
  - chunks.json      — list of chunk dicts (Chunk.__dict__) — restores ordering

Build is idempotent. We compare a `(file_count, file_mtime, sha256_of_chunk_ids)`
fingerprint stored alongside `chunks.json`. If anything changed, rebuild;
otherwise mmap-style fast-load on import.

PHI: the corpus is hand-curated guideline text only. The loader rejects
patient-shaped paths. Embeddings can therefore be cached without
HIPAA concerns.
"""
from __future__ import annotations

import hashlib
import json
import os
import pickle
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from rank_bm25 import BM25Okapi

from app.config import get_settings
from app.logging_setup import get_logger
from app.rag.corpus import Chunk, load_corpus

log = get_logger("rag.index")

INDEX_SUBDIR = ".index"
EMBEDDING_MODEL = "text-embedding-3-small"
EMBEDDING_DIM = 1536


@dataclass
class IndexBundle:
    """All-loaded retrieval indexes for one process. Singleton-cached in
    `_BUNDLE` below.
    """

    chunks: list[Chunk]
    bm25: BM25Okapi
    tokenized: list[list[str]]
    embeddings: np.ndarray | None  # None when openai_embedding is disabled

    @property
    def has_dense(self) -> bool:
        return self.embeddings is not None and self.embeddings.size > 0


_BUNDLE: IndexBundle | None = None


def get_index() -> IndexBundle:
    """Load (or build, if stale) the W2 retrieval index. Singleton."""
    global _BUNDLE
    if _BUNDLE is not None:
        return _BUNDLE

    settings = get_settings()
    corpus_root = Path(settings.rag_corpus_path)
    if not corpus_root.is_absolute():
        # Resolve relative to whatever directory the agent service runs in.
        # On Railway the working dir is /app; corpus/ is a sibling of agent/
        # in the repo, so we look both at agent's parent and at the agent dir
        # itself when bundled.
        candidates = [
            Path.cwd() / corpus_root,
            Path.cwd().parent / corpus_root,
            Path(__file__).resolve().parents[3] / corpus_root,
        ]
        for c in candidates:
            if c.exists():
                corpus_root = c
                break

    chunks = load_corpus(corpus_root)
    if not chunks:
        raise RuntimeError(f"Corpus at {corpus_root} produced zero chunks")

    index_dir = corpus_root / INDEX_SUBDIR
    fingerprint = _fingerprint(chunks)

    cached = _try_load_cached(index_dir, fingerprint)
    if cached is not None:
        bm25, tokenized, embeddings = cached
        log.info(
            "rag_index_loaded_cached",
            chunks=len(chunks),
            has_dense=embeddings is not None,
        )
    else:
        # Build BM25 always.
        tokenized = [_tokenize(c.text) for c in chunks]
        bm25 = BM25Okapi(tokenized)

        # Build dense embeddings only when an OpenAI key is configured.
        embeddings: np.ndarray | None = None
        if settings.openai_embedding_enabled:
            try:
                embeddings = _build_embeddings([c.text for c in chunks])
            except Exception as exc:  # noqa: BLE001
                log.warning("rag_dense_build_failed", error=str(exc))
                embeddings = None
        else:
            log.info("rag_dense_skipped_no_openai_key")

        _save_cached(index_dir, chunks, bm25, tokenized, embeddings, fingerprint)
        log.info(
            "rag_index_built",
            chunks=len(chunks),
            has_dense=embeddings is not None,
        )

    _BUNDLE = IndexBundle(
        chunks=chunks,
        bm25=bm25,
        tokenized=tokenized,
        embeddings=embeddings,
    )
    return _BUNDLE


# ---------------------------------------------------------------------------
# BM25 tokenizer
# ---------------------------------------------------------------------------

_STOPWORDS = frozenset(
    "a an and are as at be but by for if in into is it no not of on or such "
    "that the their then there these they this to was will with would should "
    "may might can do does did has have had been also from one two more most "
    "than less ".split()
)


def _tokenize(text: str) -> list[str]:
    """Lower, strip punctuation, drop stopwords. Keep numbers (lab values)."""
    import re

    tokens = re.findall(r"[a-zA-Z0-9]+", text.lower())
    return [t for t in tokens if t not in _STOPWORDS and len(t) > 1]


# ---------------------------------------------------------------------------
# Dense embeddings
# ---------------------------------------------------------------------------


def _build_embeddings(texts: list[str]) -> np.ndarray:
    """Embed every chunk using OpenAI text-embedding-3-small.

    Sync calls are fine here — this runs once at startup, not per request.
    """
    from openai import OpenAI

    settings = get_settings()
    client = OpenAI(api_key=settings.openai_api_key)
    log.info("rag_embedding_start", count=len(texts), model=EMBEDDING_MODEL)
    # OpenAI accepts a batch of up to 2048 inputs per request. Our corpus is
    # small enough to send in one request; batch defensively in case it grows.
    BATCH = 256
    out = np.empty((len(texts), EMBEDDING_DIM), dtype=np.float32)
    for start in range(0, len(texts), BATCH):
        batch = texts[start : start + BATCH]
        resp = client.embeddings.create(model=EMBEDDING_MODEL, input=batch)
        for i, item in enumerate(resp.data):
            out[start + i] = np.asarray(item.embedding, dtype=np.float32)
    # Normalize to unit length so cosine reduces to a dot product.
    norms = np.linalg.norm(out, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    out /= norms
    log.info("rag_embedding_complete", count=len(texts))
    return out


def embed_query(query: str) -> np.ndarray | None:
    """Return a unit-normalized embedding for a single query, or None if
    OpenAI embeddings aren't configured.
    """
    settings = get_settings()
    if not settings.openai_embedding_enabled:
        return None
    from openai import OpenAI

    client = OpenAI(api_key=settings.openai_api_key)
    resp = client.embeddings.create(model=EMBEDDING_MODEL, input=[query])
    v = np.asarray(resp.data[0].embedding, dtype=np.float32)
    n = np.linalg.norm(v)
    if n > 0:
        v = v / n
    return v


# ---------------------------------------------------------------------------
# Persistence
# ---------------------------------------------------------------------------


def _fingerprint(chunks: list[Chunk]) -> str:
    h = hashlib.sha256()
    for c in chunks:
        h.update(c.chunk_id.encode())
        h.update(b"\0")
        h.update(c.text.encode())
        h.update(b"\0")
    return h.hexdigest()[:16]


def _try_load_cached(
    index_dir: Path, fingerprint: str
) -> tuple[BM25Okapi, list[list[str]], np.ndarray | None] | None:
    fp_path = index_dir / "fingerprint.txt"
    bm25_path = index_dir / "bm25.pkl"
    embeddings_path = index_dir / "embeddings.npy"
    if not (fp_path.exists() and bm25_path.exists()):
        return None
    try:
        if fp_path.read_text().strip() != fingerprint:
            return None
        with open(bm25_path, "rb") as f:
            bm25, tokenized = pickle.load(f)
        embeddings = None
        if embeddings_path.exists():
            embeddings = np.load(embeddings_path)
        return bm25, tokenized, embeddings
    except Exception as exc:  # noqa: BLE001
        log.warning("rag_index_cache_load_failed", error=str(exc))
        return None


def _save_cached(
    index_dir: Path,
    chunks: list[Chunk],
    bm25: BM25Okapi,
    tokenized: list[list[str]],
    embeddings: np.ndarray | None,
    fingerprint: str,
) -> None:
    try:
        index_dir.mkdir(parents=True, exist_ok=True)
        with open(index_dir / "bm25.pkl", "wb") as f:
            pickle.dump((bm25, tokenized), f)
        with open(index_dir / "chunks.json", "w") as f:
            json.dump(
                [
                    {
                        "chunk_id": c.chunk_id,
                        "guideline": c.guideline,
                        "section": c.section,
                        "text": c.text,
                        "source_path": c.source_path,
                    }
                    for c in chunks
                ],
                f,
                indent=2,
            )
        if embeddings is not None:
            np.save(index_dir / "embeddings.npy", embeddings)
        (index_dir / "fingerprint.txt").write_text(fingerprint)
    except OSError as exc:
        log.warning("rag_index_cache_save_failed", error=str(exc))


def reset_for_test() -> None:
    """Drop the singleton — only for use from unit tests."""
    global _BUNDLE
    _BUNDLE = None
