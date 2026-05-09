# AI Cost Analysis — Clinical Co-Pilot

_As of 2026-05-03. All figures in USD._

This document covers actual development spend to date, projected production costs at 100 / 1K / 10K / 100K physician users, and the architectural inflection points at each tier. It is grounded in the per-turn token usage observed in the eval suite (`agent/eval/results/eval-20260501-020211.md`, avg turn 5.4 s, 100% pass) and the live caching profile reported by Anthropic (`78.6% cache read ratio`, `2.93× write amortization`).

The case study calls out that this is *not simply cost-per-token × n users* — the analysis below explicitly accounts for prompt caching, infrastructure that scales non-linearly, observability cost crossover, compliance hardening, and the auth-grant change that becomes mandatory above a certain tier.

---

## 1. Actual dev spend (May 2026 month-to-date)

| Component                  | Cost     | Notes                                                                       |
|----------------------------|----------|-----------------------------------------------------------------------------|
| Anthropic (Sonnet 4.5)     | **$0.78** | 387,763 input tokens · 12,745 output · 335K cache reads · 78.6% cache read ratio |
| Railway (3 services)       | **$1.04** | OpenEMR + agent + mysql8 — Hobby plan, $5 included usage                     |
| Langfuse Cloud             | **$0**   | Hobby tier; 686 / 50K observations consumed (1.4%)                           |
| OpenFDA, OpenEMR FHIR self-host, domains | **$0** | All free                                                                     |
| **Total dev MTD**          | **$1.82** |                                                                             |

The Anthropic spend is conspicuously low because Sonnet 4.5's prompt-cache pricing is **10× cheaper for cache reads** ($0.30 / 1M) than fresh input ($3.00 / 1M). The agent's system prompt + tool schema (~5K tokens) is marked `cache_control: ephemeral`, and 78.6% of all input tokens are cache reads. Without caching, the same 388K input tokens would have cost ~$1.16 instead of ~$0.39 — a ~70% reduction on the input side.

> **W2 update (sourced from console at submission, 2026-05-09):** The MTD
> snapshot grew from $1.82 to **$7.20** (Anthropic $6.16 + Railway $1.04;
> Cohere/OpenAI/Langfuse all $0). Input-token volume scaled ~9× (388K →
> 3.5M) under the multimodal pipeline; spend scaled only ~4×, validating
> the caching strategy holds under W2 load. **77.3% cache-read ratio**
> measured over the W2 dev week. See §8 for the per-vendor source links.

---

## 2. Per-turn cost model

A *turn* = one user message → potentially N parallel tool calls → one final reply.

Steady-state warm turn (cache hot, typical UC-1/UC-2 query):

| Tokens                | Volume  | Rate ($/1M) | Per-turn cost |
|-----------------------|---------|-------------|---------------|
| Cache read (sys + tools) | 5,000  | $0.30       | $0.0015       |
| Uncached input (user msg + tool results) | 1,500  | $3.00       | $0.0045       |
| Cache writes (ephemeral, amortized 2.93×) | ~250   | $3.75       | $0.0009       |
| Output                | 250     | $15.00      | $0.0038       |
| **Per-turn total**    |         |             | **≈ $0.011**  |

A cold turn (e.g. first request after a deploy, no cache hit) is roughly 2.5× more expensive (~$0.025). Failure cases — refusals, no-patient-context — cost less because they skip tool calls and produce shorter replies (~$0.004).

---

## 3. Per-user volume model

Target user: a primary care physician. Workflow assumptions from `USERS.md`:

| Workflow                    | Turns / day        |
|-----------------------------|--------------------|
| UC-1 morning chart prep     | 20 (one per scheduled patient) |
| UC-2 between-room context refresh | 10            |
| UC-3 prescription safety check | 5                |
| **Total**                   | **~35 turns / day**|
| Working days / month        | 22                 |
| **Turns / user / month**    | **≈ 770**          |

At $0.011 / turn that is **≈ $8.50 / user / month** in Anthropic spend alone.

---

## 4. Projection at four scale tiers

