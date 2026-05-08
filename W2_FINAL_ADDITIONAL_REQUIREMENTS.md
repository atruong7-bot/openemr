# Additional Requirements: Port the OpenEMR Patient Dashboard to a Modern Framework

OpenEMR is one of the most widely used open-source electronic health record systems in the world, built in PHP since 2001 and actively maintained on GitHub today. It works. Clinics depend on it. Your job is not to redesign it — it is to reimplement it.

The existing patient dashboard is a PHP-rendered, server-side application. The UX has already been addressed (May 2025). What has not changed is the underlying technology. Your challenge is to port the dashboard to a modern framework of your choosing, consuming OpenEMR's existing REST and FHIR API as your data layer. You are not touching the backend. You are not redesigning the interface. You are moving the presentation layer to a better tool and making the case for why that tool is the right one.

By the end of the week you should have:

- **Authentication** — Login via OAuth2/OpenID Connect
- **Patient header** — The persistent identity bar: name, date of birth, sex, MRN, and active status
- **Clinical cards** — Allergies, Problem List, Medications, Prescriptions, and Care Team, each pulling live data from the FHIR API
- **One additional section of your choice** — Encounter history, lab results, vitals, immunizations, upcoming appointments, or patient notes are all backed by the existing API

## Deliverable

A working reimplementation of the patient dashboard in a modern language and/or framework. Feature parity with the original is the standard. You must also be able to explain why you chose your framework, what you gained by moving away from PHP, and what tradeoffs came with that choice. You must document your defense in `PATIENT_DASHBOARD_MIGRATION.md` and put that file in your repo. That defense is part of the grade.

The framework decision is yours. The UX decision is yours. Own both.
