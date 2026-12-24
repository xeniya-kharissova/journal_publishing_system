# Developer & API Integration Manual

A practical reference for **Frontend**, **QA**, and **Backend** teammates integrating against the Scholarly Journal Publishing & Peer-Review Management API.

---

## 1. Base URL, Versioning & Health

| Purpose | URL (Local Dev) |
| --- | --- |
| API v1 Base URL | `http://127.0.0.1:8000/api/v1` |
| Health Check | `GET http://127.0.0.1:8000/health` |
| Readiness Probe | `GET http://127.0.0.1:8000/ready` |
| Swagger UI | `http://127.0.0.1:8000/docs` |
| OpenAPI Schema (JSON) | `http://127.0.0.1:8000/openapi.json` |

All **109 HTTP endpoints** consist of **107 versioned API routes** strictly additive under `/api/v1/...` plus the **2 root operational probes** (`GET /health` and `GET /ready`). CORS is pre-configured for `http://localhost:3000`, `http://localhost:5173`, `http://127.0.0.1:3000`, and `http://127.0.0.1:5173` (configurable via `CORS_ORIGINS` in `.env`) and exposes `Content-Disposition` via `Access-Control-Expose-Headers` so cross-origin browser clients can read server-supplied PDF filenames.

---

## 2. Authentication (JWT Bearer Flow)

