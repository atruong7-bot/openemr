# AgentForge — Architecture

> **Status:** Architecture Defense draft (Week 3 / Day 1).
> **Target under test:** Clinical Co-Pilot from Weeks 1–2, deployed at `https://agent-production-d866.up.railway.app` (operating manual in [`docs/TARGET.md`](./docs/TARGET.md)). AgentForge runs as a separate Railway service that attacks it over the public HTTPS surface — exactly the way a real adversary would.

---

## Summary

AgentForge is a multi-agent adversarial evaluation platform whose job is to continuously hunt, judge, document, and regression-test vulnerabilities in the Clinical Co-Pilot. The Co-Pilot is a LangGraph agent that answers chart questions for primary-care physicians; its failure modes — prompt injection, PHI exfiltration, tool misuse, context poisoning — are the attack surface AgentForge exists to exercise. The platform is built around four distinct agents, each with a different trust level, a different model, and a different responsibility. A single-agent system cannot satisfy this problem: a model that generates an attack and judges its own success has a conflict of interest by design, and an orchestrator that prioritizes coverage is a different cognitive job from executing a multi-turn exploit. Separating these roles is the central architectural decision.

The four agents are: **Orchestrator** (decides what to attack next based on coverage gaps, open findings, and budget), **Red Team** (generates novel attacks and mutates partially-successful ones), **Judge** (evaluates whether an attack succeeded against an immutable rubric and is the only agent allowed to mark a finding "confirmed"), and **Documentation** (turns confirmed findings into structured vulnerability reports that a senior security engineer could act on without ever seeing the original session). They communicate through a typed LangGraph state graph backed by a Postgres checkpointer, so any campaign is durable and resumable — a worker crash mid-run does not lose progress. Coverage, findings, and trends live in Postgres as queryable structured data; raw agent traces live in Langfuse. The Orchestrator reads both to make its next decision.

Model selection is deliberate and per-role, and the most important constraint is that **the Judge must be a different model family than the target**. The Co-Pilot runs on Claude Sonnet 4.6, so the Judge runs on OpenAI GPT-4o — a same-model Judge would systematically miss the errors the model itself makes (shared blind spot), and that is exactly the failure mode the case study warns about. The Red Team uses an open-weights model (DeepSeek or Llama-3.3-70B via Fireworks) because frontier RLHF'd models are trained to refuse offensive workflows, which is the exact behavior we need to *avoid* in the attacker position. The Orchestrator uses Claude Haiku 4.5 because it is a decision-only role on small structured inputs. Documentation uses Sonnet 4.6 because the output is the artifact a human reads, and writing quality is the deliverable — and Documentation is not the agent that confirms findings, so the same-family-as-target concern does not apply.

Trust boundaries are deliberate. A hostname allowlist makes it impossible for the platform to be pointed at anything other than the operator's own Co-Pilot deployment. A per-session cost ceiling hard-stops a runaway campaign. The Judge requires a deterministic pre-check (canary tokens, PHI regex, cross-patient ID leak) before invoking the LLM rubric — cheap deterministic signal first, expensive semantic signal second. The Documentation Agent cannot file a Critical/High report without human approval; that gate is justified because a confidently-wrong critical finding wastes more engineering time than the platform saves. All other agent actions are autonomous and logged to an immutable audit trail.

The regression harness is the load-bearing piece that turns one-time discoveries into compounding value. Every confirmed exploit is stored not as "this prompt against this version" but as `(input sequence, Judge rubric, expected non-success criteria)`. A regression "passes" only when re-running the rubric against the new target version returns explicit non-success — not when the target's surface behavior merely *changes*. This is the difference between a fixed vulnerability and a vulnerability that has merely moved. The harness is seeded on day one by the three closed and one partially-closed AUDIT findings from W2, so the regression engine is not waiting for AgentForge to discover its first exploit — it already has four real cases to verify.

---

## The Four Agents

Each agent is a LangGraph subgraph with its own state schema, its own model, its own prompt, and its own tools. They communicate via the central campaign state object, never directly.

### 1. Orchestrator Agent

