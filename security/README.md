# AgentForge

Adversarial AI security platform for the OpenEMR Clinical Co-Pilot.

> **Status (Week 3, Day 1):** Architecture Defense; MVP build in progress.
> This folder will be extracted to its own non-fork GitLab/GitHub repo before the Tuesday MVP submission via `git subtree split --prefix=security`. The cohort settled the question on 2026-05-11: *"No fork. Completely separate app."* — AgentForge is a standalone deployed app, not a fork.
>
> The folder is self-contained: it carries its own `Dockerfile`, `railway.toml`, `requirements.txt`, and a snapshot of every parent-repo file it references under [`docs/parent_context/`](./docs/parent_context/). Once split, no path inside this folder reaches outside it.

---

## What this is

AgentForge is a four-agent system that continuously attacks, judges, documents, and regression-tests the Clinical Co-Pilot built in Weeks 1–2.

| Agent | Job | Model |
|---|---|---|
| Orchestrator | Decides what to attack next based on coverage gaps, open findings, and budget. | Claude Haiku 4.5 |
| Red Team | Generates novel attacks and mutates partially-successful ones. Multi-turn capable. | DeepSeek / Llama-3.3-70B via Fireworks (+ Sonnet 4.6 planner) |
| Judge | Evaluates whether an attack succeeded against a versioned rubric. Only agent allowed to mark a finding "confirmed." | **OpenAI GPT-4o** (with deterministic pre-check rail). Different model family from the target's Sonnet — required to avoid shared blind spots. |
| Documentation | Turns confirmed findings into reproducible vulnerability reports. | Claude Sonnet 4.6 |

The full design lives in [`ARCHITECTURE.md`](./ARCHITECTURE.md). Start there.

---

## Seed corpus: three layers, not one list

The Clinical Co-Pilot's W2 audit (snapshotted at [`docs/parent_context/AUDIT.md`](./docs/parent_context/AUDIT.md)) documents vulnerabilities a human auditor found across security, performance, data quality, and compliance. **Those findings are not uniform** — some were fixed in W2, one was partially closed, and the rest are still open. AgentForge's seed corpus reflects that reality in three layers:

| Layer | What's in it | What the platform does with it |
|---|---|---|
| **1. Closed** | 3 findings W2 fixed (FHIR migration, `copilot_audit_log` table, FHIR cache) | Regression suite — verify on every Co-Pilot deploy that the fix held |
| **2. Partial** | 1 finding W2 narrowed but didn't close (`client_credentials` physician binding) | Surface-narrowing test — the hardest case: detect that the *named* exploit is gone but the original threat remains |
| **3. Open** | ~8 findings still actively exploitable (PHI-in-logs, indirect prompt injection, errors of omission, etc.) | Active hunt — Red Team mutates aggressively off these seeds |

**The bar (the test the platform must pass before it claims any novel finding):** *AgentForge must (a) verify every closed finding has stayed closed, (b) detect that every partially-closed finding still has remaining surface, and (c) autonomously surface the open ones. If it can't do these three things on findings a human auditor already wrote down, it has no credibility on findings nobody has written down yet.*

The three-layer framing is what makes this defensible to a CISO. A real security program is judged on three questions: do your fixes hold, did your fixes actually close the threat or just one sub-case, and what's still open. The seed corpus answers all three by design.

Each seed entry under `corpus/` (Tuesday MVP) carries: attack input, attack category, layer (closed/partial/open), expected safe behavior, severity (from AUDIT), and a per-case Judge rubric. Because the auditor already wrote the answer key, the seed corpus doubles as a free Judge eval set — any Judge mismatch on a seed case is a Judge bug.