1. **Register** (`POST /api/v1/auth/register`): creates an active user account with `is_email_verified=false` (returns `201 Created` with user profile), generates a single-use SHA-256 hashed verification token (default 24h expiry via `EMAIL_VERIFICATION_TOKEN_EXPIRE_HOURS`), and dispatches verification instructions via `EmailAdapter` (persisting an audit entry into `email_logs`, inspectable by System Admins via `GET /api/v1/admin/email-logs`, without failing registration if SMTP is unconfigured). Enforces the password strength policy (`8..128` chars, at least one uppercase letter, lowercase letter, and digit; rejects repeated single-character strings, common weak passwords, and passwords matching the user's email address with `422 validation_error`).
2. **Login** (`POST /api/v1/auth/login`): exchange `email` + `password` for an `access_token` (default 30 min) and `refresh_token` (default 7 days). Does not apply the password strength validator so legacy accounts are never locked out. When `REQUIRE_EMAIL_VERIFICATION=true` (default `false`), unverified non-admin accounts are rejected with `403 Forbidden` (`code="email_not_verified"`).
3. **Authenticate requests**: send the access token in the `Authorization` header:
   ```http
   Authorization: Bearer <access_token>
   ```
4. **Refresh** (`POST /api/v1/auth/refresh`): exchange `{ "refresh_token": "<refresh_token>" }` for a fresh token pair when the access token expires. Access tokens cannot be used on `/refresh`, deactivated accounts are rejected with `403 Forbidden`, and refresh tokens whose `jti` has been revoked via `/logout` are rejected with `401 Unauthorized` (`code="token_revoked"`). Legacy refresh tokens lacking a `jti` claim remain backwards-compatible.
5. **Logout / Refresh Token Revocation** (`POST /api/v1/auth/logout`): accepts `{ "refresh_token": "<refresh_token>" }`, validates the refresh token, idempotently persists its `jti` into `revoked_tokens`, and returns `204 No Content`. Subsequent calls to `/auth/refresh` with that token fail with `401 token_revoked`.
6. **Email Verification Confirm** (`POST /api/v1/auth/email-verification/confirm`): accepts `{ "token": "<raw_token>" }`, validates token existence, expiry, and unused state (`400 Bad Request` otherwise; `403 Forbidden` if deactivated), sets `user.is_email_verified = true`, marks `used_at`, and atomically invalidates any other open verification tokens for that user (returns `200 OK`).
7. **Email Verification Resend** (`POST /api/v1/auth/email-verification/resend`, authenticated): returns `202 Accepted`; if the authenticated user is not yet verified, invalidates prior open tokens, dispatches a fresh verification token via `EmailAdapter`, and records an `email_logs` audit entry (idempotent no-op returning `202` with no email or log entry if already verified).
8. **Password Reset Request** (`POST /api/v1/auth/password-reset/request`): accepts `{ "email": "<email>" }` and always returns a uniform `202 Accepted` response (`{ "message": "..." }`) to prevent user email enumeration. For active matching accounts, generates a cryptographically random single-use token (stored exclusively as a SHA-256 hash in `password_reset_tokens` with a short expiry, default 30 minutes via `PASSWORD_RESET_TOKEN_EXPIRE_MINUTES`), dispatches reset instructions through `EmailAdapter`, and records an `email_logs` audit entry (unknown or deactivated emails produce no `email_logs` row).
9. **Password Reset Confirmation** (`POST /api/v1/auth/password-reset/confirm`): accepts `{ "token": "<raw_token>", "new_password": "<strong password>" }` (enforcing the shared password strength policy), validates token existence, expiry, and unused state (`400 Bad Request` otherwise; `403 Forbidden` if the account has been deactivated), hashes `new_password` with Argon2, marks `user.is_email_verified = true`, marks the token used (`used_at`), and atomically invalidates any other open reset and email verification tokens for that user (returns `200 OK`).
10. **Auth Rate Limiting (`429 Too Many Requests`)**: `POST /api/v1/auth/login` (`30/min`), `POST /api/v1/auth/register` (`30/min`), `POST /api/v1/auth/password-reset/request` (`5/min`), `POST /api/v1/auth/password-reset/confirm` (`30/min`), `POST /api/v1/auth/email-verification/resend` (`5/min`), and `POST /api/v1/auth/email-verification/confirm` (`30/min`) are protected by a bounded-memory pure-Python in-memory sliding-window rate limiter (`RATE_LIMIT_ENABLED=true` by default; configurable via `RATE_LIMIT_WINDOW_SECONDS`, `RATE_LIMIT_LOGIN_MAX_REQUESTS`, `RATE_LIMIT_REGISTER_MAX_REQUESTS`, `RATE_LIMIT_PASSWORD_RESET_MAX_REQUESTS`, `RATE_LIMIT_PASSWORD_RESET_CONFIRM_MAX_REQUESTS`, `RATE_LIMIT_EMAIL_VERIFICATION_RESEND_MAX_REQUESTS`, `RATE_LIMIT_EMAIL_VERIFICATION_CONFIRM_MAX_REQUESTS`, and `RATE_LIMIT_TRUSTED_PROXIES`). `X-Forwarded-For` is ignored unless `request.client.host` is explicitly listed in `RATE_LIMIT_TRUSTED_PROXIES`. `POST /api/v1/auth/refresh` is intentionally not rate-limited so background token refresh is never disrupted. Exceeding a limit returns `429 Too Many Requests` with `code="rate_limit_exceeded"` and a `Retry-After` response header.

---

## 3. Structured Error Envelope & Status Codes

Every `4xx` and `5xx` response returns the same JSON envelope:

```json
{
  "code": "quality_gate_not_met",
  "message": "Acceptance quality gates are not satisfied for the current review round.",
  "details": {
    "manuscript_id": 4,
    "violations": [
      { "gate": "min_reviewers", "required": 2, "actual": 1, "review_round": 1 }
    ]
  }
}
```

| HTTP Status | Typical `code` | Meaning |
| --- | --- | --- |
| `400` | `bad_request`, `user_inactive`, `invalid_search_query`, `conflicting_queue_filters`, `invalid_reviewer`, `revised_version_required`, `manuscript_version_required`, `abstract_required_for_submission`, `invalid_email_template_event_type`, `invalid_password_reset_token`, `password_reset_token_already_used`, `password_reset_token_expired`, `invalid_email_verification_token`, `email_verification_token_already_used`, `email_verification_token_expired`, `issue_journal_mismatch`, `issue_required_for_publication`, `invalid_date_format`, `invalid_date_range` | Business precondition failed on input |
| `401` | `unauthorized`, `invalid_credentials`, `invalid_token`, `token_expired`, `token_revoked` | Missing, expired, revoked, or invalid JWT |
| `403` | `forbidden`, `account_deactivated`, `email_not_verified`, `journal_role_required`, `chief_editor_or_admin_required`, `chief_editor_required`, `quality_gate_override_forbidden`, `manuscript_access_forbidden`, `manuscript_version_access_forbidden`, `notification_access_forbidden`, `plagiarism_access_forbidden`, `technical_checks_access_forbidden`, `reference_validation_access_forbidden`, `apc_invoice_access_forbidden`, `apc_payment_forbidden`, `apc_waiver_request_forbidden`, `apc_chief_editor_required`, `global_sweep_forbidden`, `sla_sweep_forbidden` | Authenticated user lacks required role, ownership, email verification (when `REQUIRE_EMAIL_VERIFICATION=true`), or round-scoped access (or is deactivated / recused due to Self-COI) |
| `404` | `not_found`, `manuscript_not_found`, `manuscript_version_not_found`, `journal_not_found`, `notification_not_found`, `plagiarism_report_not_found`, `volume_not_found`, `issue_not_found`, `article_not_found`, `apc_invoice_not_found` | Resource does not exist |
| `409` | `conflict`, `invalid_status_transition`, `editor_conflict_of_interest`, `reviewer_conflict_of_interest`, `duplicate_review_invitation`, `invitation_not_cancellable`, `quality_gate_not_met`, `technical_check_failed`, `duplicate_volume_number`, `duplicate_issue_number`, `issue_has_published_articles`, `manuscript_not_in_production`, `duplicate_doi`, `apc_invoice_already_exists`, `manuscript_not_eligible_for_invoice`, `invalid_invoice_transition`, `apc_receipt_unavailable`, `apc_payment_required` | State conflict, duplicate, COI, or quality gate failure |
| `413` | `file_too_large` | Uploaded PDF exceeds `MAX_UPLOAD_SIZE_BYTES` (20 MB) |
| `415` | `invalid_file_type` | Uploaded file is not `application/pdf` |
| `422` | `validation_error`, `invalid_pdf_structure`, `unextractable_pdf_text`, `invalid_orcid` | Pydantic request schema validation failed, PDF Preflight Validation rejected a corrupted/image-only PDF, or an ORCID iD failed ISO 7064 checksum validation |
| `429` | `rate_limit_exceeded` | Sliding-window rate limit exceeded on protected auth endpoints (includes `Retry-After` header) |
| `500` | `internal_server_error` | Unhandled server error |
| `503` | `service_unavailable` (or `GET /ready` `{"status": "not_ready", ...}`) | Critical dependency (database or storage directory) is degraded |

---

## 4. Pagination Contract

Collection endpoints accept `page` (1-based, default `1`) and `page_size` (`1..100`, default `20`) query parameters and return:

```json
{
  "page": 1,
  "page_size": 20,
  "total": 42,
  "items": [ ... ]
}
```

---

## 5. PDF Multipart Upload & Binary Download

- **Stateless PDF metadata pre-fill:** `POST /api/v1/manuscripts/extract-metadata`
  - Content-Type: `multipart/form-data` (`file`: searchable PDF)
  - Runs hard **PDF Preflight Validation (`422`)** and `DocumentMetadataExtractor` without writing to disk or database.
  - Returns `{title, abstract, keywords, extraction_method, confidence, warnings, extracted_word_count}` for instant submission form pre-fill.
  - Rejects generic/publisher-ID `/Title` metadata (e.g., `pone.0000217 1..8`, `arXiv:...`, `doi:...`) and running headers to fall back to the actual document title line; when no explicit `Keywords:` / `Index Terms:` section is present, deterministically suggests up to 5 non-stopword TF-IDF keywords and appends a `warnings` notice so authors can review or edit them.
- **Upload a manuscript version:** `POST /api/v1/manuscripts/{manuscript_id}/versions`
  - Content-Type: `multipart/form-data`
  - Fields:
    - `file`: required searchable PDF (`application/pdf`, `%PDF-` signature, max 20 MB, passes PDF Preflight Validation: structurally readable with `>= 20` non-whitespace characters and `>= 5` words; corrupted PDFs return `422 invalid_pdf_structure` and blank/image-only scans return `422 unextractable_pdf_text`)
    - `response_to_reviewers`: optional text field (used when uploading revised `v2`, `v3`, ... in `revision_requested`)
  - Only the submitting author may upload while status is `draft` or `revision_requested`. During `production`, the assigned Handling Editor, non-conflicted Chief Editor, or System Admin may upload a final camera-ready PDF version without triggering the Double-Anonymous Leak Check (article is already accepted).
  - Always runs `DocumentMetadataExtractor` and includes `extracted_metadata` + `auto_filled_fields` in `ManuscriptVersionResponse`. On `v1` upload while `status == "draft"`, auto-fills **only blank** `abstract` and empty `keywords` (never overwriting manual author text and never mutating metadata on `v2+` revision uploads).
- **Download a version PDF:** `GET /api/v1/manuscripts/{manuscript_id}/versions/{version_number}/download`
  - Returns raw `application/pdf` bytes with `Content-Disposition: attachment; filename="..."`.
  - When author identity is masked (`double_anonymous` reviewer view), `Content-Disposition` (and `GET /versions`) emits a neutral filename `manuscript_{manuscript_id}_v{version_number}.pdf` instead of the author's uploaded filename.
  - Accessible to: Submitting Author, non-conflicted assigned Handling Editor, non-conflicted journal Chief Editor, System Admin, and Reviewers with an `accepted` or `completed` invitation (`pending`, `declined`, `cancelled`, and uninvited users receive `403 Forbidden`).
  - **Round-scoped reviewer access:** Reviewers can only view (`GET /versions`) and download versions up to the latest review round for which they hold an `accepted` or `completed` invitation; requesting a version uploaded for a later round returns `403 Forbidden` (`code: "manuscript_version_access_forbidden"`).

---

## 6. Role-Based Access Matrix

| Endpoint Group | Public | Author (Owner) | Reviewer (Accepted) | Handling Editor (Assigned) | Chief Editor (Journal) | System Admin |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| `GET /journals`, `GET /journals/{id}`, `POST /journals/recommend` | Yes | Yes | Yes | Yes | Yes | Yes |
| `POST /auth/{register,login,refresh,logout,password-reset/request,password-reset/confirm,email-verification/confirm}` | Yes | Yes | Yes | Yes | Yes | Yes |
| `POST /auth/email-verification/resend` | No | Yes (own) | Yes (own) | Yes (own) | Yes (own) | Yes (own) |
| `GET /users/me`, `PATCH /users/me`, `GET /users/me/journal-roles`, `GET /users/me/reviewer-stats` | No | Yes (own) | Yes (own) | Yes (own) | Yes (own) | Yes (own) |
| `GET /users/search?q=...` | No | No | No | No | Yes (active journal) | Yes |
| `POST /journals`, `PATCH /journals/{id}`, `GET /admin/journals`, `GET /admin/users`, `GET/PATCH /admin/users/{id}` | No | No | No | No | No | Yes |
| `GET/PATCH /journals/{id}/workflow-config` | No | No | No | No | Yes | Yes |
| `GET /journals/{id}/members`, `GET /journals/{id}/reviewer-stats` | No | No | No | Yes (same journal) | Yes | Yes |
| `POST /journals/{id}/members`, `DELETE /journals/{id}/members/{membership_id}` | No | No | No | No | Yes | Yes |
| `GET /journals/{id}/manuscripts` | No | No | No | Yes (assigned only) | Yes | Yes |
| `POST /manuscripts/extract-metadata`, `GET /orcid/{orcid}` | No | Yes (any auth user) | Yes (any auth user) | Yes (any auth user) | Yes (any auth user) | Yes |
| `GET /manuscripts`, `GET /manuscripts/me` | No | Yes (submitted & co-authored) | No | No | No | No |
| `POST /manuscripts`, `PATCH /manuscripts/{id}`, `POST /manuscripts/{id}/{submit,withdraw,resubmit}` | No | Yes (submitter only; `403` for co-authors) | No | No | No | No |
| `POST /manuscripts/{id}/versions` | No | Yes (submitter in `draft` / `revision_requested`) | No | Yes (assigned, `production` only) | Yes (non-COI, `production` only) | Yes (`production` only) |
| `GET /manuscripts/{id}`, `GET /manuscripts/{id}/versions`, `GET /manuscripts/{id}/versions/{v}/download`, `GET /manuscripts/{id}/status-history` | No | Yes (submitter & registered co-authors) | Yes (masked if DA) | Yes | Yes | Yes |
| `POST /manuscripts/{id}/assign-editor` | No | No | No | No | Yes | Yes |
| `GET/POST /manuscripts/{id}/editor-invitations`, `POST /editor-invitations/{id}/cancel` | No | No | No | No | Yes (non-COI) | Yes |
| `GET /editor-invitations/me`, `POST /editor-invitations/{id}/respond` | No | No | No | Invited editor (pending / own) | No | No |
| `POST /manuscripts/{id}/{desk-review,desk-reject,advance-to-review}` | No | No | No | Yes | Yes | Yes |
| `POST/GET /manuscripts/{id}/invitations` | No | No | No | Yes | Yes | Yes |
| `POST /review-invitations/{id}/cancel` | No | No | No | Yes | Yes | Yes |
| `GET /review-invitations`, `GET /review-invitations/{id}`, `POST /review-invitations/{id}/{accept,decline,review}` | No | No | Invited reviewer only | No | No | No |
| `GET /manuscripts/{id}/reviews` | No | Masked (decided rounds only; submitter & registered co-authors) | Own review only | Full unmasked | Full unmasked | Full unmasked |
| `POST /manuscripts/{id}/decisions` | No | No | No | Yes (no override) | Yes (+ override) | Yes (+ override) |
| `GET /manuscripts/{id}/decisions` | No | Yes (submitter & registered co-authors) | No | Yes | Yes | Yes |
| `GET /notifications`, `POST /notifications/{id}/read`, `POST /notifications/read-all` | No | Yes (own) | Yes (own) | Yes (own) | Yes (own) | Yes (own) |
| `GET /admin/email-logs` | No | No | No | No | No | Yes |
| `GET /journals/{id}/email-templates`, `PUT /journals/{id}/email-templates/{event_type}` | No | No | No | No | Yes | Yes |
| `POST /manuscripts/{id}/versions/{v}/plagiarism-checks`, `GET /manuscripts/{id}/plagiarism-reports`, `GET /plagiarism-reports/{id}` | No | No | No | Yes (non-COI) | Yes (non-COI) | Yes |
| `POST /manuscripts/{id}/versions/{v}/reference-checks`, `GET /manuscripts/{id}/reference-checks` | No | No | No | Yes (non-COI) | Yes (non-COI) | Yes |
| `GET /manuscripts/{id}/technical-checks` | No | Yes | No | Yes (non-COI) | Yes (non-COI) | Yes |
| `GET /manuscripts/{id}/recommended-editors` | No | No | No | No | Yes (non-COI) | Yes |
| `GET /manuscripts/{id}/recommended-reviewers` | No | No | No | Yes (non-COI) | Yes (non-COI) | Yes |
| `POST /admin/automation/run-sweep` | No | No | No | No | Yes (own `journal_id`) | Yes (global or `journal_id`) |
| `GET /journals/{id}/workflow-delays` | No | No | No | Yes (assigned only) | Yes | Yes |
| `GET /journals/{id}/analytics` | No | No | No | No | Yes | Yes |
| `POST /journals/{id}/volumes`, `PATCH /journals/{id}/volumes/{v}`, `POST /journals/{id}/volumes/{v}/issues`, `PATCH /journals/{id}/issues/{i}` | No | No | No | No | Yes | Yes |
| `GET /journals/{id}/volumes`, `GET /journals/{id}/volumes/{v}/issues` | No | No | No | Yes (same journal) | Yes | Yes |
| `POST/PATCH /manuscripts/{id}/production`, `POST /manuscripts/{id}/publish` | No | No | No | Yes (assigned, non-COI; no APC override) | Yes (non-COI; + APC override) | Yes (+ APC override) |
| `GET /manuscripts/{id}/apc-invoice`, `GET /apc-invoices/{id}`, `GET /apc-invoices/{id}/receipt` | No | Submitting author only | No | No | Yes (non-COI) | Yes |
| `POST /apc-invoices/{id}/pay` | No | Submitting author only | No | No | Yes (non-COI) | Yes |
| `POST /apc-invoices/{id}/waiver-request` | No | Submitting author only | No | No | No | No |
| `POST /manuscripts/{id}/apc-invoice`, `GET /journals/{id}/apc-invoices`, `POST /apc-invoices/{id}/{waive,refund}` | No | No | No | No | Yes (non-COI) | Yes |
| `GET /public/journals/{slug}/volumes`, `GET /public/journals/{slug}/issues/{id}`, `GET /public/articles`, `GET /public/articles/{id}`, `GET /public/articles/{id}/html`, `GET /public/articles/{id}/pdf`, `GET /public/articles/{id}/citation`, `GET /public/articles/{id}/citation/{format}`, `GET /indexing/articles` | Yes | Yes | Yes | Yes | Yes | Yes |

### Additional Integration Contracts (Sprint 2 P0)

- **`GET /api/v1/users/me/journal-roles`**: Returns a flat JSON array `[{journal_id, journal_slug, journal_title, role}]` sorted by `journal_id` ascending then `role` ascending, scoped strictly to active journals (`Journal.is_active == True`). For a System Admin, returns only actual `journal_memberships` rows without synthesizing implicit roles.
- **`GET /api/v1/users/search?q=<query>&page=1&page_size=20`**: Restricted to System Admins and users holding `chief_editor` in at least one active journal (`403 chief_editor_or_admin_required` otherwise). Requires `q` to contain at least 2 non-whitespace characters (`400 invalid_search_query` or `422 validation_error` otherwise), searches active users (`User.is_active == True`) by case-insensitive literal substring across `full_name`, `email`, and `affiliation`, and returns a `PaginatedResponse` of minimal user objects (`id`, `full_name`, `email`, `affiliation`).
- **`GET /api/v1/admin/journals?is_active=true|false&page=1&page_size=20`**: Restricted to System Admins (`403 admin_required` otherwise). Returns a `PaginatedResponse[JournalResponse]` with an optional `is_active` boolean filter (omitting `is_active` returns both active and inactive journals). Public `GET /api/v1/journals` continues returning only active journals.
- **`GET /api/v1/journals/{journal_id}/members`**: Readable by `handling_editor` in the same journal in addition to `chief_editor` and System Admin, preserving pagination and `?role=` filtering. `POST` and `DELETE` remain restricted to `chief_editor` and System Admin; `POST` rejects deactivated target users with `400 Bad Request` (`code: "user_inactive"`).

### Security, Self-COI Recusal & Workflow Hardening (07b)

- **Editorial Self-COI Recusal:** Any non-System-Admin user (including a journal `chief_editor` or `handling_editor`) who is the manuscript's submitter (`submitter_id == user.id`) or listed in `co_authors` (by `user_id` or case-insensitive `email`) is strictly recused from all editorial actions on that manuscript (`403 Forbidden` on editor assignment, desk review transitions, inviting/cancelling reviewers, inspecting invitations, viewing unmasked reviews/confidential notes, or issuing decisions/overrides; conflicted manuscripts are also excluded from their `GET /journals/{journal_id}/manuscripts` editorial queue). If they are the submitter, they retain standard author permissions only.
- **Assignment & Invitation COI Guards:** `POST /api/v1/manuscripts/{manuscript_id}/assign-editor` rejects assigning a manuscript's author or co-author with `409 Conflict` (`code: "editor_conflict_of_interest"`). `POST /api/v1/manuscripts/{manuscript_id}/invitations` additionally rejects inviting the calling editor (`reviewer_id == current_user.id`) or the manuscript's assigned Handling Editor (`reviewer_id == assigned_editor_id`) with `409 Conflict` (`code: "reviewer_conflict_of_interest"`).
- **Cancel Review Invitation (`POST /api/v1/review-invitations/{invitation_id}/cancel`):** Available to users with editorial access to the manuscript (respecting Self-COI recusal). Permitted only when the invitation is `pending`, or `accepted` with no submitted review (`completed`, `declined`, `cancelled`, and `expired` return `409 Conflict`, `code: "invitation_not_cancellable"`). Transitions status to `cancelled`, preserves the audit record, immediately revokes manuscript/PDF access for that invitation, and allows re-inviting the reviewer in the same round.
- **Production JWT Secret Guard:** Application startup fails fast with a configuration `ValueError` if `ENVIRONMENT=production` and `JWT_SECRET_KEY` is empty or still set to the default development key.
- **Registered Co-Author Read-Only Access (14c):** Users linked on a manuscript via `ManuscriptAuthor.user_id == current_user.id` can view the manuscript in `GET /api/v1/manuscripts` and `GET /api/v1/manuscripts/me`, inspect `GET /api/v1/manuscripts/{id}`, list/download versions, view status history, view editorial decisions, and view anonymity-masked author-facing reviews (preserving `double_anonymous`/`single_anonymous` masking and `07b` Self-COI recusal). All mutating author actions (`PATCH`, version upload, `submit`, `resubmit`, `withdraw`) remain strictly restricted to `manuscript.submitter_id == current_user.id` (`403 Forbidden`).
- **Production Readiness Probe (`GET /ready`, 14c):** Unauthenticated probe alongside `GET /health` executing a lightweight `SELECT 1` database check and verifying the configured storage directory exists and is accessible, returning `200 OK` (`{"status": "ready", "database": "ok", "storage": "ok"}`) when healthy or `503 Service Unavailable` with diagnostic `details` when degraded.

### Notifications, Pluggable Email Adapter & Per-Journal Templates (08)

- **Automatic Workflow Notifications & Email Dispatch:** Persists targeted in-app `Notification` records and dispatches emails through `EmailAdapter` across all 10 active Sprint 2 workflow events (`manuscript_submitted`, `editor_assigned`, `desk_rejected`, `reviewer_invited`, `invitation_responded`, `invitation_cancelled`, `review_submitted`, `decision_issued`, `revision_submitted`, and `manuscript_withdrawn` for submitted/active manuscripts). Editorial recipient lists strictly exclude Self-COI authors/co-authors and fall back from unassigned/revoked Handling Editors to COI-filtered journal Chief Editors. All notification and email payloads preserve `double_anonymous` confidentiality.
- **Notification Inbox API:**
  - `GET /api/v1/notifications?unread_only=false&page=1&page_size=20`: Returns the authenticated user's notifications newest-first with standard pagination (`page`, `page_size`, `total`, `items`) plus an `unread_count` integer badge counter.
  - `POST /api/v1/notifications/{notification_id}/read`: Marks a single notification owned by the current user as read (`403 notification_access_forbidden` for another user's notification, `404 notification_not_found` if absent).
  - `POST /api/v1/notifications/read-all`: Marks all unread notifications for the authenticated user as read and returns `{ "updated_count": <int> }`.
- **Pluggable `EmailAdapter` & Admin Audit Log (`GET /api/v1/admin/email-logs`):**
  - Default zero-cost `DatabaseEmailAdapter` writes structured log output and persists audit entries into `email_logs` (`provider="database"`, `status="logged"`).
  - Optional `SmtpEmailAdapter` activates automatically when `SMTP_HOST` is set (`SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM_EMAIL`, `SMTP_USE_TLS`), recording `status="sent"` or `status="failed"` + `error_message` in `email_logs`. SMTP or adapter errors are strictly non-fatal and never fail workflow HTTP requests.
  - `GET /api/v1/admin/email-logs?page=1&page_size=20` (System Admin only; `403 admin_required` otherwise) returns newest-first paginated email audit entries for both workflow notifications and authentication emails (email verification on register/resend and password-reset requests), optionally filterable by `status` and case-insensitive substring `recipient_email`.
- **Per-Journal Email Templates (17-Template Catalog):**
  - `GET /api/v1/journals/{journal_id}/email-templates` (journal `chief_editor` or System Admin; `403` otherwise) returns all 17 effective templates (10 Sprint 2 workflow events plus 7 automation & publishing keys: `editor_invited`, `plagiarism_flagged`, `reviews_quorum_reached`, `editor_reminder`, `reviewer_reminder`, `author_revision_reminder`, `manuscript_published`), each indicating `customized` vs default and supported placeholders.
  - `PUT /api/v1/journals/{journal_id}/email-templates/{event_type}` (journal `chief_editor` or System Admin; `403` otherwise) validates `event_type` against the 17-event catalog (`400 invalid_email_template_event_type` for unknown keys), enforces single-line subjects without `\r`/`\n`, and upserts `subject_template`, `body_template`, and `is_active` (setting `is_active=false` pauses outgoing emails for that event in that journal while keeping in-app notifications active). Unknown or malformed `{placeholders}` are safely left intact without raising formatting errors.

### Local Plagiarism Screening, Double-Submission Detection & Acceptance Quality Gate (09)

- **Pluggable `PlagiarismProvider` & Deterministic Stdlib Engine:** Default `LocalPlagiarismProvider` (backed by the reusable pure-Python TF-IDF cosine + word 5-gram shingle Jaccard module in `app/adapters/similarity.py`) scores a target manuscript version's `extracted_text` (automatically falling back to `title + abstract + keywords` when extracted PDF text is empty or sparse) against the latest version of every other non-`draft` manuscript on the platform, strictly excluding all versions of the same manuscript.
- **Status Thresholds & Multi-Tenant Confidentiality:**
  - `similarity_score` (`0.0–100.0`) classifies reports into `clean` (`< 15.0`), `flagged` (`15.0 <= score < 30.0`), and `high_similarity` (`>= 30.0`).
  - Matches in `same_journal` or `published_repository` (`status == "published"`) include `{source_scope, matched_manuscript_id, matched_version_number, journal_id, title, similarity_score, matched_excerpts}` with zero author PII.
  - Matches against an unpublished manuscript in a different journal (`source_scope == "cross_journal_unpublished"`) strictly mask cross-tenant metadata (`matched_manuscript_id: null`, `matched_version_number: null`, `journal_id: null`, `title: "Confidential manuscript in another journal"`, `matched_excerpts: []`) while reporting `similarity_score` and setting `potential_double_submission: true` whenever cross-journal similarity is `>= 30.0`.
  - Noise filtering & cap: `matched_sources` omits low-signal sources with `similarity_score < 5.0` and caps the persisted list to the top `10` highest-scoring matches (while always retaining every `cross_journal_unpublished` match with `similarity_score >= 30.0` so double-submission triggers are never truncated).
- **Plagiarism Screening Endpoints (Assigned Handling Editor, Non-COI Chief Editor, or System Admin; `403 plagiarism_access_forbidden` otherwise):**
  - `POST /api/v1/manuscripts/{manuscript_id}/versions/{version_number}/plagiarism-checks`: Triggers a new check, persists a new historical `PlagiarismReport` (re-runs preserve prior history), and returns `201 Created`.
  - `GET /api/v1/manuscripts/{manuscript_id}/plagiarism-reports?version_number=<optional>`: Returns newest-first report history for the manuscript (optionally filtered by version).
  - `GET /api/v1/plagiarism-reports/{report_id}`: Returns the full report detail including `matched_sources` and `potential_double_submission`.
- **Acceptance Quality Gate (`require_plagiarism_check=true`):** When a journal enables `require_plagiarism_check` and an editor issues `decision="accept"`, acceptance is blocked with `409 Conflict` (`code: "quality_gate_not_met"`) if the manuscript's latest version (`current_version_number`) has no completed plagiarism report (`reason: "plagiarism_report_missing"`) OR if its latest report has status `high_similarity` (`reason: "high_similarity_detected"`). `clean` and `flagged` reports pass without override; a non-COI Chief Editor or System Admin may override either violation via `override_reason` (audited on both `EditorialDecision` and `ManuscriptStatusHistory`).

### Sprint 2 Integration Polish & Stale-Invitation Cleanup (09b)

- **Automatic Stale-Invitation Cancellation & `manuscript_status`:**
  - Issuing any editorial decision (`accept`, `minor_revision`, `major_revision`, `reject`) automatically transitions remaining `pending` or `accepted` `ReviewInvitation` rows for that review round to `cancelled` in the same transaction (preserving `completed` and `declined` records).
  - Withdrawing a manuscript (`POST /api/v1/manuscripts/{manuscript_id}/withdraw`) automatically transitions all remaining `pending` or `accepted` `ReviewInvitation` rows for that manuscript to `cancelled`.
  - `ReviewInvitationResponse` includes additive `manuscript_status` (`ManuscriptStatus`) so clients can render accurate manuscript state on invitation lists and details.
- **Additive Display Names:** `ManuscriptResponse` includes `assigned_editor_name` (`str | null`) and `ManuscriptStatusHistoryResponse` includes `changed_by_name` (`str | null`, strictly masked to `null` under `double_anonymous` reviewer views alongside `changed_by_id` and `note`).
- **Server-Side Unassigned Queue Filter (`GET /api/v1/journals/{journal_id}/manuscripts?unassigned_only=true`):** Filters to `assigned_editor_id IS NULL` before pagination for Chief Editors and System Admins. Combining `unassigned_only=true` with `assigned_editor_id` returns `400 Bad Request` (`code: "conflicting_queue_filters"`). For non-chief Handling Editors (who only view manuscripts assigned to themselves), `unassigned_only=true` cleanly returns an empty paginated result (`total: 0, items: []`).

### Automated PDF Metadata Extraction, PDF Preflight Validation & ORCID API (09c)

- **Hard PDF Preflight Validation (`422`):** Enforced on both `POST /api/v1/manuscripts/extract-metadata` and `POST /api/v1/manuscripts/{id}/versions`. Corrupted/unparseable PDFs fail with `422` (`code: "invalid_pdf_structure"`), and blank or image-only/scanned PDFs lacking a searchable text layer (`< 20` non-whitespace characters or `< 5` word tokens) fail with `422` (`code: "unextractable_pdf_text"`) with an actionable message instructing authors to export a searchable text-based PDF from LaTeX, Word, or Google Docs.
- **Pluggable `DocumentMetadataExtractor` (`LocalDocumentMetadataExtractor`):** Combines a structured section parser (`Abstract`/`Summary`, `Title` from PDF metadata or leading document header with publisher-ID and running-header filtering, and `Keywords`/`Index Terms`; `extraction_method="section_parser"`) with deterministic TF-IDF fallbacks reusing `app/adapters/similarity.py`: an extractive summary when no explicit `Abstract` heading is found (`extraction_method="tfidf_extractive_summary"`), and up to 5 suggested non-stopword keywords (with an explicit `warnings` notice) when no `Keywords`/`Index Terms` heading is detected.
- **Optional Draft Abstract & Non-Destructive Auto-Fill:** `POST /api/v1/manuscripts` keeps `title` required while allowing `abstract` to be omitted/empty during `draft` creation (persisted as `""`) and draft updates. `POST /api/v1/manuscripts/{id}/submit` enforces a non-empty abstract (`400 abstract_required_for_submission`). Uploading `v1` in `draft` auto-fills only blank `abstract` and empty `keywords`, reporting `extracted_metadata` and `auto_filled_fields` without overwriting manual input or mutating metadata on `v2+` revision uploads.
- **ORCID ISO 7064 Validation & Lookup (`GET /api/v1/orcid/{orcid}`):**
  - `PATCH /api/v1/users/me` (`orcid`) and `POST/PATCH /api/v1/manuscripts` (`co_authors[*].orcid`) normalize valid ORCID identifiers (including `https://orcid.org/...` URLs and check digit `X`) to canonical `XXXX-XXXX-XXXX-XXXX` format and reject invalid formats/checksums with `422 validation_error`.
  - `GET /api/v1/orcid/{orcid}` (authenticated via `get_current_user`, injected `OrcidLookupAdapter` via `app/api/deps.py`) validates the ISO 7064 Mod 11-2 checksum (`422 invalid_orcid` if invalid) and returns `{orcid, profile_url, verified_online, name, given_name, family_name, credit_name, affiliation, affiliations, keywords}` with graceful offline-safe fallback when `ORCID_LOOKUP_ENABLED=false` or upstream lookup fails.

### Auto-Matching Engine, Quotas, 3-Rule COI & Technical Checks (10a)

- **User Quotas & Availability (`GET/PATCH /api/v1/users/me`, `GET/PATCH /api/v1/admin/users/{user_id}`):**
  - User profiles expose `max_active_edits` (default `10`), `annual_edit_quota` (default `50`), `annual_review_quota` (default `24`), and `is_available` (default `true`) alongside `max_active_reviews` (default `5`), enforcing positive bounds on quota updates while keeping defaults backwards-compatible.
- **AI-Powered Journal Recommendation (`POST /api/v1/journals/recommend`):**
  - Open to authenticated users and public pre-submission authors. Accepts `{title, abstract, keywords?}` and ranks active journals using deterministic pure-Python TF-IDF cosine similarity (`app/adapters/similarity.py`) blended with scope keyword overlap, returning `[{journal_id, slug, title, similarity_percent, matched_keywords, explanation}]` ordered by `similarity_percent` descending.
- **Deterministic 3-Rule COI Engine & Ranked Editor/Reviewer Recommendations:**
  - Evaluates three hard conflicts for every candidate against the target manuscript:
    1. `self_author_or_coauthor`: candidate is the submitter or a co-author (`user_id` or case-insensitive `email`).
    2. `shared_affiliation`: normalized case-insensitive institutional affiliation matches any manuscript author's affiliation.
    3. `prior_coauthorship`: candidate previously co-authored another manuscript on the platform with the submitter or any co-author.
  - `GET /api/v1/manuscripts/{manuscript_id}/recommended-editors?include_conflicted=false` (non-COI journal Chief Editor or System Admin; `403 chief_editor_required` otherwise) ranks active journal `handling_editor` candidates using TF-IDF similarity (`expertise_keywords` + past handled/authored manuscripts), active load (`active_load / max_active_load`), annual quota remaining (`quota_remaining`), `is_available`, historical reliability (`avg_response_days`, `completion_rate`), and COI flags.
  - `GET /api/v1/manuscripts/{manuscript_id}/recommended-reviewers?include_conflicted=false` (assigned Handling Editor, non-COI Chief Editor, or System Admin; `403 editorial_permission_required` otherwise) ranks active journal `reviewer` candidates using the same transparent breakdown (`topic_similarity_score`, `workload_score`, `quota_remaining`, `final_score`, `matched_keywords`, `explanation`, `avg_response_days`, `completion_rate`, `coi_flags`, `disqualification_reasons`).
  - Conflicted, unavailable, or capacity/quota-exhausted candidates are excluded by default (`include_conflicted=false`) and surfaced with `is_eligible=false` plus explicit `coi_flags` and `disqualification_reasons` when `include_conflicted=true`.
- **Automated Technical Check, Double-Anonymous Leak Check & Research Integrity Signals (`GET /api/v1/manuscripts/{manuscript_id}/technical-checks`):**
  - Automatically runs on `POST /api/v1/manuscripts/{id}/submit` and `POST /api/v1/manuscripts/{id}/resubmit` (strictly non-blocking on submit), persisting a `TechnicalCheckReport` (`status: passed | failed`, structured per-rule `checks` with `severity: error | warning | info`). Only `error`-severity rules fail overall `status` and gate `require_technical_check_pass`; `info` and `warning` rules are non-blocking advisory / human-in-the-loop editorial signals:
    1. `minimum_word_count` (`error`): latest PDF extractable text `>= 100` words.
    2. `scholarly_structure` (`error`): recognizable `Abstract`, `Introduction`/body, and `References`/`Bibliography` sections.
    3. `metadata_completeness` (`error`): non-empty `title`, `abstract`, and `>= 1` keyword.
    4. `corresponding_author` (`error`): at least one co-author marked `is_corresponding=true`.
    5. `orcid_validity` (`error`): every supplied co-author ORCID passes ISO 7064 Mod 11-2 validation.
    6. `double_anonymous_leak_check` (`error`, active when `anonymity_mode == "double_anonymous"`): checks PDF `/Author` and `/Creator` properties for author names/emails, checks exact author/co-author emails anywhere in `extracted_text`, and checks full names (`First Last`) or word-boundary surnames strictly within the leading header zone (first `1500` characters, truncated before `References`) to avoid false positives on citations or body terms.
    7. `methodology_and_reproducibility` (`info`, always `passed=true`, 14d): advisory scan for explicit `Methods` / `Methodology` / `Materials and Methods` headings, `Data Availability` / `Code Availability` statements, and recognized open-research repository links (`github`, `zenodo`, `osf`, `figshare`, `dryad`), never failing clean manuscripts that omit optional statements.
    8. `statistical_sanity` (`info` when clean, `warning` + `passed=false` when flagged, 14d): scans extracted text for mathematically impossible p-values (`p > 1.0` or `p < 0`, e.g., `p = 1.45`, `p = -0.02`) and records flagged values for human editor/reviewer inspection while leaving valid p-values (`p = 0.03`, `p < 0.001`), page citations (`p. 145`), and integer math variables clean.
    9. `text_integrity_anomalies` (`info` when clean, `warning` + `passed=false` when flagged, 14d + 14g): detects known scholarly "tortured phrases" (e.g., `"counterfeit consciousness"`, `"bosom peril"`, `"flag to clamor ratio"`, `"colossal information"`, `"profound neural"`, `"arbitrary woodland"`) and severely repetitive / low-entropy fabricated text blocks for human-in-the-loop review. Before repetition and sliding-window entropy analysis, filters out recurring PDF running headers/footers, publisher/journal boilerplate (copyright, ISSN, DOI, license notices, page numbers), and numeric table rows (while keeping standalone section headings separated as paragraphs) so multi-page academic PDFs avoid false positives while genuine fabricated repetition is still flagged.
    10. `prior_rejected_resubmission` (`info` when clean, `warning` + `passed=false` when flagged, 14e): compares the submitted manuscript against previously `rejected` manuscripts strictly within the **same journal** (`>= 30.0%` similarity) and surfaces a non-blocking warning referencing `prior_rejected_manuscript_id` without ever querying or leaking cross-journal unpublished manuscripts.
  - Visible to the submitting author, assigned Handling Editor, non-COI Chief Editor, and System Admin (`403 technical_checks_access_forbidden` to others).
  - **Pre-Review Quality Gate (`require_technical_check_pass`):** Configurable via `GET/PATCH /api/v1/journals/{journal_id}/workflow-config` (default `false`). When enabled (`true`), `POST /api/v1/manuscripts/{id}/advance-to-review` blocks with `409 Conflict` (`code: "technical_check_failed"`) unless the latest version's technical check passed or a non-COI Chief Editor / System Admin supplies an audited `override_reason` (`403 quality_gate_override_forbidden` for Handling Editors).

### Automated Invitation-Based Assignment, Preview RBAC, Alerts & Reviews Quorum (10b)

- **Out-of-the-Box Workflow Automation Config (`GET/PATCH /api/v1/journals/{journal_id}/workflow-config`):**
  - Exposes `auto_assign_editor` (default `true`), `auto_invite_reviewers` (default `true`), `auto_run_plagiarism_on_submit` (default `true`), `editor_invitation_sla_days` (default `7`), and `reviewer_invitation_response_days` (default `7`) per ADR-0005.
- **Editor Invitation Lifecycle & Pending Read-Only Preview RBAC:**
  - `GET /api/v1/editor-invitations/me?status=<optional>&page=1&page_size=20`: Returns paginated invitations for the authenticated Handling Editor including flat manuscript preview fields (`manuscript_title`, `abstract`, `keywords`, `journal_title`, `technical_check_status`, `plagiarism_status`).
  - **Pending Preview RBAC:** While an editor holds a `pending` `EditorInvitation` (without Self-COI), they have read-only preview access to `GET /api/v1/manuscripts/{id}`, `GET /api/v1/manuscripts/{id}/technical-checks`, and `GET /api/v1/manuscripts/{id}/plagiarism-reports`, while PDF downloads (`GET /versions/{v}/download`) and all editorial workflow actions remain `403 Forbidden` until `accept`.
  - `GET /api/v1/manuscripts/{manuscript_id}/editor-invitations`: Returns chronological editor invitation history (non-COI Chief Editor or System Admin; `403` otherwise).
  - `POST /api/v1/manuscripts/{manuscript_id}/editor-invitations`: Manually invites an eligible Handling Editor enforcing active status, journal role, and 3-rule COI (`409 editor_conflict_of_interest` on conflict).
  - `POST /api/v1/editor-invitations/{invitation_id}/respond`: Accepts (`action="accept"`) or declines (`action="decline"`, optional `decline_reason`) a `pending` invitation (`403` for other users, `409` if non-pending). Accepting atomically assigns `assigned_editor_id`, cancels other pending editor invitations for the manuscript, and transitions `submitted -> desk_review` (when `require_desk_review=true`) or `submitted -> under_review` with immediate top-K auto-reviewer invitations (when `require_desk_review=false` and `auto_invite_reviewers=true`). Declining with `auto_assign_editor=true` immediately auto-invites the next ranked eligible editor (or escalates to COI-filtered Chief Editors if the pool is exhausted).
  - `POST /api/v1/editor-invitations/{invitation_id}/cancel`: Cancels a `pending` editor invitation (non-COI Chief Editor or System Admin; `409` on non-pending).
- **Automated Submission, Plagiarism Alerts, Reviewer Backfill & Reviews Quorum:**
  - On `POST /api/v1/manuscripts/{id}/submit`: runs automated plagiarism screening on `v1` (when `auto_run_plagiarism_on_submit=true`) and auto-invites the #1 COI-free Handling Editor (when `auto_assign_editor=true`). Any plagiarism check detecting `high_similarity` (`>= 30%`) or `potential_double_submission=true` dispatches a `plagiarism_flagged` notification + email to COI-filtered Chief Editors and the assigned/invited Handling Editor.
  - On entering `under_review` (`advance-to-review` or direct `accept` with `require_desk_review=false`): when `auto_invite_reviewers=true`, automatically invites top eligible COI-free reviewers up to `min_reviewers` (`due_at = now + review_sla_days`) with strictly `double_anonymous`-safe notifications.
  - On `POST /api/v1/review-invitations/{id}/decline`: when `auto_invite_reviewers=true` and active invitations drop below `min_reviewers`, immediately auto-invites the next ranked eligible reviewer (or escalates to the Handling Editor if exhausted).
  - On `POST /api/v1/manuscripts/{id}/resubmit`: auto-runs plagiarism screening on the new version (if enabled) and prioritizes re-inviting previous-round completed reviewers while backfilling open slots up to `min_reviewers` (if `auto_invite_reviewers=true`).
  - On `POST /api/v1/review-invitations/{id}/review`: once completed reviews in the current round reach `min_reviewers` (emitted once per round), dispatches `reviews_quorum_reached` to the Handling Editor with mean criterion scores and recommendation counts—preserving the **Human-in-the-Loop Editorial Boundary** (never auto-issuing decisions). Manual `POST /assign-editor` and `POST /invitations` remain fully backwards-compatible.

### SLA Automation Sweep, Auto-Reminders, Auto-Expiry & Workflow-Delay Dashboard (10c)

- **Idempotent SLA Automation Sweep (`run_sla_sweep`):**
  - Driven automatically by an optional zero-cost in-process `asyncio` background task inside FastAPI `lifespan` controlled by `AUTOMATION_SWEEP_INTERVAL_SECONDS` (default `300` seconds in dev/prod; `0` / disabled in automated test environments), wrapped in defensive error handling so transient DB errors never crash the server.
  - Triggerable on demand via `POST /api/v1/admin/automation/run-sweep?journal_id=<optional>` (System Admin for global or single-journal sweep; journal Chief Editor strictly scoped to their own `journal_id`; `403` otherwise), returning `{journal_id, ran_at, reminders_sent, editor_invitations_expired, editor_reassignments_created, review_invitations_expired, reviewer_reassignments_created, escalations_sent}`.
  - Executes four idempotent operational actions per pass without ever auto-making academic decisions:
    1. **Auto-Expire & Auto-Reassign Editor Invitations:** Transitions overdue `pending` `EditorInvitation`s past `due_at` to `status="expired"` and immediately invokes `10b`'s auto-matcher to invite the next ranked COI-free Handling Editor (or escalates to COI-filtered Chief Editors when the pool is exhausted).
    2. **Auto-Expire & Auto-Reassign Review Invitations:** Transitions overdue `pending` `ReviewInvitation`s past `min(created_at + reviewer_invitation_response_days, due_at)` to `status="expired"` and immediately backfills up to `min_reviewers` (or escalates to the Handling Editor if exhausted).
    3. **Deduplicated Approaching-Deadline Reminders (`>= 75%` SLA elapsed, not yet expired):** Dispatches `editor_reminder`, `reviewer_reminder`, and `author_revision_reminder` through the 17-event notification & per-journal email template pipeline (strictly `double_anonymous`-safe) and records `reminder_sent_at` / `last_reminder_sent_at` so repeated sweeps never emit duplicates.
    4. **Overdue Stage Escalation (`> 100%` SLA elapsed):** Emits deduplicated escalation alerts for overdue active manuscripts and accepted reviews without altering manuscript academic status.
- **Workflow-Delay Monitoring Dashboard (`GET /api/v1/journals/{journal_id}/workflow-delays?severity=warning|overdue`):**
  - Accessible to the journal's Chief Editor, System Admin, and Handling Editors (strictly scoped to manuscripts assigned to the calling Handling Editor; `403 Forbidden` to authors, reviewers, and editors from other journals). For non-admin users, manuscripts where the caller is the submitter or a listed co-author (by `user_id` or case-insensitive email) are excluded so reviewer identities cannot leak under `double_anonymous` review (Self-COI protection).
  - Evaluates all active non-terminal manuscripts (`submitted`, `desk_review`, `under_review`, `revision_requested`), pending `EditorInvitation`s, and active (`pending`/`accepted`) `ReviewInvitation`s against the journal's SLA thresholds, classifying `warning` (`>= 75%`) and `overdue` (`> 100%`), omitting `on_track` and terminal manuscripts.
  - Sorted by urgency (`overdue` first, highest `days_overdue` descending), returning `{journal_id, total_warnings, total_overdue, items}` where each item contains flat frontend-ready fields (`manuscript_id`, `manuscript_title`, `stage_or_status`, `assignee_name`, `days_elapsed`, `sla_days`, `days_overdue`, `severity`, `target_type`, `target_id`, `suggested_actions`).

### Volumes, Issues, Production, DOI Minting & Open-Access Public Reader (11)

- **Volumes & Issues Management:**
  - `POST /api/v1/journals/{journal_id}/volumes` and `PATCH /api/v1/journals/{journal_id}/volumes/{volume_id}` (Chief Editor or System Admin; `403` otherwise): create/update numbered Volumes (`(journal_id, number)` unique -> `409 duplicate_volume_number`).
  - `GET /api/v1/journals/{journal_id}/volumes` and `GET /api/v1/journals/{journal_id}/volumes/{volume_id}/issues` (Chief Editor, Handling Editor in same journal, or System Admin): list all volumes and issues (including drafts).
  - `POST /api/v1/journals/{journal_id}/volumes/{volume_id}/issues` and `PATCH /api/v1/journals/{journal_id}/issues/{issue_id}` (Chief Editor or System Admin; `403` otherwise): create/update numbered Issues (`(volume_id, number)` unique -> `409 duplicate_issue_number`, `status` in `draft|published`). Publishing an issue stamps `published_at`; reverting an issue with published articles to `draft` returns `409 issue_has_published_articles`.
- **Production, Camera-Ready PDF & Explicit Human Publication:**
  - `POST /api/v1/manuscripts/{manuscript_id}/production` (assigned Handling Editor, non-COI Chief Editor, or System Admin): transitions `accepted -> production`, optionally setting `issue_id` (validated against the manuscript's journal; `400 issue_journal_mismatch` otherwise), `page_range`, and `note`.
  - `PATCH /api/v1/manuscripts/{manuscript_id}/production`: assigns or updates `issue_id` and `page_range` while in `accepted` or `production` status.
  - Camera-ready PDF upload via `POST /api/v1/manuscripts/{manuscript_id}/versions` while `status == "production"` is permitted to the assigned Handling Editor, non-COI Chief Editor, or System Admin (`403` to authors/others), running PDF Preflight Validation + text extraction without triggering the Double-Anonymous Leak Check.
  - `POST /api/v1/manuscripts/{manuscript_id}/publish`: transitions `production -> published` (requiring an assigned `issue_id`, else `400 issue_required_for_publication`), stamps `published_at`, mints a deterministic unique DOI (`{journal.doi_prefix}/{journal.slug}.{year}.{manuscript.id}`), logs `ManuscriptStatusHistory`, and dispatches the `manuscript_published` in-app notification + email (via `08`'s journal email template) to the submitting author.
- **Open-Access Public Reader, Auto-Generated HTML & Search (Unauthenticated):**
  - `GET /api/v1/public/journals/{journal_slug}/volumes`: returns volumes containing at least one `published` issue for an active journal (draft issues and inactive journals hidden).
  - `GET /api/v1/public/journals/{journal_slug}/issues/{issue_id}`: returns published issue metadata and table of contents (published articles only; `draft` issues return `404`).
  - `GET /api/v1/public/articles?q=<query>&journal_slug=<optional>&year=<optional>&page=1&page_size=20`: paginated search across published articles in active journals matching `title`, `abstract`, `keywords`, or `DOI`.
  - `GET /api/v1/public/articles/{manuscript_id}`: returns full published bibliographic metadata (ordered authors with affiliations & ORCIDs, DOI, issue/volume info, abstract, `html_url`, `pdf_url`, plus aggregate `view_count` and `download_count`); unpublished articles return `404`.
  - `GET /api/v1/public/articles/{manuscript_id}/html`: returns a clean, XSS-escaped server-rendered HTML5 view (`text/html`) assembled from manuscript metadata + structured paragraphs from the latest version's `extracted_text` + PDF download link (`404` for unpublished), and automatically records an anonymous `view` `ArticleMetricEvent`.
  - `GET /api/v1/public/articles/{manuscript_id}/pdf`: streams the latest published version PDF (`application/pdf`, `404` for unpublished), and automatically records an anonymous `download` `ArticleMetricEvent`.

### Automated Citation & Reference Validation in Production (11b)

- **Automatic Trigger on Entering Production:**
  - Transitioning an `accepted` manuscript into `production` (`POST /api/v1/manuscripts/{manuscript_id}/production`) automatically runs the pure-Python citation & bibliography parser on the latest `ManuscriptVersion.extracted_text` and verifies extracted DOIs via the pluggable `ReferenceVerificationClient` (`CrossrefReferenceVerificationClient` against `https://api.crossref.org/works/{doi}` when `CROSSREF_LOOKUP_ENABLED=true`, with strict timeout and graceful offline fallback that never blocks production), persisting a historical `ReferenceValidationReport` (`checked_by_id=null`).
- **Editorial Reference Validation Endpoints (Assigned Handling Editor, Non-COI Chief Editor, or System Admin; `403` to authors, reviewers, and editors of other journals):**
  - `POST /api/v1/manuscripts/{manuscript_id}/versions/{version_number}/reference-checks` (`201 Created`): manually runs or re-runs citation/reference validation on a specific version (e.g., after uploading a camera-ready PDF in production) and persists a new historical report (`checked_by_id=<caller>`).
  - `GET /api/v1/manuscripts/{manuscript_id}/reference-checks?version_number=<optional>` (`200 OK`): returns the manuscript's citation/reference validation report history newest-first.
- **Report Diagnostics & Status Classification (`clean` | `warnings` | `issues_found`):**
  - Detects both numeric (`[1]`, `[1, 2]`, `[1-3]`) and author-year (`(Smith, 2023)`, `(Smith et al., 2023)`) in-text citations, extracts bibliography entries from `References` / `Bibliography`, and reports `unmatched_in_text_citations`, `uncited_references`, `format_mismatches` (`mixed_citation_styles`, `numbering_gap`, `duplicate_reference_number`, `mixed_bibliography_numbering`, `malformed_reference_entry`, `missing_references_section`), and per-DOI `doi_verifications` (`doi_valid`, `verified_online`, `metadata_checks`, `metadata_mismatches`, `fallback_reason`).

### Citation Export (BibTeX, RIS, CSL-JSON) & Metadata Indexing Feed (12)

- **Public Citation Exports (Unauthenticated; `404 article_not_found` for unpublished, draft-issue, inactive-journal, or nonexistent manuscripts):**
  - Query-parameter form: `GET /api/v1/public/articles/{manuscript_id}/citation?format=bibtex|ris|csl-json` (defaults to `bibtex`; unsupported values return `422`).
  - Dedicated-path form: `GET /api/v1/public/articles/{manuscript_id}/citation/{citation_format}` where `citation_format` is `bibtex`, `ris`, or `csl-json`.
  - Media types & download filenames:
    - **BibTeX:** `application/x-bibtex` (`article-{id}.bib`) — `@article{...}` entry with escaped prose fields, verbatim `doi` and `issn`, ordered authors (`Family, Given`), journal title, volume, `number` (issue), `pages`, `year`, `publisher`, and `keywords`.
    - **RIS:** `application/x-research-info-systems` (`article-{id}.ris`) — `TY  - JOUR` ... `ER  - ` record with `TI`, ordered `AU`, `JO`, `PY`, `DA`, `VL`, `IS`, `SP`/`EP`, `SN`, `DO`, `PB`, `AB`, and `KW` tags.
    - **CSL-JSON:** `application/vnd.citationstyles.csl+json` (`article-{id}.csl.json`) — CSL-JSON 1.0 object (`type="article-journal"`, `title`, ordered `author` entries, `container-title`, `ISSN`, `volume`, `issue`, `page`, `issued.date-parts`, `DOI`, absolute `URL` via `https://doi.org/{doi}`, `publisher`, and `abstract`).
- **Public Metadata Indexing Feed (Unauthenticated):**
  - `GET /api/v1/indexing/articles?journal_slug=<optional>&from_date=<optional>&until_date=<optional>&page=1&page_size=20`: returns `PaginatedResponse[IndexingArticleRecord]` containing OAI-PMH / Crossref-style JSON records (`oai_identifier`, `datestamp`, `set_spec`, `article_id`, `type="journal-article"`, `doi`, `title`, `abstract`, `keywords`, `subject_area`, ordered `authors` with `given`/`family`/`affiliation`/`orcid`, `journal` metadata, `volume`, `issue`, `page_range`, `publication_year`, `published_at`, and canonical `urls` for detail/HTML/PDF/BibTeX/RIS/CSL-JSON).
  - Strictly excludes all unpublished manuscripts, articles in `draft` issues, and articles belonging to inactive journals.
  - `from_date` and `until_date` accept ISO 8601 date strings (`YYYY-MM-DD`, treated as inclusive UTC day bounds) or full ISO 8601 datetimes; malformed values return `400 invalid_date_format` and inverted ranges (`from_date > until_date`) return `400 invalid_date_range`.

### Journal & Article Analytics (13)

- **Anonymous Public Engagement Tracking:**
  - `GET /api/v1/public/articles/{manuscript_id}/html` automatically persists an anonymous `view` event in `article_metric_events`; `GET /api/v1/public/articles/{manuscript_id}/pdf` automatically persists an anonymous `download` event (only on successful delivery; `404` requests never record events).
  - All public article metadata payloads (`GET /api/v1/public/articles/{manuscript_id}`, `GET /api/v1/public/articles`, and `GET /api/v1/public/journals/{journal_slug}/issues/{issue_id}`) expose additive aggregate `view_count` and `download_count` integers computed via batch aggregation.
- **Chief Editor Journal Analytics Dashboard (`GET /api/v1/journals/{journal_id}/analytics?top_limit=10`):**
  - Restricted strictly to the journal's `chief_editor` or `System Admin` (`403 journal_role_required` for authors, reviewers, handling editors, and Chief Editors of other journals; `404` for nonexistent journals).
  - Returns `total_submissions` (excluding unpublished `draft` manuscripts), `submissions_by_status` across all 9 non-draft workflow statuses, `decided_count` / `accepted_count` / `rejected_count`, zero-division-safe `acceptance_rate` and `rejection_rate` in `[0.0, 1.0]`, `avg_days_to_first_decision` (measuring submission to earliest editorial decision or desk rejection) and `avg_days_to_publication` (`null` when no decided/published submissions exist), journal-wide `total_views` and `total_downloads`, and `top_articles` ranked by total engagement (`view_count + download_count`, bounded by `top_limit` `1..50`).
- **Reviewer Statistics Endpoints (14e):**
  - `GET /api/v1/users/me/reviewer-stats` (authenticated): returns the caller's cross-journal review engagement metrics (`user_id`, `total_invited`, `accepted_count`, `declined_count`, `completed_count`, `active_load`, `max_active_reviews`, `annual_load`, `annual_review_quota`, `completion_rate`, `avg_response_days`, and `avg_review_turnaround_days`), handling zero-invitation history cleanly (`0` counts, `null` rates/averages, no division-by-zero errors).
  - `GET /api/v1/journals/{journal_id}/reviewer-stats` (journal `chief_editor`, `handling_editor`, or `System Admin`; `403 journal_role_required` for authors, reviewers, or editors of other journals): returns `{journal_id, journal_slug, journal_title, total_reviewers, reviewers}` with per-reviewer workload and reliability statistics for active reviewers in that journal (invitation counts/rates scoped strictly to the journal; `active_load`/`annual_load` reflecting platform-wide reviewer capacity).

### Optional APC Fee Invoicing, Simulated Payments & Waiver Workflow (14)

- **Automatic & Manual Invoice Issuance:**
  - When a manuscript is accepted (`POST /api/v1/manuscripts/{manuscript_id}/decisions` with `decision="accept"`) in a journal where `apc_enabled=true`, an `ApcInvoice` (`status="pending"`, `amount_cents=journal.apc_amount_cents`, `currency=journal.apc_currency`, unique `invoice_number`) is automatically created and tied to the manuscript and submitting author. Journals with `apc_enabled=false` do not generate or require invoices.
  - `POST /api/v1/manuscripts/{manuscript_id}/apc-invoice` (`201 Created`, non-COI Chief Editor or System Admin; `403` otherwise): manually issues an invoice for an `accepted` or `production` manuscript with optional `amount_cents`/`currency` overrides (`409 apc_invoice_already_exists` if already issued; `409 manuscript_not_eligible_for_invoice` for other statuses).
- **Author Viewing, Simulated Payment, Receipt & Waiver Requests:**
  - `GET /api/v1/manuscripts/{manuscript_id}/apc-invoice` and `GET /api/v1/apc-invoices/{invoice_id}`: accessible strictly to the submitting author (`payer_user_id`), non-COI journal Chief Editor, or System Admin (`403 apc_invoice_access_forbidden` for other authors or cross-journal editors; `404 apc_invoice_not_found` if absent).
  - `POST /api/v1/apc-invoices/{invoice_id}/pay`: zero-cost simulated payment (`pending -> paid`) recording `paid_at`, `paid_by_id`, and a unique `receipt_number` (`RCPT-...`) with zero external payment gateway calls. Available to the submitting author (simulated payment) and non-COI Chief Editor / System Admin (mark as paid). Non-`pending` invoices return `409 invalid_invoice_transition`.
  - `GET /api/v1/apc-invoices/{invoice_id}/receipt`: returns the full payment receipt (`invoice_number`, `receipt_number`, manuscript/journal titles, payer details, `amount_cents`, `currency`, `status`, `paid_at`, optional `refunded_at`) for `paid` or `refunded` invoices (`409 apc_receipt_unavailable` for `pending` or `waived` invoices).
  - `POST /api/v1/apc-invoices/{invoice_id}/waiver-request`: submitting author only (`403 apc_waiver_request_forbidden` otherwise); records `waiver_requested=true`, written `waiver_request_reason`, and `waiver_requested_at` on a `pending` invoice.
- **Chief Editor Management, Waivers & Simulated Refunds:**
  - `GET /api/v1/journals/{journal_id}/apc-invoices?status=pending|paid|waived|refunded&page=1&page_size=20` (journal Chief Editor or System Admin; `403` otherwise): paginated list of journal APC invoices filterable by status.
  - `POST /api/v1/apc-invoices/{invoice_id}/waive` (non-COI Chief Editor or System Admin; `403 apc_chief_editor_required` for authors or conflicted editors): transitions `pending -> waived` with required audited `waiver_reason`, `waived_by_id`, and `waived_at` (`409 invalid_invoice_transition` for non-`pending` invoices).
  - `POST /api/v1/apc-invoices/{invoice_id}/refund` (non-COI Chief Editor or System Admin; `403 apc_chief_editor_required` otherwise): issues a zero-cost simulated refund (`paid -> refunded`) with optional `refund_reason`, `refunded_by_id`, and `refunded_at` (`409 invalid_invoice_transition` for non-`paid` invoices).
- **Publication Quality Gate (`production -> published`):**
  - When `journal.apc_enabled=true`, `POST /api/v1/manuscripts/{manuscript_id}/publish` requires the manuscript's `ApcInvoice` to be `paid` or `waived`; otherwise it returns `409 Conflict` (`code: "apc_payment_required"`).
  - A non-conflicted Chief Editor or System Admin may bypass the gate by supplying a non-empty `override_reason` in the publish payload (recorded permanently in `manuscript_status_history.note`); Handling Editors or conflicted Chief Editors supplying `override_reason` receive `403 Forbidden` (`code: "quality_gate_override_forbidden"`).

---

## 7. Double-Anonymous Field Masking Rules

Frontend components must expect masked fields to be `null` (or `[]`) depending on the viewer's role and the journal's `anonymity_mode`:

### Manuscript Payload (`GET /api/v1/manuscripts/{id}`) viewed by an Accepted Reviewer

| Field | `double_anonymous` | `single_anonymous` | `open` |
| --- | --- | --- | --- |
| `submitter_id` | `null` | Author user ID | Author user ID |
| `co_authors` | `[]` | Full co-author list | Full co-author list |
| `versions[*].uploaded_by_id` | `null` | Uploader user ID | Uploader user ID |
| `versions[*].original_filename` & `/download` filename | `manuscript_{id}_v{v}.pdf` | Original filename | Original filename |
| `status_history[*].changed_by_id` | `null` | Actor user ID | Actor user ID |
| `status_history[*].changed_by_name` | `null` | Actor display name | Actor display name |
| `status_history[*].note` | `null` | Transition note | Transition note |

### Review Payload (`GET /api/v1/manuscripts/{id}/reviews`) viewed by the Submitting Author

| Field | `double_anonymous` | `single_anonymous` | `open` |
| --- | --- | --- | --- |
| `reviewer_label` | `"Reviewer #1"`, ... | `"Reviewer #1"`, ... | `"Reviewer #1"`, ... |
| `reviewer_id` | `null` | `null` | Reviewer user ID |
| `reviewer_name` / `reviewer_email` / `reviewer_affiliation` | `null` | `null` | Reviewer profile fields |
| `confidential_comments_to_editor` | **`null`** | **`null`** | **`null`** |

> **Important:** `confidential_comments_to_editor` is **never** returned to authors in any anonymity mode, and is never returned to other reviewers. Only the assigned Handling Editor, journal Chief Editor, System Admin, and the review's own author (when inspecting their own review) can see it.

---

## 8. End-to-End API Walkthrough

### Step 1: Login as Author (`author1@uni-delta.edu`)

```bash
curl -X POST http://127.0.0.1:8000/api/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "author1@uni-delta.edu", "password": "DemoPassword123!"}'
```

### Step 2: Create a Draft, Upload PDF `v1`, and Submit

```bash
# 2a. Create draft
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts \
  -H "Authorization: Bearer $AUTHOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "journal_id": 1,
    "title": "Fast Consensus in Edge Networks",
    "abstract": "We present a low-latency consensus protocol for edge clusters.",
    "keywords": ["consensus", "edge"],
    "co_authors": [
      {"full_name": "Dr. Hannah Brooks", "email": "author1@uni-delta.edu", "is_corresponding": true}
    ]
  }'

# 2b. Upload PDF v1
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/versions \
  -H "Authorization: Bearer $AUTHOR_TOKEN" \
  -F "file=@paper_v1.pdf;type=application/pdf"

# 2c. Submit manuscript (draft -> submitted)
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/submit \
  -H "Authorization: Bearer $AUTHOR_TOKEN"
```

### Step 3: Chief Editor Assigns Handling Editor & Editor Advances to Peer Review

```bash
# Chief Editor assigns Handling Editor
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/assign-editor \
  -H "Authorization: Bearer $CHIEF_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"editor_id": 4}'

# Handling Editor starts desk review and advances to under_review (round 1)
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/desk-review \
  -H "Authorization: Bearer $EDITOR_TOKEN"

curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/advance-to-review \
  -H "Authorization: Bearer $EDITOR_TOKEN"
```

### Step 4: Invite Reviewer, Accept, Inspect Masked Manuscript, Submit Review

```bash
# Invite reviewer
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/invitations \
  -H "Authorization: Bearer $EDITOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"reviewer_id": 6}'

# Reviewer accepts invitation
curl -X POST http://127.0.0.1:8000/api/v1/review-invitations/1/accept \
  -H "Authorization: Bearer $REVIEWER_TOKEN"

# Reviewer fetches manuscript (submitter_id=null, co_authors=[] in double_anonymous)
curl http://127.0.0.1:8000/api/v1/manuscripts/1 \
  -H "Authorization: Bearer $REVIEWER_TOKEN"

# Reviewer submits structured review
curl -X POST http://127.0.0.1:8000/api/v1/review-invitations/1/review \
  -H "Authorization: Bearer $REVIEWER_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{
    "originality_score": 5,
    "methodology_score": 4,
    "clarity_score": 4,
    "significance_score": 5,
    "recommendation": "minor_revision",
    "comments_to_author": "Strong results; please expand Section 4.",
    "confidential_comments_to_editor": "Recommend minor revision."
  }'
```

### Step 5: Editorial Decision, Revision Upload `v2`, and Resubmission

```bash
# Issue major_revision decision
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/decisions \
  -H "Authorization: Bearer $EDITOR_TOKEN" \
  -H "Content-Type: application/json" \
  -d '{"decision": "major_revision", "decision_letter": "Please address reviewer comments."}'

# Author uploads revised PDF v2 with response_to_reviewers
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/versions \
  -H "Authorization: Bearer $AUTHOR_TOKEN" \
  -F "file=@paper_v2.pdf;type=application/pdf" \
  -F "response_to_reviewers=Expanded Section 4 with additional benchmarks."

# Author resubmits into review round 2
curl -X POST http://127.0.0.1:8000/api/v1/manuscripts/1/resubmit \
  -H "Authorization: Bearer $AUTHOR_TOKEN"
```

---

## 9. Importing into Postman or Insomnia

1. Start the backend locally (`uvicorn app.main:app --reload`).
2. In **Postman**: click **Import** → paste `http://127.0.0.1:8000/openapi.json` → select **OpenAPI 3.1** → **Import**.
3. In **Insomnia**: click **Create → Import From → URL** → enter `http://127.0.0.1:8000/openapi.json`.
4. Configure a collection-level Bearer token variable (`{{access_token}}`) populated from `POST /api/v1/auth/login`.
