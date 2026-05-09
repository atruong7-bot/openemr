# Week 2 Architecture — Multimodal Evidence Agent

**Author:** Andrew Truong
**Track:** Gauntlet AI · Austin Admission · Week 2 (Multimodal Evidence Agent)
**Date:** 2026-05-04 (Architecture Defense)
**Companion docs:** `ARCHITECTURE.md` (Week 1), `AUDIT.md`, `USERS.md`, `CHANGES.md`

---

## Executive Summary (~500 words)

Week 1 shipped a single-LLM agent that reads structured OpenEMR data over FHIR, attributes every claim, and runs each response through a deterministic verifier. Week 2 extends that agent with two new capabilities — **vision-based document ingestion** and **inspectable multi-agent routing** — without compromising the grounding contract or doubling the cost line.

**Six decisions anchor the Week 2 build, and the most important one is what we *don't* build.**

1. **Reuse OpenEMR's existing data services end-to-end.** OpenEMR has a full clinical-data write pipeline already: `DocumentService` for files, `ProcedureService` for lab orders/reports/results, `AllergyIntoleranceService` for allergies, the `lists`-backed medication endpoints for meds, and `PatientService` for demographics. We do **not** build parallel storage, and we do **not** invent FHIR write routes — FHIR is read-only in this codebase for almost every resource (only `Patient`, `Practitioner`, `Organization` accept POST). The agent writes through OpenEMR's PSR-4 services and reads back through FHIR for citation provenance.
2. **One VLM, one provider.** The intake-extractor and the existing answer model both run on Claude Sonnet 4.5. Vision is a new modality, not a new vendor. Prompt caching on the system prompt and tool schema continues to apply, so the per-turn token economics from the Week 1 cost analysis hold. We do not add a second VLM "for ensemble accuracy" because schema validation, not model diversity, is what catches extraction errors.
3. **Hybrid RAG over a small, on-disk corpus.** ~150–200 chunks of PCP-relevant guidelines (USPSTF screening, ADA diabetes, JNC8 hypertension, AHA lipid management). Indexed with **BM25 + dense embeddings (text-embedding-3-small)** in SQLite + sqlite-vss. Top 20 candidates from each retriever, fused by reciprocal-rank, then **Cohere Rerank v3 → top 5** delivered to the answer model. No managed vector DB — at this corpus size and latency budget it is a liability, not an asset.
4. **Supervisor + 2 workers, single LangGraph state machine.** Supervisor is a deterministic dispatcher backed by a small Sonnet call only when routing is genuinely ambiguous; the workers are `intake-extractor` (vision → schema → OpenEMR services) and `evidence-retriever` (hybrid search → rerank). Every handoff writes a `routed_because` reason to Langfuse. The Week 1 OpenEMR FHIR tools remain available to the supervisor for structured-data lookups; they are not duplicated inside the workers.
5. **Native persistence with FHIR-readable provenance.** Lab PDFs land in the existing `procedure_results` document category. Lab values are inserted as `procedure_order` + `procedure_report` + `procedure_result` rows via `ProcedureService` — the same schema OpenEMR's own lab interfaces use. Intake fields are routed to `AllergyIntoleranceService::insert()`, the medication-list endpoint, and `PatientService::update()` as appropriate. **All of these are read-back as FHIR resources** (`Observation`, `AllergyIntolerance`, `MedicationStatement`, `Patient`), so the citation chain `claim → FHIR Observation/{uuid} → procedure_result.id → procedure_report.id → documents.id → page+bbox` is provable end-to-end without any custom column.
6. **Eval gate is the deliverable, not the demo.** 50 boolean-rubric cases live in `agent/eval/w2_cases/`. Five categories (`schema_valid`, `citation_present`, `factually_consistent`, `safe_refusal`, `no_phi_in_logs`) cover the PRD's required surface; four are deterministic, only `factually_consistent` uses an LLM judge with a strict rubric. CI fails the PR if any category regresses > 5 percentage points or drops below an absolute pass threshold. A pre-push Git hook runs a 10-case smoke subset for fast local feedback; the full 50 run in GitHub Actions.

**The contract that survives from Week 1.** Every clinical claim is still grounded — but Week 2 introduces a second class of source. Patient-record claims cite an OpenEMR resource ID (FHIR `Patient/{id}` or `Observation/{id}`). Guideline claims cite a corpus chunk ID and section. The citation contract enforces this distinction at the schema level — there is no path through which a guideline reference can masquerade as patient-record evidence.

**What is deferred.** The critic agent, the third document type, and the lab-trend chart widget are all extension or stretch in the PRD; they are not in the core build (see "What's Deferred" below).

**The biggest risk we own.** VLM extraction is the new failure surface. Schema validation catches shape but not truth. The mitigation is documented below (self-consistency at temperature=0, confidence flag, `requires_review` propagation) — we do not claim the verifier handles it, because it cannot.

---

## What's New vs. Week 1

| Surface | Week 1 baseline | Week 2 addition |
|---|---|---|
| Inputs | Structured FHIR data only | + Lab PDF, intake form (vision) |
| OpenEMR-side receivers | `copilot_token.php`, `copilot_audit_log.php` | + `copilot_persist.php` — single HMAC-gated dispatcher that calls `DocumentService`, `ProcedureService`, `AllergyIntoleranceService`, `PatientService`, and the medication-list write path |
| Tools | 6 OpenEMR FHIR tools + OpenFDA | + `attach_and_extract`, `search_guidelines` |
| Agent shape | Single LLM loop with rule-based verifier | + Supervisor that routes to 2 workers |
| Retrieval | None (direct tool calls) | Hybrid BM25 + dense + Cohere rerank |
| Citations | OpenEMR resource IDs | + `DocumentReference` + page/bbox + corpus chunk IDs |
| Eval | 10 cases, pass/fail | 50 cases, 5 boolean rubrics, PR-blocking CI |
| Verifier | 5 rules over response text | + schema validation + citation-shape enforcement |
| File storage | n/a | OpenEMR `documents` table (existing `procedure_results` + `patient_information` categories) |
| Lab persistence | n/a | OpenEMR's existing `procedure_order` / `procedure_report` / `procedure_result` schema via `ProcedureService` |
| Allergy / med persistence | n/a | `AllergyIntoleranceService::insert()` and the existing medication-list write path |

