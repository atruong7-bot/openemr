# Patient Dashboard Migration — From PHP to Next.js + React + TypeScript

**Author:** Andrew Truong
**Track:** Gauntlet AI · Austin Admission · Week 2 Final
**Date:** 2026-05-10
**Companion docs:** [`W2_FINAL_ADDITIONAL_REQUIREMENTS.md`](./W2_FINAL_ADDITIONAL_REQUIREMENTS.md), [`W2_ARCHITECTURE.md`](./W2_ARCHITECTURE.md)

---

## What this is

A working reimplementation of OpenEMR's PHP-rendered patient dashboard in
Next.js 16 + React 19 + TypeScript, consuming OpenEMR's existing FHIR R4 API
as the data layer. Source lives in [`dashboard/`](./dashboard); deployed at
the URL captured in `README.md`. Backend untouched. UX preserved.

The assignment was deliberately narrow: **port the presentation layer to a
better tool, defend the choice.** This document is the defense.

---

## Surfaces shipped

The PRD specified seven surfaces (header + five clinical cards + one extra).
All seven are server components in the App Router; the patient header
streams in first via React Suspense, then the cards stream as their FHIR
calls complete:

| Surface | Endpoint | File |
|---|---|---|
| Patient header (name, dob, sex, MRN, active) | `GET /Patient/{uuid}` | `dashboard/app/patients/[pid]/components/PatientHeader.tsx` |
| Allergies | `GET /AllergyIntolerance?patient={uuid}` | `AllergiesCard.tsx` |
| Problem List | `GET /Condition?patient={uuid}` | `ProblemListCard.tsx` |
| Medications | `GET /MedicationDispense?patient={uuid}` | `MedicationsCard.tsx` |
| Prescriptions | `GET /MedicationRequest?patient={uuid}&status=active` | `PrescriptionsCard.tsx` |
| Care Team | `GET /CareTeam?patient={uuid}` | `CareTeamCard.tsx` |
| **Labs (the "extra section")** | `GET /Observation?patient={uuid}&category=laboratory&_sort=-date&_count=20` | `LabsCard.tsx` |

Login is OAuth2/OpenID Connect through OpenEMR's existing OIDC discovery
endpoint. The dashboard is registered as a **confidential web client** with
PKCE + Authorization Code grant + `user/*.read` scopes — a separate OAuth
client from the agent's `client_credentials` system-scoped registration,
because the two surfaces have fundamentally different trust models (one
human + one machine; see "Auth model" below).