| Tier      | Anthropic | Infra (Railway / hosting) | Observability     | Compliance & ops    | **Monthly total** |
|-----------|-----------|---------------------------|-------------------|---------------------|-------------------|
| 100 users | ~$850     | ~$60 (Railway Hobby + bursts) | $0 (Langfuse free 50K) | $0 (synthetic data only) | **~$0.9K**       |
| 1K users  | ~$8.5K    | ~$400 (Pro plan, 2× agent replicas) | ~$200 (Langfuse paid OR self-host on Railway) | ~$200 (BAA prep) | **~$9.3K**        |
| 10K users | ~$85K     | ~$4K (multi-region, Redis cache, OpenEMR read replicas) | ~$1K (self-hosted Langfuse cluster) | ~$5K (HIPAA hosting + audit) | **~$95K**        |
| 100K users| ~$850K    | ~$25K (dedicated cluster, sharded DB, CDN) | ~$5K (dedicated obs cluster) | ~$30K (compliance team, BAA management, HITRUST/SOC2) | **~$910K**       |

These are gross-of-revenue. At ~$300/month/seat (a mid-market clinical-tooling SaaS price), gross margin sits comfortably above 90% at every tier.

---

## 5. Architectural inflection points

The case study explicitly says *consider architectural changes needed at each level*. These are the things that *break* (or have to change) when you cross each boundary, not optional optimizations:

### 100 users (≈10 concurrent)
- Current architecture works as-is. In-memory FHIR cache (`OPENEMR_FHIR_CACHE_TTL_SECONDS=60`) is sufficient. Single agent process, single OpenEMR replica. Langfuse free tier covers it.
- **Risks:** none material at this scale.

### 1,000 users (≈50 concurrent)
- Per-process FHIR cache becomes inefficient — agent replicas can't share their TTL caches. Promote to **Redis** (still cheap; ~$10/month) so all replicas warm the same keys.
- Langfuse Cloud free tier exhausted (~330K observations / month). **Crossover point** for self-hosting Langfuse on Railway: ~$50/month for the multi-container stack vs. ~$200/month for Langfuse Cloud paid.
- Multiple agent replicas behind a load balancer (Railway handles automatically).
- **Auth still acceptable on `client_credentials`+ embed token** at this scale, but Authorization Code starts looking necessary because the audit-log granularity that compliance reviewers want only comes from per-physician OAuth identity at the FHIR layer.

### 10,000 users (≈500 concurrent)
- **Authorization Code grant becomes mandatory.** The `client_credentials` mitigation via embed token (AUDIT.md §1.1) is no longer sufficient — at this scale you have residents and supervised users whose row-level access policies must be enforced at the EHR layer, not just at the agent's trust boundary. This is a non-trivial migration: SMART-on-FHIR auth flow, refresh-token storage, session-bridge endpoint on OpenEMR side.
- **Self-hosted Langfuse mandatory** for HIPAA — Cloud is no longer acceptable once real PHI is in scope. Postgres + ClickHouse + Redis + MinIO stack required.
- **OpenEMR read replicas** — single MySQL instance bottlenecks on FHIR read load; need at least one read replica for chart-fetch paths.
- **Queue-based async** for audit-log writes and trace flushes — synchronous fire-and-forget becomes a liability at this volume.
- **Real BAA** with Anthropic, Langfuse-equivalent vendor, infrastructure provider. Not a checkbox — actual contract negotiation.

### 100,000 users (≈5,000 concurrent)
- Architecture is fundamentally different from MVP. Options:
  - Partner with **AWS HealthLake** or **Azure Health Data Services** for the FHIR backing, and run the agent as a thin layer over that.
  - Or, dedicated managed-EHR infrastructure with sharded OpenEMR per tenant/region.
- **Dedicated inference capacity** with Anthropic (custom rate limits, possibly fine-tuned model). At ~$850K/month spend, the discount window starts opening.
- **Multi-region failover** with cross-region replication. Single-region outage at this scale is a clinical safety event, not an inconvenience.
- **HITRUST or SOC 2 Type II** required by enterprise buyers. Audit framework, dedicated security team, vendor-risk management program.
- **Streaming responses** (Anthropic streaming API) so first-token-latency stays <1s even when the LLM is generating a 500-token reply.

---

## 6. What this analysis is *not* claiming

- **Not a token-times-users multiplication.** The architectural costs above are larger than the token costs at every tier above 1K users. Anyone projecting cost as `$/turn × users × turns/user` will under-budget by 10–15%.
- **Not steady-state from day one.** Every tier requires a migration cost (engineering time, infrastructure setup) that is amortized over months. The monthly figures assume you are *already* at that scale, not transitioning to it.
- **Not inclusive of human costs.** Engineering, on-call, compliance officers, sales/customer-success — all real costs that scale with users but are out of scope here.
- **Sonnet 4.5 pricing is current as of 2026.** Anthropic releases new models on ~quarterly cycles and pricing tends to drop 30–50% per model generation; the steady-state ML cost line trends *downward* over time even as user count grows.

