> **Source:** `CHANGES.md` in the parent OpenEMR Co-Pilot repo @ commit `616b25052` (snapshotted into AgentForge so this repo stands alone). The Layer 1 ("closed") seed corpus regression cases trace their fix narratives back to entries here — especially §4 (FHIR migration) and the audit-log table.

---

# Changes — MVP to Early Submission

This file is the chronological record of decisions made between the Tuesday MVP submission and the Thursday Early Submission. It complements `ARCHITECTURE.md` (which describes the system as it currently exists) by capturing *what changed and why*.

The audience for this document is anyone who reviewed the MVP submission and wants to understand what is different by Thursday — including the AI Interview reviewers, who can use this file to trace each deviation back to a deliberate decision rather than a drift.

---

## Format

Each entry follows the same shape:

- **What was originally planned** — the position taken in the MVP-stage `ARCHITECTURE.md`
- **What shipped** — the position now reflected in the system and the updated `ARCHITECTURE.md`
- **Reason for the change** — the constraint or evidence that drove the deviation
- **Closure path** — what would need to happen to return to the original plan, and what triggers that work

---

## 1. Langfuse Cloud instead of self-hosted

- **Originally planned:** Self-hosted Langfuse running on the same infrastructure as the agent backend. The original argument was that sending trace data containing patient identifiers to a third-party SaaS observability platform creates a PHI exposure risk, and self-hosting keeps that data within the trust boundary.
- **Shipped:** Langfuse Cloud at `https://us.cloud.langfuse.com`. The agent backend reads its host from a `LANGFUSE_HOST` environment variable so the migration to self-hosted is a config change rather than a code change.
- **Reason for the change:** The HIPAA argument for self-hosting binds once real PHI enters the system. Early Submission uses synthetic demo data only, per the case study's explicit instruction (`CASE_STUDY.md` line 99). With no PHI in trace bodies, self-hosting solves a problem the demo stage does not have — at the cost of provisioning Postgres, ClickHouse, Redis, and MinIO containers on Railway, which is several hours of infrastructure work that would come at the expense of the eval framework.
- **Closure path:** Provision a self-hosted Langfuse instance (Docker Compose or Railway-native containers), update `LANGFUSE_HOST` to the new URL, and confirm parity by re-running the eval suite. Zero code changes. Triggered when the system is being prepared for real-data deployment.

---

## 2. Single-page HTML chat instead of embedded React UI

- **Originally planned:** A React-based chat widget embedded directly into OpenEMR's interface layer. The embedding mechanism — iframe, Twig template, or script tag — was unspecified, and `AUDIT.md` §3.5 flagged this as unresolved work that involves CORS configuration, OpenEMR PHP-session → agent OAuth token handoff, and Twig integration.
- **Shipped:** A single static HTML page served by the FastAPI agent backend. Tailwind via CDN, vanilla JavaScript calling the `POST /chat` endpoint, no JavaScript framework. The same `POST /chat` API contract that an embedded React widget would use.
- **Reason for the change:** The case study's "Agentic Chatbot" requirement (`CASE_STUDY.md` lines 252–256) specifies three behavioral properties: conversational, multi-turn, and context-maintaining. It does not specify a framework, an embedding requirement, or a polish bar. The grading weight in the case study sits heavily on verification (`CASE_STUDY.md` lines 267–283), observability (lines 286–299), and evaluation (lines 302–310) — those sections are several times longer than the chat interface section. Reading the rubric, polish on the chat UI would not move the score; the eval framework and the verification layer would. Embedding into OpenEMR also requires solving the unresolved problems that `AUDIT.md` §3.5 already documented.
- **Closure path:** Replace the single HTML page with a React widget mounted into an OpenEMR Twig template, or served via iframe with PostMessage for session handoff. The agent's `POST /chat` API does not change. Triggered when the demo is being prepared for clinical pilot or production rollout.

---

## 3. `client_credentials` OAuth2 flow instead of Authorization Code

- **Originally planned:** OAuth2 against OpenEMR's existing server. The original plan did not specify which grant type, but the implication of the architecture was that the agent's calls would respect OpenEMR's per-user access controls.
- **Shipped:** `client_credentials` grant. The agent backend holds a `client_id` and `client_secret`, obtains a service-account bearer token from OpenEMR's `/oauth2/default/token` endpoint, caches it until expiry, and uses it for every tool call.
- **Reason for the change:** This is the deviation with the strongest pre-existing documentation: `AUDIT.md` §1.1 names the per-physician binding gap as the #1 critical finding. Implementing the Authorization Code flow correctly — physician login UI, OpenEMR `/oauth2/authorize` redirect, callback handling, per-user token storage, session-keyed token validation — is realistically four to six hours of work. Early Submission's required deliverables on Thursday are eval framework, observability, and a working deployed agent. OAuth flow flavor is not on that list. The honest position is to ship `client_credentials` with the gap documented in `AUDIT.md` and `ARCHITECTURE.md`, and to defend it in the AI Interview as a deliberate scope decision rather than a missed requirement.
- **Closure path:** Replace the token retrieval flow with Authorization Code: physician hits the chat UI, gets redirected to OpenEMR's `/oauth2/authorize`, logs in, grants consent, returns to the agent with an authorization code, agent exchanges code for a per-user bearer token, stores it in a server-side session (Redis or equivalent) keyed by chat session ID. Every tool call then validates token-physician binding before invocation. This is the first change to make before real-data deployment.