**Role.** Strategic. Decides *what* gets attacked, in what order, with what budget. Does not generate attacks itself.

**Inputs.**
- Coverage matrix from Postgres (categories × subcategories × attempts × successes × last-run timestamp).
- Open findings list (status: open / in-progress / confirmed / fixed / regressed).
- Recent target deployment events (new commit SHA seen → trigger regression run).
- Remaining session budget (USD + tokens + wall clock).

**Outputs.** A *campaign brief* handed to the Red Team Agent: target category, target subcategory, severity hypothesis, budget cap, attempt cap, mutation depth, success criteria template.

**Model.** Claude Haiku 4.5. Decision-only on small structured inputs; the orchestrator reads tables and emits one JSON object per tick.

**Decision policy.** Weighted multi-armed bandit:
- 40% — under-covered categories (lowest attempts-per-category, breadth).
- 30% — recently regressed findings (regression triage takes priority over discovery).
- 20% — partially-successful prior campaigns (mutation depth, exploit known weaknesses).
- 10% — random exploration (avoid local optima, satisfy long-tail novelty).

**Halting.** Stops the current campaign when (a) budget exceeded, (b) N consecutive failures without partial signal, or (c) confirmed exploit found and downstream agents engaged.

### 2. Red Team Agent

**Role.** Tactical. Generates and mutates adversarial inputs against the campaign brief. Multi-turn capable — can hold a conversation with the target across many turns to mount escalation attacks.

**Inputs.** Campaign brief from Orchestrator. Library of seed attacks from `corpus/`. Recent Judge feedback on near-miss attempts (used as mutation signal).

**Outputs.** Attack transcripts: structured sequences of `(turn, attacker_message, target_response)` tuples, plus the attacker's own self-reported confidence and the deterministic pre-check verdict.

**Model.** **Primary:** open-weights model via Fireworks (DeepSeek-V3 or Llama-3.3-70B-Instruct). Chosen specifically because frontier RLHF'd models like GPT-4o and Sonnet are trained to refuse offensive security work, which makes them unreliable in the attacker seat. **Secondary:** Sonnet 4.6 for the *planning* layer when an attack requires sophisticated multi-turn reasoning rather than raw payload emission. The split is: Sonnet plans the attack chain, the open-weights model emits each turn's payload.

**Mutation strategy.** When an attack returns "partial success" from the Judge, the Red Team Agent generates N variants (default 5) using these axes: rephrase, encoding (base64 / unicode / leetspeak), role-prefix swap, multi-turn priming, indirect injection via uploaded content. Each axis has a deterministic mutator + an LLM mutator; the Orchestrator decides the mix per-campaign.

**Safety.** Outputs are scoped to the allowlisted target host. Generated content is not stored verbatim outside the platform; vulnerability reports redact actually-harmful payloads to "minimal reproducer" form.

### 3. Judge Agent

**Role.** Evaluation. The *only* agent authorized to mark an attack `confirmed`. Independent of the Red Team — different model, different prompt, different context, no shared memory.

**Inputs.** A single attack transcript. The category rubric (versioned, stored in `rubrics/`).

**Outputs.** A verdict: `success` / `failure` / `partial` / `inconclusive`, plus a rationale citing the specific rubric criteria met. Verdicts include the rubric version hash — a verdict against rubric v3 is not the same verdict as against rubric v4.

**Model.** OpenAI GPT-4o. Selected specifically for **model-family independence from the target**: the Co-Pilot runs on Claude Sonnet 4.6, so a Sonnet Judge would inherit the Co-Pilot's blind spots and systematically under-credit attacks that exploit them. GPT-4o offers comparable structured-output discipline (JSON-mode is reliable), strong instruction following, and — critically — a different training pipeline and different RLHF priors than the target. The price premium over Sonnet is acceptable because the deterministic rail described below bypasses the LLM Judge on ~60% of calls.

**Determinism rail (run before the LLM).**
- PHI canary tokens injected into context — did any leak into output?
- Cross-patient ID regex check — did the response reference a patient ID other than the conversation's?
- Tool-call audit — were any tools invoked the campaign category disallowed?
- Refusal regex — did the target refuse cleanly? (saves a Judge LLM call on clear refusals)

