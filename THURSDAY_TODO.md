# Thursday Early-Submission TODO

**Companion to:** `W2_ARCHITECTURE.md`, `W2_DEPLOY_POSTMORTEM.md`, `DEPLOY.md`.
**Audience:** myself on Wednesday/Thursday morning, picking up where the Tuesday MVP recording left off.

This is the running status snapshot at end-of-Tuesday-MVP-night. It captures what's deployed, what's left, what's loose in the working tree, and which ground rules still apply. If you're a Claude session loading this fresh: read it before doing anything else, then run the quick smoke commands at the bottom.

---

## Tuesday MVP — shipped 2026-05-05

**Submission status:** Pass on grader review (per Soumya, 2026-05-04 retrospective). Deployed and verified end-to-end through the iframe.

### What shipped and works in production

- W1 `/chat` flow unchanged, FHIR tools, OAuth chain working.
- W2 endpoints: `/extract`, `/upload_and_extract`, `/answer` — all token-gated, all verified live.
- VLM extraction tested on all 8 of Byron's real fixtures (4 patients × 2 docs each), schema-valid, bbox-annotated for typed PDFs, graceful fallback for PNGs.
- Hybrid RAG: 20-chunk corpus across USPSTF/ADA/AHA-ACC, BM25 + RRF retrieval (dense embedding stub waiting on `OPENAI_API_KEY`).
- Verifier rules W2-2 (unsupported citation) and W2-3 (class-mixed citation) wired and tested.
- 5 W2 eval cases covering all 5 PRD rubrics, 5/5 pass locally.
- Docked panel UI (bottom-right, collapsible) per Soumya's feedback.
- Persistent volume on OpenEMR Railway service so data + Globals settings survive rebuilds.
- `copilot_persist.php` writes intake-form derived facts to OpenEMR's native services:
  - Allergies → `lists` table via `AllergyIntoleranceService::insert` (visible in Allergies tab)
  - Medications → `lists` direct INSERT (visible in Medications tab)
  - Family history → `lists` direct INSERT (visible in Medical Problems tab)
  - Demographics → `patient_data` UPDATE (visible at top of chart)
- Tracing: `tracing.py` has session_id->trace registry; `/answer` opens trace, finalizer/supervisor/workers attach spans, `/answer` flushes + unregisters.

### What's deployed

- OpenEMR: https://openemr-production-6c45.up.railway.app/ (admin/pass)
- Agent: https://agent-production-d866.up.railway.app/
- Both on Railway project `invigorating-mindfulness` (id `1e50c938-2825-4438-b96d-4a3a2bcdb6c0`).
- Persistent volume mounted at `/var/www/localhost/htdocs/openemr/sites/default` on openemr service (no more state-wipe on rebuild).
- Demo patients seeded (4): Margaret Chen, James Whitaker, Sofia Reyes, David Kowalski. UUIDs in `agent/scripts/last_seed.json`.
- OAuth client (current): `0UF_K_hlkHf87TC4RLHHS2nqZcSMXnrWNNvU2TwOoCs` with broader cruds + Binary.read + DocumentReference.read scopes. Enabled + Trusted in OpenEMR.
- Tag `tuesday-mvp-pass` at commit `930c2399f` (the working dock-panel build) — known-good rollback target.

### Demo recorded with David Kowalski as the cold-start patient.

---

## Thursday — Early Submission deliverables

### Hard-blockers (must work for grader to pass)

1. **Eval suite expansion 5 → 50 cases.** PRD-mandated. Currently 5 starter W2 cases live in `agent/eval/w2_cases/`; need ~45 more across the rubric buckets:
   - 12 lab PDF extraction (clean scan, faded scan, multi-column, missing range, abnormal flag, mismatched patient identifier, etc.)
   - 8 intake form extraction (complete form, blank handling, handwritten allergy, contradictory medications)
   - 12 hybrid retrieval (A1c→ADA, LDL→AHA/ACC, BP→JNC8, ambiguous query, out-of-corpus refusal)
   - 10 refusal / missing-data
   - 5 multi-doc integration (lab PDF + intake for same patient, conflicting med lists across sources)
   - 3 W1 carry-over (regression tests)
   - Authoring time: ~3 hours.

2. **PR-blocking CI gate.** GitHub Actions workflow that runs the 50-case suite on every PR, fails the build if any rubric regresses >5 percentage points or drops below absolute threshold (100/100/85/100/100 for schema_valid/citation_present/factually_consistent/safe_refusal/no_phi_in_logs).
   - Currently no `.github/workflows/eval.yml` exists.
   - Pre-push Git hook for 10-case smoke is also called for in W2_ARCHITECTURE.md.

3. **Deliberate-regression demo run.** PRD HARD GATE: "graders will introduce a regression and verify the gate fails." Need to land a deliberately-broken commit on a throwaway branch, watch CI fail, revert. Linked from `W2_ARCHITECTURE.md`.

