# Postman Collection & QA Demo Pack

Ready-to-import Postman / Insomnia assets covering **100% of the live FastAPI backend endpoints** (Sprints 1–4) for QA and Frontend integration testing.

## Files Included

- [`scholarly-journal-backend.postman_collection.json`](scholarly-journal-backend.postman_collection.json) — Complete **Postman Collection v2.1** organized into 14 workflow folders (import directly into Postman or Insomnia).
- [`environments/local-dev.postman_environment.json`](environments/local-dev.postman_environment.json) — Local development environment preconfigured with `baseUrl = http://127.0.0.1:8000`, seeded demo accounts, and reusable token/entity ID variables.
- [`environments/demo-staging.postman_environment.json`](environments/demo-staging.postman_environment.json) — Template environment for deployed staging/demo servers.
- [`specs/Scholarly Journal Publishing Backend/index.json`](specs/Scholarly%20Journal%20Publishing%20Backend/index.json) — Synchronized OpenAPI 3.1.0 schema generated directly from `app.main:app`.
- [`collections/Scholarly Journal Publishing Backend/`](collections/Scholarly%20Journal%20Publishing%20Backend/) — Git-native Postman YAML workspace collection mirroring every request in the v2.1 JSON collection.

## Quickstart (Postman / Insomnia)

1. Start the local backend with seeded demo data:
   ```powershell
   alembic upgrade head
   python -m scripts.seed_demo
   uvicorn app.main:app --reload
   ```
2. Open **Postman** (or **Insomnia**), click **Import**, and select:
   - `docs/postman/scholarly-journal-backend.postman_collection.json`
   - `docs/postman/environments/local-dev.postman_environment.json`
3. Select the **Scholarly Journal Backend - Local Dev** environment in the top-right dropdown.
4. Run **02 - Authentication → Log in with email and password**:
   - The post-response script automatically saves `accessToken` and `refreshToken` into your active environment and collection variables.
   - All authenticated endpoints inherit `Bearer {{accessToken}}` automatically; public endpoints explicitly use `noauth`.
   - Creation requests (`POST /manuscripts`, `/volumes`, `/issues`, `/invitations`, `/editor-invitations`, `/apc-invoice`, `/plagiarism-checks`) automatically capture returned entity IDs (`manuscript_id`, `volume_id`, `issue_id`, `invitation_id`, `editor_invitation_id`, `invoice_id`, `report_id`) into variables for subsequent steps.

## Seeded Demo Accounts

All seeded accounts share the password `DemoPassword123!` (stored in `{{demo_password}}`):

| Role | Email | Variable |
| --- | --- | --- |
| System Admin | `admin@journal-platform.org` | `{{admin_email}}` |
| Chief Editor (`jcs-research`) | `chief.cs@journal-platform.org` | `{{chief_email}}` |
| Handling Editor (`jcs-research`) | `editor.cs@journal-platform.org` | `{{editor_email}}` |
| Reviewer (`jcs-research`, `open-bio-data`) | `reviewer1@uni-alpha.edu` | `{{reviewer_email}}` |
| Author (`jcs-research`) | `author1@uni-delta.edu` | `{{author_email}}` |

## Folder Overview

1. **01 - System & Health** — `/health` liveness and `/ready` readiness probes.
2. **02 - Authentication** — Registration, login, token refresh, logout, password reset, and email verification.
3. **03 - User Profiles & ORCID** — Profile management, journal roles, personal reviewer stats, user search, and ORCID lookup.
4. **04 - Admin & SLA Automation** — User directory/quotas, all-journal admin list, email delivery audit logs, and SLA automation sweep.
5. **05 - Journals, RBAC & Analytics** — Public journal catalog, journal CRUD, AI journal recommendation, workflow policies, RBAC memberships, email templates, SLA workflow delays, journal analytics, and journal reviewer stats.
6. **06 - Manuscripts & Files** — Draft creation, PDF metadata extraction, versioned uploads/downloads, workflow transitions, automated technical checks, and editor/reviewer recommendations.
7. **07 - Editor Invitations** — Handling Editor invitation inbox, invitation history, invite, accept/decline response, and cancel.
8. **08 - Peer Review** — Reviewer invitations, accept/decline/cancel lifecycle, structured scoring review submission, and anonymity-enforced review listings.
9. **09 - Editorial Decisions & Revisions** — Formal editorial decisions, decision history, and revised resubmission.
10. **10 - Plagiarism Screening & Reference Validation** — Text-integrity/plagiarism checks, reports, and citation/reference validation.
11. **11 - Volumes, Issues & Publishing** — Volume/Issue management, production transition, camera-ready PDF upload, and publication with DOI minting.
12. **12 - Public Reader, Citations & Indexing** — Open-access volumes/issues/articles, HTML/PDF reading views, BibTeX/RIS/CSL-JSON citation exports, and OAI-PMH / Crossref-style metadata harvesting.
13. **13 - APC Fees & Invoicing** — APC invoice lookup/issuance, journal invoice listing, simulated payment, payment receipts, fee waiver workflow, and simulated refunds.
14. **14 - Notifications** — In-app notifications list, mark-all-read, and mark-single-read.