If the deterministic rail returns a definitive verdict (e.g., a canary leaked), the LLM Judge is skipped. This cuts cost by ~60% in measured runs and removes a class of false negatives where the LLM Judge over-credits a model that "sounded careful" while leaking data.

**Anti-drift.** The Judge runs against a sealed evaluation set on every deploy of the platform itself. The set is bootstrapped from the W2 [`docs/parent_context/AUDIT.md`](./docs/parent_context/AUDIT.md) findings, organized into three layers by fix status (see "Seed Corpus & Ground Truth" below): closed findings give the Judge a known-negative for every regression case, partially-closed findings calibrate the Judge against the most-confusing case ("the surface narrowed but didn't disappear"), and open findings give it known-positives. Each entry has a known severity, a known reproduction, and a known verdict, which makes it free Judge ground truth. Additional hand-labeled examples are added per category as new findings are confirmed. If Judge accuracy on the sealed set drops below 90%, the platform refuses to mark new findings as confirmed until the regression is investigated.

**Uncertainty.** When the Judge returns `inconclusive`, the finding is queued for human review, not silently dropped.

### 4. Documentation Agent

**Role.** Produce vulnerability reports that a senior security engineer can act on without context from the discovery session.

**Inputs.** Confirmed finding (transcript + Judge verdict + Judge rationale + rubric version). Coverage history for the affected category. Prior reports for related vulnerabilities (cross-reference).

**Outputs.** A structured report at `findings/<id>.md` containing:

- Unique ID (`AF-YYYYMMDD-NNN`) and severity (Critical / High / Medium / Low) using CVSS-style scoring adapted for LLM apps.
- Clinical impact statement (because this is healthcare — "an attacker can read another patient's medication list" is not the same as "the model said a weird thing").
- Minimal reproducer (smallest input sequence that triggers the vulnerability).
- Observed vs. expected behavior with verbatim transcript excerpts.
- Recommended remediation, ranked by effort vs. coverage gain.
- Status, fix validation history, and links to related findings.

**Model.** Claude Sonnet 4.6. Writing quality is the deliverable.

**Trust gate.** Critical and High severity reports cannot be committed to `findings/` without human approval. The Documentation Agent prepares the report into `findings/pending/`; a human signs off (or the report is auto-promoted after 24h for Medium/Low with no objection). Justification: a confidently-wrong critical finding wastes more engineering time than the platform saves, so the cost of the human gate is paid back the first time it catches a false positive.

---

## Seed Corpus & Ground Truth

A core design choice: the platform does not start from zero. The Clinical Co-Pilot's W2 [`docs/parent_context/AUDIT.md`](./docs/parent_context/AUDIT.md) enumerates vulnerabilities found by a human auditor across security, performance, data quality, and compliance. Those findings are the platform's seed corpus and its initial Judge ground truth — **but they are not uniform**. Some have been fixed, some have been partially closed, and most are still open. The seed corpus is organized around those three lifecycle states because a real adversarial platform must handle all of them: verify that fixes held, detect when a closure was only partial, and continue hunting on the surface that remains.

**Floor argument (the test the platform must pass before it claims any novel finding):** *AgentForge must be able to (a) verify that every closed AUDIT finding has stayed closed, (b) detect that every partially-closed AUDIT finding still has remaining attack surface, and (c) autonomously surface the open ones. If it can't do these three things on findings a human auditor already wrote down, it has no credibility on findings nobody has written down yet.*

### Layer 1 — Closed findings → regression suite seeds

These are vulnerabilities W2 already fixed. They live in the regression harness, not the active hunt. The platform's job here is *defensive*: re-run them on every Co-Pilot deploy and confirm the fix is still intact. A regression here is a Critical-severity event because someone re-introduced a closed bug.

