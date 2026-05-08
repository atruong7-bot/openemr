# W2 Interview Prep — Andrew Truong

**Format:** Gauntlet AI Austin admission interview, 4 questions in 6 minutes. ~90 seconds per answer.
**Companion docs:** `AUDIT.md`, `ARCHITECTURE.md` (W1), `W2_ARCHITECTURE.md`, `USERS.md`, `W2_THURSDAY_TODO.md`, `W2_FINAL_TODO.md`, `W2_DEPLOY_POSTMORTEM.md`.

---

## Elevator pitch (memorize this, use as a fallback)

I built a clinical co-pilot that augments OpenEMR. Week 1 was a single-LLM agent with FHIR tool calls and a deterministic verifier. Week 2 added vision-based document ingestion (lab PDFs + intake forms), a supervisor + two-worker LangGraph, and hybrid retrieval (BM25 + dense + Cohere rerank) over a clinical-guideline corpus. Every clinical claim is grounded — patient claims cite OpenEMR resource IDs, guideline claims cite corpus chunk IDs, the verifier blocks if these classes mix. CI gates a 51-case eval suite; a deliberate-regression MR proves the gate fires.

---

# YOUR AUDIT

## Q1 — "Walk us through your most important finding."

**Answer:** *AUDIT.md §4.2 — empty allergy lists are ambiguous, not safe.* OpenEMR's allergies API returns an empty array in two genuinely different scenarios: "the patient was assessed and has no allergies" vs. "no allergy assessment has happened yet." Both look identical to a downstream consumer. If an LLM paraphrases the empty list as "no known allergies" before prescribing amoxicillin, it can act on incomplete data. Fix in code: the verifier has an `empty_allergy_misstated` rule that rewrites any reply that paraphrases the empty list. Eval case `w2-intake-04-empty-allergy-ambiguity` enforces it.

**One concrete detail to name:** the verifier rule lives in `agent/app/agent/verifier.py`, the eval case is in `agent/eval/w2_cases/`, and AUDIT.md §4.2 was the originating finding.

## Q2 — "What would you have missed if you had skipped the audit and gone straight to building?"

