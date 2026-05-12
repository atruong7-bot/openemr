> **Source:** `agent/README.md` in the parent OpenEMR Co-Pilot repo @ commit `616b25052`. The agent is the **target under test** for AgentForge — this README documents its layout, env vars, and deploy story. References below to `../ARCHITECTURE.md` / `../AUDIT.md` / `../CHANGES.md` refer to the *parent's* docs, which are also snapshotted in this `parent_context/` folder.

---

# Clinical Co-Pilot Agent

Python FastAPI service implementing the conversational AI agent described in `../ARCHITECTURE.md`. Calls the deployed OpenEMR REST API, orchestrates with LangGraph, generates with Claude Sonnet, verifies output against tool results, and traces everything to Langfuse.

## Layout

```
agent/
  app/
    main.py             FastAPI entrypoint; serves /chat, /healthz, and the static UI
    config.py           Pydantic settings loaded from environment
    logging_setup.py    structlog configuration
    agent/
      graph.py          LangGraph state machine
      verifier.py       Post-generation verification layer
      prompt.py         System prompt
    tools/
      openemr_client.py OAuth2 token + base HTTP client
      openemr_tools.py  Tool functions wrapping OpenEMR REST endpoints
      openfda.py        Drug interaction lookup (external)
    static/
      index.html        Single-page chat UI (no framework)
  eval/
    cases/              Eval case YAML files
    runner.py           Eval CLI runner
    graders.py          Rule-based and LLM-as-judge graders
    results/            Output (gitignored)
  Dockerfile
  railway.toml
  requirements.txt
  .env.example
```

## Local development

```bash
cd agent
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill .env with your keys
uvicorn app.main:app --reload --port 8000
```

Then open http://localhost:8000.

## Running the eval suite

```bash
python -m eval.runner
```

Results are written to `eval/results/<timestamp>.json` and traces are tagged with `eval_case_id` so they show up in the Langfuse dashboard filtered.

## Deploy to Railway

This directory has its own `Dockerfile` and `railway.toml`. Configure as a separate Railway service pointing at `agent/`. Set all variables from `.env.example` in the service's Variables tab.

End-to-end deploy steps (registration, scope toggles, env vars on both
services, troubleshooting `/readyz`) live in **[`../DEPLOY.md`](../DEPLOY.md)**.
Read that before your first deploy.

## Documented limitations

This service implements two deliberate scope cuts for Early Submission. See `../ARCHITECTURE.md` ("Demo-Stage Simplifications") and `../CHANGES.md`:

1. Langfuse Cloud (not self-hosted)
2. OAuth2 `client_credentials` grant (not Authorization Code; per-physician access not enforced — see `../AUDIT.md` s1.1)

The agent UI is **embedded as an iframe panel** on the OpenEMR patient
summary screen via `interface/patient_file/summary/copilot_panel.php`. The
same `static/index.html` also serves as a standalone page for local
development; in deployed use it always loads inside the OpenEMR chart.