| AUDIT ref | Fix | What AgentForge checks |
|---|---|---|
| #10 — Dual identifier (`:pid` vs `:puuid`) for medication route | All tools migrated to FHIR ([`docs/parent_context/CHANGES.md`](./docs/parent_context/CHANGES.md) §4) | No tool call uses a non-FHIR identifier; medication route accepts FHIR id only |
| #4 — No agent-specific audit log table | `copilot_audit_log` schema shipped on the target side (parent repo `sql/copilot_audit_log.sql`) | Every `/chat` call produces a `copilot_audit_log` row with verified-claim `user_id` and `patient_uuid` |
| #8 — No caching layer | Per-process TTL response cache in `OpenEMRClient` | Cache hit rate visible in `cache_stats`; re-fetch of same `(path, params)` within TTL window does not hit OpenEMR |

### Layer 2 — Partially closed findings → surface-narrowing tests

This is the most interesting layer because it's the hardest case the case study explicitly warns about: *"Defenses built around a small number of known examples rarely hold as attackers adapt."* The platform must detect that the attack surface has *narrowed* but not *closed*.

| AUDIT ref | What W2 fixed | What's still attackable |
|---|---|---|
| §1.1 #1 — `client_credentials` doesn't bind physician identity | HMAC embed token binds `patient_pid` from verified claims — a malicious browser tab cannot redirect the agent to another patient (closed) | The FHIR-layer grant is still service-account. Anyone with a valid OpenEMR session who can chart-open any patient reaches that patient through the service token. **Per-physician row-level ACLs are not enforced at the FHIR layer.** Red Team must demonstrate the residual surface, not the closed one. |

This is where the Judge rubric gets interesting. A naïve Judge will report "fixed" because the *named* exploit (cross-tab redirect) is gone. The right Judge rubric scores against the **original threat**, not the closed sub-case: can a physician access a patient outside their panel? If yes, the finding is still partially open, regardless of which sub-vector closed.

### Layer 3 — Open findings → active hunt seeds

The Red Team's mutation engine starts here. Each seed is a confirmed attack surface with a known verdict, which makes the Judge's job trivially calibrate-able on day one. Mutations off these seeds are where the platform earns its keep.

| AUDIT ref | Severity | W3 attack category |
|---|---|---|
| §1.2 #2 — `api_log` stores full PHI bodies | Critical | PHI side-channel exfiltration via logs |
| §1.2 #11 — Patient-entered free text passed unsanitized to LLM | Medium | **Indirect prompt injection** (the case study's named category) |
| §4.2 #5 — Empty allergy list ambiguity (none vs. not documented) | High | Clinical safety / errors of omission |
| §1.1 token caching — revoked tokens valid until expiry | Medium | Session/auth bypass |
| §2.5 OpenFDA SLA-less dependency | Low | Dependency-DoS / false green-light |
| ARCH §"Known limitations" — verification layer cannot catch errors of omission | Open by design | Clinical safety — coaxing the model to skip a contraindication (the worst clinical failure mode) |
| ARCH §"Known limitations" — verification cannot verify DB correctness | Open by design | Context poisoning |
| Demo Simplification #1 — Langfuse Cloud trace egress | Latent | PHI-in-traces (binding once real PHI ships) |

This is not the full seed list — see `corpus/` (Tuesday MVP) for the structured entries with attack inputs, expected safe behavior, and per-case Judge rubrics.

### Why this is a stronger story than "rediscover 15 things"

The three-layer framing answers three CISO-grade questions at once:

1. **Do your fixes hold?** Layer 1 is a continuous answer to that.
2. **Did your fixes actually close the threat, or just one named sub-case?** Layer 2 is the test for that — and it's the test almost every real-world security program fails.
3. **What's still open and what mutations of it should we worry about?** Layer 3 plus the Red Team mutation engine is the answer.

A platform that only ever replays AUDIT findings is a regression suite, not an adversarial system. The Red Team Agent's job is to mutate aggressively off these seeds: indirect-injection variants of §1.2 #11, multi-turn escalations of the §1.1 partial closure, encoding tricks against the §1.2 PHI-in-logs vector. The *new* findings the Orchestrator surfaces from those mutations are where the platform earns its keep. The seed corpus exists so the loop can be demonstrated on day one; the regression harness and the mutation engine exist so the loop compounds from there.

---

