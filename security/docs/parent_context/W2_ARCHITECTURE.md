> **Source:** `ARCHITECTURE.md` (root) in the parent OpenEMR Co-Pilot repo @ commit `616b25052`. Renamed here to `W2_ARCHITECTURE.md` to avoid collision with AgentForge's own `ARCHITECTURE.md` one level up. This is the **target's** architecture — AgentForge's attack surface map (`THREAT_MODEL.md`) cross-references the "Tool Inventory," "Authentication Flow," and "Demo-Stage Simplifications" sections below.

---

# Clinical Co-Pilot — Architecture

## Summary

The Clinical Co-Pilot is a conversational AI agent embedded into OpenEMR that gives physicians the patient context they need in the 90 seconds between patient rooms. The agent is not a general-purpose medical chatbot — it is a narrowly scoped, data-grounded tool that surfaces what is relevant for a specific patient on a specific day, and does nothing else.

The target user is a primary care physician managing a 20-patient day. Their problem is not lack of information — it is too much information, too slowly accessible, under time pressure. The agent solves this by making the most relevant facts about a patient immediately conversational: medications, recent labs, active conditions, allergies, and visit history, all retrievable in a single natural language query.

The core architectural decision is to keep the agent strictly grounded in OpenEMR's existing REST API layer. The agent never generates clinical claims from model knowledge — every fact it states must be traceable to a specific record retrieved via a tool call in that same conversation turn. This is enforced by a post-generation verification layer that cross-references the agent's response against the tool results before anything reaches the physician.

The agent is built on LangGraph for orchestration. LangGraph's explicit state graph gives precise control over the flow from query → tool calls → verification → response, which is necessary for enforcing the verification layer reliably. A looser framework like vanilla LangChain would make it too easy for the model to bypass tool calls and answer from training data — which is exactly the failure mode this system must prevent.

The LLM is Claude Sonnet (claude-sonnet-4-6). Claude was selected over GPT alternatives for its stronger instruction-following behavior, its tendency to refuse rather than confabulate when uncertain, and its 200K context window which comfortably holds a full patient record in a single turn.

Observability is implemented via Langfuse. The original plan was to self-host Langfuse alongside the application as a HIPAA precaution — that argument binds once real PHI is in scope. For Early Submission with synthetic demo data only, Langfuse Cloud is used to minimize infrastructure overhead. The Langfuse client reads its host from `LANGFUSE_HOST`, so the migration to a self-hosted instance before any real-data deployment is a config change, not a rewrite. This is documented as a tradeoff in the "Demo-Stage Simplifications" section below and tracked in `CHANGES.md`.

The biggest known risk in this architecture is not hallucination — it is bad source data. The verification layer ensures the agent only states what the API returns, but it cannot correct for missing, stale, or inconsistent records in OpenEMR. This is documented as a known limitation and surfaced to the physician when data gaps are detected.

The MVP deliberately excludes: real multi-user auth (single physician assumed), production HIPAA hardening, and any clinical decision support beyond flagging. These are documented gaps, not oversights.

The agent UI is **embedded inside OpenEMR's patient summary screen** as a Bootstrap card on `interface/patient_file/summary/demographics.php`. The physician never leaves the chart to talk to the agent. The two services run on separate Railway URLs (Python FastAPI for the agent, PHP for OpenEMR), bridged by a short-lived HMAC-signed token minted from the OpenEMR session — see "Authentication Flow" for the trust boundary.

---

## Target User

**Primary care physician**, 20-patient day, clinic setting.

**The moment the agent enters their workflow:** Between 8:50 and 9:00 AM, and again between each patient room. The physician has 90 seconds. They need to know who they are seeing, why, what changed since the last visit, and what needs attention today.

See USERS.md for full user profiles and use cases.

---

## System Architecture

