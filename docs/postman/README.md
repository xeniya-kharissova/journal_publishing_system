# Postman Collection & QA Testing Guide

This directory contains the Postman workspace artifacts (collection, environments, globals, and OpenAPI spec) for testing the **Scholarly Journal Publishing & Peer-Review Management Backend**.

## Prerequisites

1. Start the local backend server and seed the demo data (see root [README.md](../../README.md)):
```bash
alembic upgrade head
python -m scripts.seed_demo
uvicorn app.main:app --reload
Verify the API is reachable at http://127.0.0.1:8000/health (interactive Swagger docs at http://127.0.0.1:8000/docs).

Importing into Postman
Open Postman (Desktop or Web) and click Import in the top-left sidebar.

Drag and drop or select the docs/postman/ folder (or import individually):

Collection: docs/postman/collections/Scholarly Journal Publishing Backend/

Environments (Postman Environment JSON): docs/postman/environments/Local Dev and docs/postman/environments/Demo_Staging

Globals (optional): docs/postman/globals/workspace.globals.yaml

In the top-right environment selector, switch from No Environment to Local Dev (configured with baseUrl = http://127.0.0.1:8000). Environments are optional -- default variables are also defined on the collection.

Authentication & Auto-Token Workflow
Open Authentication -> Log in with email and password (POST {{baseUrl}}/api/v1/auth/login).

Click Send using the pre-filled demo admin credentials (admin@journal-platform.org / DemoPassword123!).

The request's Scripts -> Post-response hook automatically extracts access_token from the JSON response and stores it in accessToken (both in the active environment and collection variables).

All protected requests inherit Bearer authentication (Authorization: Bearer {{accessToken}}) from the collection root and work immediately without manual token copying.

Seeded Demo Accounts
For the full list of seeded roles, emails, and journals (all sharing the demo password DemoPassword123!), see the canonical table in [suspicious link removed].

Quick QA Smoke Flow
Health Check: Run System -> Service health check (GET /health) and expect 200 OK.

Authenticate: Run Authentication -> Log in with email and password (POST /api/v1/auth/login) and expect 200 OK with accessToken populated in the Local Dev environment.

Current Profile: Run User Profiles -> Get the authenticated user's profile (GET /api/v1/users/me) and expect 200 OK for admin@journal-platform.org.

Journals & Manuscripts:

Run Journals and RBAC -> Browse active journals (public directory) (GET /api/v1/journals) to retrieve the seeded journal IDs.

As admin@journal-platform.org (or a journal editor), run Journals and RBAC -> View journal editorial manuscript queue (GET /api/v1/journals/{journal_id}/manuscripts) to inspect non-draft seeded manuscripts (submitted, under_review, revision_requested, accepted).

To inspect an author's own submissions (including draft), log in as author1@uni-delta.edu or author2@uni-epsilon.edu and run Manuscripts and Files -> List the authenticated author's submissions (GET /api/v1/manuscripts).