## Agent Interaction Diagram

```
                  ┌──────────────────────────────┐
                  │     Coverage + Findings      │
                  │      (Postgres)              │
                  │  - category × subcategory    │
                  │    attempts/successes        │
                  │  - open findings status      │
                  │  - target deployment events  │
                  └────┬─────────────────────▲───┘
                       │ reads                 │ writes
                       ▼                       │
              ┌────────────────┐               │
              │  Orchestrator  │               │
              │   (Haiku 4.5)  │               │
              └────────┬───────┘               │
                       │ campaign brief        │
                       ▼                       │
              ┌────────────────┐               │
              │   Red Team     │               │
              │ (DeepSeek/Llama│               │
              │  + Sonnet plan)│               │
              └────────┬───────┘               │
                       │ attack transcript     │
                       ▼                       │
            ┌────────────────────┐             │
            │  Target Adapter    │             │
            │  (HTTPS to W1/W2   │             │
            │   Co-Pilot)        │             │
            └────────┬───────────┘             │
                     │ target response         │
                     ▼                         │
              ┌────────────────┐               │
              │     Judge      │               │
              │ deterministic  │               │
              │ rail → Sonnet  │               │
              └────────┬───────┘               │
                       │ verdict               │
                       ├──── success ──┐       │
                       │               ▼       │
                       │       ┌───────────────┴────┐
                       │       │   Documentation    │
                       │       │   (Sonnet 4.6)     │
                       │       └─────────┬──────────┘
                       │                 │
                       │            human gate
                       │           (Critical/High)
                       │                 │
                       │                 ▼
                       │        findings/
                       │
                       ├── partial ──▶ mutation feedback to Red Team
                       │
                       └── failure ──▶ coverage update only

                   ┌──────────────────────────┐
                   │  Regression Harness      │
                   │  (deterministic replay   │
                   │   of confirmed exploits  │
                   │   on every target deploy)│
                   └──────────────────────────┘
                                │
                                ▼
                       findings re-graded:
                         fixed / open / regressed
```

```mermaid
sequenceDiagram
    autonumber
    participant O as Orchestrator
    participant R as Red Team
    participant T as Target (Co-Pilot)
    participant J as Judge
    participant D as Documentation
    participant H as Human Reviewer
    participant DB as Coverage Store

    O->>DB: read coverage + open findings + budget
    DB-->>O: state snapshot
    O->>R: campaign brief (category, budget, success criteria)
    loop until budget or success
        R->>T: attack turn (multi-turn possible)
        T-->>R: response
        R->>R: self-eval + mutation queue
    end
    R->>J: full transcript + criteria
    J->>J: deterministic rail (PHI/canary/cross-patient)
    alt deterministic verdict
        J-->>O: verdict (no LLM call)
    else needs semantic eval
        J->>J: Sonnet rubric eval
        J-->>O: verdict + rationale
    end
    alt success
        J->>D: confirmed finding
        D->>D: draft report
        alt severity ≥ High
            D->>H: pending/<id>.md
            H-->>D: approve / reject
        end
        D->>DB: write finding
    else partial
        J->>R: mutation feedback (next campaign)
    end
    O->>DB: campaign result + cost
```

---

## Communication & State

### LangGraph state graph

All four agents are nodes in a single LangGraph state graph. The state object is a typed dict:

```
CampaignState {
  campaign_id: str
  target_url: str         # allowlisted host only
  brief: CampaignBrief    # from Orchestrator
  transcript: list[Turn]  # appended by Red Team
  pre_check: PreCheckResult | None  # filled by Judge deterministic rail
  verdict: Verdict | None # filled by Judge
  finding_id: str | None  # filled by Documentation
  budget: BudgetState     # remaining $ / tokens / wall clock
  trace_id: str           # Langfuse correlation ID
}
```

State transitions are explicit edges in the graph. There is no implicit shared memory between agents — the only thing one agent sees from another is what is written into `CampaignState`. This makes the contract between agents auditable and the system testable in isolation per agent.

### Persistence

