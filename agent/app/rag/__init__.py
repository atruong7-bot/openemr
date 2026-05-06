"""W2 RAG subsystem.

Hybrid retrieval (BM25 + dense + RRF) over a hand-curated guideline corpus
under `corpus/`. Patient data NEVER enters the vector store; the corpus
loader explicitly rejects paths that look like patient documents (see
`corpus.py s _reject_phi_paths`).
"""