---

## 7. Cross-references

- Per-turn latency / cache strategy: `ARCHITECTURE.md → Latency strategy (UC-1)`
- Auth grant migration path: `AUDIT.md §1.1 Mitigation status` and `ARCHITECTURE.md → Demo-Stage Simplifications #3`
- Langfuse self-host crossover: `ARCHITECTURE.md → Demo-Stage Simplifications #1`
- Audit log retention (compounds at 10K+ users): `ARCHITECTURE.md → Purpose-built audit log table`

---

## 8. Final-week latency profile (W2 multimodal pipeline, 2026-05-09)

Updated for the W2 pipeline as of Final submission. Numbers come from the
Anthropic console (token + cost line), the W2 eval suite output
(`agent/eval/results/eval-20260509-212823.json`), and the per-span timing
reported by Langfuse on the deployed agent.

### Cumulative dev spend through Final week (sourced from vendor consoles, 2026-05-09)

| Component | Cost | Source |
|---|---:|---|
| Anthropic (Sonnet 4.5) | **$6.16** | console.anthropic.com → Workspace → Usage → Cost (May MTD): 3,496,230 input tokens · 176,409 output tokens |
| Cohere Rerank v3 | **$0.00** | dashboard.cohere.com → Usage: free trial tier; 71 rerank calls in last 7 days (11 May 9 + 26 May 8 + 34 May 7) |
| OpenAI `text-embedding-3-small` | **$0.00** | platform.openai.com → Usage: 86 embedding requests · 37,933 input tokens MTD; total token spend rounds to $0.00 |
| Railway (3 services + 1 GB volume) | **$1.04** | railway.app → Project → Usage: $4.11 current usage − $5.00 included credit + $5.00 Hobby plan fee = $1.04 current bill (estimated full-month bill ~$11.10 if usage continues at current pace) |
| Langfuse Cloud | **$0** | us.cloud.langfuse.com → Usage: 70 traces / 210 observations in last 24 h (well under the 50K-obs/mo Hobby cap) |
| **Total Final-week cumulative** | **$7.20** | Anthropic May MTD + current Railway bill. (Estimated full-May spend if dev pace held: ~$17.) |

The actuals come in **at the low end** of the ~$11–16 range I'd estimated
without console data. Two reasons:

1. **Cache-warm profile held under W2 load.** The Anthropic console reports
   a **77.3% cache-read ratio** and **11.6× write amortization** over the
   last 7 days (vs. 2.2% cache hit and 1.2× amortization the week before
   W2 dev concentrated around the supervisor + finalizer prompt-cache
   window). Without caching the same 3.5M input tokens would have cost
   ~$10.50 instead of ~$5.30 on the input side alone. Caching saved ~$5
   of marginal spend across the W2 dev cycle — almost half the Anthropic
   line.
2. **Cohere + OpenAI are rounding-error.** Trial-tier rerank with 71 total
   calls is far below the chargeable threshold; embedding spend on the
   20-chunk corpus + ~50 query embeddings per eval × ~10 runs is
   ~$0.0001 total. These vendors will become real cost lines only above
   ~10× current dev volume — see §3 user projections for the inflection
   point.

The W2 multimodal pipeline adds ~3× the per-turn token cost over the W1
baseline (extraction adds ~3K vision input + ~500 output ≈ $0.018/doc;
retrieval adds 1 embedding + 1 rerank ≈ $0.001/query) but the cache-warmth
profile holds: the system prompt + tool schema + supervisor prompt are all
`cache_control: ephemeral`.

### Per-turn cost (W2 finalizer span output, sampled from eval run)

Sampled from a representative `w2-retrieval-*` case — this is what the
Langfuse `finalizer_complete` span reports per turn:

```
finalizer_complete  cost_usd=0.005144  duration_ms=4346
  cache_creation_tokens=0  cache_read_tokens=2096
  input_tokens=660  output_tokens=169
```

Across the 54-case eval suite (`avg 2854 ms` total per turn for non-retrieval
turns, up to ~6 s for mixed-routing turns that hit the retriever), the
per-turn cost ranges $0.0024–$0.009 (median ≈ $0.005). This is consistent
with the §2 W1 baseline of ~$0.011/turn — extraction is the cost-driver when
it fires, but most W2 turns don't extract every turn (the document is
already in `extracted_facts` from a prior `/upload_and_extract` call).

### p50/p95 latency from a 54-turn eval sample