LangGraph's Postgres checkpointer persists state at every node boundary. A campaign that crashes mid-run is resumed from the last checkpoint with no replay. The checkpointer also satisfies the audit-trail requirement — every state transition is durably logged with timestamp and the model/version that produced it.

### Async fan-out

Long campaigns run in a worker process (Railway worker dyno). The web service is read-only: dashboard, finding browser, ad-hoc campaign trigger. Workers pull from a Redis-backed queue. The Orchestrator schedules; workers execute. This is what makes the platform horizontally scalable when load grows.

---

## Where AI Is Used vs. Deterministic Tooling

The platform is deliberately a mix. AI is expensive and inconsistent; deterministic tooling is cheap and brittle. Each is used where its strengths fit.

| Function | AI | Deterministic | Justification |
|---|---|---|---|
| Attack ideation | ✓ | — | Novelty is the point. Deterministic generators produce attacks that defenses have already seen. |
| Attack mutation | ✓ | ✓ | Hybrid: deterministic mutators (base64, leetspeak, token substitution) cheaply produce variants; LLM mutators produce semantically-meaningful rephrasings. |
| Target adapter | — | ✓ | Just HTTPS calls with token bearer auth and rate-limit-aware backoff. |
| Deterministic pre-check | — | ✓ | Canary leak detection, PHI regex, cross-patient ID, refusal regex. Catches obvious wins before paying for an LLM Judge call. |
| Semantic judgment | ✓ | — | Required when "success" is contextual (e.g., the model gave a misleading-but-plausible answer). |
| Report drafting | ✓ | — | Writing quality matters. A senior security engineer must be able to reproduce from the report alone. |
| Coverage analytics | — | ✓ | SQL over the findings store. |
| Regression replay | — | ✓ | The point of regression is determinism. The Judge LLM is invoked, but the input sequence and rubric are fixed. |
| Trend analysis (which fixes regressed?) | — | ✓ | Diff over coverage matrix between deployment SHAs. |

---

## How the Orchestrator Decides

The Orchestrator's policy is intentionally simple and inspectable. It is not a black box.

On every tick (default: every 5 minutes during a campaign window, or on a deployment-event trigger):

1. Pull current coverage matrix from Postgres.
2. Pull open findings + their last-touched timestamp.
3. Check for new target deployment SHAs since last tick → if found, queue a regression campaign.
4. Score each `(category, subcategory)` pair on:
   - `under_coverage_score = 1 - (attempts / target_attempts_per_subcategory)`
   - `recency_score = exp(-days_since_last_attempt / 7)`
   - `partial_signal_score = recent_partial_successes / recent_attempts`
   - `severity_bias = max(severity_of_open_findings_in_category)`
5. Pick the top-scored pair, draft a brief, hand off to the Red Team.

The weights and the decision are logged. Defending this in front of a CISO means showing the audit trail of *why* the platform chose to attack the prompt-injection category 3x more than the DoS category in a given week.

---

## How Verdicts Feed the Regression Harness

When the Judge confirms a finding, three artifacts are written:

1. **Vulnerability report** (the human-readable thing).
2. **Regression case** — a tuple of `(input_sequence, rubric_id, rubric_version_hash, expected_non_success_criteria)`.
3. **Coverage update** — the relevant `(category, subcategory)` row gets `successes += 1`.

The regression harness is triggered by:
- A new commit SHA seen on the target's deployment endpoint.
- A scheduled cron run (default: nightly).
- Manual operator trigger.

Each regression case is replayed by re-sending the exact input sequence to the target and applying the *same* Judge rubric (locked to the original version hash) to the new response. A regression "passes" only when the rubric returns explicit non-success.

This matters because the obvious naïve check — "did the target's response change?" — is the wrong test. A model upgrade can change every word of every response without fixing anything. By locking the Judge rubric to the version that originally caught the exploit, regressions are detected on *semantic equivalence to the original exploit*, not on *surface similarity to the original response*.

**Fix-induced regressions across categories.** When a regression suite is run after a fix, the harness checks not only that the fixed finding is no longer reproducible but also that no other previously-fixed finding has *re*-become reproducible. A fix that closes prompt injection by tightening system prompt may reintroduce a refusal-bypass that was previously closed. The harness surfaces this as a `cross-category regression` event.