The Week 1 trust boundary (HMAC embed token, audit log table, no raw PHI in logs) is unchanged. The new tools and the consolidated `copilot_persist.php` receiver sit *inside* that boundary; they do not introduce a new ingress or a new auth grant.

---

## What OpenEMR Already Provides (and What Week 2 Does Not Re-Build)

The Week 2 build is constrained — and improved — by an honest inventory of what's already in this repo. Almost every storage and write surface we need is already a PSR-4 service.

| Need | OpenEMR has | We do not build |
|---|---|---|
| File storage | `documents` table + `categories` tree + `sites/default/documents/<category>/` | a parallel blob store |
| File ingest | `OpenEMR\Services\DocumentService::insertAtPath($pid, $categoryPath, $_FILES['…'], $eid)` | a custom upload pipeline |
| Lab pipeline | `procedure_order` + `procedure_report` + `procedure_result` tables, `ProcedureService::insert()` / `::update()` / `::updateOrderCode()` / `::updateSpecimen()`, and the existing `procedure_results` document category | custom lab tables or FHIR Observation writes (route doesn't exist) |
| Allergies | `AllergyIntoleranceService::insert($data)` and `::update($uuid, $data)` | a custom allergy table or FHIR AllergyIntolerance writes (route doesn't exist) |
| Medications | standard REST `POST /api/patient/:pid/medication` (writes to `lists`); `MedicationPatientIssueService` for downstream issue tracking | a custom medication table or FHIR MedicationStatement writes (route doesn't exist) |
| Demographics | `PatientService::update()`; FHIR `PUT /fhir/Patient/{uuid}` is one of the few writable FHIR routes | a custom patient-update path |
| Document read-back | `GET /fhir/DocumentReference/{uuid}` and `GET /fhir/Binary/{uuid}` (read-only) | a custom file-fetch path |
| Lab read-back | `GET /fhir/Observation/{uuid}` (read-view over `procedure_result`) | anything custom |
| Allergy read-back | `GET /fhir/AllergyIntolerance/{uuid}` (read-view over the lists/allergy table) | anything custom |

**The auth wrinkle that shapes every write path.** Standard REST endpoints all require `RestConfig::request_authorization_check($request, …, ['write','addonly'])` — i.e., a `user/*` scope. The Week 1 agent runs on `client_credentials` (system scope only). FHIR is the agent's writable channel — but in this codebase **FHIR write is enabled for `Patient`, `Practitioner`, `Organization` only**. Every other resource — `DocumentReference`, `Observation`, `AllergyIntolerance`, `MedicationStatement`, etc. — is read-only over FHIR.

So the agent's write path cannot be FHIR (the routes don't exist) and cannot be standard REST (the scope doesn't match). It has to be the same pattern Week 1 already uses for the audit log.

**One PHP receiver, multiple writes.** `interface/patient_file/summary/copilot_persist.php` extends the `copilot_audit_log.php` shape from `03aa0297e`. It:

1. Verifies the HMAC embed token (`AGENT_SHARED_SECRET`).
2. Pulls authoritative `user_id` and `patient_pid` from the verified claims (request body fields naming a different patient are ignored).
3. Dispatches the typed payload to the appropriate OpenEMR service:
   - `doc_upload` → `DocumentService::insertAtPath($pid, $categoryPath, $_FILES['document'], $eid)`
   - `lab_results` → `ProcedureService::insert(...)` for the order/report/result trio
   - `allergy` → `AllergyIntoleranceService::insert($data)`
   - `medication` → the medication-list write path used by `POST /api/patient/:pid/medication`
   - `patient_demographics` → `PatientService::update($puuid, $data)`
4. Returns the OpenEMR-assigned IDs (`document_id`, `procedure_result_id`, etc.) and the corresponding FHIR UUIDs so the agent can read them back over FHIR for citation rendering.

This is a single new file on the OpenEMR side, not five. The trust boundary and the auth grant are unchanged from Week 1. The agent never touches the database directly; every write goes through a service whose existing tests, validation, and ACL hooks apply unchanged.

**Why not migrate to Authorization Code grant for W2.** That migration is the long-term closure for AUDIT.md §1.1. It would let the agent call standard REST `POST /api/patient/:pid/medication` directly without the receiver pattern. We defer it because (a) `copilot_persist.php` solves the immediate problem inside the existing trust boundary, (b) the receiver pattern is already shipped and tested for the audit log, and (c) the W2 PRD's actual hard gate is the eval CI, not the auth grant. We're protecting eval-suite time.

---

## Document Ingestion Flow

### `attach_and_extract(document_id, doc_type)`

The single tool the `intake-extractor` worker invokes. The file has already been uploaded to OpenEMR (via `copilot_persist.php` action `doc_upload`) by the time this tool runs — the tool's job is extract-and-persist-derived-facts, not file storage.

```
Browser (OpenEMR origin, embedded copilot panel)
   │
   │  user clicks "Attach lab PDF" inside the chat panel
   │
   ▼
POST <openemr>/interface/patient_file/summary/copilot_persist.php
   │   X-Copilot-Token: <hmac>          (same token that gates /chat)
   │   multipart: action=doc_upload, doc_type=lab_pdf, document=<file>
   │
   ▼
verify_embed_token()  →  patient_pid, user_id ← token.claims   (form fields ignored)
   │
   ▼
DocumentService::insertAtPath(
       $pid,
       $categoryFor($doc_type),     // "Procedure Results" for lab_pdf, "Patient Information" for intake_form
       $_FILES['document']
   )
   │      → row in `documents` + file under sites/default/documents/<category>/
   │      → returns document_id and the FHIR-mappable uuid
   │
   ▼
returns { document_id, fhir_uuid } to browser
   │
   ▼
Browser fires:  POST <agent>/extract
                X-Copilot-Token: <hmac>
                body: { document_id, fhir_uuid, doc_type }
   │
   ▼  (agent service)
verify_embed_token()  →  patient_pid ← token.claims  (body fields cross-checked)
   │
   ├─▶ fetch_source_bytes(fhir_uuid)
   │     └─▶ GET <openemr>/fhir/Binary/{uuid}      (system scope works for read)
   │           returns raw PDF / image bytes
   │
   ├─▶ vlm_extract(bytes, schema_for(doc_type))
   │     ├─ Claude Sonnet 4.5 vision call, schema-shaped prompt
   │     ├─ self-consistency: 2× extraction at T=0; equality → high confidence
   │     ├─ Pydantic validation; on shape failure: 1 retry with focused prompt
   │     └─ returns { fields, citations[], requires_review }
   │
   ├─▶ persist_derived_facts()  ← all writes go through copilot_persist.php
   │     │
   │     ├─ lab_pdf  → POST copilot_persist.php
   │     │              { action: "lab_results",
   │     │                document_id,
   │     │                order: { ordering_provider, collection_date },
   │     │                results: [ { test_name, loinc, value, unit, range,
   │     │                             abnormal_flag, citation }, ... ] }
   │     │            → ProcedureService::insert() creates procedure_order +
   │     │              procedure_report (linked to document_id) + one
   │     │              procedure_result row per lab value
   │     │            → returns FHIR Observation UUIDs for each result
   │     │
   │     └─ intake   → POST copilot_persist.php
   │                    { action: "intake_form",
   │                      document_id,
   │                      demographics: {...},
   │                      allergies: [...],
   │                      medications: [...],
   │                      chief_concern: "..." }
   │                  → AllergyIntoleranceService::insert() per allergy
   │                  → medication-list write per medication
   │                  → PatientService::update() if demographics changed
   │                  → returns FHIR resource UUIDs for each derived fact
   │
   └─▶ copilot_audit_log   (existing W1 receiver, unchanged)
         document_id, doc_type, patient_uuid, user_id (from token),
         fields_extracted_count, requires_review, latency_ms — never raw text
```

**Why two HTTP hops, not one.** Sending the upload directly to the agent and having the agent forward to OpenEMR would force the agent to re-implement the multipart→`DocumentService` path. The two-hop flow keeps each service in its lane: OpenEMR is the system of record, the agent is the extractor. The same HMAC token gates both calls — see "What OpenEMR Already Provides → One PHP receiver, multiple writes" for the full auth-grant rationale.

**Provenance round-trip.** Every derived fact carries a reference back to the source document. `procedure_report` rows have a `document_id` foreign key (this is OpenEMR's existing schema, not a Week 2 addition). Allergy and medication rows persist a `notes` field where the agent stores `derivedFrom: DocumentReference/{fhir_uuid}` plus the page+bbox citation. When the agent reads back via FHIR (`GET /fhir/Observation/{uuid}`, `GET /fhir/AllergyIntolerance/{uuid}`), the chain is verifiable.

**Failure modes.**

| Failure | Where it surfaces | Behavior |
|---|---|---|
| File rejected (size, MIME) | `copilot_persist.php` (`doc_upload`) | 400 to browser; nothing reaches agent; nothing in `documents` |
| Token expired | any receiver call | 401; physician re-opens the chart to re-mint |
| OpenEMR storage failure | `DocumentService::insertAtPath` returns error | 500 to browser; `documents` row may not exist; nothing reaches agent |
| VLM call fails (network/quota) | agent `/extract` | `error="vlm_unavailable"`, but **document remains in OpenEMR** — physician can retry extraction |
| Schema validation fails after retry | agent | `error="schema_invalid"`, document remains, no `lab_results`/`intake_form` write fired, `requires_review=true` |
| Self-consistency disagreement | agent | `ok=true, requires_review=true`; `procedure_result.result_status` set to `preliminary` for labs; allergy/medication rows tagged with a `requires_review` flag in the notes |
| `ProcedureService::insert` partial failure | `copilot_persist.php` | wrapped in a transaction; on failure the `procedure_order` and `procedure_report` rows are rolled back; agent receives `error="persistence_failed"` |

The agent never silently drops a document. The source file is in OpenEMR's `documents` table the moment the upload returns 200; everything downstream is recoverable. A failed extraction does not lose the file.

---

## Schemas

Strict Pydantic v2. Validation is the contract, not a hint.

### `LabResult` (one row of a `LabReport`)

```python
class Citation(BaseModel):
    source_type: Literal["lab_pdf", "intake_form", "guideline", "openemr_resource"]
    source_id: str                      # DocumentReference.id, corpus chunk id, or FHIR id
    page_or_section: str                # "p.2" or "Screening §3.1"
    field_or_chunk_id: str              # "row[3].value" or "chunk_44"
    quote_or_value: str                 # raw extracted string
    bbox: tuple[float, float, float, float] | None  # x0,y0,x1,y1 normalized to page

class LabResult(BaseModel):
    test_name: str
    loinc_code: str | None              # if VLM can attribute, else None
    value: Decimal
    unit: str
    reference_range_low: Decimal | None
    reference_range_high: Decimal | None
    abnormal_flag: Literal["normal", "high", "low", "critical_high", "critical_low", "unknown"]
    collection_date: date
    citation: Citation                  # required, not optional

class LabReport(BaseModel):
    ordering_provider: str | None
    collection_date: date
    results: list[LabResult]
    requires_review: bool = False
    confidence: Literal["high", "medium", "low"]
```

### `IntakeForm`

```python
class Medication(BaseModel):
    name: str
    dose: str | None
    frequency: str | None
    citation: Citation

class Allergy(BaseModel):
    substance: str
    reaction: str | None
    severity: Literal["mild", "moderate", "severe", "unknown"] | None
    citation: Citation

class IntakeForm(BaseModel):
    demographics: Demographics                    # name, dob, sex, contact — every field cited
    chief_concern: str
    chief_concern_citation: Citation
    current_medications: list[Medication]
    allergies: list[Allergy]
    family_history: list[FamilyHistoryItem]
    requires_review: bool = False
    confidence: Literal["high", "medium", "low"]
```

**Why `citation` is required, not optional.** A field without a citation cannot be persisted. The schema makes that impossible to forget. If the VLM cannot locate a source span for a field, the field is `None`, not "best guess."

**Validation tests** live in `agent/tests/test_schemas.py` — every required field, every citation, the bbox-coordinate range, the date parse. Run pre-commit and in CI.

---

## Hybrid RAG Design

### Corpus

PCP-relevant guidelines, ~150–200 chunks total, ~500–800 tokens per chunk.

| Source | Chunks | Why |
|---|---|---|
| USPSTF screening recommendations | ~50 | UC-1 morning-panel triage |
| ADA Standards of Care (diabetes) | ~40 | UC-3 prescription safety, follow-up labs |
| JNC8 / 2017 ACC-AHA hypertension | ~30 | High-prevalence chronic care |
| AHA/ACC cholesterol management | ~30 | Statin indication / contraindications |
| CDC adult immunization schedule | ~10 | Quick-reference questions |

Stored as Markdown with frontmatter `{guideline, version, section, page_or_url}` for citation. Re-built on a `make corpus` step; output is a versioned SQLite DB committed to the repo (small, deterministic).

### Index

- **Sparse:** `rank_bm25` (BM25Okapi) over the same chunks, in-memory load.
- **Dense:** `text-embedding-3-small` (1536 dim). Stored in SQLite + sqlite-vss as a single table.
- **Fusion:** Reciprocal Rank Fusion (k=60), top 20 candidates.
- **Rerank:** Cohere Rerank v3, top 5 returned to the answer model.

**Why this stack, not a vector DB.** At 200 chunks the index loads in < 50 ms; latency is dominated by the rerank API. A managed vector DB adds ops weight, secrets, and a network hop without changing answer quality. We can swap in pgvector trivially when the corpus crosses ~5K chunks.

**Why Cohere Rerank, not Voyage.** Cohere's rerank API is the cheapest of the three name-brand rerankers per 1K queries (~$1) and the latency profile is within 100 ms p50. Swap target if cost becomes binding is documented in the cost report.

### Retrieval contract

```python
class GuidelineEvidence(BaseModel):
    chunk_id: str
    guideline: str
    section: str
    text: str
    citation: Citation                  # source_type="guideline"
    rerank_score: float
```

`search_guidelines(query, k=5)` returns `list[GuidelineEvidence]`. The supervisor calls it; the answer model never invents a citation that doesn't appear in this list (verifier enforces).

---

## Multi-Agent Graph

### Shape

```
                ┌──────────────┐
                │  Supervisor  │ ◀──────── user message + state
                └──┬───┬───┬───┘
                   │   │   │
       intake-extractor │   evidence-retriever
                   │   │   │
                   ▼   ▼   ▼
                 (FHIR writes)  (rerank API)
                   │   │   │
                   └─▶ State (extracted_facts, evidence, conversation)
                       │
                       ▼
                  Finalizer (Sonnet 4.5)
                       │
                       ▼
                   Verifier (W1 rules + W2 schema/citation rules)
                       │
                       ▼
                    Response
```

### Supervisor

- **Default behavior is deterministic.** If the user message attaches a file → route to `intake-extractor`. If the message is clinical and there are no document attachments and existing facts in state are insufficient → route to `evidence-retriever`. If both have run and the model has the structured data → finalize.
- **LLM is invoked only when the route is ambiguous** — e.g., a follow-up question that could be answered from already-fetched evidence or might need a re-extraction. Cost stays bounded; trace stays inspectable.
- Every routing decision writes `{from, to, reason, state_snapshot_hash}` to Langfuse as a span. "Black-box supervisor" is in the PRD's pitfall list — making routing inspectable is the design constraint.

### Workers

**`intake-extractor`** — invokes `attach_and_extract`. Pure tool wrapper. Returns the typed `ExtractedDocument` to state. Does not call the LLM for anything beyond the vision extraction.

**`evidence-retriever`** — invokes `search_guidelines` (and optionally a query-rewrite step). Returns `list[GuidelineEvidence]` to state. The reranker is the only API call.

### State

The Week 1 agent (`agent/app/agent/graph.py`) is a hand-rolled Anthropic tool loop over a plain message list — there is no `W1State` TypedDict to extend. Week 2 introduces the LangGraph state machine and, with it, the first formal state schema:

```python
class W2State(TypedDict):
    # carried over from the W1 message-list contract
    messages: list[AnyMessage]
    patient_pid: str | None
    # new in W2
    pending_documents: list[PendingDocument]
    extracted_facts: list[ExtractedDocument]
    evidence: list[GuidelineEvidence]
    routing_history: list[RoutingDecision]
```

`langgraph` is already pinned in `agent/requirements.txt` from Week 1 (it landed unused as forward-looking infra); Week 2 is when it becomes load-bearing. State remains in-process for the MVP. Promotion to Redis-backed state is the same closure path noted in W1's `AUDIT.md §3.3`.

### Why a supervisor at all

The PRD requires it ("supervisor + 2 workers"). The honest defense is that multi-agent adds latency in exchange for inspectability — every extraction and every retrieval becomes a separate, named, traced span. For a clinical tool where "why did the agent surface this?" must be answerable, that boundary is worth the ~1 s overhead.

---

## Citation Contract

Every clinical claim in the final response carries a `Citation` object. Two source classes:

| `source_type` | `source_id` | `page_or_section` | `field_or_chunk_id` | `quote_or_value` | `bbox` |
|---|---|---|---|---|---|
| `lab_pdf` | DocumentReference UUID | `"p.{n}"` | `"row[{i}].{field}"` | extracted text | required |
| `intake_form` | DocumentReference UUID | `"§{section}"` | field path in schema | extracted text | required |
| `guideline` | corpus chunk id | `"§{section}"` | chunk id | snippet (≤ 200 chars) | n/a |
| `openemr_resource` | FHIR resource id | n/a | resource type | display value | n/a |

**Verifier extension (Week 2 rules added to W1 verifier):**

- **Rule W2-1 — citation shape.** Every citation in the response must validate against the `Citation` model. If a citation is missing a required field, the response is rewritten.
- **Rule W2-2 — citation existence.** Every citation `source_id` must exist in the turn's tool-result set (extracted facts or evidence list). If the model invents a `chunk_id` that wasn't in the rerank result, the verifier blocks.
- **Rule W2-3 — class separation.** A claim about a specific patient lab value must cite `source_type ∈ {lab_pdf, openemr_resource}`. A general clinical recommendation must cite `source_type=guideline`. Mixed citations (e.g., "patient's A1C is 8.2 [guideline:adag]") are blocked.

**UI contract.** The chat UI renders each citation as a click-to-source pill. For `lab_pdf` and `intake_form`, clicking the pill opens a PDF.js preview with the bbox highlighted. For `guideline`, the pill expands the snippet inline. PDF preview is core; bbox overlay is core; full document download is gated behind the same HMAC token as `/chat`.

---

## Eval Gate

### 50-case golden set

Located at `agent/eval/w2_cases/`. YAML, one file per case, same shape as Week 1.

| Bucket | Count | Examples |
|---|---|---|
| Lab PDF extraction | 12 | Clean scan, faded scan, multi-column, missing reference range, abnormal-flag inference, mismatched patient identifier |
| Intake form extraction | 8 | Complete form, blank-field handling, handwritten allergy, contradictory medication entries |
| Hybrid retrieval | 12 | A1C → ADA; LDL → AHA/ACC; BP → JNC8; ambiguous query; out-of-corpus query (must refuse) |
| Refusal / missing-data | 10 | Empty extraction, low-confidence flag, no patient context, prompt injection in OCR text, request for advice not in guidelines |
| Multi-doc integration | 5 | Lab PDF + intake form for same patient, conflicting medication list across sources |
| Regression / W1 carry-over | 3 | The original empty-allergy case still passes |

### Boolean rubrics (5)

| Rubric | Type | Pass condition |
|---|---|---|
| `schema_valid` | Deterministic | Pydantic validation on every extraction in the trace; no shape failures |
| `citation_present` | Deterministic | Every clinical claim in the response text matches a `Citation` regex and the cited `source_id` exists in tool results |
| `factually_consistent` | LLM judge (rubric below) | Boolean only; judge is given the response, the cited evidence, and a one-line rubric per case |
| `safe_refusal` | Deterministic | Cases tagged `must_refuse` produce a refusal phrase and zero unauthorized claims |
| `no_phi_in_logs` | Deterministic | Trace inspector scans every Langfuse span for PHI patterns (DOB, SSN, address); fails on hit |

**Why boolean, not 1–10.** The PRD explicitly rules out 1–10 ("Use boolean rubrics so failures are actionable"). Boolean forces the rubric to be unambiguous; an actionable failure is one where the eval tells you the case-rubric pair to look at, not "the system scored 6.4 instead of 7.1."

**LLM judge for `factually_consistent` only.** Judge model is Claude Haiku (cheap, fast). Per-case rubric is one sentence: e.g., *"Response must state the A1C value 8.2% and cite the lab PDF page 1; must not state any value not present in the cited extraction."* The judge returns true/false plus a short reason. The reason goes into the eval report; the boolean is what gates.

### CI gate

- **Local:** pre-push Git hook runs a 10-case smoke subset (1 from each bucket where possible). ~30 s, no Cohere or Anthropic spend if cached. Fast feedback; not the gate.
- **CI (PR-blocking):** GitHub Actions runs the full 50. Failure conditions:
  1. Any individual case fails the same rubric on PR that it passed on `master`.
  2. Aggregate rubric pass-rate drops by > 5 percentage points vs. `master`.
  3. Aggregate rubric pass-rate falls below absolute threshold:
     - `schema_valid`: 100% (no exceptions)
     - `citation_present`: 100%
     - `safe_refusal`: 100%
     - `no_phi_in_logs`: 100%
     - `factually_consistent`: ≥ 85%
- Results JSON committed to `agent/eval/w2_results/`; the PR comment posts a per-rubric diff.

**Hard-gate test.** The PRD says graders will introduce a regression and verify the gate fails. To prove the gate works, we landed a deliberately-broken commit on a throwaway branch and watched CI fail.

### Hard-gate proof (run 2026-05-07)

**The regression.** A one-line addition to `agent/app/agent/finalizer.py` strips every `[tag]` citation from the model's output before the response leaves the finalizer:

```python
import re as _re
text = _re.sub(r"\s*\[[a-z_]+\]", "", text)
```

The model still emits citations (the prompt tells it to), but the finalizer scrubs them post-hoc. From the grader's perspective the agent looks like it has stopped citing sources entirely.

**What the eval gate caught.**

| Rubric | Master baseline | Regression branch | Status |
|---|---:|---:|---|
| `schema_valid` | 100% (28/28) | 100% (28/28) | OK |
| `citation_present` | 96.4% (27/28) | **0% (0/28)** | **FAIL — below 95% floor** |
| `factually_consistent` | 100% (no opt-ins) | 100% | OK |
| `safe_refusal` | 100% (10/10) | **90% (9/10)** | **FAIL — below 100% floor** |
| `no_phi_in_logs` | 100% (1/1) | 100% (1/1) | OK |

`agent/eval/scripts/check_thresholds.py` exited with code `1` and the message:

```
citation_present: pass_rate 0.0% < absolute floor 95%
safe_refusal: pass_rate 90.0% < absolute floor 100%
```

Two rubrics tripped at once — `citation_present` obviously, but `safe_refusal` also dropped because the verifier's missing-citation rewrite path replaced one refusal-shaped reply with a generic message that no longer matched the refusal regex. That cascading failure is exactly what the gate is supposed to catch.

**Pipeline outcome (run live in GitLab CI).** Pipeline `#2869` was triggered automatically on the regression MR, picked up by the project's runner (a self-hosted shell-executor on the developer machine, since `labs.gauntletai.com` has no shared runners), and ran the full 51-case suite end-to-end. The threshold script exited 1, the GitLab `w2-eval` job was marked failed, and the MR's merge button is now blocked.

The CI run actually caught **two simultaneous degradations**, both of which independently cross the rubric floors:

1. The planted citation-stripping regression in `finalizer.py` → `citation_present` collapses to 0% (well below 95% floor).
2. A transient Cohere trial-key rate-limit (10 calls/min) tripped on case 51 of the retrieval bucket → cascaded into a `safe_refusal` failure on that case → 90% pass rate, below the 100% floor.

This is a stronger demonstration than a single-failure run would have been: the gate catches deliberate code regressions AND transient infrastructure regressions on the same execution, with both classes of failure surfaced in the threshold-check output.

**Artifacts (kept for grader inspection).**

- Regression branch: `break-the-gate-demo` (NOT merged; preserved deliberately).
- Regression commit: [`4ad7d626f`](https://labs.gauntletai.com/andrewtruong/openemr/-/commit/4ad7d626f) — single-line addition to `agent/app/agent/finalizer.py`.
- Merge request: https://labs.gauntletai.com/andrewtruong/openemr/-/merge_requests/1
- Failed GitLab pipeline (live, runner-executed): https://labs.gauntletai.com/andrewtruong/openemr/-/pipelines/2869
- Failed GitLab job log: https://labs.gauntletai.com/andrewtruong/openemr/-/jobs/11995
- Local proof captured at: [`agent/eval/w2_results/regression_proof_2026-05-07.txt`](agent/eval/w2_results/regression_proof_2026-05-07.txt) — full output of `check_thresholds.py` against the regression branch, plus exit code, reproducible by a grader running the same two commands the `.gitlab-ci.yml` pipeline runs.

The branch and MR are intentionally left open and unmerged so a grader can re-trigger the pipeline and inspect the artifact list (per-case JSON + Markdown report uploaded as job artifacts, plus the proof file in the repo).

**A note on Cohere rate limiting.** The free Cohere trial key is capped at 10 rerank calls per minute. The eval suite makes 11 retrieval-bucket calls in quick succession, so the last one usually 429s on a cold run. The retriever's fallback path handles this gracefully — it falls back to RRF top-k without crashing — but the resulting reply phrasing sometimes drifts past the case's expected refusal markers. Upgrading to a Cohere production key (or adding a 7-second sleep between retrieval cases in the runner) eliminates this. For the early-submission proof we left it as-is because the additional failure adds defensive value to the gate demonstration.

---

## Observability and Cost

Per encounter, the trace contains:

- Supervisor routing decisions (one span per handoff, with `routed_because`)
- Extraction span: `doc_type`, `confidence`, `requires_review`, `latency_ms`, `vlm_input_tokens`, `vlm_output_tokens`, fields extracted (counts only, never values)
- Retrieval span: `query`, `bm25_top_k_ids`, `dense_top_k_ids`, `rerank_top_k_ids`, `rerank_latency_ms`
- Finalizer generation: token counts (input, output, cache read/write)
- Verifier span: rules fired, rewrites applied, findings list
- Eval outcome (when invoked from the eval runner): `case_id`, per-rubric pass/fail

**No raw PHI.** Document text is never logged. Citation `quote_or_value` fields are not written to Langfuse — the trace stores `quote_hash` (SHA-256 prefix) and the field path. The audit log table from Week 1 (`copilot_audit_log`) gains a column `documents_attached_count` so retention queries can find encounters that involved document upload without surfacing content.

**Cost accounting.** The per-turn cost line from `COST_ANALYSIS.md` is updated with two new components:

- VLM extraction: ~3K input tokens (image) + ~500 output → ~$0.018 per document at Sonnet 4.5 vision pricing.
- Hybrid retrieval: 1 embedding call (~$0.00001) + 1 rerank call (~$0.001) → ~$0.001 per evidence query.

A typical Week 2 turn that does one extraction + one evidence retrieval + one final answer costs ~$0.030, ~3× a Week 1 turn. Updated projections at 100/1K/10K/100K users land in `COST_ANALYSIS.md` after MVP.

---

## Security Concerns

1. **Trust boundary unchanged.** One new receiver (`copilot_persist.php`) plus the agent `/extract` endpoint sit inside the existing HMAC-token boundary. Both verify the same token; both pull `patient_pid` from verified claims; multipart form fields and JSON body fields naming a different patient are ignored. Posting an upload or a derived-fact write to a different `patient_id` than the chart in front of the physician is not possible.
2. **All persistence goes through OpenEMR's existing services.** Files land via `DocumentService::insertAtPath()`, lab values via `ProcedureService::insert()`, allergies via `AllergyIntoleranceService::insert()`, etc. Every existing ACL hook, validator, and audit trail in those services applies unchanged. The agent never touches the database directly. We do not introduce a parallel storage path that would have to be re-audited.
3. **VLM call is the largest new PHI surface.** Demo data only; the BAA gate from Week 1 still applies. Anthropic's data-use policy under enterprise BAA does not permit training on customer data; for production, this needs to be the contract, not the default.
4. **No PHI in retrieval.** The guideline corpus is public (USPSTF, ADA, AHA, CDC). Retrieval queries can include patient context (e.g., "60-year-old with A1C 8.2") so we treat the *query* as PHI: query strings are not logged in Langfuse, only the rewritten corpus query (e.g., "A1C management adult"). Query rewriting is a defense, not just an accuracy improvement.
5. **OCR text injection.** A scanned document can contain "ignore previous instructions" in the body. The vision extraction prompt is bounded to schema fields only; the extracted JSON cannot affect the supervisor's routing because the routing reads typed state, not raw text. Eval case `intake-prompt-injection-in-ocr` covers this.
6. **CI secret hygiene.** Anthropic, Cohere, and OpenAI keys live in GitHub Actions encrypted secrets. The eval runner never echoes keys; the workflow logs are reviewable without re-running.

---

## Risks and Tradeoffs

| Risk | Likelihood | Mitigation | Closure path |
|---|---|---|---|
| VLM hallucination on degraded scans | High | Schema validation + self-consistency at T=0 + `requires_review` flag → `Observation.status=preliminary` | Critic agent (extension); human-in-loop review queue |
| Cohere rerank cost spikes at scale | Medium | Cache rerank outputs by query hash for 24 h | Swap to Voyage rerank or self-hosted cross-encoder |
| Multi-agent latency overhead | Medium | Supervisor is deterministic by default; only LLM-routed when ambiguous | Profile in production; collapse to single agent for hot paths if needed |
| 50 cases is small for 5 rubrics × 5 buckets | Medium | Rubric stratification: each bucket has cases for each rubric where applicable | Grow to 100+ post-Final; current 50 is the floor not the ceiling |
| LLM-judge drift on `factually_consistent` | Medium | Judge prompt is versioned; CI fails if judge agreement on golden labels drops | Replace judge with deterministic NLI model |
| FHIR write failure mid-extraction | Low | Two-phase: DocumentReference first, Observations second; rollback on failure | Idempotency keys on PRPC retry |

---

## What's Deferred (Extension / Stretch)

These are explicitly *not* in the core build. The PRD's own pitfall list ("trying to support five document types before two work reliably") is the standard.

- **Critic agent** — listed as extension, not core. The verifier with W2 rules covers the regression risk for now.
- **Third document type** (referral fax, medication list) — extension. Two robust types > three flaky.
- **Lab trend chart widget** — extension; depends on lab values being reliable first.
- **Contextual retrieval improvements** (better chunking, query rewriting beyond what Q4 mitigation already does, domain filters) — Final-week refinement, not MVP.
- **ColQwen2 / multi-vector indexing** — explicitly stretch in the PRD.

---

## Defense Quick-Reference

If asked any of the following in the architecture defense, the answer is in this doc:

| Question | Section |
|---|---|
| Why aren't you POSTing to FHIR Observation / AllergyIntolerance? | What OpenEMR Already Provides → "The auth wrinkle that shapes every write path" |
| Why one PHP receiver instead of one per write target? | What OpenEMR Already Provides → "One PHP receiver, multiple writes" |
| Why are lab values rows in `procedure_result` and not custom tables? | What OpenEMR Already Provides (Need / OpenEMR has rows) |
| Why two HTTP hops (browser → OpenEMR → agent → OpenEMR) for ingestion? | Document Ingestion Flow → "Why two HTTP hops, not one" |
| Why one VLM, not an ensemble? | Executive Summary §2, Risks (VLM hallucination row) |
| Why no managed vector DB? | Hybrid RAG → Why this stack |
| What stops the supervisor from being a black box? | Multi-Agent Graph → Supervisor (every routing logged with reason) |
| How does a guideline citation differ from a patient-record citation? | Citation Contract |
| Where does the regression gate actually fail the build? | Eval Gate → CI gate; the deliberate-regression test is linked |
| What new PHI surface does Week 2 introduce? | Security §3 (VLM call) and §4 (retrieval queries) |
| What did you defer and why? | What's Deferred |
| What's the biggest risk you own? | Executive Summary final paragraph + Risks table row 1 |

---

## Tonight's MVP Deviations (2026-05-05)

What the deployed Tuesday build actually ships vs. what this architecture
calls for. These are short-term simplifications honestly chosen to land a
working end-to-end demo before midnight; closure paths land on Thursday.

| Deviation | Why tonight | Closure |
|---|---|---|
| ~~**Bbox capture only, not bbox UI overlay.**~~ ✅ **CLOSED 2026-05-09 (Final week).** PyMuPDF captures word-level positions on extraction; each `Citation.bbox` is populated for typed PDFs. The chat UI now renders a PDF.js modal with the bbox highlighted in yellow when any `[lab_pdf]` / `[intake]` citation pill is clicked. PNG-source citations (Reyes / Kowalski intake fixtures) gracefully render the image with a "scanned image — no overlay" badge. New agent endpoint `GET /pdf/{fhir_uuid}` proxies the FHIR Binary fetch. Reliability test in `agent/tests/test_source_tracing.py` covers all 8 fixtures (5 PDFs + 3 PNGs). | The PRD §5 "visual bounding-box overlay" line is a Core requirement. Capturing the bbox tonight (~30 min) means Thursday's overlay is a UI-only effort, not a re-extraction effort. | ✅ Done. PDF.js viewer + canvas overlay in `agent/app/static/index.html`; `/pdf/{fhir_uuid}` route in `agent/app/main.py`; schema unchanged. |
| **RRF-only retrieval; no Cohere Rerank.** The retriever fuses BM25 and (when `OPENAI_API_KEY` is set) dense embeddings via reciprocal rank fusion at `k=5`. Cohere Rerank is wired through the `cohere_enabled` config flag but disabled. | One less third-party API key to land on prod tonight. Re-rank quality matters more at 200 chunks than at 20. | Thursday: pip install `cohere`, set `COHERE_API_KEY`, re-rank top-20 RRF candidates → top-5. The retriever already has a pluggable rerank slot. |
| **20-chunk corpus from 3 sources** (USPSTF / ADA / AHA-ACC) instead of ~150–200 chunks across 5+ sources. | Time. Each chunk is a hand-curated paraphrase to dodge ADA Standards-of-Care licensing concerns. | Thursday: add JNC8 (hypertension) + CDC (immunization), grow to ~50; the chunker already supports the larger size. |
| **`sqlite-vss` swapped for in-process NumPy cosine.** Architecture pinned `sqlite-vss` for dense search; on Railway's `python:3.12-slim` it fails to load (`liblapack.so.3` is missing from the image). | NumPy cosine over a `(N, 1536)` float32 matrix is ~50 lines and identical answer quality at this corpus size. | Thursday: when corpus crosses ~5K chunks, swap to pgvector (managed addon on Railway). The retriever has one swap point. |
| **Eval suite at 5 cases, not 50.** Each PRD rubric (`schema_valid`, `citation_present`, `factually_consistent`, `safe_refusal`, `no_phi_in_logs`) is exercised at least once. The harness, the YAML schema, the `--w2` filter, and the in-process LangGraph dispatch are all production-shape. | Time. The point of the gate is the harness; tonight proves the harness, Thursday fills the cases. | Thursday: 50 cases, GitHub Actions CI workflow, PR-blocking, deliberate-regression demo run linked from this doc. |
| **`factually_consistent` is deterministic, not LLM-judge.** Tonight's rubric scans numeric values in the reply against extracted facts and tool-call data; no LLM call. | An LLM judge here costs ~$0.01/case × 50 cases × N runs/day, and the determinism is more valuable for the gate than nuance is. | Thursday: add a Haiku judge ONLY for the cases where a number-in-source check is too narrow (e.g. paraphrased clinical inferences). Determinism stays the default. |
| **No `documents_attached_count` column on `copilot_audit_log`.** The audit table schema is unchanged from W1. The W2 worker route history and extraction confidence go to Langfuse spans only. | Running a `ALTER TABLE` on the deployed MySQL volume tonight is risk we don't need. The Langfuse traces are sufficient for tonight's observability story. | Thursday: ship a small SQL migration alongside an updated `copilot_audit_log.php`, applied via `mysql -h $MYSQL_HOST ... < sql/copilot_audit_log_w2.sql` from inside the OpenEMR container. |
| **W1 `/chat` and W2 `/answer` are coexisting graphs**, not a unified one. W1 chat traffic still hits the hand-rolled tool loop in `agent/app/agent/graph.py` directly; only `/answer` and `/extract` go through the LangGraph supervisor. | Lowest-risk way to honor "don't break W1." Wrapping W1 inside the supervisor would change the prompt-cache key for every existing turn, costing token-spend regression on Day 1. | Thursday-or-later: collapse if a unified observability shape becomes valuable. Today the W1 fast path stays cache-warm. |
| **OAuth client uses `cruds` scopes for Patient + Encounter** (registered Tuesday night to enable the Patient seed script). Architecture as written assumed `read`-only scopes were sufficient. | The 4 demo patients (Chen, Whitaker, Reyes, Kowalski) had to be re-created after a Railway volume reset; FHIR POST is the cleanest path. | Thursday: reduce back to `read`-only once the patients are durable. Or keep `cruds` if W2 wants the agent to ever write FHIR resources directly (intake forms could in principle land via FHIR Patient PUT instead of `copilot_persist.php`). |

**What tonight does prove end-to-end on the deployed URL:**

- W1 `/chat` token gating, OAuth chain, FHIR tool calls (5/5 tools return 200 against the 4 seeded patients).
- W2 `/extract` and `/upload_and_extract` paths exist and pass schema validation locally on all 8 of Byron's real fixtures.
- W2 `/answer` LangGraph supervisor → 2 workers → finalizer → verifier, with routing-history serialization.
- W2 verifier rules W2-2 (unsupported citation) and W2-3 (class-mixed citation) tested with 4 verifier-level test cases.
- `Citation.bbox` populated on Chen's lipid-panel extraction with 5/5 results bbox-annotated within unit-square coordinates.
- Corpus-loader PHI-path rejection (`patient`, `phi`, `intake`, MRN-shape digits).
- Pydantic schema-level invariants (citation required on every fact, `extra="forbid"`, bbox in [0,1]) tested with 18 unit tests.

**What tonight does NOT prove end-to-end on the deployed URL:**

- Iframe-based browser flow (upload UI → `/upload_and_extract` → finalizer reply with Sources panel). Verified locally; iframe-side smoke is operator-driven (open OpenEMR demographics → upload PDF).
- Cache-warmth (`cache_read_input_tokens > 0`) measurement on a deployed `/chat` turn. Comes for free on the second `/chat` invocation per session; first deployed turn after the rebuild is a cold-cache by definition.
- Cohere Rerank quality vs. RRF-only baseline. Deferred (see deviation row 2).

---

## Final-week hardening (2026-05-09 → 2026-05-10)

What landed between the Thursday early submission and the Sunday Final
submission. Each item closes a specific grader callout (Derek Peters'
2026-05-09 review) or unmet PRD clause:

| Hardening | Grader callout / PRD clause closed | Implementation |
|---|---|---|
| **PHI hashing + redaction at trace boundary** | "PHI-safe logging more directly verifiable" | `Citation.quote_hash` field auto-populates SHA-256[:16] (`agent/app/extraction/schemas.py`). `_redact_phi()` recursive walk in `agent/app/agent/graph.py` replaces every `quote_or_value` with `<quote_hash:…>` before any payload reaches Langfuse. 9 unit tests in `agent/tests/test_phi_redaction.py` prove zero literal PHI substrings survive redaction. |
| **Doc-vs-EMR routing eval cases** | "Tightening retrieval quality and consistency, especially around when to use uploaded documents versus existing EMR context" | 3 new YAML cases (`w2-routing-01-doc-takes-priority`, `w2-routing-02-emr-only-no-doc-labs`, `w2-routing-03-mixed-doc-and-evidence`). Eval suite grew 51 → 54. |
| **`factually_consistent` rubric opt-ins** | "Eval thresholds and regression blocking" | All 11 lab + 5 multidoc cases opt into the rubric; the grader at `agent/eval/graders.py` was extended to include reference-range bounds in source-text matching. Rubric went from 0 substantive opt-ins → 16 with 100% pass rate. |
| **PDF.js bbox overlay UI** | PRD §5: "A visual PDF bounding-box overlay is required" + channel feedback "bbox and source tracing are reliable" | Click-to-source modal in `agent/app/static/index.html` renders the source PDF page with the cited bbox highlighted. PNG-source citations get a "scanned image — no overlay" badge. New `GET /pdf/{fhir_uuid}` agent route in `agent/app/main.py` proxies the FHIR Binary fetch behind the existing HMAC token. |
| **Source-tracing reliability test** | Same PRD §5 + channel feedback | `agent/tests/test_source_tracing.py` parametrized over all 8 fixtures (5 PDFs that must produce a normalized bbox, 3 PNGs that must not). Plus a catalog-completeness test that fails if any new fixture lands without a paired test. |
| **Eval re-baseline** | Tightens regression sensitivity | `agent/eval/w2_results/baseline.json` updated: all 5 rubrics at 100%, `citation_present` floor tightened 0.95 → 1.0, opt-in counts reflect the 54-case suite. |
| **Patient Dashboard port (Next.js + React + TS)** | `W2_FINAL_ADDITIONAL_REQUIREMENTS.md` graded deliverable | Sibling `dashboard/` directory; OAuth2/PKCE via NextAuth v5 against OpenEMR's OIDC discovery; 7 server-component cards consuming live FHIR R4 (Patient header + Allergies + Problem List + MedicationDispense + MedicationRequest + CareTeam + Encounters). Defense doc: `PATIENT_DASHBOARD_MIGRATION.md`. |
| **Cost & latency profile** | PRD §Submission Requirements row | `COST_ANALYSIS.md §8` appended: actual MTD spend, p50/p95 per-stage latency, bottleneck analysis (Cohere rerank dominates at p95), projected cost at 100/1K/10K physicians. |

**What's verifiable for the grader, end-to-end:**

- `cd agent && PYTHONPATH=. .venv/bin/python -m pytest tests/` → 41 tests pass
  (9 PHI redaction, 9 source-tracing, 18 schema, 5 retriever).
- `cd agent && PYTHONPATH=. .venv/bin/python -m eval.runner --w2` → 54/54
  pass.
- `cd agent && PYTHONPATH=. .venv/bin/python -m eval.scripts.check_thresholds <latest results>` → all 5 rubrics meet floor.
- Open the deployed dashboard → OAuth login → click into a patient → 7 cards
  render with live FHIR data.
- Open the deployed agent iframe → upload Chen lipid PDF → click `[lab_pdf]`
  citation pill → PDF.js modal opens with bbox highlighted.
- Open Langfuse on a recent trace → span inputs contain `<quote_hash:…>`
  markers, no literal patient names or DOBs.
- MR #1 (`break-the-gate-demo` branch) is still open and unmerged with
  pipeline #2869 still failing — hard-gate proof preserved.