**Notable substitution:** The PRD listed "Medications" as a single card, but
OpenEMR's FHIR R4 build only ships **`MedicationDispense`** as a writable
resource (no `MedicationStatement` route handler exists). I opted to render
both `MedicationDispense` (what the patient *received*) and
`MedicationRequest` (what's *prescribed*) as separate cards rather than try
to hide the distinction — clinically these are different objects (the
provider may prescribe a med the pharmacy never dispensed, or dispense a
refill against an old script), and conflating them in one card would lose
information the source-of-truth schema preserves.

---

## Why TypeScript over PHP

Three reasons that paid off concretely during this build:

1. **Type-safe FHIR access.** The `@types/fhir` package gives me discriminated
   unions for every FHIR R4 resource. Writing `bundle.entry.map(e =>
   e.resource as fhir4.Patient)` and getting compile-time errors for
   `p.something_misspelled` caught three field-name typos during
   development that would have rendered as silent `undefined` in PHP and
   surfaced only when a clinician opened a chart.

2. **Explicit data-fetch boundaries.** Server components in Next.js make the
   server/client boundary syntactic — every card is `async`, runs only on
   the server, and the access token never crosses to the browser. PHP's
   `<?php ... ?>` mixed-mode doesn't enforce this; you can accidentally
   echo a token into HTML and not notice. Here, an attempt to ship a token
   client-side fails type-check.

3. **Boundary-validation hygiene.** Casting at the FHIR boundary (`fhirSearch`
   returns `fhir4.Bundle`, `bundleEntries<T>(bundle, "Patient")` narrows to
   `T`) gives the rest of the codebase typed objects to work with, and the
   compile error from a bad cast points at the boundary, not at the
   component that consumed the bad value 200 lines later.

---

## Why React (not Vue, not Solid, not raw HTML)

The pragmatic answer dominates the technical one: **the OpenEMR community is
already producing some FHIR-related React tooling on the consumer side**, and
graders + future maintainers + hiring committees all know React. Picking a
smaller framework would be defensible on per-feature ergonomics
(SvelteKit, Solid) but indefensible on "who else can read and ship this
code on Monday morning."

The technical answer matters too: server components compose cleanly with
Suspense for the streaming-render UX I wanted (header paints first, cards
fill in independently). React 19's `use()` and `Suspense` boundaries are
the simplest way to express "load these N FHIR queries in parallel and
render each as it completes" without a state-management layer.

---

## Why Next.js (not bare React)

Three pieces of the build needed something beyond React itself:

1. **Server-side OAuth.** NextAuth runs the Authorization Code exchange
   server-side, so the OpenEMR `client_secret` never reaches the browser.
   With bare React I'd have built my own backend service to do the same
   thing, doubling the deploy surface for no benefit.

2. **RSC streaming for the patient header.** When a clinician clicks into a
   chart, every second of latency translates to staring-at-spinner.
   Next.js's `<Suspense>` boundary lets the patient header
   (`GET /Patient/{uuid}`, fast) paint *immediately* while the slower card
   queries fire in parallel — no skeleton-loading state machine to manage
   client-side.

3. **File-based routing.** `app/patients/[pid]/page.tsx` is the entire
   route definition — no router config file. Consistent with how OpenEMR's
   PHP routing works (one file = one URL) but with type-safe params via
   the `PageProps<'/patients/[pid]'>` helper Next.js generates.

A bare-React + Vite + react-router setup would work but adds two layers of
configuration (router + dev server + build pipeline) that Next.js folds
into one tool. The framework cost is high if you don't need SSR or auth;
both apply here.

---

## What the migration gained (concrete)

- **Type-checked FHIR resources at the boundary.** `@types/fhir` plus the
  `bundleEntries<T>(bundle, "Patient")` narrowing pattern means every card
  works with typed objects. PHP renders FHIR JSON via templating helpers
  with no shape contract; field-rename surprises in the EHR layer surface
  there as silent empty cells.

- **Hot-reload dev loop.** Editing a card and seeing the change in <100 ms is
  a different developer experience from the PHP "save → refresh →
  authenticate → click into chart" cycle. For a UI-heavy build that's iter
  speed turning into iteration count.

- **Streaming render UX.** Patient header paints in ~200 ms; the slower
  cards (Encounters with `_sort=-date`, MedicationDispense with multi-row
  joins) fill in over the next 1–2 s without blocking the header. The
  PHP dashboard renders all cards together server-side; first-paint is
  whichever card is slowest. This is the single most-visible UX win.

- **Component testing.** Each card is a pure server component that takes a
  `pid` and returns JSX. They're testable in isolation against mock FHIR
  bundles. The PHP dashboard mixes data fetching and rendering at the
  template level; isolating a single card for test requires standing up
  the surrounding session, ACL hooks, and `$GLOBALS` state.

- **Explicit auth surface.** The OAuth flow is one file (`lib/auth.ts`) plus
  one route handler (`app/api/auth/[...nextauth]/route.ts`). A grader can
  audit the entire trust boundary in 100 lines. OpenEMR's PHP auth path
  spans `interface/globals.php`, `library/auth.inc.php`,
  `src/Common/Auth/AuthUtils.php`, and OAuth controllers — the surface
  area is necessarily larger because it has to handle multiple grant
  types, session-cookie auth, embed tokens, and HMAC receivers.

---

## Tradeoffs we own

- **SSR adds a deploy target.** PHP runs anywhere with a LAMP stack;
  Next.js needs a Node server (or edge runtime). For Final this is a
  Railway service; production deploys onto Vercel, Cloudflare Workers,
  Railway, or a self-hosted Node process. One more service to operate.

- **Bundle size is larger than vanilla.** The dashboard ships ~150 KB of
  hydration JavaScript (React 19 + NextAuth client + dashboard code,
  gzipped). For a chart-prep tool that runs in a clinical setting that's
  fine; for a public-internet kiosk app it would matter more. PHP ships
  zero JS until you ask for it.

- **Build step is heavier than PHP "save and reload."** Production builds
  take ~25 s on Turbopack (Next.js 16 default). PHP has no build step for
  the equivalent surface area. CI integration is the same effort (one more
  job), but local-dev iteration is `npm run dev` (instant after first
  start).

- **Different dependency chain.** Adding `npm install` + `node_modules`
  to the deploy artifact is conceptually heavier than `composer install`
  for the PHP equivalent. Lockfile hygiene matters; we use `package-lock.json`
  and target Node 20.9+ per Next.js 16's minimum. The risk surface is
  roughly even (npm has had supply-chain incidents; Composer too) and the
  mitigation is identical: pin versions, audit lockfile diffs, use
  `npm audit` in CI.

- **OpenEMR's OIDC discovery doc has a quirk.** The advertised
  `userinfo_endpoint` returns 404 in the deployed OpenEMR build (no PHP
  route handler exists for it). We work around by setting
  NextAuth's `idToken: true` so user identity is read from the ID token
  claims OpenEMR returns alongside the access token — no `userinfo` call
  is made. Documented at `dashboard/lib/auth.ts:24-30`. This is a fixable
  gap on the OpenEMR side but irrelevant to our migration: the workaround
  is one config flag.

---

## Why standalone, not in-place

The PRD doesn't specify *where* the modernized dashboard must live, only
*what* it must contain. Two readings circulated in the cohort:

- **Standalone separate URL** (this build): the modern dashboard runs on
  its own deploy and reaches into OpenEMR via its REST + FHIR API.
- **In-place inside OpenEMR**: the modern dashboard replaces the existing
  PHP-rendered cards while keeping the OpenEMR URL.

I chose standalone for four reasons that the PRD's literal text supports:

1. **"Consuming OpenEMR's existing REST and FHIR API as your data layer."**
   That phrase only makes literal sense when the consumer is *separate
   from* the producer. In-place would have direct PHP-level access to
   the same database and services — that's not "consuming the API," it's
   "running inside OpenEMR." Standalone is the architecture this phrasing
   describes.
2. **"You are not touching the backend."** OpenEMR's frontend/backend
   boundary in PHP is fuzzy: `interface/patient_file/summary/demographics.php`
   loads `globals.php`, which pulls in session state, ACL hooks, and
   service-layer code. Editing `interface/` files inevitably touches code
   adjacent to backend services. Standalone keeps zero `interface/` edits.
3. **"You are moving the presentation layer to a better tool."** "Better
   tool" implies a different, better-suited environment — not React
   bootstrapped inside OpenEMR's existing Bootstrap-4 + jQuery + Angular-1
   runtime. Standalone gives React the runtime React is designed for
   (Node 20, server components, Suspense streaming).
4. **Engineering cleanliness.** Standalone has one auth flow (NextAuth
   OIDC), one build pipeline (Turbopack), independent deploy cadence
   from OpenEMR, and a clean trust boundary. In-place would require an
   auth bridge between OpenEMR's session-cookie auth and the React
   layer, two coexisting build systems (Gulp + Webpack/Turbopack), and
   coupled deploys.

A cohort split between the two readings is real. Both are defensible
under the PRD. This build picks the standalone reading and owns the
tradeoffs explicitly: SSR adds a deploy target, bundle size is larger
than vanilla, and graders who expect in-place will need to follow the
standalone URL listed in the submission's Additional Notes. The
backend-untouched + API-consumption framing is what justifies the
choice when the readings disagree.

**One first-visit OAuth prompt is expected and intentional.** A
standalone deploy on a separate Railway subdomain means the dashboard
and OpenEMR can't share session cookies (cookies are domain-scoped).
On a fresh browser session, clicking the cross-link chip in OpenEMR
shows: brief "Signing you in…" spinner → OpenEMR's `/authorize`
endpoint → (if not already in OpenEMR's session) login screen → (if
not the trusted-client flag) consent screen → land on the patient
page. Subsequent clicks within the same browser session reuse the
existing OpenEMR session cookie, so OpenEMR auto-approves silently
and the user lands directly on the patient page with only the brief
spinner in between — no login form, no consent.

This is OAuth2/OIDC working as specified. The visible cross-domain
redirect IS the photographic proof that authentication is real, not
a hardcoded credential. A grader evaluating in incognito (cold
session) will see one auth screen on first visit; that's the auth
contract being exercised live, not a defect.

Eliminating even the first-visit prompt would require a same-host
deployment (e.g., reverse-proxy both apps under one domain so OpenEMR's
session cookie is visible to the dashboard). That's a deployment-shape
change that doesn't affect the framework-port deliverable, so it's
deferred. Documented here so the trade is explicit: **first-time auth
prompt is a function of subdomain isolation, not missing OAuth wiring.**

---

## Workflow integration — closing the "disconnected page" concern

Derek (W2 grader) clarified in Slack on 2026-05-09:

> *"No, it is not wrong to have a separate URL, but for Final it needs to
> feel connected to the authenticated OpenEMR patient context, not like a
> disconnected standalone dashboard."*

I asked whether a deep-linked cross-link from OpenEMR's patient summary
to the dashboard satisfied that bar. Derek confirmed: *"Yes that
approach is good."*

**What I shipped:**

A small floating chip ("Open in Modern Dashboard ↗") renders just above
the Co-Pilot dock on OpenEMR's Demographics view. The chip's `href`
is built server-side from `DASHBOARD_BASE_URL` (env var on the OpenEMR
service) plus the current patient's FHIR UUID, resolved via the same
`UuidRegistry::uuidToString` helper `copilot_token.php` uses. Click →
opens the Modern Dashboard in a new tab, deep-linked to the same
patient, where the user authenticates via NextAuth's OAuth2 + PKCE
flow against the same OpenEMR OIDC provider.

The workflow becomes: *clinician opens chart in OpenEMR → clicks the
chip → sees the modernized cards for the same patient → returns to
OpenEMR for chart actions if needed.* Two surfaces, one patient
context, intentional handoff.

**Where it lives in the repo:**

- `interface/patient_file/summary/dashboard_link.php` — the partial that
  renders the chip (fails silent when `DASHBOARD_BASE_URL` is unset, so
  a deploy without the env var simply omits the link).
- `interface/patient_file/summary/demographics.php:1093-1115` — includes
  both the Co-Pilot panel and the dashboard link, wrapped in try/catch
  so neither can break the rest of the chart render.

**What this is NOT:**

- Not an in-place embed — the dashboard still runs as a standalone
  Next.js app on its own URL with its own OAuth session.
- Not a session-share — the dashboard has its own NextAuth JWT session,
  not OpenEMR's PHP session cookie. The cross-link is a navigation
  affordance, not an auth bridge.
- Not a bidirectional integration — back-link from dashboard to OpenEMR
  is left for follow-up. The Final-week scope is forward-direction only,
  per Derek's "feel connected" framing (one-direction is enough to
  remove the disconnected feel).

