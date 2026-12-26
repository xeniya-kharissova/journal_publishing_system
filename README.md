# Scholarly Journal Publishing & Peer-Review Management Backend

An autonomous, modular REST API and relational database backend for an **Integrated Scholarly Journal Publishing and Peer-Review Management System** (SFWE343 — Software Analysis and Design, Topic 2).

Built with **Python 3.11+**, **FastAPI**, **Pydantic v2**, **SQLAlchemy 2.0**, and **Alembic**, running locally out of the box on **SQLite** with zero container setup while remaining 100% **PostgreSQL 16-compatible** via a single `DATABASE_URL` environment variable.

## System Overview

- **109 HTTP Endpoints:** `107` versioned routes under `/api/v1/*` plus `2` root operational probes (`GET /health` liveness and `GET /ready` readiness).
- **25 Relational Tables across 18 Alembic Migrations:** Single linear migration head (`0001_create_users_table` through `0018_create_revoked_tokens`), strictly portable between SQLite and PostgreSQL.
- **327 Automated Tests across 38 Modules:** End-to-end HTTP API and domain test suite running against real Alembic-migrated databases with zero ORM mocking, verified in dual **SQLite + PostgreSQL 16** CI.

## Key Capabilities

- **Identity, Auth & Security Hardening:** Argon2 password hashing, shared password strength policy (`8..128` chars, mixed case + digit), JWT access/refresh tokens with `jti` claims, server-side refresh token revocation (`POST /api/v1/auth/logout` backed by `revoked_tokens`), pure-Python sliding-window auth rate limiting (`429 rate_limit_exceeded` + `Retry-After`), single-use SHA-256 email verification and password-reset flows with `email_logs` audit persistence, production JWT secret startup guard, user workload quotas/availability, and System Admin controls.
- **Multi-Journal Management & Per-Journal RBAC:** Multiple independent journals on one platform with per-journal roles (`chief_editor`, `handling_editor`, `reviewer`, `author`), configurable editorial policies (`anonymity_mode`, `min_reviewers`, `require_desk_review`, `require_plagiarism_check`, `require_technical_check_pass`, workflow automation toggles, SLA deadlines, and optional APC settings), active-journal role discovery, and scoped user search.
- **Manuscript Submissions, PDF Preflight & Metadata Extraction:** Ordered co-authors with ISO 7064 ORCID validation and registered co-author read-only access, sequential immutable PDF versions (`v1`, `v2`, ...) via `StorageAdapter`, hard PDF Preflight Validation (`422` on corrupted or image-only PDFs), deterministic `DocumentMetadataExtractor` (section parser plus TF-IDF extractive-summary and keyword fallbacks), stateless form pre-fill (`POST /api/v1/manuscripts/extract-metadata`), non-destructive `v1` draft auto-fill, and round-scoped role-enforced downloads.
- **Editorial Workflow State Machine, Peer Review & Anonymity Masking:** Centralized validated transitions (`draft -> submitted -> desk_review -> under_review -> revision_requested -> accepted -> production -> published`, plus `rejected` / `withdrawn`) with an immutable `manuscript_status_history` audit trail, editorial Self-COI recusal, structured 1–5 peer reviews, server-side masking across `double_anonymous`, `single_anonymous`, and `open` modes (including anonymized PDF download filenames), stale-invitation cleanup, and audited Chief Editor quality-gate overrides.
- **Plagiarism Screening & Research Integrity Signals:** Deterministic pure-Python TF-IDF + 5-gram shingle `LocalPlagiarismProvider` with multi-tenant `cross_journal_unpublished` confidentiality masking, `potential_double_submission` detection, and `require_plagiarism_check` acceptance gate; automated non-blocking `TechnicalCheckReport` on submit/resubmit covering scholarly structure, Double-Anonymous Leak Check, `methodology_and_reproducibility`, `statistical_sanity`, `text_integrity_anomalies` (filtering running headers, footers, publisher boilerplate, and numeric tables before repetition/entropy analysis), and same-journal `prior_rejected_resubmission` checks.
- **ORCID Lookup & 80% Workflow Automation (Human-in-the-Loop):** ISO 7064 Mod 11-2 ORCID validation with offline-safe public ORCID v3.0 lookup (`GET /api/v1/orcid/{orcid}`); pure-Python TF-IDF journal recommendation (`POST /api/v1/journals/recommend`) and ranked editor/reviewer matching enforcing a deterministic 3-rule COI engine (`self_author_or_coauthor`, `shared_affiliation`, `prior_coauthorship`), active/annual quotas, availability, and historical reliability; automated `EditorInvitation` preview RBAC, decline auto-fallback, revision re-invitation, `reviews_quorum_reached` alerts, idempotent SLA Automation Sweeps (`POST /api/v1/admin/automation/run-sweep` + optional FastAPI `lifespan` loop), and journal workflow-delay dashboards—keeping desk review, formal decisions, and publication strictly human-triggered.
- **Notifications, Email Audit & Per-Journal Templates:** Persistent in-app notification inbox with `unread_count` badge counter, pluggable `EmailAdapter` (`DatabaseEmailAdapter` default + optional non-fatal `SmtpEmailAdapter`), System Admin audit log (`GET /api/v1/admin/email-logs`) covering both workflow and auth verification/password-reset emails, and a 17-event customizable per-journal email template catalog.
- **Volumes, Issues, Production, Crossref Citation Validation & Open-Access Publishing:** Numbered Volumes and Issues management, production camera-ready PDF uploads, automated in-text vs. bibliography citation validation with offline-safe Crossref DOI verification (`POST /api/v1/manuscripts/{id}/versions/{v}/reference-checks`, `GET /api/v1/manuscripts/{id}/reference-checks`), deterministic unique DOI minting (`{doi_prefix}/{slug}.{year}.{id}`), unauthenticated Open-Access Public Reader (issue TOC, search, XSS-safe HTML5 view, PDF stream), BibTeX/RIS/CSL-JSON citation exports, and paginated OAI-PMH / Crossref-style metadata indexing feed (`GET /api/v1/indexing/articles`).
- **Journal, Article & Reviewer Analytics:** Anonymous `view` and `download` tracking (`article_metric_events`) surfaced as aggregate counts on public article endpoints, Chief Editor journal analytics dashboard (`GET /api/v1/journals/{id}/analytics`), and dedicated caller (`GET /api/v1/users/me/reviewer-stats`) and per-journal (`GET /api/v1/journals/{id}/reviewer-stats`) reviewer workload and reliability statistics.
- **Optional APC Invoicing & Publication Quality Gate:** Automatic `ApcInvoice` issuance upon acceptance for `apc_enabled` journals (plus manual Chief Editor issuance), zero-cost simulated payments with unique receipts, author waiver requests, Chief Editor waiver approvals and simulated refunds, and the `production -> published` APC payment gate (`409 apc_payment_required`) with audited Chief Editor override.
- **Operational Observability:** Unauthenticated `GET /health` liveness check and `GET /ready` readiness probe verifying live database connectivity (`SELECT 1`) and storage directory read/write health (`200 ready` or `503 not_ready`).

