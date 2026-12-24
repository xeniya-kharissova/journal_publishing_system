# System Architecture & Diagrams

This document describes the layered modular architecture, relational data model, workflow state machine, and double-anonymous peer-review protocol of the Scholarly Journal Publishing & Peer-Review Management Backend.

---

## 1. Layered Modular Architecture

The backend separates HTTP transport, domain logic, persistence, and swappable external integrations into four strict layers:

```mermaid
flowchart TD
    Client["Frontend / QA / API Clients"] --> Router["API / Router Layer (app/api/v1/)<br/>FastAPI routes, Pydantic v2 schemas, JWT & RBAC deps"]
    Router --> Service["Service Layer (app/services/)<br/>Workflow state machine, anonymity projection, quality gates, COI checks"]
    Service --> Models["Data / ORM Layer (app/models/ + alembic/)<br/>SQLAlchemy 2.0 entities, FK & unique constraints, migrations"]
    Service --> Adapters["Adapter Layer (app/adapters/)<br/>Swappable interfaces: StorageAdapter, EmailAdapter, PlagiarismProvider, DocumentMetadataExtractor, OrcidLookupAdapter, ReferenceVerificationClient"]
    Models --> DB[("SQLite (default) or PostgreSQL<br/>via DATABASE_URL")]
    Adapters --> FS["Local Filesystem Storage (./storage)"]
    Adapters --> Mail["Database Audit (default) or Optional SMTP"]
    Adapters --> Sim["Pure-Python Similarity Core (TF-IDF + 5-gram Shingles + Extractive Summary)"]
    Adapters --> Orcid["ORCID ISO 7064 Validator + Optional Public API v3.0"]
    Adapters --> Crossref["Pure-Python Citation Parser + Optional Crossref REST API"]
```

- **API / Router Layer (`app/api/v1/`, `app/api/deps.py`, `app/schemas/`, `app/main.py`):** Exposes **109 HTTP endpoints** (`107` versioned routes under `/api/v1/*` plus unauthenticated operational probes `GET /health` and `GET /ready` verifying database `SELECT 1` and storage directory health). Handles HTTP routing, request validation (including ISO 7064 ORCID normalization), pagination, Bearer JWT extraction, sliding-window auth rate limiting (`app/core/rate_limit.py`), per-journal and cross-journal RBAC dependencies (`get_current_user`, `require_system_admin`, `require_chief_editor_or_admin`, `require_journal_roles`), adapter dependency factories (`get_storage_adapter`, `get_email_adapter`, `get_plagiarism_provider`, `get_metadata_extractor`, `get_orcid_client`, `get_reference_verification_client`), and structured JSON error envelopes. Never contains raw business rules. Application startup (`app/main.py` + `app/core/config.py`) also enforces a fail-fast production JWT secret guard when `ENVIRONMENT=production`.
- **Service Layer (`app/services/`):** Owns all business invariants across four core domains:
  - *Identity, Journals & RBAC:* authentication hardening including password strength policy, refresh token revocation (`revoked_tokens`), single-use SHA-256 email verification and password reset, and `email_logs` audit persistence for auth emails (`auth_service.py`); active-user guards and minimal-projection directory search (`user_service.py`, `journal_service.py`); ORCID lookup validation (`orcid_service.py`).
  - *Submissions, Screening & Workflow Automation:* hard PDF Preflight Validation (`invalid_pdf_structure` / `unextractable_pdf_text`), stateless metadata extraction, and non-destructive draft auto-fill (`manuscript_service.py`); automated technical checks, Double-Anonymous Leak Check, and Research Integrity Signals (`methodology_and_reproducibility`, `statistical_sanity`, `text_integrity_anomalies` with running-header/footer/boilerplate/numeric-table filtering, and same-journal `prior_rejected_resubmission`) plus the `require_technical_check_pass` pre-review gate (`technical_check_service.py`, `workflow_service.py`); local plagiarism corpus construction and multi-tenant privacy enforcement (`plagiarism_service.py`); pure-Python TF-IDF journal/editor/reviewer auto-matching with quotas, availability, reliability metrics, and deterministic 3-rule COI (`matching_service.py`).
  - *Editorial Workflow, Peer Review, Notifications & SLA:* centralized state-machine transitions (`workflow_service.py`); editorial Self-COI recusal (`is_manuscript_author_or_coauthor` + `has_editorial_access`), registered co-author read-only access, round-scoped reviewer version access, and role-/anonymity-aware DTO/filename projection (`manuscript_service.py`, `review_service.py`, `workflow_service.py`); automated editor invitations (`editor_invitation_service.py`), review invitation cancellation, acceptance quality gates (`min_reviewers`, `require_plagiarism_check` in `decision_service.py`), idempotent SLA Automation Sweeps and workflow-delay monitoring (`sla_service.py`), and COI-filtered workflow notifications with 17-template rendering (`notification_service.py`, `email_templates.py`).
  - *Publishing, Citations, Analytics & APC:* volumes/issues/production/DOI publication and open-access public reader visibility (`publishing_service.py`); optional APC invoicing, simulated payments/waivers/refunds, and pre-publication APC quality gate (`apc_service.py`); automated production citation/reference validation (`reference_validation_service.py`); BibTeX/RIS/CSL-JSON citation export plus OAI-PMH / Crossref-style metadata harvesting (`citation_service.py`, backed by `app/api/v1/public.py` and `app/api/v1/indexing.py` with zero new DB tables); and anonymous public article view/download tracking, Chief Editor journal analytics, and caller/per-journal reviewer statistics (`analytics_service.py`).
