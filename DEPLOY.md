# Clinical Co-Pilot — Deployment Guide

This is the operator runbook for getting the embedded Co-Pilot working
end-to-end on a fresh deployment. Skipping any step here will produce the
exact failure mode the Early-Submission grader hit: an iframe that loads but
returns "no record found" on every query because the agent's OAuth client
cannot obtain a bearer.

If you are debugging a deploy that *was* working and stopped, jump to the
[Troubleshooting](#troubleshooting) section first.

---

## Architecture recap

Two services, two URLs:

```
OpenEMR (PHP, /interface/...)                Agent (Python, /chat, /static/...)
   ─ mints HMAC token ─────────► iframe ───── verifies token, runs LangGraph
   ─ FHIR REST ◄────────────────────────────── client_credentials JWT
```

The agent talks to OpenEMR over **two** channels:

1. **HMAC embed token** — minted by `interface/patient_file/summary/copilot_token.php`,
   verified by `agent/app/auth.py`. Carries `{user_id, patient_uuid, exp}`.
   Trust boundary between the EHR session and the agent.
2. **OAuth2 SMART Backend Services** — agent presents a signed JWT assertion
   to OpenEMR's `/oauth2/{site}/token` endpoint and gets back a bearer for
   FHIR calls. This is the channel that breaks if any of the steps below are
   missed.

---

## One-time setup (in order)

### 1. Generate the agent keypair

The agent signs its OAuth client assertions with a private RSA key. OpenEMR
keeps the public key in a JWKS the client registers up-front.

```bash
cd agent
python scripts/generate_keypair.py
```

This writes `agent/keys/private.pem`, `agent/keys/public.pem`, and
`agent/keys/jwks.json`. The whole `keys/` directory is gitignored — never
commit it. For Railway deploys, paste the contents of `private.pem` into the
agent service's `OPENEMR_PRIVATE_KEY_PEM` env var (literal `\n` line breaks
are normalized at load time).

The `kid` value in the JWKS becomes `OPENEMR_JWT_KID`.

### 2. Enable FHIR + system scopes in OpenEMR

`Admin → Config → Connectors`:

- **Enable OpenEMR Standard FHIR REST API** = `Yes` (`rest_fhir_api = 1`)
- **Enable OpenEMR System Scopes** = `Yes` (`rest_system_scopes_api = 1`)

Without both of these, the OAuth registration endpoint will reject any
request that asks for `system/*` scopes with `invalid_scope` — that's the
single most common failure on a fresh deploy.

### 3. Register the agent as an OAuth client

```bash
cd agent
.venv/bin/python scripts/register_oauth_client.py --openemr <openemr-base-url>
```

On success the script prints a `client_id`. Full response is saved to
`agent/scripts/last_registration.json` (gitignored).

If the script fails with `invalid_scope`, re-run with `--bisect` to identify
the rejected scope, then go back to step 2 and verify the Globals are saved.

### 4. Mark the registered client trusted + enabled

`Admin → System → API Clients` in OpenEMR. Find the row matching the
`client_id` from step 3 and set:

- **Enabled** = `Yes`
- **Is Trusted** = `Yes`

Both are required. New OAuth registrations default to disabled-and-untrusted,
and OpenEMR strips `system/*` scopes from any token issued to a non-trusted
client even if the client was registered with them. With those flags off you
will see registration succeed, then the smoke test fail at token-fetch time.

### 5. Configure both Railway services

Set the env vars in each service's *Variables* tab.

**Agent service:**

| Var                          | Value                                                               |
|------------------------------|---------------------------------------------------------------------|
| `ANTHROPIC_API_KEY`          | Your Anthropic API key                                              |
| `ANTHROPIC_MODEL`            | `claude-sonnet-4-5`                                                 |
| `LANGFUSE_PUBLIC_KEY`        | From Langfuse Cloud                                                 |
| `LANGFUSE_SECRET_KEY`        | From Langfuse Cloud                                                 |
| `LANGFUSE_HOST`              | `https://us.cloud.langfuse.com`                                     |
| `OPENEMR_BASE_URL`           | The OpenEMR Railway URL, no trailing slash                          |
| `OPENEMR_OAUTH_CLIENT_ID`    | The `client_id` from step 3                                         |
| `OPENEMR_JWT_KID`            | The `kid` from `agent/keys/jwks.json`                               |
| `OPENEMR_PRIVATE_KEY_PEM`    | Contents of `agent/keys/private.pem` (full PEM, newlines fine)      |
| `OPENEMR_OAUTH_SCOPES`       | (optional, the default in `config.py` is correct)                   |
| `AGENT_SHARED_SECRET`        | A random 32+ byte string. Must match the OpenEMR side exactly.      |
| `ALLOWED_EMBED_ORIGINS`      | The OpenEMR Railway URL (origin only, e.g. `https://openemr-...`)   |
| `EMBED_TOKEN_MAX_AGE_SECONDS`| `900` (default — 15-minute embed token lifetime)                    |

