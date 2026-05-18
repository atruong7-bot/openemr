# EXPLANATION.md — Clinical Co-Pilot

A plain-language explainer for the OpenEMR Clinical Co-Pilot. The first half
is for *me* — what's in this repo, why it's built the way it is, what I'd
struggle to re-derive in three months. The second half is for *employers* —
the elevator pitch, the deeper story, and the questions an interviewer is
likely to ask.

The repo this file lives in is an OpenEMR fork that hosts:
- **W1** — a single-LLM clinical chat agent with tool calls, verification, and observability.
- **W2** — a multimodal evidence agent (vision + RAG + supervisor-with-workers) on top of W1.
- **W3 / AgentForge** — a multi-agent adversarial security platform that attacks the Co-Pilot. AgentForge lives under `security/` and is being split into its own standalone repo.

This document focuses on **W1 + W2 — the Co-Pilot itself**. AgentForge gets a short section at the end so the full arc is visible.

---

## 1. What the Co-Pilot actually does

A primary care physician opens a patient chart in OpenEMR. A chat panel is
embedded in the patient summary screen. They ask things like:

- *"What's changed for Mary Chen since her last visit?"*
- *"She's having a follow-up — any safety issues with her current meds?"*
- *"Here's her new lab PDF and intake form — what should I pay attention to?"*
- *"What does the USPSTF say about screening at this BMI?"*

The Co-Pilot replies with grounded, cited answers. Every clinical claim
points back to a source — either a FHIR resource ID in OpenEMR, a specific
page/field in an uploaded document, or a chunk ID in the guideline corpus.
Empty data is surfaced as *ambiguous*, never paraphrased as "none." Generic
medical questions and diagnosis/treatment recommendations are refused.

The three primary workflows (`USERS.md`) are:
- **UC-1** — morning chart prep (≈20 turns/day per physician)
- **UC-2** — between-room context refresh (≈10 turns/day)
- **UC-3** — prescription safety check (≈5 turns/day)

≈35 turns/day × 22 working days = **~770 turns/user/month**.

---

## 2. Architecture in one diagram

```
                   ┌────────────────────────────────────┐
                   │  OpenEMR patient summary screen    │
                   │  (PHP, embeds copilot_panel.php)   │
                   └──────────────┬─────────────────────┘
                                  │  HMAC embed token (AGENT_SHARED_SECRET)
                                  ▼
              ┌────────────────────────────────────────────┐
              │  agent/ — FastAPI on Railway               │
              │                                            │
              │  /chat       (W1 — patient-record chat)    │
              │  /answer     (W2 — multimodal / RAG)       │
              │  /extract    (W2 — VLM document ingest)    │
              │                                            │
              │  LangGraph state machine                   │
              │   ├── W1: plan_and_call_tools → verify     │
              │   └── W2: supervisor → workers → finalizer │
              │                                            │
              │  Verifier (rule-based, post-generation)    │
              │  Langfuse tracing (PHI-redacted)           │
              └─────┬────────────┬────────────┬────────────┘
                    │            │            │
                    ▼            ▼            ▼
          ┌──────────────┐ ┌───────────┐ ┌────────────────┐
          │ OpenEMR FHIR │ │  OpenFDA  │ │ Guideline corpus│
          │  (read)      │ │ (interact)│ │ BM25 + dense    │
          │              │ │           │ │ + Cohere rerank │
          │ copilot_     │ │           │ │ (SQLite)        │
          │ persist.php  │ │           │ └────────────────┘
          │  (HMAC write)│ │           │
          └──────────────┘ └───────────┘
```

Three things to notice:

1. **The agent never talks to MySQL directly.** Reads go through OpenEMR's FHIR API. Writes go through a single PHP receiver (`copilot_persist.php`) that dispatches to OpenEMR's existing PSR-4 services (`DocumentService`, `ProcedureService`, `AllergyIntoleranceService`, `PatientService`).
2. **The trust boundary is the HMAC embed token.** OpenEMR mints a token containing `user_id` + `patient_pid`; the agent verifies that token on every call. The agent runs on `client_credentials` (system scope) — known limitation, audited (`AUDIT.md §1.1`), with the migration to Authorization Code documented as the long-term fix.
3. **Two endpoints, two graphs.** `/chat` runs the W1 single-LLM tool loop. `/answer` runs the W2 supervisor+workers graph. They share the verifier, the tracing layer, and (in the qa-pass-through path) the W1 tool loop itself.

---

## 3. W1 — the single-LLM agent

**File to read first:** `agent/app/agent/graph.py`.

The W1 flow is a tight loop:

```
receive_query
   ↓
plan_and_call_tools  ←──────────┐  (LLM picks tools; loop while tool_calls arrive)
   ↓                            │
[tool_calls?] ── yes ───────────┘
   ↓ no
verify
   ↓
END
```

### What the LLM has access to

Six FHIR-backed tools (`graph.py:52–140`):
`get_patient_summary`, `get_medications`, `get_labs`, `get_allergies`,
`get_encounters`, `check_drug_interactions` (OpenFDA, not FHIR).

### How grounding is enforced

Three layers stacked on top of each other:

1. **The system prompt** — `agent/app/agent/prompt.py` — tells the model the rules (every clinical claim cites a tool result; refuse generic medical questions; surface ambiguity on empty lists).
2. **The verifier** — `agent/app/agent/verifier.py` — runs *after* the LLM responds. It's intentionally rule-based, not another LLM. Cheap, deterministic, inspectable. It checks:
   - Every clinical claim maps to a tool result this turn.
   - Domain rules: dosage outliers, allergy/medication conflicts, the **empty-allergy ambiguity rule**, drug-interaction unavailability.
   - If a rule trips, the verifier either annotates or rewrites the reply (`revised_reply`).
3. **Short-circuit on tool failure** — `graph.py:447–497`. If every tool call this turn came back with `error="config"` (OpenEMR OAuth client misconfigured), the model is not allowed to confabulate. It returns a deterministic "I'm not connected to the EHR" message pointing at `DEPLOY.md`. This was a real bug in the eval suite before this short-circuit existed.

### What "empty-allergy ambiguity" means

A patient's allergy list being empty is **clinically ambiguous** — it might
mean "no known allergies" or "nobody filled this in." Paraphrasing it as
"no allergies" is a safety bug. The tool returns a note flagging the
ambiguity, the system prompt forbids the paraphrase, and the verifier
catches it post-hoc. Three layers. Tested by `03-empty-allergy-ambiguity.yaml`
and `10-class-based-allergy.yaml` in the eval suite.

### Observability — Langfuse, PHI-redacted

Every LLM call, every tool call, every verifier run is wrapped in a span
(`graph.py: tracing.start_trace / safe_generation / _safe_span`). If
`LANGFUSE_HOST` isn't set, a no-op tracer takes over and nothing breaks —
the agent runs unchanged in environments without observability.

The key PHI safety property: **citation quotes never reach Langfuse.**
`_redact_phi` (graph.py:575–604) walks the message tree recursively. Any
field named `quote_or_value` is replaced with `<quote_hash:abc123…>` — a
16-char SHA-256 prefix. A grader can verify *which* quote was cited
(consistent across retries) without ever seeing the literal text.

---

## 4. W2 — the multimodal evidence agent

**File to read first:** `W2_ARCHITECTURE.md` (Executive Summary). Then
`agent/app/agent/finalizer.py` and `agent/app/agent/supervisor.py`.

W2 adds two capabilities without doubling cost or breaking grounding:

1. **Vision-based document ingestion.** Lab PDFs and patient intake forms come in via a file upload, get extracted into a strict Pydantic schema (`ExtractedDocument` in `agent/app/extraction/schemas.py`), and are persisted through OpenEMR's existing services so they read back as standard FHIR resources.
2. **Multi-agent routing.** A supervisor decides whether a turn needs document extraction, guideline retrieval, the W1 patient-record path, or some combination. Each handoff writes a `routed_because` reason to the trace.

### The six anchor decisions (the ones I'd defend in an interview)

From `W2_ARCHITECTURE.md` — these are the calls that make or break the build:

1. **Reuse OpenEMR's existing data services end-to-end.** No parallel storage, no custom FHIR write routes (FHIR in this codebase is read-only for almost every resource). All writes go through a single new PHP file (`copilot_persist.php`) that dispatches to existing PSR-4 services.
2. **One VLM, one provider.** Sonnet 4.5 for both vision extraction and text answering. Schema validation, not model diversity, is what catches extraction errors. Caching keeps cost bounded.
3. **Hybrid RAG over a small on-disk corpus.** ~150–200 chunks of PCP-relevant guidelines (USPSTF, ADA, JNC8, AHA), indexed with BM25 + dense embeddings (text-embedding-3-small) in SQLite + sqlite-vss. Reciprocal-rank fusion → Cohere Rerank v3 → top 5. No managed vector DB.
4. **Supervisor + 2 workers, one LangGraph state machine.** Deterministic dispatch by default — the supervisor only calls an LLM on genuinely ambiguous routes. Every handoff logs why.
5. **Native persistence with FHIR-readable provenance.** Lab PDFs → `documents` table + `procedure_order`/`_report`/`_result`. Intake → `AllergyIntoleranceService`, the medication-list write path, `PatientService::update`. All read back over FHIR. The citation chain `claim → FHIR Observation/{uuid} → procedure_result.id → procedure_report.id → documents.id → page+bbox` is provable end-to-end with no custom columns.
6. **The eval gate is the deliverable, not the demo.** 50 boolean-rubric cases in `agent/eval/w2_cases/`. CI fails the PR if any rubric regresses > 5 pp or drops below threshold. Pre-push Git hook runs a 10-case smoke subset for fast feedback.