## Quickstart

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
alembic upgrade head
python -m scripts.seed_demo
uvicorn app.main:app --reload
```

### macOS / Linux (POSIX)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
alembic upgrade head
python -m scripts.seed_demo
uvicorn app.main:app --reload
```

`alembic upgrade head` applies all **18 migrations** (`0001`–`0018`, head `0018_create_revoked_tokens`) to create the 25 relational tables.

Once running:
- **Interactive Swagger UI:** http://127.0.0.1:8000/docs
- **ReDoc:** http://127.0.0.1:8000/redoc
- **OpenAPI Schema (JSON, 109 endpoints):** http://127.0.0.1:8000/openapi.json
- **Liveness Health Check:** http://127.0.0.1:8000/health
- **Production Readiness Probe (DB + Storage):** http://127.0.0.1:8000/ready

## Running Tests & CI Verification

```powershell
pytest
```

The automated test suite comprises **327 tests across 38 modules** in `tests/`. Each test run initializes an isolated database through the real Alembic migrations (`0001`–`0018` via `alembic upgrade head`) and exercises the full HTTP API boundary (`/api/v1/...`, `/health`, `/ready`) with zero ORM mocking. Set `TEST_DATABASE_URL` to run the same suite directly against PostgreSQL.

### Dual SQLite + PostgreSQL 16 CI

GitHub Actions ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) runs two independent jobs on every push and pull request targeting `main`:

1. **SQLite CI:** Verifies a single Alembic migration head (`alembic heads`), executes `alembic upgrade head`, runs `python -m scripts.seed_demo` twice to prove idempotency, and runs `pytest -v`.
2. **PostgreSQL 16 Verification:** Provisions a live `postgres:16` service container, installs `psycopg[binary]`, verifies the single Alembic head, runs `alembic upgrade head` from scratch and double-runs `python -m scripts.seed_demo`, then executes the full `pytest -v` suite against PostgreSQL (`TEST_DATABASE_URL`).

## Switching to PostgreSQL

No application or migration code changes are required. Install `psycopg[binary]` (or `psycopg2-binary`) and set `DATABASE_URL` in `.env`:

```env
DATABASE_URL="postgresql+psycopg://USER:PASSWORD@HOST:5432/DBNAME?sslmode=require"
```

Then run:

```bash
alembic upgrade head
python -m scripts.seed_demo
```

## Seeded Demo Data & Accounts

Running `python -m scripts.seed_demo` is **idempotent** (safe to run repeatedly without duplicating records). It populates **13 users**, **2 journals**, **13 memberships**, **6 manuscripts**, **2 volumes**, **3 issues**, **8 article metric events**, and **1 paid APC invoice**:

- **`jcs-research` (*Journal of Computing Systems*):** `double_anonymous`, `min_reviewers=2`, `require_desk_review=true`, `apc_enabled=false`, DOI prefix `10.9999`. Seeded with **Volume 1** (Issue 1 `published`, Issue 2 `draft`) and 4 manuscripts across `draft`, `submitted` (with an overdue automated `EditorInvitation` ready to demo `POST /api/v1/admin/automation/run-sweep` auto-reassignment), `under_review` (with 1 completed review and 1 warning-level pending review invitation ready for `GET /api/v1/journals/{id}/workflow-delays`), and `revision_requested` (co-authored with `reviewer.coi.coauthor` to demonstrate prior-coauthorship COI).
- **`open-bio-data` (*Open Biomedical Data Journal*):** `open` review, `min_reviewers=1`, `require_desk_review=false`, **`apc_enabled=true`** ($500.00 USD / `50000` cents), DOI prefix `10.9998`. Seeded with **Volume 1, Issue 1 (`published`)**, 1 `accepted` manuscript (ready to demonstrate production and APC workflows), and 1 **`published`** open-access article with a minted DOI, pages `1-14`, 5 `view` + 3 `download` `article_metric_events`, and a **`paid` `ApcInvoice`** with receipt.

All seeded accounts share the demo password (and are pre-verified with `is_email_verified=true`):

> **Password:** `DemoPassword123!`

| Email | Name | Platform / Journal Roles |
| --- | --- | --- |
| `admin@journal-platform.org` | Dr. Elena Vance | **System Admin** |
| `chief.cs@journal-platform.org` | Prof. Marcus Sterling | `chief_editor` in `jcs-research` (`double_anonymous`) |
| `editor.cs@journal-platform.org` | Dr. David Chen | `handling_editor` in `jcs-research` |
| `editor.ml@journal-platform.org` | Dr. Maya Lin | `handling_editor` in `jcs-research` (SLA reassignment fallback candidate) |
| `chief.bio@journal-platform.org` | Prof. Claire Moreau | `chief_editor` in `open-bio-data` (`open`, APC enabled) |
| `editor.bio@journal-platform.org` | Dr. Sofia Alvarez | `handling_editor` in `open-bio-data` |
| `reviewer1@uni-alpha.edu` | Prof. Liam O'Connor | `reviewer` in `jcs-research` & `open-bio-data` |
| `reviewer2@uni-beta.edu` | Dr. Priya Patel | `reviewer` in `jcs-research` |
| `reviewer3@uni-gamma.edu` | Dr. Henrik Lindholm | `reviewer` in `open-bio-data` |
| `reviewer.coi.aff@uni-delta.edu` | Dr. Owen Miller | `reviewer` in `jcs-research` (shares affiliation with `author1` — shared-affiliation COI demo) |
| `reviewer.coi.coauthor@uni-zeta.edu` | Dr. Nadia Kowalski | `reviewer` in `jcs-research` (prior co-author with `author1` — co-authorship COI demo) |
| `author1@uni-delta.edu` | Dr. Hannah Brooks | `author` in `jcs-research` (owns `draft`, `submitted`, `under_review`, `revision_requested` manuscripts) |
| `author2@uni-epsilon.edu` | Dr. Kenji Takahashi | `author` in `open-bio-data` (owns `accepted` and `published` manuscripts) |

## Documentation

- [Domain Glossary](GLOSSARY.md) — Canonical scholarly publishing vocabulary.
- [Developer & API Integration Manual](docs/api-manual.md) — Auth, error envelope, pagination, RBAC matrix, double-anonymous masking contract, and end-to-end walkthroughs for frontend & QA teammates.
- [System Architecture & Diagrams](docs/architecture.md) — Layered architecture, 25-table Mermaid ERD (`0001`–`0018`), automation pipeline, workflow state machine, and double-anonymous sequence diagram.
- [Requirements Traceability](docs/requirements-traceability.md) — Mapping of SFWE343 Topic 2 requirements to endpoints, domain modules, and all 36 automated test suites.
- [Architecture Decision Records](docs/adr/) — Concise records documenting key design choices (`ADR-0001` through `ADR-0005`).