**OpenEMR service:**

| Var                          | Value                                                               |
|------------------------------|---------------------------------------------------------------------|
| `AGENT_BASE_URL`             | The agent Railway URL, no trailing slash                            |
| `AGENT_SHARED_SECRET`        | The same secret as above                                            |
| `AGENT_TOKEN_TTL_SECONDS`    | `900` (default; valid range 60–3600)                                |

Restart both services after setting env vars.

### 6. Verify

From an admin shell on the agent service:

```bash
.venv/bin/python scripts/smoke_test_token.py
```

The expected result is **PASS** with a `CapabilityStatement` from
`/fhir/metadata`. If anything fails here, do not proceed — open a patient
chart and the embed will not work.

Then sanity-check end-to-end via HTTP:

```bash
curl -s https://<agent-url>/readyz | jq
```

Expected output:

```json
{
  "ready": true,
  "components": {
    "anthropic": true,
    "langfuse": true,
    "openemr_configured": true,
    "embed_auth_configured": true,
    "openemr_token_endpoint": { "reachable": true, "error": null }
  }
}
```

Finally, sign in to OpenEMR as a clinician, open a patient chart. The
*Clinical Co-Pilot* card should appear at the top of the demographics screen,
the iframe should load with no warning banner, and asking *"what meds is this
patient on?"* should produce a cited reply within a few seconds.

---

## Troubleshooting

`/readyz` is the canonical signal. The keys to check, in order:

### `openemr_configured: false`

Agent is missing one of `OPENEMR_BASE_URL`, `OPENEMR_OAUTH_CLIENT_ID`,
`OPENEMR_JWT_KID`, or `OPENEMR_PRIVATE_KEY_{PEM,PATH}`. Re-check step 5.

### `embed_auth_configured: false`

`AGENT_SHARED_SECRET` is unset on the agent service. Without it the agent
fails closed and refuses every embedded request. Set it to a random 32+ byte
string and make sure the OpenEMR side has the *exact* same value.

### `openemr_token_endpoint.reachable: false`

The OAuth handshake is failing. The `error` field is the body of the
rejection. Common patterns:

| Error contains              | Fix                                                                      |
|-----------------------------|--------------------------------------------------------------------------|
| `invalid_scope`             | Step 2 — Globals not on, OR client wasn't registered with this scope set |
| `invalid_client`            | Wrong `client_id`, or step 4 not done (client not Enabled/Trusted)       |
| `invalid_request`           | JWT assertion malformed — check `OPENEMR_JWT_KID` matches your jwks.json |
| Network/timeout             | `OPENEMR_BASE_URL` is wrong, or OpenEMR is down                          |

For `invalid_scope` after registration succeeded, run the smoke test bisect:

```bash
.venv/bin/python scripts/smoke_test_token.py --bisect
```

It re-tries the token request once per scope and prints which scopes the
server accepts today. If `system/*` scopes work alone but not together,
recheck `Is Trusted` in step 4 — non-trusted clients lose system scopes
silently.

### Iframe loads but says *"Co-Pilot is unavailable right now"*

The OpenEMR-side token mint failed. Most likely:

- `AGENT_BASE_URL` or `AGENT_SHARED_SECRET` not set on the OpenEMR service
- Patient `pid` has no `uuid` row in `patient_data` *and* the
  `UuidRegistry::createMissingUuids` call failed (rare; check OpenEMR PHP
  error log for `copilot_token:` lines)

### Iframe loads, ready banner says *"can't reach the EHR data API"*

That's the agent side. Click through the chain: open
`https://<agent-url>/readyz` directly — the JSON tells you exactly which
component reported not-ready. Match against the table above.

### Agent answers but cites nothing / says "I don't have access to that patient"

Token is being issued, FHIR call is failing or returning empty. Check the
Langfuse trace: each tool call has a span. A 404 on `/Patient/{uuid}` means
the embed token's `pid` claim doesn't match a FHIR Patient resource — usually
because the OpenEMR `patient_data.uuid` column is null for that pid (the
embed token resolver auto-creates it now via `UuidRegistry`, but the very
first request after a fresh DB import may need a retry).

