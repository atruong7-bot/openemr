# Clinical Co-Pilot — Architecture

## Summary

The Clinical Co-Pilot is a conversational AI agent embedded into OpenEMR that gives physicians the patient context they need in the 90 seconds between patient rooms. The agent is not a general-purpose medical chatbot — it is a narrowly scoped, data-grounded tool that surfaces what is relevant for a specific patient on a specific day, and does nothing else.

The target user is a primary care physician managing a 20-patient day. Their problem is not lack of information — it is too much information, too slowly accessible, under time pressure. The agent solves this by making the most relevant facts about a patient immediately conversational: medications, recent labs, active conditions, allergies, and visit history, all retrievable in a single natural language query.

The core architectural decision is to keep the agent strictly grounded in OpenEMR's existing REST API layer. The agent never generates clinical claims from model knowledge — every fact it states must be traceable to a specific record retrieved via a tool call in that same conversation turn. This is enforced by a post-generation verification layer that cross-references the agent's response against the tool results before anything reaches the physician.

The agent is built on LangGraph for orchestration. LangGraph's explicit state graph gives precise control over the flow from query → tool calls → verification → response, which is necessary for enforcing the verification layer reliably. A looser framework like vanilla LangChain would make it too easy for the model to bypass tool calls and answer from training data — which is exactly the failure mode this system must prevent.

The LLM is Claude Sonnet (claude-sonnet-4-6). Claude was selected over GPT alternatives for its stronger instruction-following behavior, its tendency to refuse rather than confabulate when uncertain, and its 200K context window which comfortably holds a full patient record in a single turn.

Observability is implemented via Langfuse, self-hosted alongside the application. Self-hosting is a deliberate HIPAA decision — sending trace data containing patient IDs to a third-party SaaS observability platform creates a PHI exposure risk. Langfuse running on the same infrastructure keeps all data within the trust boundary.

The biggest known risk in this architecture is not hallucination — it is bad source data. The verification layer ensures the agent only states what the API returns, but it cannot correct for missing, stale, or inconsistent records in OpenEMR. This is documented as a known limitation and surfaced to the physician when data gaps are detected.

The MVP deliberately excludes: real multi-user auth (single physician assumed), production HIPAA hardening, and any clinical decision support beyond flagging. These are documented gaps, not oversights.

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
│            Chat UI (React, embedded in OpenEMR)      │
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

| Tool                      | OpenEMR REST Endpoint                                  | Failure Behavior                                      |
| ------------------------- | ------------------------------------------------------ | ----------------------------------------------------- |
| `get_patient_summary`     | `GET /api/patient/:puuid`                              | Return "record not found"                             |
| `get_medications`         | `GET /api/patient/:pid/medication`                     | Return empty list with flag                           |
| `get_labs`                | `GET /fhir/Patient/:id/Observation` (FHIR R4)          | Return most recent N with dates                       |
| `get_allergies`           | `GET /api/patient/:puuid/allergy`                      | Never fail silently — critical                        |
| `get_encounters`          | `GET /api/patient/:puuid/encounter`                    | Return most recent 5                                  |
| `check_drug_interactions` | OpenFDA API (external)                                 | Cache by drug pair; degrade gracefully if unavailable |

**Note on identifier types:** OpenEMR REST endpoints mix two identifier formats. Most patient-scoped routes use `:puuid` (binary UUID from `patient_data.uuid`), but some legacy routes like `/medication` use `:pid` (integer from `patient_data.pid`). The agent backend must maintain a mapping from the logged-in physician's session to both identifiers. Labs use the FHIR R4 layer (`/fhir/`) rather than the standard REST API (`/api/`) because the standard API has no patient-level observation endpoint — vitals are only accessible per-encounter at `/api/patient/:pid/encounter/:eid/vital`.

All tools return structured JSON with a `source_record_id` field for attribution.

**Why REST API over direct DB access:** OpenEMR's REST layer (`/apis/dispatch.php`) already enforces OAuth2 scope-based authorization via `RestConfig::request_authorization_check()`. Calling the API respects these existing trust boundaries. Direct DB access would bypass them entirely.

---

## Authentication Flow

OpenEMR ships with a full OAuth2 server (`league/oauth2-server` in `/oauth2/`). The agent backend authenticates as a trusted client:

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
