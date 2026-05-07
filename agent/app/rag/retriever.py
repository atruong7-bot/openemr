"""Hybrid retrieval: BM25 + dense + RRF + (optional) Cohere Rerank v3.

`search_guidelines(query, k=5)` returns up to `k` `GuidelineEvidence` objects.
The pipeline is:

    BM25 top-20  +  dense top-20   →   RRF fuse   →   Cohere Rerank top-k

When dense embeddings are unavailable (no OpenAI key) the dense leg is
skipped and BM25 carries fusion alone. When a Cohere key is absent (or the
rerank API call fails) the function falls back to the RRF top-k —
retrieval still returns evidence, the contract is unchanged, only the
ordering quality degrades.

`rerank_score` on each `GuidelineEvidence` is the Cohere relevance score
when rerank ran, `None` on the RRF-only path.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.extraction.schemas import Citation, GuidelineEvidence
from app.logging_setup import get_logger
from app.rag.index import IndexBundle, embed_query, get_index
from app.rag.corpus import Chunk

log = get_logger("rag.retriever")

RRF_K = 60  # standard RRF constant (Cormack et al.)
TOP_PER_RETRIEVER = 20
COHERE_RERANK_MODEL = "rerank-english-v3.0"

# Lazy-cached Cohere client. None means "not yet initialized";
# False means "init failed, do not retry this process."
_cohere_client: Any | None = None


@dataclass
class _ScoredChunk:
    chunk: Chunk
    rrf_score: float
    rerank_score: float | None = None


async def search_guidelines(query: str, *, k: int = 5) -> list[GuidelineEvidence]:
    """Return up to k guideline evidence chunks for `query`.

    The function is async even though the underlying ops are CPU-bound — it
    matches the worker-call shape (`await search_guidelines(...)`) and lets
    the Cohere Rerank call sit on the same await without blocking the loop.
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

    settings = get_settings()
    if settings.cohere_enabled and fused:
        reranked = _cohere_rerank(query, fused, top_k=k)
        if reranked is not None:
            return [_to_evidence(sc) for sc in reranked]
        # Rerank failed; fall through to RRF top-k. The fallback log is
        # emitted inside _cohere_rerank so we don't double-log here.

    top = fused[:k]
    return [_to_evidence(sc) for sc in top]


def _cohere_rerank(
    query: str, fused: list[_ScoredChunk], *, top_k: int
) -> list[_ScoredChunk] | None:
    """Re-rank `fused` via Cohere Rerank v3.

    Returns the top-`top_k` `_ScoredChunk` objects with `rerank_score`
    populated from the API's relevance scores, or `None` if the rerank
    call failed (caller should fall back to RRF top-k).
    """
    client = _get_cohere_client()
    if client is None:
        return None

    documents = [sc.chunk.text for sc in fused]
    try:
        resp = client.rerank(
            model=COHERE_RERANK_MODEL,
            query=query,
            documents=documents,
            top_n=min(top_k, len(documents)),
        )
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "retriever_cohere_rerank_failed",
            error=str(exc),
            error_type=type(exc).__name__,
        )
        return None

    reranked: list[_ScoredChunk] = []
    for result in resp.results:
        idx = result.index
        if idx < 0 or idx >= len(fused):
            continue
        original = fused[idx]
        reranked.append(
            _ScoredChunk(
                chunk=original.chunk,
                rrf_score=original.rrf_score,
                rerank_score=float(result.relevance_score),
            )
        )

    log.info(
        "retriever_cohere_rerank_ok",
        candidates=len(fused),
        returned=len(reranked),
    )
    return reranked


def _get_cohere_client() -> Any | None:
    """Lazy-init a single module-level Cohere client. Returns None if the
    SDK is unavailable, the key is empty, or initialization failed earlier.
    """
    global _cohere_client
    if _cohere_client is False:
        return None
    if _cohere_client is not None:
        return _cohere_client

    settings = get_settings()
    if not settings.cohere_api_key:
        _cohere_client = False
        return None

    try:
        import cohere  # type: ignore[import-untyped]

        _cohere_client = cohere.Client(api_key=settings.cohere_api_key)
        return _cohere_client
    except Exception as exc:  # noqa: BLE001
        log.warning(
            "retriever_cohere_init_failed",
            error=str(exc),
            error_type=type(exc).__name__,
        )
        _cohere_client = False
        return None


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
        rerank_score=sc.rerank_score,
    )
