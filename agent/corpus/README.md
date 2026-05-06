# Clinical Guideline Corpus (Week 2)

Hand-curated, paraphrased summaries of public clinical guidelines used by
the W2 Clinical Co-Pilot's evidence-retriever worker. **No PHI lives here.**
The corpus loader (`agent/app/rag/corpus.py`) refuses paths that look like
patient documents.

## Sources

| File | Source | License |
|---|---|---|
| `uspstf/*.md` | USPSTF A/B-grade recommendations (public domain summaries written by hand for this corpus) | Public-domain summary content |
| `ada/*.md` | American Diabetes Association "Standards of Care" key recommendations (paraphrased) | Summary paraphrase under fair use; the full ADA Standards of Care is copyrighted and is **not** reproduced here |
| `aha-acc/*.md` | AHA/ACC cholesterol management guidelines (paraphrased) | Summary paraphrase under fair use |

These chunks are **summaries, not the source documents themselves**.
For grading or production use, replace each `.md` with the verifiable
upstream PDF and re-run `scripts/build_corpus.py`.

## Tonight (Tuesday MVP) scope

3 sources, ~50 chunks total. Thursday expansion: add JNC8 hypertension
and CDC adult immunization (target ~200 chunks).

## Index files

`.index/` is gitignored at the directory level (see `.gitignore`).
`scripts/build_corpus.py` produces:
  - `bm25.pkl`        — tokenized BM25 index
  - `embeddings.npy`  — float32 (N, 1536) for cosine search
  - `chunks.json`     — per-chunk metadata (id, guideline, section, text, source_path)