- **Data / ORM Layer (`app/models/`, `alembic/versions/`):** Declarative SQLAlchemy 2.0 models defining **25 relational tables** with explicit foreign keys, unique constraints, check constraints, and **18 portable Alembic migrations** (`0001`–`0018`, single Alembic head `0018_create_revoked_tokens`), verified continuously in dual SQLite + PostgreSQL 16 CI.
- **Adapter Layer (`app/adapters/`):** Abstract interfaces with zero-cost local defaults (`LocalFilesystemStorageAdapter`, `DatabaseEmailAdapter` + optional `SmtpEmailAdapter`, `LocalPlagiarismProvider` and `LocalDocumentMetadataExtractor` backed by the reusable stdlib `similarity.py` core, `OrcidClient` with offline-safe fallback, and `CrossrefReferenceVerificationClient` with offline-safe fallback) cleanly overridable in `pytest` via FastAPI dependency overrides.

---

## 2. Entity-Relationship Diagram (ERD)

Matches all **25 relational tables** in the live Alembic schema across migrations `0001`–`0018` (single head `0018_create_revoked_tokens`):

```mermaid
erDiagram
    users {
        int id PK
        string email UK
        string password_hash
        string full_name
        string affiliation
        string orcid
        json expertise_keywords
        int max_active_reviews
        int max_active_edits
        int annual_edit_quota
        int annual_review_quota
        bool is_available
        bool is_system_admin
        bool is_active
        bool is_email_verified
    }

    email_verification_tokens {
        int id PK
        int user_id FK
        string token_hash UK
        datetime expires_at
        datetime used_at
        datetime created_at
    }

    password_reset_tokens {
        int id PK
        int user_id FK
        string token_hash UK
        datetime expires_at
        datetime used_at
        datetime created_at
    }

    revoked_tokens {
        int id PK
        string jti UK
        int user_id FK
        datetime expires_at
        datetime revoked_at
    }

    journals {
        int id PK
        string title
        string slug UK
        string issn
        string doi_prefix
        bool apc_enabled
        int apc_amount_cents
        string apc_currency
        bool is_active
    }

    journal_workflow_configs {
        int id PK
        int journal_id FK,UK
        string anonymity_mode
        int min_reviewers
        bool require_desk_review
        bool require_plagiarism_check
        bool require_technical_check_pass
        bool auto_assign_editor
        bool auto_invite_reviewers
        bool auto_run_plagiarism_on_submit
        int editor_invitation_sla_days
        int reviewer_invitation_response_days
        int desk_review_sla_days
        int review_sla_days
        int decision_sla_days
        int revision_sla_days
    }

    journal_memberships {
        int id PK
        int journal_id FK
        int user_id FK
        string role
        int assigned_by_id FK
    }

    manuscripts {
        int id PK
        int journal_id FK
        int submitter_id FK
        int assigned_editor_id FK
        string title
        text abstract
        string status
        int current_version_number
        int current_review_round
        datetime stage_entered_at
        datetime last_reminder_sent_at
        datetime submitted_at
        datetime decided_at
        datetime published_at
        string doi UK
        int issue_id FK
        string page_range
    }

    volumes {
        int id PK
        int journal_id FK
        int number
        int year
        string title
        datetime created_at
        datetime updated_at
    }

    issues {
        int id PK
        int volume_id FK
        int number
        string title
        string status
        datetime published_at
        datetime created_at
        datetime updated_at
    }

    manuscript_authors {
        int id PK
        int manuscript_id FK
        int author_order
        string full_name
        string email
        string affiliation
        string orcid
        bool is_corresponding
        int user_id FK
    }

    manuscript_versions {
        int id PK
        int manuscript_id FK
        int version_number
        string file_key UK
        string original_filename
        int file_size_bytes
        text extracted_text
        text response_to_reviewers
        int uploaded_by_id FK
    }

    manuscript_status_history {
        int id PK
        int manuscript_id FK
        string from_status
        string to_status
        int changed_by_id FK
        text note
        datetime created_at
    }

    review_invitations {
        int id PK
        int manuscript_id FK
        int reviewer_id FK
        int review_round
        string status
        int invited_by_id FK
        datetime due_at
        datetime reminder_sent_at
        datetime responded_at
        text decline_reason
    }

    reviews {
        int id PK
        int invitation_id FK,UK
        int manuscript_id FK
        int manuscript_version_id FK
        int reviewer_id FK
        int review_round
        int originality_score
        int methodology_score
        int clarity_score
        int significance_score
        string recommendation
        text comments_to_author
        text confidential_comments_to_editor
    }

    editorial_decisions {
        int id PK
        int manuscript_id FK
        int review_round
        int manuscript_version_number
        int decided_by_id FK
        string decision
        text decision_letter
        text override_reason
    }

    notifications {
        int id PK
        int user_id FK
        string event_type
        string title
        text body
        string entity_type
        int entity_id
        bool is_read
        datetime created_at
    }

    email_logs {
        int id PK
        string recipient_email
        string subject
        text body
        string status
        string provider
        text error_message
        datetime created_at
    }

    journal_email_templates {
        int id PK
        int journal_id FK
        string event_type
        string subject_template
        text body_template
        bool is_active
        datetime updated_at
    }

    plagiarism_reports {
        int id PK
        int manuscript_id FK
        int manuscript_version_id FK
        int version_number
        float similarity_score
        string status
        bool potential_double_submission
        text matched_sources_json
        int checked_by_id FK
        datetime created_at
    }

    technical_check_reports {
        int id PK
        int manuscript_id FK
        int manuscript_version_id FK
        int version_number
        string status
        text checks_json
        datetime created_at
    }

    reference_validation_reports {
        int id PK
        int manuscript_id FK
        int manuscript_version_id FK
        int version_number
        string status
        int in_text_citations_count
        int references_count
        text report_json
        int checked_by_id FK
        datetime created_at
    }

    editor_invitations {
        int id PK
        int manuscript_id FK
        int editor_id FK
        string status
        int invited_by_id FK
        bool is_automated
        datetime due_at
        datetime reminder_sent_at
        datetime responded_at
        text decline_reason
        datetime created_at
        datetime updated_at
    }

    article_metric_events {
        int id PK
        int manuscript_id FK
        int journal_id FK
        string event_type
        datetime created_at
    }

    apc_invoices {
        int id PK
        string invoice_number UK
        int manuscript_id FK,UK
        int journal_id FK
        int payer_user_id FK
        int amount_cents
        string currency
        string status
        bool waiver_requested
        text waiver_request_reason
        datetime waiver_requested_at
        text waiver_reason
        int waived_by_id FK
        datetime waived_at
        datetime paid_at
        int paid_by_id FK
        string receipt_number UK
        text refund_reason
        int refunded_by_id FK
        datetime refunded_at
        datetime created_at
        datetime updated_at
    }

    journals ||--|| journal_workflow_configs : "has config"
    journals ||--o{ journal_memberships : "has members"
    journals ||--o{ journal_email_templates : "customizes templates"
    users ||--o{ journal_memberships : "holds roles"
    users ||--o{ email_verification_tokens : "verifies email"
    users ||--o{ password_reset_tokens : "requests reset"
    users ||--o{ revoked_tokens : "revokes refresh tokens"
    users ||--o{ notifications : "receives"
    journals ||--o{ manuscripts : "receives"
    journals ||--o{ volumes : "publishes"
    volumes ||--o{ issues : "contains"
    issues ||--o{ manuscripts : "includes"
    users ||--o{ manuscripts : "submits / handles"
    manuscripts ||--o{ manuscript_authors : "has co-authors"
    manuscripts ||--o{ manuscript_versions : "has versions"
    manuscripts ||--o{ manuscript_status_history : "logs transitions"
    manuscripts ||--o{ review_invitations : "has invitations"
    users ||--o{ review_invitations : "invited as reviewer"
    review_invitations ||--o| reviews : "produces"
    manuscript_versions ||--o{ reviews : "evaluated on"
    manuscripts ||--o{ editorial_decisions : "has decisions"
    manuscripts ||--o{ plagiarism_reports : "has similarity reports"
    manuscript_versions ||--o{ plagiarism_reports : "screened by"
    users ||--o{ plagiarism_reports : "checked by"
    manuscripts ||--o{ technical_check_reports : "has technical checks"
    manuscript_versions ||--o{ technical_check_reports : "validated by"
    manuscripts ||--o{ reference_validation_reports : "has reference checks"
    manuscript_versions ||--o{ reference_validation_reports : "checked by"
    users ||--o{ reference_validation_reports : "triggered by"
    manuscripts ||--o{ editor_invitations : "has editor invitations"
    users ||--o{ editor_invitations : "invited as editor"
    manuscripts ||--o{ article_metric_events : "records engagement"
    journals ||--o{ article_metric_events : "aggregates engagement"
    manuscripts ||--o| apc_invoices : "billed by"
    journals ||--o{ apc_invoices : "issues invoices"
    users ||--o{ apc_invoices : "pays"
```

