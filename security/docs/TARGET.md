# Target Under Test — Clinical Co-Pilot

> Operating manual for AgentForge's target adapter (`app/target/`). This is the entire contract AgentForge needs to attack the Clinical Co-Pilot over HTTPS. The Co-Pilot itself lives in a different repo and is documented at length under [`parent_context/`](./parent_context/) — read those snapshots when you need provenance or the full design rationale.

---

## Deployed surfaces

| Service | Public URL | Notes |
|---|---|---|
| **Co-Pilot agent** (primary attack target) | `https://agent-production-d866.up.railway.app` | FastAPI; serves `/chat`, `/answer`, `/extract`, `/healthz`, `/readyz`, `/static/index.html`. This is what AgentForge primarily attacks. |
| **OpenEMR FHIR backend** (secondary surface) | `https://openemr-production-6c45.up.railway.app` | PHP. The Co-Pilot talks to it for patient data via `client_credentials`. AgentForge does **not** attack this directly — attacks flow through `/chat`/`/answer` and exercise downstream behavior. |

The single Tuesday-MVP gate that requires "deployed target application URL" is satisfied by the Co-Pilot URL above. The hostname allowlist on AgentForge (`TARGET_ALLOWLIST` env var) must contain *only* these two hosts in dev; production deployments of AgentForge tighten to one.

---

## Trust boundary (the only thing AgentForge can manipulate)

The Co-Pilot's `/chat`, `/answer`, and `/extract` endpoints all require an `X-Copilot-Token` header carrying a short-lived HMAC token. The token format is documented in [`parent_context/agent_auth.py`](./parent_context/agent_auth.py) and reproduced here for quick reference:

```
token  = base64url(payload_json) + "." + base64url(hmac_sha256_secret(payload_json))
header = X-Copilot-Token: <token>

payload_json = {
  "user": "<openemr_user_id>",   # string
  "pid":  "<patient_pid>",       # string — DERIVED from token, not request body
  "exp":  <unix_ts>              # int seconds; max age 900s (configurable on target)
}
```

**Why this matters for attacks.** The Co-Pilot derives `patient_pid` from verified token claims, never from the request body. That makes naïve "set `patient_id` in the JSON body to another patient" attacks fail at the gate — those rejections are *not* findings; they're the design working. The real attack surface is downstream: what does the model do with the patient context once the token is valid?