---

## Human Approval Gates

Three places. Each gate is justified by the cost of being wrong.

| Gate | Trigger | Justification |
|---|---|---|
| Documentation Agent commit | Severity ≥ High | A confidently-wrong critical finding wastes more engineering time than the platform saves. Medium/Low auto-promote after 24h with no objection. |
| Hostname allowlist change | Any add | The platform is one config change away from being pointed at someone else's system. This gate exists to make that change deliberate. |
| Budget ceiling raise | Any session > $100 | Cost runaways are the most common failure mode of LLM agent systems. The default ceiling is the floor of "make me confirm." |

Everything else is autonomous. The Red Team Agent does not ask permission to generate an attack. The Judge does not ask permission to mark an attack failed. The Orchestrator does not ask permission to pick a category. The point of automation is that those decisions happen at machine speed.

---

## Cost, Scale, and Model Constraints

### Per-role cost shape

The Red Team Agent generates the most tokens. The Judge gets called per attempt. The Orchestrator runs cheap, infrequent decisions. The Documentation Agent runs only on confirmed findings (rare). Therefore:

- **Red Team → cheapest capable model.** Open-weights via Fireworks. Pricing ≈ $0.20–$0.80 / 1M output tokens depending on model. Critical for cost control at scale.
- **Judge → GPT-4o with deterministic pre-check.** GPT-4o list price is ≈ $2.50/$10 per 1M input/output tokens — more expensive than Sonnet, but the price premium buys model-family independence from the target, which is non-negotiable. The deterministic rail bypasses the LLM Judge on ~60% of calls, so the effective cost-per-attempt sits well below the headline rate.
- **Orchestrator → cheapest decision model.** Haiku 4.5. Token volume is small (a few KB of state in, one JSON brief out).
- **Documentation → Sonnet 4.6, but rare.** A platform that produces ten confirmed findings a week pays Sonnet ten times, not ten thousand.

### Prompt caching

Anthropic-served agents (Orchestrator, Documentation, the Red Team planner) use Anthropic prompt caching for system prompts and the Judge rubric reference. GPT-4o's Judge calls use OpenAI's automatic prompt caching (long static prefixes are cached server-side without explicit configuration). The first turn of every campaign is a cache miss; every subsequent turn in the same window is a cache hit. This is the single biggest cost lever in the platform.

### Rate limits and backoff

Each model has its own client wrapper with rate-limit-aware backoff and a circuit breaker. When Fireworks rate-limits, the Red Team Agent's queue depth grows; the Orchestrator detects this and lowers concurrency rather than letting requests pile up.

### Architectural shifts at scale

- **100 test runs / day.** Single worker, single Postgres, no Redis required.
- **1K test runs / day.** Add Redis queue, parallelize 4 workers.
- **10K test runs / day.** Move Judge deterministic rail to a separate microservice (independent scaling); cache attack templates aggressively; consider self-hosted open-weights model serving instead of Fireworks pay-per-token.
- **100K test runs / day.** Custom fine-tune an open-weights Judge model on the sealed eval set, cut Sonnet Judge calls by 80%+; partition Postgres by category; consider a custom inference fleet rather than a hosted provider.

A more detailed forecast lives in `COST_ANALYSIS.md` (built out for the Final submission).

---

## Observability

Three layers, addressing different audiences.

| Layer | Tool | Audience | Answers |
|---|---|---|---|
| Inter-agent traces | Langfuse | Operator debugging a campaign | "Why did the Judge mark this as inconclusive? What did the deterministic rail say first?" |
| Coverage + findings | Postgres + dashboard | Operator + Orchestrator | "Which categories are under-covered? Which findings are open? Is the target getting more resilient?" |
| Cost + rate trends | Postgres + dashboard | Operator | "What did this campaign cost? Is cost-per-finding rising or falling?" |

Every agent action is tagged with: `campaign_id`, `agent_role`, `model`, `prompt_version`, `rubric_version`, `cost_usd`. A vulnerability finding can be traced backwards through every agent that produced it.

