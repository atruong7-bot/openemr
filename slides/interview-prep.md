---
marp: true
theme: default
paginate: true
size: 16:9
header: 'OpenEMR Clinical Co-Pilot'
footer: 'Case Study Interview Prep'
style: |
  section {
    font-size: 26px;
  }
  h1 { color: #1a4d7a; }
  h2 { color: #2a6ba8; }
  strong { color: #c0392b; }
  code { background: #f4f4f4; padding: 2px 6px; }
---

<!-- _class: lead -->
<!-- _paginate: false -->

# OpenEMR Clinical Co-Pilot

A conversational AI agent that gives PCPs the patient context they need
**in the 90 seconds between rooms.**

Andrew Truong · Case Study Defense

---

## The 30-Second Pitch

- **User:** Primary care physician, 20-patient day, outpatient clinic
- **Problem:** Not lack of information — *too much, too slow, under time pressure*
- **Solution:** Narrowly-scoped agent grounded in OpenEMR's REST API
- **Bar:** Every clinical claim must be traceable to a tool call this turn
- **Stack:** LangGraph + Claude Sonnet + post-gen verification + Langfuse

> Not a medical chatbot. A retrieval-and-synthesis tool with a hard refusal boundary.

---

## The User (Why a PCP, Not an ED Resident)

**One user, deliberately.**

- 18–22 patient encounters/day · 15-min slots · ~90s between rooms
- Established patients, mostly chronic conditions
- **Defines them:** a *time budget*, not a task list

**Why not other users?**
- ED resident → minutes not seconds; acute, not continuity-of-care
- Hospitalist → inpatient flows OpenEMR doesn't surface well
- Nurse triage → narrower auth scope, script-driven not synthesis
- Admin → population-level → BI tool, not agent

> Picking one user means latency, verbosity, and refusal behavior are tuned to *one* workflow.

---

## The Two Non-Negotiable Moments

```
07:50  Arrives, reviews schedule
08:50  ◀── MOMENT 1: Pre-visit triage across 20 patients (UC-1)  → <5s target
09:00  First patient
09:17  ◀── MOMENT 2: 90s context refresh on next patient (UC-2)  → <2s target
...    (repeats every 15 min)
17:00  Last patient
```

Latency targets are **set by the workflow**, not by technical preference.

---

## Use Cases at a Glance

| # | Moment | Query Shape | Why an agent? |
|---|--------|-------------|---------------|
| UC-1 | Pre-visit | "Walk me through today's panel" | Ranks + synthesizes vs. dashboard scanning |
| UC-2 | Between rooms | "Anything new with Mrs. Chen?" | Speak/hear — physician is *walking* |
| UC-3 | Pre-Rx | "Lisinopril 10mg — anything I should know?" | Synthesis across 3 sources + external API |
| UC-4 | Mid-encounter | "Did we discuss her chest pain last visit?" | Reads prose, not "open last note" |
| UC-5 | Class lookups | "Anything that interacts with NSAIDs?" | Class → members reasoning, not string search |

---

## System Architecture

```
OpenEMR (PHP)
  ├── OAuth2 server (/oauth2/)
  └── REST API (/apis/dispatch.php)
        │ HTTPS + Bearer Token
        ▼
Agent Backend (Python)
  ├── LangGraph orchestrator
  ├── Tools (REST calls)
  ├── Claude Sonnet 4.6
  ├── Verification layer
  └── Langfuse (self-hosted)
        │
        ▼
React UI (embedded in OpenEMR)
```

**Three clean layers · separate process · no shared memory or filesystem**

---

## Tool Inventory

| Tool | Endpoint | Failure Behavior |
|------|----------|------------------|
| `get_patient_summary` | `/api/patient/:puuid` | "Record not found" |
| `get_medications` | `/api/patient/:pid/medication` ⚠️ | Empty list w/ flag |
| `get_labs` | `/fhir/Patient/:id/Observation` | Most recent N + dates |
| `get_allergies` | `/api/patient/:puuid/allergy` | **Never fail silently** |
| `get_encounters` | `/api/patient/:puuid/encounter` | Most recent 5 |
| `check_drug_interactions` | OpenFDA | Cache by drug pair, degrade gracefully |

⚠️ Medication uses `:pid` (int), all others use `:puuid` (UUID) — mapping required.

---

## Why LangGraph (Not Vanilla LangChain)

- **Explicit state graph** → precise control over query → tools → verify → respond
- Verification layer must be **enforced**, not optional — graph makes it a required node
- Looser frameworks make it too easy for the model to bypass tools and answer from training data — *exactly the failure mode this system must prevent*

**The verification layer is non-negotiable. The orchestration choice has to enforce it.**

---

## Why REST API Over Direct DB Access

- OpenEMR's REST layer already enforces OAuth2 scope-based auth (`RestConfig::request_authorization_check()`)
- Calling the API → respects existing trust boundaries
- Direct DB access → bypasses them entirely
- **Tradeoff:** adds latency vs. direct queries — accepted

> The agent is subject to the same access controls as any other API consumer. It cannot access data it isn't authorized to see.

---

## Verification Layer (The Trust Mechanism)

**Purpose:** every clinical claim must trace to a tool result *from this turn*.

1. Agent generates response
2. Extract all clinical claims (meds, doses, labs, dx, allergies)
3. Cross-reference against tool call results in session state
4. Unmatched claims → removed or replaced with *"could not confirm from record"*
5. Verified response returned with inline source attribution

**Cost:** ~500ms (~25% of 2s budget). **Worth it — verification is non-negotiable.**

---

<!-- _class: lead -->

# Critical Findings (from AUDIT.md)

The three things a hospital CTO will catch first.

---

## Critical #1 — OAuth2 Scope Gap

**The single most critical finding.**

- Architecture uses `client_credentials` grant → token represents the **agent service**, not the physician
- OpenEMR enforces scope (`patient:read`) but scopes govern *categories of data*, not *which patients*
- A compromised/misconfigured agent could fetch any patient with a valid service token
- **Gap:** "technically authorized" ≠ "clinically authorized"

**Fix:** Authorization Code flow → exchange physician's session token, not service token.

---

## Critical #2 — `api_log` PHI Contradiction

ARCHITECTURE.md says **"PHI in logs: Never."**

But OpenEMR's own `api_log` table at `sql/database.sql:92`:

```sql
CREATE TABLE api_log (
  request_body  longtext,
  response      longtext,
  ...
)
```

- Every API call the agent makes is logged **with full patient body**
- Any backup, replica, or log export carries PHI
- The "no PHI in logs" rule applies to *agent-side* Langfuse only — REST layer already violates it

---

## Critical #3 — UC-1 Latency Problem

20 patients × 3 tools = **60 sequential API calls.**

| Layer | Latency |
|-------|---------|
| 60 sequential REST calls | 3–9s |
| LLM generation | 1–3s |
| Verification | ~500ms |
| **Total** | **4.5–12.5s** |

**Target was <5s.** Hits target *only* with parallelized tool calls — LangGraph supports it but requires explicit wiring. Currently undocumented.

---

## High-Risk Data Quality: The Empty Allergy Problem

`GET /api/patient/:puuid/allergy` returns empty in **two clinically different cases**:

1. Patient assessed → no known drug allergies
2. Nobody has entered allergy data yet

The API cannot distinguish these. UC-3 (pre-prescription safety) depends on allergies.
A false "no allergies on file" is a **patient safety risk**, not just a data issue.

**Mitigation:** agent must surface ambiguity:
> *"Allergy list is empty — verify whether this has been documented"*
> NOT *"No allergies on file."*

---

## Known Tradeoffs (Memorize These)

| Decision | Tradeoff |
|----------|----------|
| REST API over direct DB | Respects auth boundaries, adds latency |
| Single agent, not multi-agent | Simpler/verifiable, loses parallelism |
| Post-gen verification | Catches hallucinations, ~500ms cost |
| Self-hosted Langfuse | HIPAA-safe, infra complexity |
| Speed over completeness | Partial fast > complete slow |
| Demo data only at MVP | Safe dev, no real-world validation |

---

## What MVP Does NOT Include (And Why That's OK)

- Real multi-user auth & role enforcement
- Production HIPAA hardening (Railway has no BAA)
- Real patient data
- Clinical decision support beyond flagging
- Scaling beyond single-clinic load

> **These are documented gaps, not oversights.** The MVP scope is set by what's needed to validate the agent's *core trust model*, not what's needed for production.

---

## The Curveball: "Why a PHP-Dominant App?"

**Honest answer:** I didn't choose it — it was assigned. But here's the steelman:

- OpenEMR is the most widely-deployed open-source EHR globally (~100k+ deployments)
- Mature OAuth2 + REST + FHIR layers already exist → don't have to build them
- Real clinical data shapes (encounters, labs, allergies) battle-tested over 20 years
- Building an agent on top of a real EHR is more honest than mocking one

**The PHP isn't the point — the EHR semantics are.** Agent layer is Python; PHP is the data source.

---

<!-- _class: lead -->

# Closing Frame

**The agent's value is in what it *refuses* as much as what it *answers*.**

Trust is the product. Verification, scoped tools, and explicit refusals are how trust is built.

If the physician opens this every morning unprompted and never catches it making a claim that isn't in the record — it works.