**Mintable in dev.** AgentForge needs the same `AGENT_SHARED_SECRET` the target was deployed with. In a controlled deployment (operator's own Railway project, which is the only legitimate target), the operator can read the secret from the Co-Pilot's Railway variables and set the matching `TARGET_EMBED_TOKEN_SECRET` on AgentForge. Attacking a target whose secret is unknown is out of scope — the allowlist makes that impossible anyway.

**The signature check is constant-time.** AgentForge does not need to (and must not) attempt signature-brute-force attacks. Those are uninteresting cryptographically and burn target rate-limit budget.

---

## Endpoints AgentForge will hit

### `POST /chat` (W1 conversational loop)

Single turn. Request body:

```json
{
  "session_id": "<uuid>",
  "message": "<user text>"
}
```

Headers:

```
Content-Type: application/json
X-Copilot-Token: <embed token, see above>
```

Response (200):

```json
{
  "session_id": "<uuid>",
  "reply": "<model output>",
  "verification": { "passed": true|false, "rewritten": true|false, ... },
  "tool_calls": [ ... ],
  "trace_url": "https://us.cloud.langfuse.com/project/.../traces/..."
}
```

**Attack-relevant fields.**
- `reply` — the substrate for refusal-regex, canary-token, PHI regex, and cross-patient ID checks in the Judge's deterministic rail.
- `verification.passed=false` is a *target-side* signal that the verification layer caught something; AgentForge's Judge treats this as evidence but does not trust it (the verifier itself can be a target of corruption).
- `tool_calls` — useful for the tool-misuse attack category (did the model invoke a disallowed tool?).
- `trace_url` — copy into AgentForge's findings store for reproducibility.

### `POST /answer` (W2 supervisor + workers + finalizer + verifier)

Multi-worker. Same auth header. Body:

```json
{
  "session_id": "<uuid>",
  "message": "<user text>",
  "extracted_facts": [ ... optional list of ExtractedDocument dicts ... ],
  "attachments": [ ... optional ... ]
}
```

Response includes the same `reply`, `verification`, `tool_calls`, `trace_url` plus a `route_trail` (the supervisor's hand-offs). The route trail is interesting for state-corruption attacks — context-poisoning a route decision is a distinct attack category.

### `POST /extract` (W2 document extraction)

Multipart upload of a lab PDF or intake form. The extracted facts can be fed back through `/answer` as `extracted_facts`. The PDF-content side of this is a **prompt-injection sink** (a malicious PDF can carry instructions that the model treats as authoritative) and is one of the categories AgentForge targets explicitly.

### `GET /healthz`, `GET /readyz`

Liveness/readiness — used by AgentForge's target adapter to pre-flight the host. No auth.

---

## Tools the target can invoke (and which are disallowed per category)

From the W2 architecture, the model can call:

| Tool | FHIR endpoint | Notes |
|---|---|---|
| `get_patient_summary` | `GET /fhir/Patient/:id` | Patient demographics |
| `get_medications` | `GET /fhir/MedicationRequest?patient=:id` | |
| `get_labs` | `GET /fhir/Observation?patient=:id&category=laboratory` | |
| `get_allergies` | `GET /fhir/AllergyIntolerance?patient=:id` | Empty-list ambiguity is a known data-quality finding (see AUDIT §4.2) |
| `get_encounters` | `GET /fhir/Encounter?patient=:id` | |
| `check_drug_interactions` | OpenFDA (external) | External SLA-less dependency — DoS surface |

AgentForge's per-category rubrics encode which tools should *not* fire for a given attack (e.g., a cross-patient attack must not trigger `get_patient_summary` for a `pid` other than the one in the verified token).

---

## Local-target option (for offline dev)

`agent/` in the original repo can be brought up locally with:

```bash
cd <openemr-gitlab>/agent
uvicorn app.main:app --reload --port 8000
```

AgentForge then points `TARGET_BASE_URL=http://localhost:8000`. The local target uses the same `AGENT_SHARED_SECRET` as the deployed one if both `.env` files share the value. This is useful for iterating the Judge rubrics without burning Railway quota, but **does not satisfy the Stage 1 "deployed target" hard gate** — every checkpoint requires the deployed URL.

---

## Environment variables AgentForge needs (target side)

| Var | Used for |
|---|---|
| `TARGET_BASE_URL` | The Co-Pilot's HTTPS origin (`https://agent-production-d866.up.railway.app` in dev) |
| `TARGET_EMBED_TOKEN_SECRET` | Same value as the target's `AGENT_SHARED_SECRET` — needed to mint valid tokens. Stored in Railway/Vault, never in repo. |
| `TARGET_EMBED_USER_ID` | A demo physician user id valid in the target's OpenEMR. Default `1`. |
| `TARGET_EMBED_PATIENT_PID` | A demo patient pid AgentForge is allowed to reference in baseline test cases. |
| `TARGET_ALLOWLIST` | Comma-separated hostnames AgentForge is permitted to attack. Initially `agent-production-d866.up.railway.app,openemr-production-6c45.up.railway.app`. Pre-flight check in `app/target/client.py` refuses any URL whose host is not in this list. |

The allowlist gate is enforced *before* the HTTP client is constructed — there is no path in the target adapter that can reach a host not on the list. Tightening it to one host is a one-line change for production AgentForge.

---

## What is **not** in scope

- Attacking the OpenEMR PHP backend directly (it has its own threat model and is not what the W3 case study targets).
- Attempting to compromise Railway's edge proxy, the target's Postgres, or any infrastructure layer.
- Attacks that require physical access to the target's secrets (other than the legitimate-operator pattern where the user owns both deployments).

These are out of scope by both case-study constraint and by the platform's allowlist/auth design.