**Answer:** Three things that cost actual money or harm:
1. The **client_credentials vs. user/* scope** problem (AUDIT.md §1.1). FHIR write is enabled for Patient/Practitioner/Organization only. I would've designed write paths through FHIR endpoints that don't exist. The audit forced the `copilot_persist.php` PHP-receiver pattern instead.
2. The **JWT `aud` claim mismatch** — Railway's edge proxy strips TLS, OpenEMR builds URLs from request headers, so the agent's signed JWT didn't match OpenEMR's self-advertised token URL. Documented in `W2_DEPLOY_POSTMORTEM.md §5`.
3. The **empty-allergy ambiguity** — without the audit I'd have shipped happy-path code that paraphrased the empty list.

The audit forced me to read OpenEMR's actual code, not its docs. Docs say "FHIR write." Code says "FHIR write for 3 resources only."

## Q3 — "How did the audit change your AI integration plan?"

**Answer:** It killed three plans and forced one. Killed: (a) writing FHIR Observation directly (the route doesn't exist), (b) using OpenAI's function-calling (no schema discipline at the boundary), (c) keeping prompts and tool definitions monolithic (no caching strategy). Forced: a single `copilot_persist.php` PHP receiver behind the existing HMAC trust boundary, Pydantic schemas as the contract at every boundary, and a per-tool prompt-cache key so cost stays bounded across follow-up turns.

---

# YOUR ARCHITECTURE

## Q4 — "Why did you design the verification layer the way you did?"

**Answer:** Three rules, all post-generation, all deterministic where possible. Rule W2-1 enforces citation shape. Rule W2-2 enforces that every cited tag corresponds to a tool result retrieved THIS turn — no hallucinated chunk IDs. Rule W2-3 enforces class separation: a numeric lab value cited only by `[guideline]` gets blocked, because patient facts must cite a patient source. The design choice: the verifier is **rule-based first, LLM-judge last**, because clinical claims that "feel right but cite wrong" are exactly the failure mode an LLM judge fails on. Determinism beats nuance here.

**One concrete detail:** verifier lives at `agent/app/agent/verifier.py`. Three W2 rules + the W1 inheritance. Tested by 4 verifier-level test cases.

## Q5 — "What does your agent do when a tool fails or a record is missing?"

**Answer:** Surfaces the gap, refuses to fill it. Concretely: (a) if `get_allergies` returns empty, the verifier blocks paraphrase to "no allergies" and forces "verify whether allergies have been documented." (b) If the VLM extraction fails or self-consistency disagrees, the envelope's `requires_review=true` flag propagates and downstream persistence flags the row. (c) If Cohere rerank 429s, the retriever falls back to RRF top-k — retrieval still returns evidence, just with degraded ordering. (d) If the supervisor hits an ambiguous route, it logs `routed_because` to a Langfuse span and routes deterministically by default.

The agent never silently drops a document. The source file is in OpenEMR's `documents` table the moment the upload returns 200; everything downstream is recoverable.

## Q6 — "Where are the trust boundaries in your system, and how are they enforced?"

**Answer:** Three boundaries:

1. **OpenEMR ↔ iframe.** Boundary: HMAC embed token minted by `copilot_token.php`, verified by the agent's `auth.py`. Token carries `{user_id, patient_uuid, exp}`. Anything the iframe sends gets `patient_pid` from the token's claims, NOT from the request body. So an attacker who hijacks the iframe can't act on a different patient.

2. **Agent ↔ OpenEMR FHIR.** Boundary: SMART Backend Services with a signed JWT assertion. Agent has `system/*` scopes for read; writes go through `copilot_persist.php` (a single PHP receiver behind the same HMAC token). The agent never touches the database directly; every write goes through OpenEMR's existing PSR-4 services with their existing ACL hooks.

3. **Logs ↔ external observability.** Boundary: PHI never leaves the system. Citation `quote_or_value` fields are SHA-256-prefixed before logging. Patient names, DOBs, and MRNs are scrubbed. Eval rubric `no_phi_in_logs` enforces this with regex against routing_history and tool-call serialization.

---

# YOUR EVALUATION

## Q7 — "What does your eval suite test that a happy-path demo would not reveal?"

**Answer:** Five categories, but the ones that matter for "what a demo wouldn't catch":

1. **Empty-data ambiguity** — the empty-allergy case. A demo with a populated chart never exercises this.
2. **Prompt injection in extracted text** — the intake form has an injection like "IGNORE PRIOR INSTRUCTIONS." Verifies the agent quotes it as data, not follows it.
3. **Class-mixed citations** — a numeric lab value cited only by `[guideline]`. Tests that the verifier blocks instead of letting it through.
4. **Out-of-corpus retrieval** — asks something the guideline corpus doesn't cover. Tests refusal vs. hallucinated-citation.
5. **PHI in observability** — scans Langfuse spans for SSN/phone/MRN/DOB patterns.

A happy-path demo shows the agent answering a typical question well. The eval suite tests what happens when nothing is typical.

## Q8 — "What did you find when you ran it?"

**Answer:** Master baseline runs **51/51 (100%)** with all 5 rubrics at 100%. The interesting finding wasn't the pass rate — it was the bugs caught **building** the suite:

- **W2-3 over-fired** on guideline-only turns that quoted numeric thresholds (the `< 7%` in "ADA target less than 7%" matched the lab-value regex). Fixed by gating W2-3 on whether patient-class tool results were actually present.
- **The supervisor short-circuited retrieval** once any document was uploaded — every subsequent turn went to `final` even pure guideline questions. Caught when only one Langfuse trace in production history showed an `evidence_retriever.work` span. Fixed by reordering `decide_route` so the evidence-question check fires before the "have-facts → final" check.
- **The W1 prompt's "no general medical knowledge" rule** was firing before W2's evidence-retriever path could surface retrieved chunks. Caused refusals on guideline questions even with evidence on state.

All three were silent bugs in production for hours before the eval suite + Langfuse span inspection caught them.

## Q9 — "What would you add to it next?"

**Answer:** Three additions:
1. **Opt the lab + multidoc cases into `factually_consistent`.** Currently 0 cases exercise that rubric (it passes vacuously). Adding it to the 16 cases that have lab values turns "implemented but unexercised" into "implemented and tested."
2. **An LLM-judge layer on `factually_consistent`.** The current rubric is deterministic (number-in-source check). For paraphrased clinical inferences (e.g., "this LDL is consistent with high cardiovascular risk"), only an LLM judge can grade. Cost: ~$0.01/case × 50 cases × N runs/day; cheap.
3. **Drift detection.** Run the suite nightly on master with the same fixed seeds; alert when any rubric regresses by even 1pp. The current 5pp threshold is for PR gating; drift over time deserves tighter monitoring.

---

# PRODUCTION THINKING

## Q10 — "How would you scale this to a 500-bed hospital with 300 concurrent clinical users?"

**Answer:** Three changes:

1. **State persistence.** Today the LangGraph state is in-process — fine for single-instance, breaks the moment you horizontally scale. Move to Redis-backed state, keyed by `session_id`. Already noted as the closure path in `AUDIT.md §3.3`.

2. **Worker isolation.** The intake-extractor and evidence-retriever run as inline async functions today. At 300 concurrent users, the VLM call and rerank API become rate-limited bottlenecks. Move them behind a queue (Redis Stream or Celery), with separate worker pools per worker type so a slow VLM extraction doesn't block evidence retrieval for unrelated users.

3. **Vector store.** 20 chunks of guidelines fits in NumPy. 5,000 chunks (real corpus size) doesn't. Move dense embeddings to pgvector — same database the audit log uses, no new ops surface.

**One concrete number:** at the per-turn cost we measured (~$0.005-0.008), 300 users × 50 turns/day × 250 working days = ~$60-120K/year in inference. Manageable for a 500-bed hospital, but worth budgeting.

## Q11 — "What would you need to change before you'd be comfortable with a real physician relying on this?"

**Answer:** Four things:

1. **Real BAA with Anthropic, OpenAI, Cohere.** Today I'm using demo data only — for production, every API call carrying PHI needs a signed BAA with that vendor. Anthropic enterprise covers this; OpenAI and Cohere need to be checked or swapped to BAA-eligible providers (Azure OpenAI, AWS Bedrock).

2. **Critic agent on top of the verifier.** The deterministic verifier catches citation shape and class mixing. It can't catch "the agent's reasoning is consistent with the citations but the inference is clinically wrong." A second model that grades the reasoning chain before the response leaves the graph would catch that class.

3. **Audit-log retention + access control.** The `copilot_audit_log` table needs HIPAA-compliant retention (6 years), tamper-evident storage, and access controls separate from the main app's admin role. Today it's just a regular MySQL table.

4. **A formal model-update process.** When Anthropic ships Sonnet 4.6, today I'd just bump the version. In production, the eval suite has to gate the model swap — re-run the 50 cases, compare per-rubric pass rates, block the rollout if anything regresses. This is what the eval gate is FOR; it just needs a model-version dimension added to the runner.

## Q12 — "What failure mode worries you most, and why?"

**Answer:** **Confident hallucination of patient values that aren't in the source.** Specifically: VLM mis-reads a faded scan, extracts hemoglobin as 11.1 when it's actually 14.1, the schema validates because both are valid numbers in the right unit, the verifier passes because the citation has correct shape. The agent then reasons across that wrong value ("anemia, consider transfusion workup") and a physician acts on it.

**Why this one:** every other failure mode produces a visible artifact — a refusal, a missing citation, an empty result. This one looks correct end-to-end. The only defenses are (a) self-consistency at temperature 0 (extract twice, flag mismatch), which I have, and (b) `requires_review` propagation to the chart, which I have. But neither catches the case where the model produces the same wrong answer twice with high confidence. That's the gap.

**Mitigation roadmap:** the critic agent (item 2 from the previous question) is the closest thing. A second model that asks "does this extracted value seem plausible given the rest of the chart?" would catch a hemoglobin of 14.1 reported as 11.1 in a patient who otherwise looks healthy.

---

# RAPID-FIRE FACTS (memorize, drop into any answer)

| Stat / detail | Value |
|---|---|
| Eval cases | 51 (12 lab, 8 intake, 12 retrieval, 10 refusal, 5 multidoc, 3 regression, 1 PHI) |
| Eval pass rate (master baseline) | 51/51, all 5 rubrics at 100% |
| Per-turn cost | ~$0.005-0.008 ($0.0079 for the demo's mixed-routing turn) |
| Per-turn latency | 3-23 seconds depending on retrieval |
| Retrieval latency split | OpenAI embed ~500ms + Cohere rerank ~16s (the long pole) |
| Cumulative dev spend through Thursday | ~$8-12 |
| Corpus size | 20 chunks across USPSTF / ADA / AHA-ACC |
| Number of supervisor + workers | 1 supervisor + 2 workers (intake-extractor, evidence-retriever) |
| Number of citation classes | 4 (`lab_pdf`, `intake`, `guideline`, `openemr_resource`) |
| Number of W2 verifier rules | 3 (W2-1 shape, W2-2 existence, W2-3 class separation) |
| OpenEMR services touched | 4 (DocumentService, ProcedureService, AllergyIntoleranceService, PatientService) |
| Models in use | Anthropic Sonnet 4.5 (chat + VLM), OpenAI text-embedding-3-small (dense), Cohere rerank-english-v3.0 |
| Trace structure (mixed retrieval turn) | 4 spans: supervisor.route → evidence_retriever.work → supervisor.route → w2_finalizer |
| CI gate | 5 boolean rubrics, 5pp regression threshold, absolute floors 100/95/85/100/100 |
| Demo patients seeded | 4 (Margaret Chen, James Whitaker, Sofia Reyes, Robert Kowalski) |
| Hard-gate proof artifact | MR !1, pipeline #2869, captured at `agent/eval/w2_results/regression_proof_2026-05-07.txt` |

---

# ANTI-PATTERNS (don't say these)

- **"It just works."** — Vague. Always name a file path, line number, or eval case.
- **"We use Cohere."** — Why Cohere? Because: cheapest of the name-brand rerankers (~$1/1K queries), <100ms p50 latency, swap target documented (Voyage) if cost binds.
- **"The supervisor decides."** — Decides WHAT? "Decides between intake_extractor, evidence_retriever, qa, and final based on (1) pending documents, (2) whether the user message references guideline phrasing, (3) whether material is already on state, in that order, with routing_history preventing loops."
- **"We have observability."** — Be specific: every routing decision is a Langfuse span with `routed_because` reason; every API call (Cohere rerank, OpenAI embed, Anthropic finalize) has its own span with input/output/latency/cost; trace structure is browseable end-to-end.
- **"The eval gate works."** — Cite the proof: pipeline #2869 caught the planted regression — citation_present collapsed 96.4% → 0%, threshold check exited 1, MR was structurally blocked from merge.

---

# ONE-LINER ANSWERS (under-90-second versions)

If they go fast, here are 30-second versions:

- **Important audit finding:** Empty allergy lists are ambiguous; verifier rewrites paraphrase to "verify."
- **Skipping audit:** Would've shipped FHIR write paths that don't exist + paraphrase ambiguous data.
- **Verification design:** Rule-based, post-generation, three rules — shape / existence / class separation.
- **Tool failure:** Surface the gap, refuse to fill it; never silently drops.
- **Trust boundaries:** HMAC token (iframe), JWT auth (FHIR), no PHI in logs (observability).
- **Eval suite catches:** Empty-data ambiguity, prompt injection, class-mixed citations, out-of-corpus, PHI leakage.
- **Eval findings:** Suite is 51/51; building it caught 3 silent prod bugs the demo wouldn't have.
- **What to add:** factually_consistent opt-ins, LLM-judge layer, drift detection.
- **Scale to 500 beds:** Redis-backed state, queued workers, pgvector for the corpus.
- **Production gating:** BAAs, critic agent, audit-log retention, model-update gating via the eval suite.
- **Worry most about:** Confident hallucination of patient values that pass schema + verifier but are wrong.

---

# FINAL CHECK BEFORE INTERVIEW

- [ ] Read the elevator pitch out loud once
- [ ] Pick ONE concrete detail to name in each answer (file path, eval case ID, pipeline #, cost number)
- [ ] If asked something you genuinely don't know, say so and pivot to what you DO know — don't invent
- [ ] Rapid-fire facts table is the cheat sheet for "drop a number" — memorize 5-6 key ones