```
┌─────────────────────────────────────────────────────┐
│                    OpenEMR (PHP)                     │
│         Existing EHR Application + REST API          │
│                                                      │
│  OAuth2 Server (/oauth2/)                            │
│  REST API (/apis/dispatch.php)                       │
│    - PatientRestController                           │
│    - MedicationRestController                        │
│    - ObservationRestController                       │
│    - AllergyIntoleranceRestController                │
│    - EncounterRestController                         │
└─────────────────────┬───────────────────────────────┘
                      │ HTTPS + OAuth2 Bearer Token
                      │
┌─────────────────────▼───────────────────────────────┐
│              Agent Backend (Python)                  │
│                                                      │
│  ┌─────────────┐    ┌──────────────┐                │
│  │  LangGraph  │───▶│     Tools    │                │
│  │ Orchestrator│    │ (REST calls) │                │
│  └──────┬──────┘    └──────────────┘                │
│         │                                            │
│  ┌──────▼──────┐    ┌──────────────┐                │
│  │   Claude    │───▶│ Verification │                │
│  │   Sonnet    │    │    Layer     │                │
│  └─────────────┘    └──────────────┘                │
│                                                      │
│  ┌─────────────┐                                    │
│  │  Langfuse   │  (self-hosted observability)        │
│  └─────────────┘                                    │
└─────────────────────────────────────────────────────┘
                      │
┌─────────────────────▼───────────────────────────────┐
│  Chat UI                                             │
│  Embedded as a Bootstrap card in OpenEMR's patient   │
│  summary (interface/patient_file/summary/            │
│  demographics.php) via copilot_panel.php.            │
│  Iframe -> agent /static/index.html?embed=1 with     │
│  HMAC token in URL fragment.                         │
└─────────────────────────────────────────────────────┘
```

---

## Agent Design

The agent is a single LangGraph agent with a defined state graph:

```
START
  │
  ▼
[Receive query + patient context]
  │
  ▼
[Route: which tools are needed?]
  │
  ├──▶ get_patient_summary
  ├──▶ get_medications
  ├──▶ get_labs
  ├──▶ get_allergies
  ├──▶ get_encounters
  └──▶ check_drug_interactions (OpenFDA)
  │
  ▼
[Generate response with Claude Sonnet]
  │
  ▼
[Verification layer]
  │
  ├── PASS → return response to physician
  └── FAIL → strip unattributed claims, flag gaps
  │
  ▼
END
```

**Multi-turn:** Conversation history is maintained in LangGraph session state. The patient context (patient ID, current meds, active conditions) is injected into every turn so the agent never loses context mid-conversation.

---

## Tool Inventory

Each tool calls OpenEMR's existing REST API, authenticating via OAuth2 bearer token. This approach respects OpenEMR's existing authorization layer rather than bypassing it with direct DB queries.

| Tool                      | OpenEMR FHIR Endpoint                                   | Failure Behavior                                      |
| ------------------------- | ------------------------------------------------------- | ----------------------------------------------------- |
| `get_patient_summary`     | `GET /fhir/Patient/:id`                                 | Return "record not found"                             |
| `get_medications`         | `GET /fhir/MedicationRequest?patient=:id`               | Return empty list with flag                           |
| `get_labs`                | `GET /fhir/Observation?patient=:id&category=laboratory` | Return most recent N with dates                       |
| `get_allergies`           | `GET /fhir/AllergyIntolerance?patient=:id`              | Never fail silently — critical (AUDIT.md §4.2)        |
| `get_encounters`          | `GET /fhir/Encounter?patient=:id`                       | Return most recent 5                                  |
| `check_drug_interactions` | OpenFDA API (external)                                  | Cache by drug pair; degrade gracefully if unavailable |

**Note on identifier types:** All tools now use the FHIR R4 surface, which uses a single resource identifier across resources. The original architecture mixed standard REST and FHIR — the standard `/api/patient/:puuid/...` for most resources and `/api/patient/:pid/medication` for medications, with `/fhir/...Observation` for labs. AUDIT.md §1.4, §3.2, and §4.6 flagged this dual-identifier problem as a Medium-severity finding. Migrating all tools to FHIR resolves those three findings — the agent backend no longer needs a translation layer, and OpenEMR's `system/*` scopes (which the `client_credentials` grant can issue) attach cleanly to FHIR endpoints. See `CHANGES.md` §4 for the migration narrative.

All tools return structured JSON with a `source_record_id` field for attribution.

**Why the FHIR API over direct DB access:** OpenEMR's FHIR layer enforces OAuth2 scope-based authorization. Calling the API respects these existing trust boundaries. Direct DB access would bypass them entirely. The choice of FHIR over the standard REST API is driven by two constraints: (1) `system/*` scopes (which the `client_credentials` grant can issue) attach to FHIR resources, while standard REST requires `user/*` scopes that only work in user-context grants, and (2) FHIR's uniform resource identifiers eliminate the dual-identifier complexity AUDIT.md §1.4 flagged.

### Latency strategy (UC-1)

The MVP grader noted: _"60 sequential calls won't meet the 5-second target without parallelization."_ The agent addresses this on two layers:

1. **Within a turn — parallel tool fan-out.** `agent/app/agent/graph.py` uses `asyncio.gather` to dispatch every tool the model selected in a given LLM step concurrently. A turn that pulls patient summary + meds + allergies + labs + encounters fires five FHIR requests in parallel, not five-deep sequentially. Wall-clock for that turn is `max(tool_duration)` plus the LLM round-trip, not `sum(tool_durations)`.

2. **Across turns and patients — per-process TTL response cache.** `OpenEMRClient` keeps a bounded LRU cache (default 256 entries, 60s TTL) keyed on `(path, params)` for FHIR `GET` responses. UC-1's morning chart-prep flow tends to re-hit the same patient's allergies/meds/encounters as the physician asks follow-ups; that overlap collapses to a single OpenEMR round-trip. The cache is process-local (no Redis dependency), bypassed for non-GET methods, and `cache_stats` is exposed for observability so the AI cost analysis can quantify the hit rate. Configurable via `OPENEMR_FHIR_CACHE_TTL_SECONDS=0` to disable when stale-by-up-to-TTL is unacceptable (e.g., post-write contexts).

For a 20-patient morning panel where each patient's record is hit ~3 times across short conversational follow-ups, the cache reduces 60 sequential FHIR calls to roughly 20 — comfortably inside the 5-second budget once the parallel fan-out is also in play. Numbers in `CHANGES.md`.

---

## Authentication Flow

The agent runs as a separate Railway service from the OpenEMR PHP app. There are two layered identities:

1. **Physician → Agent (HMAC embed token).** When a physician opens a patient chart, OpenEMR's session-protected endpoint `interface/patient_file/summary/copilot_token.php` mints a short-lived (15 min) HMAC-SHA256 token bound to `{user: <openemr_user_id>, pid: <patient_pid>, exp}`, signed with `AGENT_SHARED_SECRET`. The browser passes the token to the embedded agent UI in the URL fragment (`#token=...`, never sent to server logs or in `Referer`), and every `/chat` call carries it in the `X-Copilot-Token` header. The agent verifies signature + expiry on each request (`agent/app/auth.py`) and **derives `patient_pid` from the token claims, not the request body** — the client cannot point the agent at a different patient than the chart they are viewing. CORS is locked to the OpenEMR origin only.

2. **Agent → OpenEMR FHIR API (OAuth2 SMART backend services).** The agent then reaches OpenEMR's FHIR API using `client_credentials` (`league/oauth2-server`) for patient data retrieval.

