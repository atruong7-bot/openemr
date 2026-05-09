# Clinical Co-Pilot for OpenEMR

> Fork of [openemr/openemr](https://github.com/openemr/openemr) extended with an
> embedded AI co-pilot for primary care physicians. Built for the GauntletAI
> Austin track. The original OpenEMR README is preserved below this section.

**Live deployments:**

- OpenEMR (with embedded Co-Pilot panel): <https://openemr-production-6c45.up.railway.app/>
- Agent service: <https://agent-production-d866.up.railway.app/>
- **Patient Dashboard (Next.js port — Week 2 Final): see deployed URL in submission form.** Source: [`dashboard/`](./dashboard); migration defense: [`PATIENT_DASHBOARD_MIGRATION.md`](./PATIENT_DASHBOARD_MIGRATION.md).

**The 30-second pitch.** A primary care physician has 90 seconds between
patient rooms. The Clinical Co-Pilot lives directly inside OpenEMR's patient
demographics screen — no separate page, no FHIR ID to paste — and answers
clinical context questions about the chart in front of the physician with
every claim cited back to the actual record. Verification is rule-based, not
probabilistic; the agent literally cannot say "no known allergies" against an
empty allergy list because the verifier rewrites it before the response
reaches the physician.

**Architecture & rationale:** see [`ARCHITECTURE.md`](./ARCHITECTURE.md). Begins
with a one-page summary of key decisions (verification-over-generation,
LangGraph for orchestration, Claude Sonnet 4.5 for instruction-following,
Langfuse for observability, embedded iframe panel + HMAC-signed embed token
for the trust boundary).

---

## Week 2 — Multimodal Evidence Agent

Week 2 layers two new capabilities on top of Week 1 without touching the W1
trust boundary or `/chat` flow:

| Surface           | Week 1 baseline                                  | Week 2 addition                                                                     |
| ----------------- | ------------------------------------------------ | ----------------------------------------------------------------------------------- |
| Inputs            | Structured FHIR data only                        | + Lab PDF and intake form (vision via Claude Sonnet 4.5)                            |
| Endpoints         | `POST /chat` (token-gated, unchanged)            | + `POST /upload_and_extract`, `POST /extract`, `POST /answer` (all token-gated)     |
| Agent shape       | Single LLM tool loop                             | + Supervisor + 2 workers (intake-extractor, evidence-retriever) via LangGraph       |
| Retrieval         | None (direct FHIR tool calls)                    | + Hybrid BM25 + (optional) dense + RRF fusion over a small public-guideline corpus  |
| Citations         | OpenEMR resource IDs                             | + `[lab_pdf]`, `[intake]`, `[guideline]` tags with bbox capture for typed PDFs      |
| Verifier          | 5 W1 rules (forbidden / empty-allergy / interaction / dropped-notes / missing-cite) | + W2 rules: unsupported-citation block, class-mixed (lab value with only [guideline] cite) block |
| OpenEMR receivers | `copilot_token.php`, `copilot_audit_log.php`     | + `copilot_persist.php` — multi-action HMAC-authed dispatcher (doc_upload / lab_results / intake_form) |
| Eval              | 10 cases, pass/fail                              | + 5 starter W2 cases with the 5 PRD-mandated boolean rubrics (50-case set lands Thursday) |

**Coexisting graphs.** The W1 `/chat` endpoint still calls `run_agent()`
unchanged, so its prompt-cache key and behavior are preserved. W2 traffic
flows through `/upload_and_extract` (multipart upload → OpenEMR
`copilot_persist.php` → VLM extract → persist derived facts) and `/answer`
(LangGraph supervisor + workers + finalizer + verifier). See
[`W2_ARCHITECTURE.md`](./W2_ARCHITECTURE.md) for the full design.

**Demo data.** Four synthetic patients (Chen, Whitaker, Reyes, Kowalski) and
their lab/intake fixtures live under
[`agent/eval/fixtures/example-documents/`](./agent/eval/fixtures/example-documents/).
The fixtures are demo-only — no PHI. The synthetic clinical narratives
(lipid panel, CBC, A1c, CMP) are designed to exercise the citation contract
end-to-end.

**New env vars (agent service):**

| Var                       | Required | Default                                                                            | Notes                                                                                    |
| ------------------------- | -------- | ---------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| `OPENAI_API_KEY`          | No       | unset                                                                              | When present, the RAG retriever adds dense embeddings (`text-embedding-3-small`). When absent, BM25-only retrieval still works. |
| `COHERE_API_KEY`          | No       | unset                                                                              | Reserved for Thursday's Cohere Rerank stage. Tonight's retrieval is RRF-only by design.  |
| `RAG_CORPUS_PATH`         | No       | `corpus`                                                                           | Path (relative to working dir) to the guideline corpus. The Docker image bakes it at `/app/corpus/`. |
| `OPENEMR_PERSIST_ENDPOINT`| No       | `${OPENEMR_BASE_URL}/interface/patient_file/summary/copilot_persist.php`           | Override only for testing.                                                               |

The agent's broader OAuth scopes (Patient + Encounter `cruds`) need to be
present in the registered client; see `DEPLOY.md` for re-registration.

**Architecture & deviations:** see [`W2_ARCHITECTURE.md`](./W2_ARCHITECTURE.md).
Tonight's MVP deviations (RRF-only retrieval, 20-chunk corpus, deterministic
W2 rubrics, deferred bbox UI overlay) are documented in the appendix.