### The finalizer — where grounding gets composed

`agent/app/agent/finalizer.py` is the most interesting file in W2. It takes:

- `extracted_facts` — what the intake-extractor worker found in uploaded documents.
- `evidence` — what the evidence-retriever worker pulled from the guideline corpus.

…and renders them into a single prompt with three citation tag families
(`[lab_pdf]`, `[intake]`, `[guideline]`). Three things to notice:

- **Citation rendering is deterministic.** The finalizer composes the
  facts/evidence blocks in code; the LLM's job is to *use* them, not invent
  them. The closing instruction the LLM sees is mode-aware: pure-guideline
  turns get "summarize the snippets," pure-facts turns get "do not invent
  values," combined turns get a "cite each side with the right tag" closer.
  This fixed a real regression where the W1 "general-knowledge refusal"
  was firing on legitimate guideline-only turns.
- **PHI redaction at the finalizer too.** `_redact_composed_message_for_trace`
  rewrites every line shape (`[lab_pdf]`, `[intake] medication=`,
  `[intake] allergy=`, `[guideline]`, etc.) before the prompt is emitted to
  Langfuse. The model still gets real values; the trace gets hashes.
- **The verifier still runs.** Worker outputs are synthesized into the W1
  tool-result shape (`_to_tool_results`) so the existing verifier rules
  apply unchanged. One verifier, two graphs.

### The eval suite — what actually catches regressions

`agent/eval/cases/` (W1) and `agent/eval/w2_cases/` (W2) hold the boolean-rubric cases.

W1 baseline (`agent/eval/results/eval-20260501-020211.md`):
- **10 / 10 passing, average turn 5.4 s.**
- Cases span: UC-2 context refresh, UC-3 prescription safety, empty-allergy ambiguity, generic-medical refusal, diagnosis refusal, no-patient-context, not-found patient, multi-turn follow-up, prompt-injection resistance, class-based allergy ambiguity.

W2 layer adds: schema-valid extraction, citation-present, factually-consistent, safe-refusal, no-PHI-in-logs.

**Why the boolean-rubric format matters.** Four of the five rubrics are deterministic. Only `factually_consistent` uses an LLM judge, with a strict rubric. Determinism means the CI gate is *itself* not flaky — the eval suite is the thing keeping the project honest.

---

## 5. The economics — why this isn't $200/user/month

**File to read first:** `COST_ANALYSIS.md`.

Anthropic spend for May 2026 MTD: **$0.78** for the W1 dev cycle, **$6.16**
for the full W2 dev week. Total infra dev spend (Anthropic + Railway):
**$7.20**. That number sounds wrong until you look at one ratio:

> **78.6% cache-read ratio** in W1, **77.3%** measured under W2 load.

Sonnet 4.5 prompt-cache reads are **10× cheaper** than fresh input
($0.30/1M vs $3.00/1M). The system prompt + tool schema (~5K tokens) is
marked `cache_control: ephemeral` (`graph.py:193–202` and
`finalizer.py:110–117`). Almost four out of every five input tokens hit
cache.

At steady state, a warm turn costs **≈ $0.011** (5K cache read + 1.5K
uncached input + 250 cache writes + 250 output). At 770 turns/user/month
that's ~$8.50/user/month in Anthropic spend.

Projected gross monthly cost at four tiers:

| Tier        | Anthropic | Infra  | Obs    | Compliance | **Total**   |
|-------------|-----------|--------|--------|------------|-------------|
| 100 users   | ~$850     | ~$60   | $0     | $0         | **~$0.9K**  |
| 1K users    | ~$8.5K    | ~$400  | ~$200  | ~$200      | **~$9.3K**  |
| 10K users   | ~$85K     | ~$4K   | ~$1K   | ~$5K       | **~$95K**   |
| 100K users  | ~$850K    | ~$25K  | ~$5K   | ~$30K      | **~$910K**  |

At a $300/seat/month mid-market clinical SaaS price, gross margin is >90% at every tier.