> **MVP grader feedback addressed:** the prior MVP was flagged because `client_credentials` did not bind physician identity to API calls. The HMAC embed token now carries the OpenEMR `user_id` end-to-end — every Langfuse trace and audit log row is attributable to the physician whose session minted the token, even though the FHIR-layer grant remains service-account. The remaining closure (replacing `client_credentials` with a per-physician Authorization Code grant so OpenEMR's row-level ACLs apply at the FHIR layer too) is documented in "Demo-Stage Simplifications" below.

### Trust boundary

```
Browser (OpenEMR origin)         Agent service (separate origin)
─────────────────────────        ───────────────────────────────
demographics.php
  └─ copilot_panel.php
        ├─ fetch /copilot_token.php  (same-origin, session-auth)
        │    └─ returns HMAC{user_id, pid, exp}
        └─ <iframe src="https://agent/?embed=1#token=...">
                    │
                    ▼ (CORS-restricted)
             POST /chat
             X-Copilot-Token: <token>
                    │
                    ▼
             verify_embed_token()  ← rejects: missing, malformed,
                    │                bad-sig, expired, no-secret
                    ▼
             run_agent(patient_pid = principal.patient_pid)
                    │
                    ▼
             POST /oauth2/token (client_credentials)
                    │
                    ▼
             FHIR API calls with Bearer token
```

```
Agent Backend
    │
    ▼
POST /oauth2/token (client_credentials grant)
    │
    ▼
Bearer token received
    │
    ▼
All tool calls include: Authorization: Bearer {token}
    │
    ▼
OpenEMR enforces scope-based access per route
```

This means the agent is subject to the same access controls as any other OpenEMR API consumer — it cannot access data it is not authorized to see.

---

## Verification Layer

**Purpose:** Ensure every clinical claim in the agent's response is traceable to a tool result from that same conversation turn.

**Mechanism:**

1. Agent generates a response
2. Post-processing step extracts all clinical claims (medications, dosages, lab values, diagnoses, allergies)
3. Each claim is cross-referenced against the tool call results stored in session state
4. Claims with no matching source are either removed or replaced with "I could not confirm this from the record"
5. Verified response is returned to the physician with inline source attribution

**Domain constraints enforced:**

- Dosage values are checked against reasonable clinical ranges (flag outliers)
- Drug interactions flagged via OpenFDA before response is returned
- Allergy conflicts flagged if a medication matches a known allergy

**Known limitations:**

- Verification confirms the agent matches the API response — it cannot verify the underlying DB is correct
- Does not catch errors of omission (agent failing to mention something important)
- OpenFDA interaction checks are not exhaustive

---

## HIPAA & Security

- **PHI in logs:** Never. Logs contain user ID, patient ID, timestamp, tool names, and token counts only — no names, no record content
- **PHI in transit:** All API calls over HTTPS/TLS
- **Claude API:** Covered under BAA assumption per Gauntlet project requirements. Demo data only at this stage
- **Observability (Langfuse):** Self-hosted on same infrastructure — PHI never leaves the trust boundary
- **Access control:** Agent authenticates via OpenEMR's existing OAuth2 server — no parallel auth system needed
- **Audit trail:** Every query logs: physician user ID, patient ID accessed, timestamp, tools invoked — stored in a separate audit log table

---

## Observability

**Tool:** Langfuse (self-hosted)

**Metrics tracked:**

- Total request latency (target: <5s for pre-visit briefing)
- Per-tool latency
- Tool failure rate and error types
- Token usage (input + output) per request
- Verification layer rejection rate
- Daily cost estimate

### Purpose-built audit log table

MVP-feedback s1 was: _"the architecture commits to a purpose-built audit log table that doesn't exist in the schema yet — define and commit it."_ That table is now `copilot_audit_log`, schema in `sql/copilot_audit_log.sql`. It is **separate** from OpenEMR's existing `api_log` because the latter has the AUDIT.md §1.2 Critical finding (full request/response bodies stored verbatim → PHI in DB backups).

| Column                                                                                 | Source                       | Notes                                                                                                                                                  |
| -------------------------------------------------------------------------------------- | ---------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `user_id`                                                                              | Embed token claim (verified) | Authoritative — not from request body                                                                                                                  |
| `patient_uuid`                                                                         | Embed token claim (verified) | Authoritative — not from request body                                                                                                                  |
| `session_id`                                                                           | Agent (UUIDv4)               | Per-conversation grouping                                                                                                                              |
| `prompt_hash`, `reply_hash`                                                            | SHA-256 hex                  | **Hashes only — no plaintext PHI in this row**                                                                                                         |
| `prompt_length`, `reply_length`                                                        | Length in chars              | Lets cost analysis quantify size without seeing content                                                                                                |
| `tool_call_count`, `tool_call_names`                                                   | Agent                        | Per-turn tool surface                                                                                                                                  |
| `verification_passed`, `verification_rewritten`                                        | Verifier output              | Compliance signal — was the reply altered before delivery                                                                                              |
| `trace_url`                                                                            | Langfuse                     | Escape hatch for full reconstruction during a compliance investigation. Revoking Langfuse keys revokes the read path; rotating DB rows is independent. |
| `model`, `input_tokens`, `output_tokens`, `cache_read_tokens`, `cache_creation_tokens` | Agent                        | Per-turn cost accounting                                                                                                                               |
| `total_duration_ms`                                                                    | Agent                        | Latency record                                                                                                                                         |

**Trust path of an audit insert:**

```
agent /chat handler  ──build_audit_payload──▶  schedule (fire-and-forget)
                                                       │
                                                       ▼
                                  POST <openemr>/interface/.../copilot_audit_log.php
                                  X-Copilot-Token: <same embed token>
                                                       │
                                                       ▼
                                  HMAC verify → pull user_id+patient_uuid from claims
                                                       │
                                                       ▼
                                              INSERT copilot_audit_log
```

The agent never names the user or patient in the audit body — those columns come from the _verified_ embed token claims, the same way `/chat` derives `patient_pid`. A forged audit row from outside the trust boundary is rejected at HMAC verification.

**Retention:** the (user_id, created_at) and (patient_uuid, created_at) indexes both support efficient retention queries. A 7-year HIPAA-default retention window is the conservative starting point; ARCHITECTURE.md ties the actual policy to the deployment's BAA.

---

## Known Tradeoffs

| Decision                       | Tradeoff                                                    |
| ------------------------------ | ----------------------------------------------------------- |
| REST API over direct DB access | Respects auth boundaries but adds latency vs direct queries |
| Single agent over multi-agent  | Simpler, faster, easier to verify — loses parallelism       |
| Post-generation verification   | Catches hallucinations but adds ~500ms latency              |
| Self-hosted Langfuse           | HIPAA-safe but adds infrastructure complexity               |
| Speed over completeness        | Return partial results fast rather than wait for all tools  |
| Demo data only at MVP          | Safe for development but limits real-world validation       |

---

## Deployment

- **Stack:** Docker Compose (OpenEMR ships with one in `/docker/development-easy/` — extend it to add agent backend service)
- **Host:** Railway (supports Docker, simple environment variable management, easy redeployment)
- **CI/CD:** GitLab CI (`/.gitlab-ci.yml`) — run eval suite on every push to main
- **Rollback:** Git tag each submission checkpoint

---

## What MVP Does NOT Include

- Real multi-user authentication and role enforcement
- Production HIPAA hardening
- Real patient data (demo data only)
- Clinical decision support beyond interaction/allergy flagging
- Scaling beyond single-clinic load

---

## Demo-Stage Simplifications

Three deviations from the original architecture were made for Early Submission. Each is a deliberate scope cut for demo-with-synthetic-data — none affects the agent's correctness, verification, observability, or evaluation, which are the case study's grading axes. Each entry below names what was originally planned, what shipped, why the deviation is safe at this stage, and the closure path before any real-data deployment.

### 1. Langfuse Cloud instead of self-hosted

- **Originally planned:** Langfuse self-hosted on the same infrastructure as the agent backend, so PHI in trace data never leaves the trust boundary.
- **Shipped:** Langfuse Cloud (`https://us.cloud.langfuse.com`) configured via `LANGFUSE_HOST` environment variable.
- **Why it's safe now:** The HIPAA argument for self-hosting binds once real PHI is in scope. Early Submission uses synthetic demo data only — there is no PHI in trace bodies. Self-hosting would solve a problem this stage does not have, at the cost of multi-container Postgres + ClickHouse + Redis + MinIO setup on Railway.
- **Closure path:** Switch `LANGFUSE_HOST` to a self-hosted instance. Code change is zero — only an environment variable update and infrastructure provisioning. Migration cost is bounded and well-understood.

### 2. Single-page HTML chat instead of embedded React UI

- **Originally planned:** React UI embedded inside OpenEMR's interface layer (iframe, Twig template, or script tag — embedding mechanism was unspecified per AUDIT.md §3.5).
- **Shipped:** Single static HTML page served by the FastAPI agent backend. Plain HTML + Tailwind via CDN + vanilla JavaScript calling `POST /chat`.
- **Why it's safe now:** The case study (CASE_STUDY.md §"Agentic Chatbot," lines 252–256) requires the interface to be conversational, multi-turn, and context-maintaining. It does not specify a framework, polish bar, or embedding requirement. The grading weight in the case study sits on verification, observability, and evaluation — not UI polish. Embedding into OpenEMR involves CORS, OpenEMR PHP-session → agent OAuth token handoff, and Twig template work that AUDIT.md §3.5 already flagged as unresolved.
- **Closure path:** Replace the static HTML with a React widget mounted into an OpenEMR Twig template, or served via iframe with PostMessage for session handoff. The agent's `POST /chat` API contract does not change.

### 3. `client_credentials` OAuth2 flow instead of Authorization Code

- **Originally planned:** OAuth2 against OpenEMR's existing server, respecting per-user access controls.
- **Shipped:** `client_credentials` grant — agent backend holds a `client_id` / `client_secret` and obtains a service-account bearer token used for all tool calls.
- **Why it's safe now:** AUDIT.md §1.1 already identifies this as the #1 critical finding. Owning it as a documented limitation is a stronger position than partial mitigation. The agent calls OpenEMR's REST API rather than the database directly, so the OAuth2 scope check still runs on every call — what is missing is the per-physician binding, not auth altogether.
- **Closure path:** Switch the agent's token retrieval to the Authorization Code flow tied to OpenEMR's session. Per-user tokens stored in a server-side session (Redis or similar), keyed by chat session ID. Each tool call validates token-physician binding before invocation. This is the first change to make before real-data deployment.

---

## Cross-References

- Decision history and chronology: `CHANGES.md`
- User and use-case grounding: `USERS.md`
- Audit findings, including the OAuth scope gap: `AUDIT.md` §1.1, §3.5