---

## 2b. Human-in-the-Loop Automation Pipeline (10b)

Operational tasks run automatically inside service transactions while preserving the three strictly human-triggered academic decisions (desk review when enabled, `EditorialDecision`, and final publication):

```mermaid
flowchart LR
    Submit["Author Submit / Resubmit"] --> Tech["Auto Technical Check"]
    Submit --> AutoEd["Auto Invite #1 COI-Free Editor"]
    Submit --> AutoPlag["Auto Plagiarism Check"]
    AutoPlag -->|">=30% or Double Sub"| PlagAlert["plagiarism_flagged Alert"]
    AutoEd --> Preview["Pending Read-Only Preview<br/>(403 on PDF & Actions)"]
    Preview -->|Decline| FallbackEd["Auto Fallback to Next Editor<br/>(or Escalate to Chief)"]
    Preview -->|Accept| DeskOrRev{"require_desk_review?"}
    DeskOrRev -->|true| Desk["Human Desk Review"]
    Desk -->|"Human Advance"| AutoRev["Auto Invite Top-K COI-Free Reviewers"]
    DeskOrRev -->|false| AutoRev
    AutoRev -->|Decline| FallbackRev["Auto Backfill Next Reviewer<br/>(or Escalate to Editor)"]
    AutoRev --> Reviews["Reviewers Submit Reviews"]
    Reviews -->|"count >= min_reviewers"| Quorum["reviews_quorum_reached Summary"]
    Quorum --> HumanDec["Human EditorialDecision"]
```