**W2 schemas:** Pydantic v2 with `extra="forbid"` and `min_length=1` on every
`Citation` field. See `agent/app/extraction/schemas.py` and 18 validation
tests in `agent/tests/test_schemas.py`.

---

**Setup:** see [`DEPLOY.md`](./DEPLOY.md) for the full operator runbook —
register the agent's OAuth client, enable FHIR + system-scope Globals on
OpenEMR, set Railway env vars on both services, apply the audit-log SQL
migration. Each step is keyed to the failure mode `/readyz` reports if it's
skipped.

**Security audit:** see [`AUDIT.md`](./AUDIT.md). Begins with a one-page
summary; §1.1 documents the `client_credentials`-vs-physician-identity gap
and the partial mitigation shipped via the embed token.

**User profile and use cases:** see [`USERS.md`](./USERS.md).

**Cost analysis (dev spend + projections at 100/1K/10K/100K users):** see
[`COST_ANALYSIS.md`](./COST_ANALYSIS.md).

**Agent service code:** under [`agent/`](./agent/) — Python FastAPI +
LangGraph + Anthropic SDK + Langfuse. Eval suite and results in
[`agent/eval/`](./agent/eval/).

**OpenEMR-side embed:** the iframe panel is rendered by
[`interface/patient_file/summary/copilot_panel.php`](./interface/patient_file/summary/copilot_panel.php),
included from the patient demographics screen. The HMAC token is minted by
[`interface/patient_file/summary/copilot_token.php`](./interface/patient_file/summary/copilot_token.php).
The audit-log receiver is at
[`interface/patient_file/summary/copilot_audit_log.php`](./interface/patient_file/summary/copilot_audit_log.php);
schema in [`sql/copilot_audit_log.sql`](./sql/copilot_audit_log.sql).

---

# OpenEMR (upstream)

