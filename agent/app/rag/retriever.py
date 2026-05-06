"""Hybrid retrieval: BM25 + dense + RRF.

`search_guidelines(query, k=5)` returns up to `k` `GuidelineEvidence` objects
sorted by reciprocal-rank-fused score across the BM25 and dense signals.
When dense embeddings are unavailable (no OpenAI key), we fall back to
BM25-only — the function still returns valid evidence, with an empty dense
contribution.

Cohere Rerank is **not** used tonight; the architecture committed to it
for Thursday. The retriever exposes the rerank_score field on each result
as None tonight so the UI/eval doesn't need to change shape Thursday.
"""
from __future__ import annotations

from dataclasses import dataclass

from app.extraction.schemas import Citation, GuidelineEvidence
from app.logging_setup import get_logger
from app.rag.index import IndexBundle, embed_query, get_index
from app.rag.corpus import Chunk

log = get_logger("rag.retriever")

RRF_K = 60  # standard RRF constant (Cormack et al.)
TOP_PER_RETRIEVER = 20


@dataclass
class _ScoredChunk:
    chunk: Chunk
    rrf_score: float


async def search_guidelines(query: str, *, k: int = 5) -> list[GuidelineEvidence]:
    """Return up to k guideline evidence chunks for `query`.

    The function is async even though the underlying ops are CPU-bound — it
    matches the worker-call shape (`await search_guidelines(...)`) and gives
    us room to add a Cohere Rerank step later without changing callers.
    """
    if not query or not query.strip():
        return []

    try:
        bundle = get_index()
    except Exception as exc:  # noqa: BLE001
        log.warning("retriever_index_unavailable", error=str(exc))
        return []

    bm25_hits = _bm25_topk(bundle, query, top=TOP_PER_RETRIEVER)
    dense_hits = _dense_topk(bundle, query, top=TOP_PER_RETRIEVER)

    fused = _reciprocal_rank_fusion([bm25_hits, dense_hits])
    top = fused[:k]

    return [_to_evidence(sc) for sc in top]


def _bm25_topk(bundle: IndexBundle, query: str, *, top: int) -> list[tuple[int, float]]:
    """Return [(chunk_idx, score), ...] sorted desc."""
    from app.rag.index import _tokenize

    q_tokens = _tokenize(query)
    if not q_tokens:
        return []
    scores = bundle.bm25.get_scores(q_tokens)
    # Avoid returning chunks with zero score; they're not relevant matches.
    indexed = [(i, float(s)) for i, s in enumerate(scores) if s > 0]
    indexed.sort(key=lambda x: x[1], reverse=True)
    return indexed[:top]


def _dense_topk(bundle: IndexBundle, query: str, *, top: int) -> list[tuple[int, float]]:
    if not bundle.has_dense:
        return []
    try:
        q_vec = embed_query(query)
    except Exception as exc:  # noqa: BLE001
        log.warning("retriever_embed_query_failed", error=str(exc))
        return []
    if q_vec is None:
        return []
    # Cosine = dot product after L2 normalization (both query and chunks).
    sims = bundle.embeddings @ q_vec  # type: ignore[operator]
    pairs = [(int(i), float(sims[i])) for i in range(sims.shape[0])]
    pairs.sort(key=lambda x: x[1], reverse=True)
    return pairs[:top]


def _reciprocal_rank_fusion(
    rankings: list[list[tuple[int, float]]],
) -> list[_ScoredChunk]:
    """Merge multiple ranked lists into one. Each list is `[(idx, score), ...]`
    sorted desc; we re-rank by the sum of `1 / (RRF_K + rank)` across lists.
    """
    bundle = get_index()
    rrf: dict[int, float] = {}
    for ranked in rankings:
        for rank, (idx, _score) in enumerate(ranked):
            rrf[idx] = rrf.get(idx, 0.0) + 1.0 / (RRF_K + rank + 1)
    fused = [
        _ScoredChunk(chunk=bundle.chunks[idx], rrf_score=score)
        for idx, score in rrf.items()
    ]
    fused.sort(key=lambda x: x.rrf_score, reverse=True)
    return fused


def _to_evidence(sc: _ScoredChunk) -> GuidelineEvidence:
    chunk = sc.chunk
    snippet = chunk.text.strip()
    quote = snippet if len(snippet) <= 300 else snippet[:297] + "..."
    citation = Citation(
        source_type="guideline",
        source_id=chunk.chunk_id,
        page_or_section=f"§{chunk.section}",
        field_or_chunk_id=chunk.chunk_id,
        quote_or_value=quote,
        bbox=None,
    )
    return GuidelineEvidence(
        chunk_id=chunk.chunk_id,
        guideline=chunk.guideline,
        section=chunk.section,
        text=snippet,
        citation=citation,
        rrf_score=sc.rrf_score,
        rerank_score=None,
    )