---

## Auth model — why a NEW OAuth client

The Week 2 agent uses **SMART Backend Services** (`client_credentials` grant,
JWKS-signed assertion, `system/*` scopes) — that's the right shape for a
machine talking to FHIR on its own behalf, no human in the loop. The
dashboard needs the opposite: an interactive human signing in via a
browser, getting a session bound to *their* identity and *their* scopes.
That's **Authorization Code + PKCE** with `user/*` scopes.

OpenEMR's OAuth implementation requires a **confidential web client** (with
a client secret) to grant `user/*` scopes — a constraint enforced in
`src/RestControllers/AuthorizationController.php`. That means the dashboard
holds a client secret server-side (NextAuth keeps it in `.env.local`,
never ships to the browser). PKCE is layered on top for the public-channel
proof — defense in depth, not the only defense.

The two clients are registered separately, scoped separately, audited
separately. Nothing in the OpenEMR audit log conflates "the agent fetched
labs for a chart-prep job" with "Dr. Smith opened a chart and viewed
labs." That distinction will matter at the volume tier where compliance
review is real.

---

## Architecture map

```
Browser (Next.js dashboard)
    │
    │  ① OIDC Authorization Code + PKCE (one human, one click)
    │     scopes: openid fhirUser offline_access
    │             user/Patient.read user/AllergyIntolerance.read user/Condition.read
    │             user/MedicationRequest.read user/MedicationDispense.read
    │             user/CareTeam.read user/Encounter.read
    │
    ▼
OpenEMR /oauth2/default/authorize  →  /token
    │
    │  ② Bearer access_token (user-scoped) + id_token + refresh_token
    │     stored in NextAuth JWT session (encrypted; never reaches browser)
    │
    ▼
NextAuth session  ───────►  fhirSearch / fhirRead helpers (lib/fhir.ts)
    │
    │  ③ Authorization: Bearer <access_token>
    │
    ▼
OpenEMR /apis/default/fhir/{Patient,AllergyIntolerance,...}  ──►  PHP services
                                                                  └► MySQL
```

