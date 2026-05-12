# Context — How AgentForge stands alone

AgentForge ships as a brand-new standalone repo. The Clinical Co-Pilot it attacks lives in a different repo (a fork of OpenEMR built across Gauntlet Weeks 1–2). This folder is the **frozen context** AgentForge needs to make sense without ever reaching across to the parent repo. Everything you might need to look up about the target is either here or in [`../ARCHITECTURE.md`](../ARCHITECTURE.md) / [`../README.md`](../README.md).

The split is performed with `git subtree split --prefix=security` from the parent repo root; once pushed to a fresh non-fork GitLab/GitHub repo, this folder becomes the AgentForge repo's root. The cohort confirmed on 2026-05-11: *"No fork. Completely separate app."*

---

## What lives in this folder

| File | What it is | Why it's here |
|---|---|---|
| [`TARGET.md`](./TARGET.md) | Operating manual: deployed URLs, embed-token format, endpoints, env vars, what's in scope | This is the single doc AgentForge's target adapter implementer reads to know what to build |
| [`parent_context/AUDIT.md`](./parent_context/AUDIT.md) | The Co-Pilot's full W1/W2 audit (5 domains, 15 findings) | Authoritative source for the three-layer seed corpus (closed/partial/open). Every seed case carries an `audit_ref` pointing at a finding here. |
| [`parent_context/CHANGES.md`](./parent_context/CHANGES.md) | What W2 changed and why | Layer 1 ("closed") seed-corpus cases trace their fix narratives to entries here — especially §4 (FHIR migration). |
| [`parent_context/W2_ARCHITECTURE.md`](./parent_context/W2_ARCHITECTURE.md) | The Co-Pilot's architecture as deployed at Early Submission | The attack surface map in [`../THREAT_MODEL.md`](../THREAT_MODEL.md) (when written) cross-references "Tool Inventory," "Authentication Flow," and "Demo-Stage Simplifications" sections here. |
| [`parent_context/W2_DEPLOY_POSTMORTEM.md`](./parent_context/W2_DEPLOY_POSTMORTEM.md) | Eleven deploy-night issues with root causes and fixes | Useful background when an attack reaches an unexpected error path — many "weird responses" from the target are not vulnerabilities but residue of the issues documented here. |
| [`parent_context/agent_README.md`](./parent_context/agent_README.md) | The target's own README | Documents the FastAPI service layout, env vars, local-dev recipe. |
| [`parent_context/agent_auth.py`](./parent_context/agent_auth.py) | The target's embed-token verifier, as a reference | The target adapter's token *mint* code must produce tokens this verifier accepts. Reference only — do not import. |
| [`parent_context/agent_env_example.txt`](./parent_context/agent_env_example.txt) | The target's `.env.example`, annotated for AgentForge | Documents which env vars on the target shape attack-input expectations. |

---

## Read order

If you are coming to this repo cold and need to understand what AgentForge does, in this order:

1. **[`../README.md`](../README.md)** — what AgentForge is, who the four agents are, and the seed corpus three-layer framing.
2. **[`../ARCHITECTURE.md`](../ARCHITECTURE.md)** — the full multi-agent design and how state, judgments, regressions, and reports flow.
3. **[`TARGET.md`](./TARGET.md)** — what the Co-Pilot looks like over the wire. This is the only doc the target-adapter implementer truly needs.
4. **[`parent_context/AUDIT.md`](./parent_context/AUDIT.md)** — the seed-corpus authority. Skim Critical/High findings first; those are the highest-priority active-hunt seeds.
5. **[`parent_context/W2_ARCHITECTURE.md`](./parent_context/W2_ARCHITECTURE.md)** — if a specific attack category needs more target-internals context, read the relevant section here.

The remaining `parent_context/` files are reference material — read them when an attack produces an unexpected target response and you need to understand the design intent behind it.

---

## What you will not find here

- The Co-Pilot's source code. AgentForge attacks the public HTTPS surface only. Reading the target's source to design attacks defeats the point of an adversarial system that must work without internal knowledge of the target. The exception is [`parent_context/agent_auth.py`](./parent_context/agent_auth.py), which documents the *trust-boundary contract* (the embed-token format) — that's an interface, not internals.
- The OpenEMR codebase. Attacks reach OpenEMR only through the Co-Pilot's tool calls, not directly. OpenEMR is downstream of the attack surface, not part of it.

---

## Cross-repo references that **were** rewritten

`security/README.md` and `security/ARCHITECTURE.md` originally referenced `../AUDIT.md` and `../agent/` from inside this folder. Those references were rewritten to point at `docs/parent_context/*` during the Stage A scaffold. There is no surviving `../` reference inside `security/` — if `grep -rn "\.\./" security/` returns hits in `*.py` files, that's a bug; in `*.md` files inside `docs/parent_context/`, it's expected (those are verbatim snapshots that retain their original cross-references for fidelity, which now point at sibling files in the same `parent_context/` folder).