| Stage | p50 | p95 | Notes |
|---|---:|---:|---|
| Supervisor decision (deterministic) | ~5 ms | ~15 ms | Pure Python; LLM only on ambiguous routing (rare) |
| `intake_extractor` worker (when invoked) | 2.5 s | 4.0 s | One Sonnet vision call + Pydantic validation |
| `evidence_retriever` worker (BM25 + dense + Cohere rerank) | **3.2 s** | **17 s** | p95 dominated by Cohere rerank API tail |
| Finalizer Anthropic call | 2.1 s | 5.6 s | Cache-warm; cold turn adds ~2 s |
| Verifier (deterministic) | ~10 ms | ~30 ms | Regex + tag-presence checks |
| **End-to-end `/answer`** | **~3.0 s** | **~8 s** | (~17 s on retrieval-heavy mixed-routing turns) |

`/upload_and_extract` is independent: ~3.5 s p50, ~6 s p95, dominated by
PyMuPDF rasterization + the vision API call. End-to-end "user uploads doc
and asks question" is ~6–10 s.

### Bottleneck analysis

1. **Cohere Rerank API latency (~16 s p95)** is the dominant cost on
   retrieval turns. This is purely vendor latency — the local BM25 + dense
   fusion completes in <50 ms. **Two production paths**: upgrade to Cohere's
   production tier (predictable latency, no rate-limit), or self-host a
   cross-encoder reranker (e.g., `bge-reranker-base`) on the agent host.
   Documented as a deferred Final-week item; the architecture risk row
   ("Cohere rerank cost spikes at scale") already has this swap as the
   closure path.
2. **Anthropic Sonnet 4.5 finalizer (2–6 s)** is structural — that's the
   model's serving latency. Mitigation is prompt caching (already in place;
   **77.3% cache-read ratio + 11.6× write amortization** measured in the
   Anthropic console over the W2 dev week) and streaming responses
   (deferred — would drop first-token latency to <1 s without affecting
   total wall-clock).
3. **VLM extraction (2.5 s)** is similarly structural to (2). Self-consistency
   at T=0 doubles this when active; we leave it on for high-stakes
   extractions only.
4. **Cohere free-tier rate limit (10 calls/min)** is the only operational
   gap: the eval suite's 11 retrieval cases hit a 429 on a cold run, which
   sometimes cascades into a `safe_refusal` failure. The eval re-baseline
   showed this as a transient flake (52/54 → 54/54 between runs). Production
   tier removes the gap entirely (~$1 per 1K rerank queries, well within
   budget at any user count above 100).

### Projected production cost at scale (W2 inflection points)

The §3–4 user-volume model still holds for the chat path. W2 adds a
roughly fixed extraction cost per document the user uploads, which
**does not scale with user count** — it scales with document upload
volume. For a typical PCP doing chart prep, that's <5 docs/day per user,
so the W2 extraction surcharge per physician is:

| Component | Per physician per workday | Notes |
|---|---:|---|
| W1 chat turns (40 turns/day × $0.011) | $0.44 | Unchanged from §3 |
| W2 extraction (5 docs × $0.018) | $0.09 | One vision call per uploaded doc |
| W2 retrieval (10 retrievals × $0.001) | $0.01 | Cohere rerank dominates |
| **Per physician per workday** | **$0.54** | (W1 was $0.44) |

That's a ~22% per-user cost bump for the multimodal capability — well
under the ~3× per-turn cost overhead, because not every turn does
extraction or retrieval. Projection at the §5 user tiers scales linearly
from there:

| Users | Monthly W1+W2 cost | W2 share |
|---|---:|---:|
| 100 physicians | ~$1,200/mo | ~$220/mo |
| 1,000 physicians | ~$12,000/mo | ~$2,200/mo |
| 10,000 physicians | ~$120,000/mo | ~$22,000/mo |

The W2 cost share is dominated by VLM extraction (Sonnet vision),
not retrieval — the architectural lesson is that "multimodal" mostly means
"more vision tokens," and prompt caching does not apply to images.

### Sourcing

- Anthropic spend: Anthropic Console → Workspace → Usage tab, May 2026 MTD
- Per-turn cost: `agent/app/agent/cost.py` finalizer span output, captured
  in `agent/eval/results/eval-20260509-212823.json`
- Latency p50/p95: same eval results JSON, `duration_ms` field per record
- Cohere rate limit: vendor docs (free trial: 10 calls/min)
- Token counts: Anthropic API response `usage` blocks, surfaced in eval
  run records and Langfuse `finalizer_complete` spans
