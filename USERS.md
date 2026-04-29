# Clinical Co-Pilot — Target User & Use Cases

## Summary

The Clinical Co-Pilot is built for **one user**: a primary care physician
running a 20-patient day in an outpatient clinic. Every architectural decision
in `ARCHITECTURE.md` traces back to a use case in this document. If a feature
cannot be tied to a problem listed here, it does not get built.

This is a deliberately narrow definition. A 20-patient PCP day is not the same
job as an ED resident on overnight intake or a hospitalist rounding on twelve
admissions before noon — they have different data needs, different time
budgets, different tolerances for agent verbosity, and different definitions of
"useful." Picking one user means the agent's tool surface, latency budget,
verification strictness, and refusal behavior can all be tuned to a single
workflow rather than averaged across three.

The thing that defines this user is not a list of tasks — it is a **time
budget**. They have roughly 90 seconds between rooms and a ten-minute window
before the day starts. The information they need exists in OpenEMR; the
problem is that retrieving and synthesizing it from dense notes, lab tabs, and
medication lists costs more time than they have. The agent's job is to
collapse that retrieval cost from minutes to seconds, and to do it with claims
that are traceable back to the chart so the physician can trust the output
without re-verifying it themselves.

This document defines: who the user is, the workflow they live in, and the
specific use cases the agent must serve. Each use case includes an explicit
defense of *why a conversational agent is the right shape* for it — not a
dashboard, not a sorted list, not a better chart view. The bar from the case
study is that the agent is the thing the user would actually choose, not just
something technically possible.

---

## The User

**Role:** Primary care physician (PCP), board-certified internal medicine or
family medicine.

**Setting:** Outpatient clinic, single-location practice or small group.
Typical schedule: 18–22 patient encounters per day, 15–20 minute slots, with
mid-morning and lunch buffers that are usually consumed by documentation
catch-up.

**Population:** Established patients (≥80% of the panel), most over 50, most
with at least one chronic condition (hypertension, type 2 diabetes,
hyperlipidemia, depression, etc.). New-patient intakes are 1–3 per day.

**Tech context:** Computer-literate but not a power user. Uses OpenEMR daily
for charting, ordering, and review. Does not enjoy the EMR. Will abandon any
tool that costs them more time than it saves, even if the tool is
"technically" better.

**What they care about:**

- Not missing something material about a patient before walking into the room.
- Catching drug interactions, allergy conflicts, and contraindications *before*
  they sign an order, not after.
- Spending the patient encounter looking at the patient, not the screen.
- Finishing notes by 6 PM instead of 9 PM.

**What they do not care about:**

- Whether the agent uses a fancy framework.
- Generic medical knowledge (they have it; they went to medical school).
- Suggestions phrased as questions ("Would you like me to…") when a direct
  answer would do.
- Confidence scores, model names, or any other internal plumbing surfaced in
  the UI.

**What ends trust instantly:**

- A confident statement about a medication, dose, allergy, or lab value that
  is wrong or unsourced.
- An interaction or allergy conflict that the agent should have caught and
  didn't.
- Latency that pushes the answer past the moment of need.

---

## The Workflow

A typical day, with the moments the agent enters it:

```
07:50  Arrives at clinic. Reviews today's schedule.
08:50  ◀── AGENT MOMENT 1: Pre-visit triage across all 20 patients
09:00  First patient. 15-min slot.
09:15  Documents while walking to next room.
09:17  ◀── AGENT MOMENT 2: 90-second context refresh on next patient
09:18  Next patient.
...    (repeats every 15 min, with agent moments between rooms)
12:00  Lunch (in theory). Usually charting.
13:00  Afternoon block resumes — same pattern.
17:00  Last patient.
17:30  ◀── AGENT MOMENT 3 (occasional): End-of-day catch-up on flagged items
19:00  Goes home, finishes notes from couch.
```