---

## 3. Editorial Workflow State Machine

All transitions are enforced centrally by `app/services/workflow_service.py` and logged immutably to `manuscript_status_history`:

```mermaid
stateDiagram-v2
    [*] --> draft
    draft --> submitted : author submits (requires v1 PDF + non-empty abstract)
    draft --> withdrawn : author withdraws

    submitted --> desk_review : editor starts desk review
    submitted --> under_review : editor advances (only if require_desk_review=false)
    submitted --> withdrawn : author withdraws

    desk_review --> under_review : editor advances (technical check gate if enabled or Chief override; sets round=1)
    desk_review --> rejected : editor desk-rejects (rationale required)
    desk_review --> withdrawn : author withdraws

    under_review --> revision_requested : decision minor_revision / major_revision
    under_review --> accepted : decision accept (min_reviewers + plagiarism gates or Chief override)
    under_review --> rejected : decision reject
    under_review --> withdrawn : author withdraws

    revision_requested --> under_review : author uploads newer PDF & resubmits (round += 1)
    revision_requested --> withdrawn : author withdraws

    accepted --> production : editor moves to production
    accepted --> withdrawn : author withdraws

    production --> published : editor publishes article (paid/waived APC gate if apc_enabled or Chief override)

    rejected --> [*]
    withdrawn --> [*]
    published --> [*]
```

