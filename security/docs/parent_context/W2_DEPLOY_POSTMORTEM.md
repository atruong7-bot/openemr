> **Source:** `W2_DEPLOY_POSTMORTEM.md` in the parent OpenEMR Co-Pilot repo @ commit `616b25052`. Snapshotted because AgentForge's target adapter and seed corpus need awareness of the Co-Pilot's deployment quirks — especially the embed-token receivers (`copilot_token.php`, `copilot_audit_log.php`), the `Site Address Override` Globals field, and the `$ignoreAuth = true` pattern for HMAC server-to-server endpoints. These quirks shape valid vs. invalid attack-input expectations.

---

# Week 2 Deploy-Night Post-Mortem

**Author:** Andrew Truong
**Track:** Gauntlet AI · Austin Admission · Week 2
**Date:** 2026-05-05 (Tuesday MVP deploy night)
**Companion docs:** [`W2_ARCHITECTURE.md`](./W2_ARCHITECTURE.md) (system as designed), [`DEPLOY.md`](./DEPLOY.md) (operator runbook)

---

## Why this document exists

The Week 2 build itself was straightforward to write — schemas, supervisor, two workers, a verifier extension, an eval scaffold. What was *not* straightforward was getting it deployed end-to-end against a real OpenEMR Railway instance whose state had drifted since the W1 submission. Eight separate failures surfaced between agent build-time and the working iframe demo, each one cascading the next. Every fix is committed; this document is the index, so the next person (or future me) hitting the same chain of issues can recognize the shape immediately.

This is **not** a list of design decisions or scope deferrals — those live in `CHANGES.md` and `W2_ARCHITECTURE.md` "Tonight's MVP Deviations." This is the deploy-night incident log, in chronological order.

---

## Format

Each entry:

- **Symptom** — what the operator saw
- **Root cause** — what was actually wrong
- **Fix** — the patch that landed (with commit hash)
- **Why it took $duration to find** — what made the diagnosis hard, so the next person spots it faster

---

## 1. OpenEMR Railway service had been deleted (not just stopped)

- **Symptom:** Every endpoint at `https://openemr-production-6c45.up.railway.app/` returned `{"status":"error","code":404,"message":"Application not found","request_id":"…"}`. Including `/`, `/oauth2/default/.well-known/...`, and the registration endpoint. The W1 submission's `/chat` flow was completely dead.
- **Root cause:** The Railway service had been deleted. `railway list` only showed `agent` (the live one); `railway status --json` revealed `mysql8` and `openemr` were also still in the project but the latter's `latestDeployment.status = FAILED` with `canRedeploy = False`.
- **Fix:** Re-built the OpenEMR service with `railway up --service openemr` from the repo root. The `railway.toml` and root `Dockerfile` were intact, so a fresh build came up cleanly. Commit: nothing — pure ops.
- **Time to diagnose:** ~10 min. The "Application not found" wording is Railway's edge proxy 404 (no service bound to that hostname), not OpenEMR's PHP 404. Knowing that distinction up front would have saved the time spent debugging "did OpenEMR break?" before checking "is OpenEMR even running?".

---

## 2. OpenEMR ran the install wizard on every image rebuild, wiping data

- **Symptom:** After successful `railway up`, Margaret Chen and the other 3 demo patients I'd just FHIR-POSTed were gone after the next rebuild. So was the registered OAuth client. Globals (Site Address Override, FHIR API enabled) were reset to defaults.
- **Root cause:** The OpenEMR `flex` base image's entrypoint runs an install-wizard wrapper that **only skips when `sites/default/sqlconf.php` exists with `$config = 1;`**. That file lives on the container filesystem, not on a Railway volume. Image rebuild → fresh filesystem → no `sqlconf.php` → wizard runs → `DROP TABLE IF EXISTS` on every OpenEMR table including `oauth_clients` and `patient_data`. The MySQL volume itself is preserved (mysql8 service is independent), but it gets re-CREATE-TABLEd by the wizard on every rebuild. So data appears wiped even though MySQL is up.
- **Fix:** Mounted a Railway persistent volume at `/var/www/localhost/htdocs/openemr/sites/default` on the openemr service. After the next rebuild, `sqlconf.php` lands on the volume and survives. From that point forward, every rebuild reads it back, the wizard sees "already configured," and skips. MySQL data, OAuth clients, Globals settings, uploaded documents, audit log all persist. **Cost:** ~$0.25/mo for a 1 GB Railway volume.
- **Time to diagnose:** ~25 min, plus ~30 min of redo work (re-flipping Globals, re-registering OAuth, re-seeding patients) the first time before recognizing the pattern. The misleading clue was that `mysql8` was untouched — the obvious hypothesis ("Railway lost my MySQL data") was wrong; the real story was OpenEMR's own install scripts dropping the schema on every container start.