[![Syntax Status](https://github.com/openemr/openemr/actions/workflows/syntax.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/syntax.yml)
[![Styling Status](https://github.com/openemr/openemr/actions/workflows/styling.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/styling.yml)
[![Testing Status](https://github.com/openemr/openemr/actions/workflows/test.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/test.yml)
[![JS Unit Testing Status](https://github.com/openemr/openemr/actions/workflows/js-test.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/js-test.yml)
[![PHPStan](https://github.com/openemr/openemr/actions/workflows/phpstan.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/phpstan.yml)
[![Rector](https://github.com/openemr/openemr/actions/workflows/rector.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/rector.yml)
[![ShellCheck](https://github.com/openemr/openemr/actions/workflows/shellcheck.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/shellcheck.yml)
[![Docker Compose Linting](https://github.com/openemr/openemr/actions/workflows/docker-compose-lint.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/docker-compose-lint.yml)
[![Dockerfile Linting](https://github.com/openemr/openemr/actions/workflows/hadolint.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/hadolint.yml)
[![Isolated Tests](https://github.com/openemr/openemr/actions/workflows/isolated-tests.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/isolated-tests.yml)
[![Inferno Certification Test](https://github.com/openemr/openemr/actions/workflows/inferno-test.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/inferno-test.yml)
[![Composer Checks](https://github.com/openemr/openemr/actions/workflows/composer.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/composer.yml)
[![Composer Require Checker](https://github.com/openemr/openemr/actions/workflows/composer-require-checker.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/composer-require-checker.yml)
[![API Docs Freshness Checks](https://github.com/openemr/openemr/actions/workflows/api-docs.yml/badge.svg)](https://github.com/openemr/openemr/actions/workflows/api-docs.yml)
[![codecov](https://codecov.io/gh/openemr/openemr/graph/badge.svg?token=7Eu3U1Ozdq)](https://codecov.io/gh/openemr/openemr)

[![Backers on Open Collective](https://opencollective.com/openemr/backers/badge.svg)](#backers) [![Sponsors on Open Collective](https://opencollective.com/openemr/sponsors/badge.svg)](#sponsors)

# OpenEMR

[OpenEMR](https://open-emr.org) is a Free and Open Source electronic health records and medical practice management application. It features fully integrated electronic health records, practice management, scheduling, electronic billing, internationalization, free support, a vibrant community, and a whole lot more. It runs on Windows, Linux, Mac OS X, and many other platforms.

### Contributing

OpenEMR is a leader in healthcare open source software and comprises a large and diverse community of software developers, medical providers and educators with a very healthy mix of both volunteers and professionals. [Join us and learn how to start contributing today!](https://open-emr.org/wiki/index.php/FAQ#How_do_I_begin_to_volunteer_for_the_OpenEMR_project.3F)

> Already comfortable with git? Check out [CONTRIBUTING.md](CONTRIBUTING.md) for quick setup instructions and requirements for contributing to OpenEMR by resolving a bug or adding an awesome feature 😊.

### Support

Community and Professional support can be found [here](https://open-emr.org/wiki/index.php/OpenEMR_Support_Guide).

Extensive documentation and forums can be found on the [OpenEMR website](https://open-emr.org) that can help you to become more familiar about the project 📖.

### Reporting Issues and Bugs

Report these on the [Issue Tracker](https://github.com/openemr/openemr/issues). If you are unsure if it is an issue/bug, then always feel free to use the [Forum](https://community.open-emr.org/) and [Chat](https://www.open-emr.org/chat/) to discuss about the issue 🪲.

### Reporting Security Vulnerabilities

Check out [SECURITY.md](.github/SECURITY.md)

### API

Check out [API_README.md](API_README.md)

### Docker

Check out [DOCKER_README.md](DOCKER_README.md)

### FHIR

Check out [FHIR_README.md](FHIR_README.md)

### For Developers

If using OpenEMR directly from the code repository, then the following commands will build OpenEMR (Node.js version 24.* is required) :

```shell
composer install --no-dev
npm install
npm run build
composer dump-autoload -o
```

### Contributors

This project exists thanks to all the people who have contributed. [[Contribute]](CONTRIBUTING.md).
<a href="https://github.com/openemr/openemr/graphs/contributors"><img src="https://opencollective.com/openemr/contributors.svg?width=890" /></a>


### Sponsors

Thanks to our [ONC Certification Major Sponsors](https://www.open-emr.org/wiki/index.php/OpenEMR_Certification_Stage_III_Meaningful_Use#Major_sponsors)!


### License

[GNU GPL](LICENSE)