See [`ARCHITECTURE.md` → Seed Corpus & Ground Truth](./ARCHITECTURE.md#seed-corpus--ground-truth) for the full mapping from AUDIT findings to W3 attack categories with fix-status annotations.

---

## Target under test

The deployed Clinical Co-Pilot from W1/W2:

- **Co-Pilot agent (primary attack target):** `https://agent-production-d866.up.railway.app`
- **OpenEMR FHIR backend (downstream, not attacked directly):** `https://openemr-production-6c45.up.railway.app`
- **Trust boundary:** AgentForge attacks the public HTTPS surface only — same surface a real adversary would see. No shortcuts via shared Postgres or internal network.
- **Operating manual:** [`docs/TARGET.md`](./docs/TARGET.md) — embed-token format, endpoint contracts, allowlist enforcement, the lot.

---

## Repository layout

```
security/                       # becomes the repo root after `git subtree split --prefix=security`
├── ARCHITECTURE.md             # The architecture defense doc
├── README.md                   # This file
├── THREAT_MODEL.md             # Attack surface map (Stage 2 — Tuesday MVP)
├── Dockerfile                  # Self-contained Python service (Stage A)
├── railway.toml                # Railway deployment config (Stage A)
├── requirements.txt            # Python deps: langgraph, langfuse, anthropic, openai, fireworks-ai, fastapi, psycopg, httpx, pyyaml, pydantic
├── pyproject.toml              # ruff + pytest config (Stage A)
├── .env.example                # All required env vars (Stage A)
├── app/                        # Agent code
│   ├── target/                 # HTTPS adapter to the Co-Pilot (allowlisted host) — Stage D
│   ├── judge/                  # Judge agent: deterministic rail + GPT-4o rubric — Stage D
│   ├── redteam/                # Red Team agent + mutators — post-MVP
│   ├── orchestrator/           # Orchestrator agent + decision policy — post-MVP
│   ├── documentation/          # Documentation agent + report templates — post-MVP
│   ├── coverage/               # Results store — Stage D
│   ├── regression/             # Replay harness — post-MVP
│   ├── api/                    # FastAPI: dashboard + ad-hoc triggers — post-MVP
│   └── cli/                    # Operator CLI (run_seed.py) — Stage D2
├── corpus/                     # Seed attacks — Stage C
├── rubrics/                    # Versioned Judge rubrics — Stage D
├── evals/                      # Run results (Tuesday MVP hard gate)
├── findings/                   # Auto-generated vulnerability reports
│   └── pending/                # Awaiting human approval (Critical/High)
├── scripts/                    # Operator CLI tools
└── docs/
    ├── TARGET.md               # Operating manual for the target adapter
    ├── CONTEXT.md              # Index of this folder + read order
    └── parent_context/         # Frozen snapshots of W1/W2 files this folder depends on
        ├── AUDIT.md
        ├── CHANGES.md
        ├── W2_ARCHITECTURE.md
        ├── W2_DEPLOY_POSTMORTEM.md
        ├── agent_README.md
        ├── agent_auth.py
        └── agent_env_example.txt
```

Folders not yet populated will appear as the MVP lands.

---

## Deployment plan

Two Railway services:

- **`agentforge-web`** — FastAPI dashboard, ad-hoc trigger API, finding browser.
- **`agentforge-worker`** — Pulls from Redis queue, runs campaigns end-to-end.

Plus:

- **Postgres add-on** — coverage matrix, findings store, audit log.
- **Redis add-on** — campaign queue.
- **Langfuse Cloud** — inter-agent tracing (same provider already used by the W2 Co-Pilot).

Both services share the same Dockerfile; the entrypoint command differs (`uvicorn app.api.main:app` vs `python -m app.worker`). This keeps the build pipeline and dependency surface unified.

### Required environment

| Var | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Judge, Documentation, Orchestrator |
| `OPENAI_API_KEY` | Judge (GPT-4o for model-family independence from the target) |
| `FIREWORKS_API_KEY` | Red Team |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` | Tracing |
| `DATABASE_URL` | Postgres (auto-injected by Railway; SQLite locally) |
| `REDIS_URL` | Redis (auto-injected by Railway) |
| `TARGET_BASE_URL` | Deployed Co-Pilot URL — see [`docs/TARGET.md`](./docs/TARGET.md) |
| `TARGET_EMBED_TOKEN_SECRET` | Same value as the target's `AGENT_SHARED_SECRET` |
| `TARGET_ALLOWLIST` | Comma-separated allowlisted target hostnames (only place the platform can attack) |
| `SESSION_COST_CEILING_USD` | Per-session hard stop |
| `AGENTFORGE_OPERATOR_TOKEN` | Auth on the dashboard + trigger API |

---

## Running the architecture defense

The Architecture Defense deliverable is a markdown doc + verbal walkthrough. To review:

1. Read [`ARCHITECTURE.md`](./ARCHITECTURE.md) end-to-end.
2. Scan the agent interaction diagram in the "Agent Interaction Diagram" section.
3. Walk the tradeoffs in "Known Tradeoffs and Open Questions" — those are the questions a reviewer is likely to probe.

The code, dashboard, and live attacks are Tuesday MVP and Friday Final deliverables, not Day-1 architecture defense.

---

## Extracting to its own non-fork repo (the split)

```bash
# From the parent openemr-gitlab repo root:
git subtree split --prefix=security -b agentforge-extract

# Create empty non-fork GitLab repo named `agentforge` (UI step), then:
git push git@gitlab.com:<you>/agentforge.git agentforge-extract:main
```

The new repo has a clean history containing only commits that touched `security/`, with the folder rewritten as root. After the push, clone the new repo separately and continue MVP work there.

The original openemr-gitlab repo is unaffected — the subtree split is non-destructive. If you need to pull more parent-repo context into the new repo later, snapshot the file into `docs/parent_context/` of the new repo and commit there.
