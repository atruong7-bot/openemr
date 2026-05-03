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