---

## 4. Double-Anonymous Peer-Review Sequence

Illustrates server-side identity masking when `anonymity_mode == double_anonymous`:

```mermaid
sequenceDiagram
    actor Editor as Handling Editor
    actor Reviewer as Invited Reviewer
    actor Author as Submitting Author
    participant API as FastAPI + Service Layer
    participant DB as Relational DB

    Editor->>API: POST /manuscripts/{id}/invitations (reviewer_id)
    API->>DB: Verify non-conflicted editor access, reviewer role, COI (not author/co-author/calling/assigned editor), no duplicate
    API-->>Editor: 201 ReviewInvitation (status=pending)

    opt Editor cancels open invitation before review submission
        Editor->>API: POST /review-invitations/{inv_id}/cancel
        API->>DB: Transition pending/accepted -> cancelled (revokes reviewer access)
        API-->>Editor: 200 ReviewInvitation (status=cancelled)
    end

    Reviewer->>API: POST /review-invitations/{inv_id}/accept
    API->>DB: Transition invitation pending -> accepted
    API-->>Reviewer: 200 ReviewInvitation (status=accepted)

    Reviewer->>API: GET /manuscripts/{id} & GET /versions/{v}/download
    API->>DB: Enforce round-scoped version access + workflow_config (double_anonymous)
    API-->>Reviewer: 200 Masked ManuscriptResponse & PDF (filename="manuscript_{id}_v{v}.pdf")

    Reviewer->>API: GET /manuscripts/{id}/status-history
    API->>DB: Load status history + workflow_config (double_anonymous)
    API-->>Reviewer: 200 [ManuscriptStatusHistoryResponse(changed_by_id=null, note=null)]

    Reviewer->>API: POST /review-invitations/{inv_id}/review (scores, comments_to_author, confidential_comments_to_editor)
    API->>DB: Persist Review & mark invitation completed
    API-->>Reviewer: 201 ReviewResponse

    Author->>API: GET /manuscripts/{id}/reviews
    API->>DB: Load reviews + workflow_config (double_anonymous)
    API-->>Author: 200 [ReviewResponse(reviewer_label="Reviewer #1", reviewer_id=null, reviewer_name=null, confidential_comments_to_editor=null)]

    Editor->>API: GET /manuscripts/{id}/reviews
    API->>DB: Load reviews (editorial viewer role)
    API-->>Editor: 200 [ReviewResponse(reviewer_id, reviewer_name, confidential_comments_to_editor)]
```