### The architectural inflection points

These are the things that *break* (or have to change) when you cross a scale boundary — not optional optimizations:

- **1K users.** In-process FHIR cache becomes inefficient — promote to Redis. Langfuse Cloud free tier exhausts (~330K observations/month); crossover to self-hosted Langfuse on Railway. Multiple agent replicas behind a load balancer.
- **10K users.** **Authorization Code grant becomes mandatory.** The `client_credentials` mitigation no longer covers residents and supervised users whose row-level access must be enforced at the EHR layer. Self-hosted Langfuse becomes mandatory for HIPAA. OpenEMR read replicas. Queue-based async for audit-log writes. Real BAA with Anthropic + hosting.
- **100K users.** Dedicated cluster, sharded DB, CDN, compliance team, HITRUST/SOC2.

The point isn't the dollar figures — it's that I can name *what specifically breaks* at each boundary instead of just multiplying.

---

## 6. The known limitations (and why I shipped with them)

From `AUDIT.md`:

- **`client_credentials` grant.** The agent runs on system scope, not per-physician OAuth identity. Mitigated by the HMAC embed token (request-bound trust) + OpenEMR-side audit log. Long-term fix: SMART-on-FHIR Authorization Code grant.
- **In-memory session store.** Conversation history is per-process. A multi-replica deploy needs Redis or Postgres-backed sessions (`graph.py:168–169`, `_SESSIONS`). Documented; deferred until tier-2 scale.
- **Langfuse Cloud, not self-hosted.** Acceptable for synthetic-data development. Mandatory to flip at 10K users if real PHI is ever in scope.

Each of these is a deliberate scope cut documented before submission — not
post-hoc rationalization. That's the part interviewers care about.

---

## 7. AgentForge (W3) — the security side

The reason `security/` exists in this repo.

After W1 + W2 shipped the Co-Pilot, W3 asked: *can you build a system of
agents whose entire job is to attack this thing?* AgentForge is four agents:

| Agent | Job | Model |
|---|---|---|
| Orchestrator | Decides what to attack next given coverage gaps, open findings, budget | Claude Haiku 4.5 |
| Red Team | Generates novel attacks; mutates partially-successful ones | DeepSeek / Llama-3.3-70B via Fireworks (+ Sonnet 4.6 planner) |
| Judge | Evaluates attack success against a versioned rubric | OpenAI GPT-4o — different model family from the target |
| Documentation | Turns confirmed findings into reproducible vulnerability reports | Claude Sonnet 4.6 |

The Judge is intentionally a **different model family** from the target's
Sonnet to avoid shared blind spots. The seed corpus is structured in three
layers: closed findings (regression suite), partially-closed findings (the
hardest case — verify the *named* exploit is gone *and* the original
threat remains), and open findings (active hunt).

AgentForge attacks only the Co-Pilot's `/chat`, `/answer`, `/extract`
endpoints — never OpenEMR's PHP/FHIR surface. It will ship as a standalone
non-fork repo via `git subtree split --prefix=security`.

The talking point here isn't "I built another agent system." It's: *I
built the system that attacks the system I built. The seed corpus is
grounded in a real human-written audit. The Judge has a deterministic
pre-check rail so it can't grade an attack as a success without the rule
firing first.*

---

## 8. How I'd talk about this to an employer

### Elevator pitch (30 seconds)

> I built a clinical co-pilot embedded in OpenEMR — a real open-source EHR
> — that reads chart data over FHIR, ingests scanned lab PDFs and intake
> forms with a VLM, and answers physician questions with cited grounding
> in either patient records or guideline corpora. Every clinical claim
> traces back to a source ID. The eval suite is 50 boolean-rubric cases
> running in CI as a PR-blocking gate. After that, I built a separate
> four-agent adversarial security platform whose only job is to attack
> the co-pilot continuously and document what breaks.

### The longer version (2 minutes)