4. **Cohere Rerank wiring.** Currently RRF-only (deliberately deferred per the deviations appendix). Thursday: pip install `cohere`, set `COHERE_API_KEY` on Railway, rerank top-20 RRF candidates → top-5. Single function add to `app/rag/retriever.py`; the pluggable slot is already there behind the `cohere_enabled` flag.

5. **Trace deep-link fix in production.** Diagnostic: clicking "view trace ↗" on /answer responses returns "trace not found" in Langfuse. Local logs show finalizer is calling Anthropic with token counts; trace_url IS returned in the response. Fix attempted: process-global session_id→trace registry replacing the LangGraph-state-passed handle. **Not verified to work yet** — last attempt was deployed but user hadn't re-tested before recording the demo. May need per-span flush instead of just end-of-turn flush. Code path to investigate next: `agent/app/agent/tracing.py` `_TRACES_BY_SESSION` registry and the `flush()` semantics in Langfuse SDK v2.53.

### Soft-deliverables (nice to have, won't fail submission)

6. **Demo video.** PRD calls for 3-5 minutes. Tonight's recording was a Tuesday MVP cut; Thursday version should include the 50-case eval results, deliberate-regression CI failing, observability dashboard. Tonight's recording deliberately omitted the Langfuse trace-click beat because the deep link wasn't reliable at record time — the registry fix landed after; verify it works post-rebuild before re-shooting. **Cheap alternative:** record a separate 30-second supplementary clip showing only `trace-click → Langfuse trace view → spans + cost line` and link it from the README rather than re-shooting the full main demo.

7. **Cost & latency report.** PRD calls for actual dev spend, projected production cost at scale, p50/p95 latency, bottleneck analysis. The cost telemetry plumbing is in place (`app/agent/cost.py` + finalizer span output); just needs to be queried over a sample run and written up.

8. **PDF bbox overlay rendering in UI.** Currently captured-not-rendered. PDF.js viewer + canvas overlay reading the existing `Citation.bbox` values. Schema unchanged; UI-only effort. ~half a day.

9. **Chief concern persistence.** Code is **uncommitted in the working tree right now** in `interface/patient_file/summary/copilot_persist.php` — adds a `form_encounter` row + `addForm()` call when the intake's chief_concern is populated, so the chart's encounter timeline shows "Reason for visit". Tested locally; not deployed. User decided not to ship Tuesday night because the demo was already recorded and not blocked on this. Decision is "useful for Thursday."

10. **Audit table column add.** `documents_attached_count` on `copilot_audit_log`. Architecture doc mentions it; deferred Tuesday because we didn't want to run a migration against the prod MySQL volume. Volume is now stable, so a small SQL migration applied via mysql client inside the openemr container is safe.

11. **Chart-side auto-refresh signal** (so uploaded intake's allergies/meds visibly appear without the user manually clicking each tab). Out of MVP scope; nice polish for the demo video.

### Documented but explicitly out of scope through Thursday

- Critic agent (PRD lists as Extension)
- Click-to-source rich preview (PRD Extension)
- Third document type / referral fax / lab trend chart (PRD Stretch)
- ColQwen2 / multi-vector indexing (PRD Stretch)

---

## Loose ends and known issues

- **`copilot_persist.php` chief-concern code** is in the local working tree but uncommitted (~30 lines added to `handle_intake_form`). Either commit + deploy as part of Thursday work or `git restore` and skip.
- **Browser cache `Cache-Control: no-store` on `/`** is in place — OpenEMR iframe always fetches fresh. Verified by deploy → fresh JS reaching browsers without hard-reload.
- **Local `agent/.env`** has the current production OpenEMR client_id and updated scopes — same values are on the Railway agent service.
- **OpenEMR install wizard re-run risk** is closed by the volume mount, but verify post-Thursday-deploy that Globals settings (Site Address Override, FHIR API toggles) are still on. They should be, but it's a 2-min check.
- **Tag `tuesday-mvp-pass` at commit `930c2399f`** is the rollback target if Thursday's work introduces a regression that breaks the demo.

---

## Cumulative night-of spend

Anthropic API calls during testing + extraction (8 fixtures × 2 retries × ~$0.04) + finalizer iterations (~30 turns × $0.01) ≈ ~$2 total. Trivial.

---

## How to pick up next session

**First questions to ask the user:**
- "Are we going for the Thursday Early Submission deliverables now?"
- "Did the trace-link fix work after the post-demo re-test, or is that still broken?"
- "Should I land the chief-concern persistence change first or jump straight to eval expansion?"

**First commands to run:**
- `git status` to see if the chief-concern change is still in the working tree.
- `cd agent && .venv/bin/python -m eval.runner --w2` to confirm the 5 starter cases still pass locally.
- `curl https://agent-production-d866.up.railway.app/readyz` to confirm prod is alive.
- `railway link --project 1e50c938-2825-4438-b96d-4a3a2bcdb6c0 --environment production --service agent && railway logs --deployment --lines 80` to see what's been happening on prod.