---

## Week 2 additions

### New env vars on the agent service

| Var | Required for | Set with |
|---|---|---|
| `OPENAI_API_KEY` | Dense embeddings in the RAG retriever (graceful degradation when absent — BM25 still works) | `railway variables --service agent --set OPENAI_API_KEY=sk-...` |
| `COHERE_API_KEY` | Cohere Rerank — Thursday work; tonight unused | (skip) |
| `RAG_CORPUS_PATH` | Override the corpus location | Defaults to `corpus`; the agent Dockerfile copies it to `/app/corpus/` |
| `OPENEMR_PERSIST_ENDPOINT` | Override the persist receiver URL | Defaults to `${OPENEMR_BASE_URL}/interface/patient_file/summary/copilot_persist.php` |

### W2 requires broader OAuth scopes

The W1 client registered with `system/Patient.read` is sufficient for W1
chat. W2 adds two needs:

1. The `seed_demo_patients.py` script POSTs new FHIR Patient resources →
   `system/Patient.cruds` required.
2. Future intake-form persistence may PUT FHIR Patient (currently goes
   through `copilot_persist.php` instead) → `system/Patient.cruds` is the
   cleanest path.

To re-register with the broader scope set:

```bash
cd agent
.venv/bin/python scripts/register_oauth_client.py \
    --jwks keys/jwks.json \
    --scopes "api:fhir system/Patient.read system/Patient.cruds system/Encounter.read system/Encounter.cruds system/Observation.read system/AllergyIntolerance.read system/MedicationRequest.read"
```

Then in OpenEMR Admin → System → API Clients, find the new client and flip
**Enabled = Yes** AND **Is Trusted = Yes** (both required for `system/*`).

Then update `OPENEMR_OAUTH_CLIENT_ID` on the agent service to the new
`client_id`, and redeploy.

### Site Address Override is REQUIRED on Railway

OpenEMR's URL builder reads `Host` and proto from the request, but Railway's
edge proxy strips/rewrites them. Without override OpenEMR builds OAuth2
endpoints as `http://...` while clients (including this agent) sign JWTs
with `aud: https://...`. The token endpoint then 400s with
`invalid_client` even though the keypair matches.

**Fix:** Admin → Config → Connectors → "Site Address Override (if needed
for OAuth2, FHIR, CCDA, or Payment Processing)" → set to:

```
https://openemr-production-6c45.up.railway.app
```

(no trailing slash, no `/site=default`). Save. The OIDC well-known
endpoint should immediately switch to `https://...` URLs.

### Demo patient seed (run once after install / volume reset)

```bash
cd agent
set -a && source .env && set +a
.venv/bin/python scripts/seed_demo_patients.py
```

Creates Chen / Whitaker / Reyes / Kowalski as FHIR Patient resources and
writes the resulting UUIDs to `agent/scripts/last_seed.json`. Idempotency:
the script does NOT check for duplicates — re-running creates a second copy
of each patient. To re-seed cleanly, delete the previous patients via the
OpenEMR UI first.

### W2 endpoints

Once deployed, the agent service exposes:

| Endpoint | Auth | Purpose |
|---|---|---|
| `POST /chat` | `X-Copilot-Token` | W1 chat (unchanged) |
| `POST /extract` | `X-Copilot-Token` | W2: extract from a document already in OpenEMR (by `fhir_uuid`) |
| `POST /upload_and_extract` | `X-Copilot-Token`, multipart | W2: upload + extract + persist in one call |
| `POST /answer` | `X-Copilot-Token` | W2: full supervisor + 2 workers + finalizer + verifier |

All four return JSON with the citation contract:
`{source_type, source_id, page_or_section, field_or_chunk_id, quote_or_value, bbox?}`.

---

## Production hardening (out of scope for Early Submission)

These are documented in `AUDIT.md` and `ARCHITECTURE.md → Demo-Stage
Simplifications`:

- **Per-physician OAuth identity binding** — current `client_credentials`
  grant is service-account only. Closure path: Authorization Code flow with
  the OpenEMR session cookie pinned through to the agent.
- **Self-hosted Langfuse** — required before any real-data deploy under HIPAA.
- **Audit log retention** — OpenEMR's `api_log` keeps response bodies; this
  needs PHI redaction or off-host retention before production use.
- **Rate limiting** on `/chat` per `(user_id, patient_uuid)` to defend against
  cost-pumping attacks via a compromised browser session.