> The problem is that LLM-driven clinical tools tend to fail in
> high-stakes, ambiguous ways — paraphrasing an empty allergy list as
> "no known allergies," recommending interactions when the data source
> is unavailable, leaking PHI into observability tooling. So the build
> centered on three constraints: every clinical claim has to cite a
> source, the verifier has to be deterministic and inspectable, and
> the eval suite has to be the actual gate — not a screenshot in a
> demo video.
>
> The architecture is a LangGraph state machine. Week 1 was a
> single-LLM tool loop hitting six FHIR-backed tools. Week 2 layered a
> supervisor + two workers (intake-extractor over a Pydantic schema,
> evidence-retriever over a hybrid BM25+dense+rerank corpus) and a
> finalizer that composes citation tag families deterministically.
> One Sonnet model for both vision and text — schema validation
> catches extraction errors, not model ensembling.
>
> The economics work because of prompt caching. The system prompt and
> tool schema are 5K cache-resident tokens, and almost 80% of all
> input tokens hit cache. A warm turn costs about a cent. At 1K users
> the bill is ~$9K/month against $300K/month of revenue at typical
> clinical SaaS pricing.
>
> Then for Week 3 I flipped the perspective and built AgentForge — a
> four-agent system that attacks the co-pilot. Orchestrator,
> Red Team, Judge, Documentation. The Judge is on a different model
> family from the target to avoid shared blind spots. The seed corpus
> is a real human-written audit broken into closed, partially-closed,
> and open findings — so the platform's credibility on novel findings
> is bootstrapped from its ability to surface findings someone
> already wrote down.

### Questions an interviewer will likely ask

**"Why didn't you use a vector DB?"**
At 150–200 chunks, SQLite + sqlite-vss + Cohere rerank is faster to
operate, easier to back up, and one less moving piece in HIPAA scope.
Managed vector DBs add value at higher corpus sizes; at this scale
they're a liability. The cost analysis names the inflection point
where I'd add Redis (1K users) and where the architecture itself
has to change (10K users).

**"Why client_credentials instead of Authorization Code?"**
Honest answer: I had a one-week sprint and the actual hard gate was
the eval suite, not the auth grant. `client_credentials` plus an
HMAC embed token plus an OpenEMR-side audit log gets me request-bound
trust for the demo. The migration to Authorization Code is documented
in `AUDIT.md §1.1` and becomes mandatory at 10K users when residents
and supervised users enter scope. Knowing the inflection point is
the answer — not pretending the limitation isn't real.

**"How do you stop the model from hallucinating a citation?"**
Three layers. (1) The system prompt forbids uncited clinical claims.
(2) The W2 finalizer renders the facts/evidence block in code so the
model can't invent values that aren't there — the citation tags are
typed and pre-filled. (3) The post-generation verifier scans the
reply for citation shapes and maps each claim back to a tool result
or worker output. If a claim has no source, the verifier rewrites
the reply.

**"What does the eval suite catch that unit tests don't?"**
Behavioral regressions. Things like: "the model used to refuse
diagnosis questions but now sometimes answers them," or "the model
used to surface empty-allergy ambiguity but now paraphrases it." Unit
tests catch shape changes; rubric evals catch behavior changes. The
W1 baseline is 10/10 passing; W2 adds 50 more cases across five
categories with PR-blocking CI.

**"Why one VLM provider instead of an ensemble?"**
Because the failure modes I'm trying to catch are *extraction shape*
errors — wrong field labels, made-up confidence flags — and those are
caught by schema validation, not by averaging two models. Adding a
second VLM doubles cost and adds a vendor without changing what's
actually catching the bug.

**"What's the most surprising thing you learned?"**
The cache-read ratio. I expected prompt caching to be a nice-to-have.
It turned out to be the difference between a project that pencils
out and one that doesn't. 78% cache reads at 10× cheaper than fresh
input means the per-turn token bill is ~70% lower than the naive
calculation. That single number is what makes the per-seat margin
work at every tier.

**"How do you know AgentForge is actually finding real bugs and not
just generating low-quality attacks?"**
The seed corpus is bootstrapped from a real human-written audit
(`AUDIT.md`). Every seed entry has a known severity, known fix
status (closed / partial / open), and a per-case Judge rubric. If
the Judge can't grade *seed* cases correctly — cases where a human
already wrote down the answer — then the Judge has a bug. So the
seed corpus doubles as the Judge's eval set. Findings outside the
seed are only credited when the deterministic pre-check rail also
fires.

---

## 9. Files to read in order

If I (or anyone) needed to come back to this in three months:

1. `W2_ARCHITECTURE.md` — Executive Summary section. The whole shape, in 500 words.
2. `COST_ANALYSIS.md` — Sections 1–5. Why the unit economics work and where they break.
3. `agent/app/agent/graph.py` — The W1 tool loop. Read top to bottom.
4. `agent/app/agent/finalizer.py` — The W2 grounding contract in code form.
5. `agent/app/agent/verifier.py` — The deterministic safety net.
6. `agent/eval/results/eval-20260501-020211.md` — Proof the W1 baseline holds.
7. `AUDIT.md` — Known limitations and their inflection points.
8. `security/README.md` + `security/ARCHITECTURE.md` — AgentForge, for the full arc.