---

## 3. Agent silently authenticated against a stale OAuth client

- **Symptom:** Token endpoint returned `404 Application not found`, then later `400 invalid_client`, after rebuild. `register_oauth_client.py --bisect` returned the same.
- **Root cause:** The W1-era OAuth client we'd registered weeks ago was wiped by the install wizard re-run (issue #2). The agent service's `OPENEMR_OAUTH_CLIENT_ID` env var was still pointing at the dead `client_id`. The 404 happened because OpenEMR's API was disabled (issue #4 below); the 400 happened after API was re-enabled but the client_id was stale.
- **Fix:** Re-registered via `agent/scripts/register_oauth_client.py --jwks keys/jwks.json --scopes "..."`. Set `OPENEMR_OAUTH_CLIENT_ID` to the new value on the Railway agent service via `railway variables --set`. Manually flipped Enabled + Is Trusted in OpenEMR Admin → System → API Clients. After the persistent volume landed (issue #2 fix), this re-registration only needs to happen once.
- **Time to diagnose:** ~15 min. Mostly compounded with the next two issues; once the install-wizard wipe was understood, this was an expected consequence.

---

## 4. OpenEMR's API was disabled by default after install-wizard re-run

- **Symptom:** OAuth registration POST returned `{"error":"An error occurred","message":"OpenEMR Error: API is disabled","code":0}`. The `oauth2/default/.well-known/smart-configuration` endpoint returned 404. FHIR metadata endpoint returned 404.
- **Root cause:** The fresh-install schema initializes the API toggles to OFF. **Three separate Globals checkboxes** had to be re-enabled in Admin → Config → Connectors:
  - Enable OpenEMR Standard REST API
  - Enable OpenEMR Standard FHIR REST API
  - Enable OpenEMR FHIR System Scopes
- **Fix:** Manual UI step. (`globals` table is on the volume after issue #2 is fixed, so this also persists going forward.)
- **Time to diagnose:** ~5 min (DEPLOY.md already documented this, just had to re-do it).

---

## 5. JWT `aud` claim mismatched OpenEMR's self-advertised token URL (https vs http)

- **Symptom:** Token request returned `400 invalid_client` even after re-registration with correct keypair. The agent's logs showed `kid="6a2995e14a87d638"` (matching the registered JWKS) so signature verification should work, but OpenEMR rejected the assertion.
- **Root cause:** OpenEMR's URL builder reads `Host` and proto from the request, but Railway's edge proxy strips/rewrites them — OpenEMR thinks its own base is `http://...` (because it sees the internal proxied port, not the public TLS-terminated edge), while the agent signs JWTs with `aud: https://openemr-production-6c45.up.railway.app/oauth2/default/token`. OpenEMR's `JWTClientAuthenticationService` enforces `PermittedFor($this->authTokenUrl)` as a strict string-equality match (constraint #4 in `src/Services/JWTClientAuthenticationService.php`), so https vs http made the client look forged.
- **Fix:** Set OpenEMR's **Site Address Override** Globals field (Admin → Config → Connectors → "Site Address Override (if needed for OAuth2, FHIR, CCDA, or Payment Processing)") to the explicit HTTPS public URL: `https://openemr-production-6c45.up.railway.app`. After save, the OIDC well-known immediately switches all advertised endpoints from `http://...` to `https://...` and the JWT assertion validates.
- **Time to diagnose:** ~30 min. The misleading clue was that the `kid` lined up correctly and we'd just done a fresh registration with the matching JWKS, so signature verification couldn't be the issue. Reading OpenEMR's source for `invalid_client` was what surfaced the audience-check constraint, and re-probing `/.well-known/...` showed the http://... URLs in the response.

---

## 6. OpenEMR's `globals.php` rejected our HMAC-authed receivers with empty 400

- **Symptom:** Every direct POST to `/interface/patient_file/summary/copilot_persist.php` (the new W2 receiver) and to `/interface/patient_file/summary/copilot_audit_log.php` (the W1 receiver, which had been silently working before) returned `HTTP 400` with `content-length: 0`. Our PHP code never executed; OpenEMR killed the request before reaching it. Browser-side iframe upload showed "failed: upload_failed" with no useful error.
- **Root cause:** OpenEMR's `interface/globals.php` includes `library/auth.inc.php`, which calls `AuthUtils::authCheckSession()` and bails to `authLoginScreen(true)` when no authenticated browser session is present. For a server-to-server endpoint (like our HMAC-token receivers) this means a 400 with empty body — `auth.inc.php`'s exit path doesn't return a JSON body, just sets the status and dies. The W1 audit-log receiver had **never actually worked** in production — `audit.py::schedule()` is fire-and-forget, so the silent 400s were hidden behind background-task error swallowing.
- **Fix:** Added `$ignoreAuth = true;` immediately before the `require_once globals.php` line in both `copilot_persist.php` and `copilot_audit_log.php`. That tells `globals.php` to skip the session-auth gate. Our HMAC-token check inside the receiver is the actual security boundary; the session check was dead weight that mis-rejected legitimate server-to-server calls. Commit: `1cf91920e`.
- **Time to diagnose:** ~45 min. Two confounding factors: (a) the empty body forced reasoning from the response code alone, no error message to grep for; (b) the W1 audit-log receiver had been "working" for weeks (in the sense that the agent fired the POST and didn't crash), so the symptoms looked like a W2-specific regression when in fact it was a long-standing latent bug. Reading `globals.php` line-by-line to find the early-exit path was what cracked it.

---

## 7. Patient lookup used MySQL `UUID_TO_BIN(?, true)` which doesn't match ramsey/uuid byte order

- **Symptom:** After fix #6, the receiver started running our PHP code and returned `404 patient_not_found` on every authenticated upload. The browser chip showed "failed: upload_failed". Agent logs showed `body="{\"error\":\"patient_not_found\"}"`.
- **Root cause:** The receiver resolved the integer pid from the FHIR uuid in the embed token via `SELECT pid FROM patient_data WHERE uuid = UUID_TO_BIN(?, true) LIMIT 1`. MySQL's `UUID_TO_BIN(uuid, swap_flag=true)` rearranges the time-low and time-mid bytes for index efficiency. OpenEMR stores UUIDs using ramsey/uuid's `getBytes()`, which uses **standard byte order, no swap**. The two byte representations don't match, so the SQL returned zero rows even though the uuid was a valid Patient.
- **Fix:** Replaced the SQL with `UuidRegistry::uuidToBytes($patientUuid)` (the inverse of `UuidRegistry::uuidToString()` that `copilot_token.php` uses to mint the token's pid claim). Now the round-trip is canonical: token mint → uuidToString → embed token → receive token → uuidToBytes → matches stored bytes. Commit: `48ed8a4e6`.
- **Time to diagnose:** ~20 min. The clue was that `GET /apis/default/fhir/Patient/<uuid>` (which uses OpenEMR's own service-layer code) returned the patient successfully, while my SQL using the same uuid returned nothing — meaning the issue had to be in the byte-conversion path I'd written, not in OpenEMR's data.

---

## 8. OAuth client lacked `system/Binary.read` for FHIR document fetch

- **Symptom:** After fix #7, upload to OpenEMR succeeded (document_id and FHIR uuid returned), but the agent's subsequent `GET /apis/default/fhir/Binary/<uuid>` to fetch the bytes back for VLM extraction returned `403 forbidden`. Agent logs: `OpenEMR refused FHIR Binary fetch for a1b62765-...`.
- **Root cause:** The OAuth client was registered with read-only Patient/Encounter/Observation/AllergyIntolerance/MedicationRequest scopes. FHIR Binary is a separate resource type and requires `system/Binary.read` (and `system/DocumentReference.read` for the metadata side). With those scopes missing, the bearer token came back without them and OpenEMR's scope enforcement rejected the read.
- **Fix:** Re-registered the OAuth client with the broader scope set (`agent/scripts/register_oauth_client.py --scopes "... system/Patient.cruds system/Binary.read system/DocumentReference.read"`). Updated `OPENEMR_OAUTH_CLIENT_ID` and `OPENEMR_OAUTH_SCOPES` on the agent service. Commit (env var only — the script is unchanged).
- **Time to diagnose:** ~10 min. The error message was specific ("OpenEMR refused FHIR Binary fetch") and the next obvious question — "do we have the scope for Binary?" — landed the answer immediately.

---

## 9. W2 supervisor routed follow-up turns to `qa` instead of `final`

- **Symptom:** Lab PDF uploaded successfully, Sources panel rendered all 5 [lab_pdf] citations correctly, but the chat reply was **"No lab observations are available in OpenEMR for this patient [labs]"** — citing FHIR-empty data instead of the lab values that were just extracted. Route trail showed `supervisor→qa qa→supervisor` (W1 chat-loop worker handling it instead of the W2 finalizer).
- **Root cause:** W2 graph state is per-`/answer`-call, ephemeral. The `/upload_and_extract` call exited with the extracted facts in its own state, then the followup `/answer` call started with an empty initial state. The supervisor's `decide_route` saw `extracted_facts_count=0`, `pending_documents_count=0`, no guideline phrasing in the message → fell through to `qa` (the W1 chat-loop worker), which dutifully called the W1 FHIR `get_labs` tool and got the empty list, since the `procedure_result` rows existed but the FHIR Observation read service hadn't picked them up yet (likely a caching/timing issue but irrelevant to the actual fix).
- **Fix:** Three-line patch — `AnswerRequest` gained an optional `extracted_facts: list[dict]` field; the `/answer` handler validates each through `ExtractedDocument.model_validate`; the chat UI's `sendMessage()` forwards `attachments[].extracted` back to `/answer` as `extracted_facts`. Now follow-up turns hand the prior extraction back to the server and the supervisor sees them on initial state, routing to `final` directly. Commit: `1e4a701c9`.
- **Time to diagnose:** ~15 min after seeing the route trail in the UI. The Sources panel rendering correctly was the giveaway: the client-side `attachments[]` array had the data, the server didn't, so the fix had to be in the JSON serialization layer between them.

---

## 10. Browser cached the old `index.html` across deploys

- **Symptom:** After fix #9 was deployed, the user's existing iframe session (and even hard-reloaded sessions) continued to send empty `extracted_facts` arrays to `/answer`. The deployed JS already had the new `extractedFacts` filter logic (verified by `curl https://agent.../static/index.html | grep extractedFacts`), but the browser was running an older cached version.
- **Root cause:** FastAPI's `StaticFiles` and the `FileResponse` for `/` don't set explicit cache headers. Modern browsers heuristically cache same-origin HTML aggressively. Hard-reload only invalidates the document, not necessarily the iframe's resources, depending on browser. Disable-cache + DevTools also misses some paths. Incognito worked because it has a fresh cache.
- **Fix:** Set `Cache-Control: no-store, max-age=0` on the `FileResponse` returned by the agent's `/` route. The HTML is ~25 KB, refetched on every page load — bandwidth cost negligible, deploy-shadow problem eliminated. Commit: `9989aec3a`.
- **Time to diagnose:** ~20 min. Compounded with fix #9 since both manifested as "the JS isn't doing what I just deployed." The diagnostic that nailed it was scripting `curl` against the deployed `/static/index.html` and confirming the new code was there server-side, then realizing the gap was browser-side.

---

## 11. `verifier blocked` badge fired even on passing responses

- **Symptom:** Reply text was correct, all citations valid, route trail clean (`supervisor→final`), but the meta-line below showed an orange "verifier blocked" pill. Cosmetic, not functional, but undermined the demo's "verification-first" framing.
- **Root cause:** The `/answer` endpoint returned `verification: {}` (an empty dict, hard-coded) because the W2 graph's finalizer was running `verify()` but throwing the result away. The UI's render code treated `v.passed === false` (where `v.passed` is `undefined` from an empty dict) as a real block, then drew the warning pill.
- **Fix:** (a) `W2State` gained a `verification` field; (b) `finalizer_node` returns the verifier's `to_dict()` on state; (c) `qa_worker` propagates the W1 verifier result through the same path; (d) `/answer` surfaces `final_state["verification"]` in the response body; (e) belt-and-suspenders: UI now skips the pill entirely when `verification` is `{}` or missing `passed`. Commit: `702f6923f`.
- **Time to diagnose:** ~10 min. Once the demo flow worked I noticed the pill, traced its render condition in the JS, and grep'd for where the dict was getting set on the server.

---

## Lessons (the closure paths)

- **Always mount a persistent volume on stateful Docker images on Railway**, even if you "only" rebuild monthly. The hidden cost of a wiped install is several hours of redo.
- **Server-to-server endpoints in OpenEMR need `$ignoreAuth = true`** before `globals.php`. Document this in DEPLOY.md so it's not re-discovered.
- **OpenEMR's URL builder + Railway's proxy = need Site Address Override** every time, in every environment that fronts OpenEMR with TLS termination at the edge.
- **The browser-cache `Cache-Control: no-store` on the iframe HTML** is a tiny one-time cost that prevents hours of "I deployed it, why isn't it working" confusion.
- **JS state across `/upload_and_extract` and `/answer` is ephemeral.** Future-state work that wants real session memory should add a session-scoped store keyed by `session_id`, not lean on the client's in-memory `attachments[]`.

These five lessons are the durable ones. Eight near-failures, eight commits, one volume mount, one Globals checkbox, and one CSS block (the docking change from grader feedback) — and the deployed Tuesday MVP works end-to-end.