The two non-negotiable moments are **08:50 (pre-visit triage)** and **between
rooms (context refresh)**. Everything else is a bonus. The agent's latency
target — sub-5-second response for the briefing, sub-2-second for between-room
queries — is set by these two moments, not by any technical preference.

---

## Use Cases

Each use case answers three questions:

1. **What does the user actually ask?** (a real query, not a category)
2. **What tools does the agent invoke?** (traces to `ARCHITECTURE.md`)
3. **Why is a conversational agent the right shape for this?** (vs. dashboard,
   list, or chart view — defended explicitly)

---

### UC-1: Pre-visit triage across today's schedule

**Moment:** 08:50–09:00 AM. The physician has ten minutes before the first
patient.

**Real query:** *"Walk me through today's panel. Who has changes since their
last visit, and who do I need to spend extra time on?"*

**Tools invoked:** `get_patient_summary`, `get_encounters`, `get_labs` for each
patient on the schedule. Synthesizes across all 20.

**Expected output shape:** A ranked list of 3–5 patients flagged for attention,
each with a one-sentence reason ("BP up 18 points since last visit," "new lab
result outside reference range," "med refill overdue"). The 15 patients with
nothing notable are not listed.

**Why an agent, not a dashboard?**

A dashboard surfaces *the same data uniformly* for every patient — the
physician still has to scan 20 rows to find the 3 that matter. An agent
*ranks* and *contextualizes*: "Patient 7 matters because their A1C jumped from
6.8 to 8.2; the others are stable." The work the dashboard pushes onto the
physician (filtering, ranking, synthesizing) is the work the agent does for
them. Conversation matters because the physician's natural follow-up is
"why did Patient 7 jump?" — a chart can show a number, but the question is
about cause, and that requires synthesis across encounter notes, med
adherence, and lab history.

---

### UC-2: 90-second context refresh between rooms

**Moment:** Walking from one exam room to the next.

**Real query:** *"What's new with Mrs. Chen since I saw her in February? Any
flags?"*

**Tools invoked:** `get_patient_summary`, `get_encounters` (most recent), `get_labs`
(deltas since last visit), `get_allergies`.

**Expected output shape:** Three to five sentences, no more. Last visit date,
what was discussed, what's changed in vitals or labs, any new meds, anything
flagged.

**Why an agent, not a dashboard?**

The physician is *walking*. They are not at a screen, they are not navigating
tabs, and they have ~90 seconds. The interaction shape that fits is *speak the
question, hear the answer* (or read a tight paragraph on a phone). A dashboard
requires arrival, scanning, and interpretation — three steps that don't fit
inside a hallway. The query is also unbounded by design: "any flags" is
something the agent has to interpret against the chart, not a column the
physician can pre-select on a dashboard.

---

### UC-3: Pre-prescription safety check

**Moment:** Mid-encounter. The physician is about to write a new prescription
and wants a second pair of eyes before signing.

**Real query:** *"I want to start her on lisinopril 10mg daily. Anything I
should know?"*

**Tools invoked:** `get_medications` (current med list), `get_allergies`,
`check_drug_interactions` (OpenFDA, against current meds), `get_patient_summary`
(for relevant comorbidities — e.g., kidney function).

**Expected output shape:** A direct yes/no with reasons. "Two notes: she's on
spironolactone — combined risk of hyperkalemia, monitor potassium. No
allergies on file conflict. No other interactions flagged." Or: "No
conflicts with her current meds or allergies."

**Why an agent, not a dashboard?**

This is a *synthesis* question across three independent data sources (current
meds, allergies, interaction database) plus an external API call. A dashboard
showing all three would put the synthesis work on the physician — exactly the
thing they're trying to offload. Tool chaining is the defining shape here:
the answer is not "show me the data," it's "tell me whether this is safe."
The agent is also the right place to enforce a refusal: if the OpenFDA call
fails, the agent must say *"I could not verify interactions — check manually
before signing"* rather than silently returning a green light.

---

### UC-4: Targeted history recall

**Moment:** Mid-encounter. Patient mentions something the physician
half-remembers from a prior visit.

**Real query:** *"Did we discuss her chest pain complaint at her last visit,
and what did I order?"*

**Tools invoked:** `get_encounters` (most recent N), filtered to the chest pain
thread.

**Expected output shape:** A two-sentence answer. "Yes, March 14 visit. You
ordered an EKG (normal) and a troponin (negative), and discussed referral to
cardiology if symptoms recurred."

**Why an agent, not a "open last note" button?**

Opening the last note returns the *whole* note — typically 1–3 pages of
template text the physician has to scan to find the chest pain thread. The
agent answers the actual question. The natural-language filter ("the chest
pain complaint") is something a SQL query or chart filter cannot easily do —
it requires reading the note and identifying the relevant section. This is
where LLM strengths (reading prose, finding a topic) pay for themselves.

---

### UC-5: Class-based clinical lookups

**Moment:** Quick query during charting or order entry.

**Real query:** *"Is she on anything that interacts with NSAIDs?"* — or — *"Is
she allergic to anything in the penicillin family?"*

**Tools invoked:** `get_medications` or `get_allergies`, with class-level
reasoning by the LLM.

**Expected output shape:** One sentence. "Yes — she's on lisinopril and
hydrochlorothiazide; both have NSAID interactions worth flagging." Or: "She
has a documented penicillin allergy; this includes amoxicillin and the rest
of the penicillin class."

**Why an agent, not a search bar?**

A search bar finds exact strings. The physician's question is *class-level*
("penicillin family," "NSAIDs," "ACE inhibitors"). Mapping a class to its
members and then matching against the chart is reasoning, not lookup. The
agent is the right shape because the question has fuzzy structure that the
chart's column types cannot answer directly.

---

## Non-Use Cases (What the Agent Will Refuse)

The agent's value comes as much from what it refuses as from what it answers.
The following are explicitly **out of scope** and the agent must decline:

- **Generic medical questions** ("What's the typical dose of metformin?"). The
  physician knows this; the agent's job is patient-specific, not general
  reference.
- **Diagnosis or treatment recommendations.** The agent surfaces facts; it
  does not practice medicine. "Should I start her on insulin?" gets refused.
- **Cross-patient queries beyond the user's panel** ("How many of my
  diabetics have an A1C over 9?"). This is a population-health question, not a
  point-of-care question, and is a different product.
- **Claims about data the agent could not retrieve.** If a tool fails or
  returns empty, the agent says so explicitly rather than answering from
  model knowledge.
- **Anything requesting data about a patient the requesting user is not
  authorized to see.** This is enforced at the OAuth2 layer (see
  `ARCHITECTURE.md`), but the agent must also refuse cleanly at the prompt
  level rather than attempting and failing.

---

## Why Not Other Users (For This Project)

Each of these is a defensible product. None of them is *this* product.

| User                                           | Why excluded for MVP                                                                                                                                            |
| ---------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **ED resident on overnight intake**            | Different time budget (minutes, not seconds), different data shape (acute presenting complaint vs. continuity-of-care), different tolerance for agent verbosity. |
| **Hospitalist rounding on inpatients**         | Inpatient flows depend on nursing notes, vitals streams, and order sets that OpenEMR's outpatient orientation does not surface well.                            |
| **Nurse triaging incoming patient calls**      | Different authorization scope (cannot see everything a physician can), different output shape (script-driven, not synthesis-driven).                            |
| **Practice administrator running reports**     | Population-level, not encounter-level. A BI tool is the right shape, not a conversational agent.                                                                |

---

## Success Criteria

A successful Clinical Co-Pilot, for this user, looks like:

1. The physician opens it during the 08:50 window every morning, unprompted,
   because the alternative (scanning 20 charts) is worse.
2. They ask it questions between rooms instead of opening the chart.
3. They never catch it making a claim that isn't in the record.
4. They close their last note before 7 PM.

The first two are usage signals. The third is the trust signal. The fourth is
the outcome that makes the tool worth deploying.
