"""Tests for the W2 hybrid retriever's Cohere Rerank integration.

These tests exercise the on/off/api-failure paths through `search_guidelines`
without hitting the real Cohere API or requiring a built corpus.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from app.rag import retriever as retriever_module
from app.rag.corpus import Chunk
from app.rag.retriever import _ScoredChunk, _to_evidence, search_guidelines


def _chunk(idx: int) -> Chunk:
    return Chunk(
        chunk_id=f"test-chunk-{idx}",
        guideline="USPSTF",
        section=f"Section {idx}",
        text=f"Test chunk text number {idx} about diabetes screening.",
        source_path=f"uspstf/test-{idx}.md",
    )


@dataclass
class _FakeBundle:
    chunks: list[Chunk]
    bm25: Any
    tokenized: list[list[str]]
    embeddings: None = None

    @property
    def has_dense(self) -> bool:
        return False


class _FakeBM25:
    """Minimal BM25 stand-in: returns descending integer scores."""

    def __init__(self, n: int) -> None:
        self._n = n

    def get_scores(self, _tokens: list[str]) -> list[float]:
        return [float(self._n - i) for i in range(self._n)]


@pytest.fixture
def fake_index(monkeypatch: pytest.MonkeyPatch) -> list[Chunk]:
    """Install a 6-chunk in-memory index over the retriever module."""
    chunks = [_chunk(i) for i in range(6)]
    bundle = _FakeBundle(
        chunks=chunks,
        bm25=_FakeBM25(len(chunks)),
        tokenized=[c.text.split() for c in chunks],
    )

    def _fake_get_index() -> _FakeBundle:
        return bundle

    # The retriever calls `get_index` from two places: directly inside
    # search_guidelines, and inside _reciprocal_rank_fusion. Patch both
    # bindings on the retriever module.
    monkeypatch.setattr(retriever_module, "get_index", _fake_get_index)

    # Reset the lazy cohere client so each test starts clean.
    monkeypatch.setattr(retriever_module, "_cohere_client", None, raising=False)

    return chunks


def _settings_with_cohere(enabled: bool) -> Any:
    """Patch get_settings to return a fake config with cohere on/off."""

    class _S:
        cohere_api_key = "test-key" if enabled else ""

        @property
        def cohere_enabled(self) -> bool:
            return bool(self.cohere_api_key)

    return _S()


# ---------------------------------------------------------------------------
# Disabled path: rerank_score must be None on every result.
# ---------------------------------------------------------------------------


def test_cohere_rerank_disabled_falls_back_to_rrf(
    fake_index: list[Chunk], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        retriever_module, "get_settings", lambda: _settings_with_cohere(False)
    )

    results = asyncio.run(search_guidelines("diabetes screening", k=3))

    assert len(results) == 3
    assert all(ge.rerank_score is None for ge in results)
    # RRF ordering: chunk-0 (highest BM25) should land on top.
    assert results[0].chunk_id == "test-chunk-0"


# ---------------------------------------------------------------------------
# Enabled path: rerank API hands back permuted indices + relevance scores.
# ---------------------------------------------------------------------------


class _FakeCohereResult:
    def __init__(self, index: int, relevance_score: float) -> None:
        self.index = index
        self.relevance_score = relevance_score


class _FakeCohereResponse:
    def __init__(self, results: list[_FakeCohereResult]) -> None:
        self.results = results


class _FakeCohereClient:
    """Returns the fused list reversed, with descending relevance scores."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def rerank(
        self,
        *,
        model: str,
        query: str,
        documents: list[str],
        top_n: int,
    ) -> _FakeCohereResponse:
        self.calls.append(
            {"model": model, "query": query, "n_docs": len(documents), "top_n": top_n}
        )
        # Reverse the input order to prove rerank changed it.
        n = min(top_n, len(documents))
        results = [
            _FakeCohereResult(index=len(documents) - 1 - i, relevance_score=1.0 - i * 0.1)
            for i in range(n)
        ]
        return _FakeCohereResponse(results=results)


def test_cohere_rerank_enabled_uses_api(
    fake_index: list[Chunk], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        retriever_module, "get_settings", lambda: _settings_with_cohere(True)
    )
    fake_client = _FakeCohereClient()
    monkeypatch.setattr(retriever_module, "_get_cohere_client", lambda: fake_client)

    results = asyncio.run(search_guidelines("diabetes screening", k=3))

    assert len(results) == 3
    # Rerank scores were attached and arrive in descending order.
    scores = [ge.rerank_score for ge in results]
    assert all(s is not None for s in scores)
    assert scores == sorted(scores, reverse=True)
    # The fake reverses the fused list, so the top result should NOT be
    # chunk-0 (which would be RRF top), proving rerank ran.
    assert results[0].chunk_id != "test-chunk-0"
    # Cohere was called once with the expected shape.
    assert len(fake_client.calls) == 1
    call = fake_client.calls[0]
    assert call["model"] == "rerank-english-v3.0"
    assert call["query"] == "diabetes screening"
    assert call["top_n"] == 3


# ---------------------------------------------------------------------------
# Failure path: API raises -> retriever falls back to RRF top-k.
# ---------------------------------------------------------------------------


class _BrokenCohereClient:
    def rerank(self, **_kwargs: Any) -> _FakeCohereResponse:
        raise RuntimeError("cohere quota exceeded")


def test_cohere_rerank_api_failure_falls_back(
    fake_index: list[Chunk], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        retriever_module, "get_settings", lambda: _settings_with_cohere(True)
    )
    monkeypatch.setattr(
        retriever_module, "_get_cohere_client", lambda: _BrokenCohereClient()
    )

    results = asyncio.run(search_guidelines("diabetes screening", k=3))

    # Retrieval contract preserved: still returns evidence.
    assert len(results) == 3
    # Rerank failed, so fallback path leaves rerank_score as None.
    assert all(ge.rerank_score is None for ge in results)
    # And the order is the RRF order (chunk-0 first).
    assert results[0].chunk_id == "test-chunk-0"


# ---------------------------------------------------------------------------
# Empty / blank query short-circuits.
# ---------------------------------------------------------------------------


def test_blank_query_returns_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        retriever_module, "get_settings", lambda: _settings_with_cohere(True)
    )
    assert asyncio.run(search_guidelines("", k=5)) == []
    assert asyncio.run(search_guidelines("   ", k=5)) == []


# ---------------------------------------------------------------------------
# _to_evidence carries rerank_score through.
# ---------------------------------------------------------------------------


def test_to_evidence_propagates_rerank_score() -> None:
    sc = _ScoredChunk(chunk=_chunk(0), rrf_score=0.05, rerank_score=0.87)
    ge = _to_evidence(sc)
    assert ge.rerank_score == 0.87
    assert ge.rrf_score == pytest.approx(0.05)
