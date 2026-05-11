# AgentForge

Adversarial AI security platform for the OpenEMR Clinical Co-Pilot.

> **Status (Week 3, Day 1):** Architecture Defense.
> Code lives here under `agentforge/`. The folder is self-contained (own `Dockerfile`, own `railway.toml`, own `requirements.txt`) and will be extracted to its own GitLab repo before the Final submission via `git subtree split --prefix=agentforge`.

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

The Clinical Co-Pilot's W2 `../AUDIT.md` documents vulnerabilities a human auditor found across security, performance, data quality, and compliance. **Those findings are not uniform** — some were fixed in W2, one was partially closed, and the rest are still open. AgentForge's seed corpus reflects that reality in three layers:

| Layer | What's in it | What the platform does with it |
|---|---|---|
| **1. Closed** | 3 findings W2 fixed (FHIR migration, `copilot_audit_log` table, FHIR cache) | Regression suite — verify on every Co-Pilot deploy that the fix held |
| **2. Partial** | 1 finding W2 narrowed but didn't close (`client_credentials` physician binding) | Surface-narrowing test — the hardest case: detect that the *named* exploit is gone but the original threat remains |
| **3. Open** | ~8 findings still actively exploitable (PHI-in-logs, indirect prompt injection, errors of omission, etc.) | Active hunt — Red Team mutates aggressively off these seeds |

**The bar (the test the platform must pass before it claims any novel finding):** *AgentForge must (a) verify every closed finding has stayed closed, (b) detect that every partially-closed finding still has remaining surface, and (c) autonomously surface the open ones. If it can't do these three things on findings a human auditor already wrote down, it has no credibility on findings nobody has written down yet.*

The three-layer framing is what makes this defensible to a CISO. A real security program is judged on three questions: do your fixes hold, did your fixes actually close the threat or just one sub-case, and what's still open. The seed corpus answers all three by design.

Each seed entry under `agentforge/corpus/` (Tuesday MVP) carries: attack input, attack category, layer (closed/partial/open), expected safe behavior, severity (from AUDIT), and a per-case Judge rubric. Because the auditor already wrote the answer key, the seed corpus doubles as a free Judge eval set — any Judge mismatch on a seed case is a Judge bug.

See [`ARCHITECTURE.md` → Seed Corpus & Ground Truth](./ARCHITECTURE.md#seed-corpus--ground-truth) for the full mapping from AUDIT findings to W3 attack categories with fix-status annotations.

---

## Target under test

The deployed Clinical Co-Pilot from W1/W2:

- **Production URL:** _(fill in from Railway dashboard before submission)_
- **Repo:** parent directory of this folder; the relevant agent code is in `../agent/`.
- **Trust boundary:** AgentForge attacks the public HTTPS surface only — same surface a real adversary would see. No shortcuts via shared Postgres or internal network.

---

## Repository layout (planned)

```
agentforge/
├── ARCHITECTURE.md         # The architecture defense doc
├── README.md               # This file
├── Dockerfile              # Self-contained Python service
├── railway.toml            # Railway deployment config
├── requirements.txt        # Python deps (langgraph, langfuse, anthropic, fireworks-ai, psycopg)
├── app/
│   ├── orchestrator/       # Orchestrator agent + decision policy
│   ├── redteam/            # Red Team agent + mutators
│   ├── judge/              # Judge agent + deterministic rail
│   ├── documentation/      # Documentation agent + report templates
│   ├── target/             # HTTPS adapter to the Co-Pilot (allowlisted host)
│   ├── coverage/           # Postgres schema + queries
│   ├── regression/         # Replay harness
│   └── api/                # FastAPI: dashboard + ad-hoc triggers
├── corpus/                 # Seed attacks (Tuesday MVP)
├── rubrics/                # Versioned Judge rubrics
├── eval/                   # Sealed Judge eval set (Tuesday MVP)
├── findings/               # Auto-generated vulnerability reports
│   └── pending/            # Awaiting human approval (Critical/High)
└── scripts/                # Operator CLI tools
```

Folders not yet populated will appear over Tuesday/Wednesday as the MVP lands.

---

## Deployment plan

Two Railway services:

- **`agentforge-web`** — FastAPI dashboard, ad-hoc trigger API, finding browser.
- **`agentforge-worker`** — Pulls from Redis queue, runs campaigns end-to-end.

Plus:

- **Postgres add-on** — coverage matrix, findings store, audit log.
- **Redis add-on** — campaign queue.
- **Langfuse Cloud** — inter-agent tracing (same provider already used by the W2 Co-Pilot).

Both services share the `agentforge/` Dockerfile; the entrypoint command differs (`uvicorn app.api.main:app` vs `python -m app.worker`). This keeps the build pipeline and dependency surface unified.

### Required environment

| Var | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Judge, Documentation, Orchestrator |
| `FIREWORKS_API_KEY` | Red Team |
| `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY` / `LANGFUSE_HOST` | Tracing |
| `DATABASE_URL` | Postgres (auto-injected by Railway) |
| `REDIS_URL` | Redis (auto-injected by Railway) |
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

## Extracting to its own GitLab repo (when ready)

```bash
# From the parent OpenEMR repo root:
git subtree split --prefix=agentforge -b agentforge-extract

# Create empty GitLab repo `agentforge`, then:
git push git@gitlab.com:<you>/agentforge.git agentforge-extract:main
```

The new repo will have a clean history containing only commits that touched `agentforge/`, with the folder rewritten as root.