---

## 4. All patient-data tools migrated to FHIR endpoints (resolves AUDIT.md §1.4 / §3.2 / §4.6)

- **Originally planned:** Mixed REST/FHIR tool surface — `get_patient_summary`, `get_medications`, `get_allergies`, `get_encounters` against the standard `/api/patient/...` endpoints; `get_labs` against the FHIR Observation endpoint. The architecture acknowledged this inconsistency and AUDIT.md §1.4, §3.2, and §4.6 documented the dual-identifier problem (`:puuid` for most routes, `:pid` for `/medication`) as a Medium-severity finding requiring careful translation in the agent backend.
- **Shipped:** All six tools now call FHIR endpoints exclusively (`/fhir/Patient/:id`, `/fhir/MedicationRequest?patient=`, `/fhir/AllergyIntolerance?patient=`, `/fhir/Encounter?patient=`, `/fhir/Observation?patient=`, plus the unchanged OpenFDA call). Patient identifiers are now uniform — every tool takes a single FHIR resource id and there is no translation layer.
- **Reason for the change:** Two constraints converged on the same answer. **(1)** OpenEMR's authorization model maps `system/*` scopes to FHIR endpoints and `user/*` scopes to the standard REST API. Since the agent uses the `client_credentials` grant (see deviation #3), it can only obtain `system/*` scopes, which means the standard `/api/...` endpoints would have returned 401/403 on every call. Catching this before runtime saved hours of debugging. **(2)** The migration also collapses the dual-identifier problem AUDIT.md flagged — a single change closes three audit findings (§1.4 dual identifier, §3.2 integration-point inconsistency, §4.6 identifier-mapping bug surface) without writing any translation code.
- **Closure path:** Not applicable — this change is the closure path. The original mixed-surface approach was inferior on both axes (auth and identifier consistency) and there is no scenario in which reverting would be the right call.

---

## 5. Decision Support Intervention (DSI) disclosure on OAuth client registration

- **Originally planned:** Not addressed — DSI disclosure is a regulatory requirement under ONC HTI-1 (effective 2025) that surfaced during the OpenEMR OAuth2 client registration flow.
- **Shipped:** OAuth client registered with **Predictive DSI Used** selected. The Clinical Co-Pilot uses an LLM (Claude Sonnet) to synthesize patient data and rank attention items, which is predictive intervention rather than evidence-based decision support (which would describe a guideline/protocol-driven system like UpToDate). "No DSI" would be inaccurate for an LLM-powered agent.
- **Reason:** ONC HTI-1's source-attribute disclosure rule requires healthcare software using predictive AI to register the fact and disclose source attributes (training data category, model behind the predictions, intended use). For a real-data deployment, full source-attribute documentation would need to accompany this registration. For Early Submission with synthetic data, the registration itself is sufficient.
- **Closure path before real-data deployment:** Compile the source-attribute disclosure document covering Claude Sonnet training data categories (per Anthropic's model card), intended use (patient-context retrieval, not diagnosis), and model performance characteristics. Submit alongside the OAuth client registration in the production deployment environment.

---

## What did not change

For the record, the following architectural commitments from MVP were preserved through Early Submission:

- LangGraph as the orchestration framework
- Claude Sonnet (claude-sonnet-4-6) as the LLM
- REST API access to OpenEMR rather than direct database queries — the trust-boundary argument in `ARCHITECTURE.md` still holds, just without the per-physician binding
- The post-generation verification layer
- The empty-allergy ambiguity handling documented in `AUDIT.md` §4.2 (now applied at the FHIR `AllergyIntolerance` endpoint)
- Railway as the deployment target
- Demo data only — no real PHI

---

## Cross-references

- System as currently implemented: `ARCHITECTURE.md`, including the "Demo-Stage Simplifications" section
- Audit findings that the deviations relate to: `AUDIT.md` §1.1, §3.5, §4.2; resolved by deviation #4: §1.4, §3.2, §4.6
- User and use-case grounding (unchanged from MVP): `USERS.md`