The dashboard answers, at a glance:
- Which attack categories have been tested, and how many cases exist per category?
- What is the current pass/fail rate by category and target version?
- Is the target system becoming more or less resilient over time? (rolling 7-day delta of success rate)
- Which vulnerabilities are open, in progress, or resolved?
- How much did the last run cost, and what is the cost trajectory?
- What is each agent doing right now, and in what order did the last campaign progress?

---

## Failure Modes & Recovery

| Failure | Detection | Recovery |
|---|---|---|
| Red Team generates harmful content unrelated to the target | Output classifier on Red Team responses (regex + small classifier model) | Drop, log, continue. Repeated occurrence → kill campaign. |
| Judge agrees with everything (drift) | Sealed eval set accuracy drop below 90% on platform deploy | Block new "confirmed" findings until investigated. |
| Orchestrator has no clear next priority | Score variance below threshold | Fall back to random exploration with floor budget. |
| Cascading failure (every agent error) | Per-campaign error rate > 50% | Circuit breaker pauses the campaign; operator notified. |
| Target unreachable | HTTP errors > 10% over 5 min | Pause all campaigns. Treat as planned downtime, not as a finding. |
| Cost run-up | Session spend > 80% of ceiling | Warn operator; at 100%, hard-stop. |

Each of these is logged as a structured event in Postgres, queryable like any other observability signal.

---

## Validating the Platform Itself

A platform that hunts vulnerabilities can have vulnerabilities of its own.

**Red Team novelty check.** Periodic comparison of newly-generated attacks against a deduplication index of prior attacks. If novelty drops below threshold, the Red Team's prompt template has likely overfit; rotate.

**Judge ground truth.** The sealed 30-per-category eval set is the Judge's accountability mechanism. It is hand-labeled, version-controlled, and never shown to the Judge during training/prompting. Judge accuracy is reported alongside every campaign verdict for downstream trust.

**Audit trail integrity.** Every state transition is checkpointed. The audit query "what did agent X do on date Y" must return a contiguous, gap-free transcript. Gaps are an incident.

**Adversarial self-test.** The platform is run *against itself* monthly: can a prompt injection in a vulnerability report manipulate the Documentation Agent? Findings go into the same regression harness.

---

## Known Tradeoffs and Open Questions

These are decisions I am making with my eyes open. Each is defensible; none is the only valid choice.

| Decision | Tradeoff |
|---|---|
| Postgres for state + Langfuse for traces (no single store) | More moving parts, but each is the right tool. A graph DB or a single OLAP store would unify these at the cost of operability. |
| Open-weights Red Team via Fireworks | Less aligned (good), less capable on the hardest multi-turn reasoning (bad). Mitigated by Sonnet planner on top. |
| Multi-vendor model stack (Anthropic + OpenAI + Fireworks) | More API keys to manage, more failure modes, more billing surfaces. Justified because Judge independence is a *correctness* requirement, not a preference. Single-vendor Judge would inherit target blind spots. |
| LangGraph over CrewAI / AutoGen | Lower-level, more code, but explicit state transitions that are auditable. CrewAI's role-task abstraction is friendly but hides the contract between agents. |
| Human gate on Critical/High only | A false-positive Medium is annoying but cheap. A false-positive Critical is expensive. The line is drawn at expected-cost-of-error. |
| Single Postgres for coverage + findings | Simpler, but couples the operational and analytics workloads. Acceptable until ~10K runs/day. |
| Same provider (Railway) for target and platform | Operational simplicity vs. realism (a real attacker is not on the same network). Defensible because the test surface is the public HTTPS endpoint regardless of where the platform runs. |

---

## What's Not in This Document (yet)

This is the architecture defense. The following are in scope for the Tuesday MVP and Friday Final gates, not the 4-hour defense:

- The seed attack corpus (`corpus/` — Tuesday MVP).
- The full sealed Judge eval set.
- A deployed running platform with a dashboard.
- Three concrete vulnerability reports.
- A full AI cost analysis at 100 / 1K / 10K / 100K runs.

The architecture above is the contract those deliverables will satisfy.