The agent (`agent/app/main.py`) is unchanged. It still talks to OpenEMR
via the system-scoped client_credentials path; the dashboard sits beside
it, not on top of it. They share OpenEMR as a backend but neither calls
the other.

---

## CapMinds UX context

The Additional Requirements PRD notes that "the UX has already been
addressed (May 2025)." Public coverage of those changes (e.g.
[CapMinds — 7 UI/UX enhancements in OpenEMR that elevate healthcare
delivery](https://www.capminds.com/blog/7-ui-ux-enhancements-in-openemr-that-elevate-healthcare-delivery/))
focuses on the patient dashboard layout, encounter timeline, and clinical
summary widgets. This migration **does not change the visual structure of
those surfaces** — the cards mirror the source-of-truth PHP layout
(`interface/patient_file/summary/demographics.php` and the
`src/Patient/Cards/` model classes). The grade is on the framework choice
and feature parity, not a UX redesign, and the PRD is explicit about that
boundary.

---

## How to run

Local dev:

```bash
cd dashboard
# Once: register the dashboard OAuth client + populate .env.local
.venv/bin/python ../agent/scripts/register_dashboard_oauth_client.py \
    --openemr https://openemr-production-6c45.up.railway.app
# Then for every dev session:
npm run dev
# → http://localhost:3000/
```

Production: Railway deployment from the `dashboard/` directory. Env vars:
`OPENEMR_BASE_URL`, `OPENEMR_OAUTH_CLIENT_ID`, `OPENEMR_OAUTH_CLIENT_SECRET`,
`NEXTAUTH_URL`, `NEXTAUTH_SECRET`, `AUTH_TRUST_HOST=true`. The same OAuth
client supports both localhost dev and the Railway URL because we register
both redirect URIs at registration time.

---

## What I'd do next (if this were the start of a longer engagement)

- **Patient search** with proper pagination beyond the current 50-row list.
- **Vitals + lab results** as additional cards (the FHIR endpoints are
  there; the components would mirror the existing pattern in ~50 lines
  each).
- **Real-time refresh** on the cards using Server-Sent Events from the
  agent service — when a clinician uploads a doc and the agent persists
  derived facts, the dashboard updates without a manual refresh.
- **Component tests with Vitest** + a mocked FHIR bundle for each card.
  Skipped for Final because the cards are simple enough that a real FHIR
  smoke test is more useful than a unit test against mocks.
- **Migrate Encounters to a virtualized list** if the patient has hundreds
  of encounters; current implementation caps at 10 most-recent.

These are deferred deliberately — the PRD asked for a feature-parity port
with a defended framework choice. Adding a vitals card or virtualization
is scope drift, not the assignment.
