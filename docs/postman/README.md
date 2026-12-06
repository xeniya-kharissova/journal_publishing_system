# Postman Collection & QA Testing Guide

This directory contains the Postman workspace artifacts (collection, environments, globals, and OpenAPI spec) for testing the **Scholarly Journal Publishing & Peer-Review Management Backend**.

## Prerequisites

1. Start the local backend server and seed the demo data (see root `README.md`):
   ```bash
   alembic upgrade head
   python -m scripts.seed_demo
   uvicorn app.main:app --reload
   ```
   Verify the API is reachable at http://127.0.0.1:8000/health (interactive Swagger docs at http://127.0.0.1:8000/docs).

## Importing into Postman
1. Open Postman (Desktop or Web) and click Import in the top-left sidebar.

2. Drag and drop or select the docs/postman/ folder (or import individually):

   Collection: docs/postman/collections/Scholarly Journal Publishing Backend/

   Environments: docs/postman/environments/Local Dev.environment.yaml and docs/postman/environments/Demo_Staging.environment.yaml

   Globals (optional): docs/postman/globals/workspace.globals.yaml

3. In the top-right environment selector, switch from No Environment to Local Dev (configured with baseUrl = http://127.0.0.1:8000).


## Authentication & Auto-Token Workflow
1. Open Authentication → Log in with email and password (POST {{baseUrl}}/api/v1/auth/login).

2. Click Send using the pre-filled demo admin credentials (admin@journal-platform.org / DemoPassword123!).

3. The request's Scripts → Post-response hook automatically extracts access_token from the JSON response and stores it in accessToken (both in the active environment and collection variables).

4. All protected requests inherit Bearer authentication (Authorization: Bearer {{accessToken}}) from the collection root and will work immediately without manual token copying.


## Seeded Demo Accounts
All accounts created by python -m scripts.seed_demo share the password DemoPassword123!

     Role                     Email                         Scope/Journal
1.  System Admin      admin@journal-platform.org       Platform-wide administration
2.  Chief Editor      chief.cs@journal-platform.org    Journal of Computing Systems (jcs-research)
3.  Chief Editor      chief.bio@journal-platform.org   Open Biomedical Data Journal (open-bio-data)
4.  Handling Editor   editor.cs@journal-platform.org   Journal of Computing Systems (jcs-research)
5.  Handling Editor   editor.bio@journal-platform.org  Open Biomedical Data Journal (open-bio-data)
6.  Reviewer          reviewer1@uni-alpha.edu          Both demo journals
7.  Reviewer          reviewer2@uni-beta.edu           Journal of Computing Systems (jcs-research)
8.  Reviewer          reviewer3@uni-gamma.edu          Open Biomedical Data Journal (open-bio-data)
9.  Author            author1@uni-delta.edu            Journal of Computing Systems (jcs-research)
10. Author            author2@uni-epsilon.edu          Open Biomedical Data Journal (open-bio-data)


## Quick QA Smoke Flow
1. Health Check: [Run System → Health Check (GET /health) → expect 200 OK].

2. Authenticate: [Run Authentication → Log in with email and password → expect 200 OK] and accessToken populated in the Local Dev environment.

3. Current Profile: [Run Users → Get current user profile (GET /api/v1/users/me) → expect 200 OK] with admin@journal-platform.org.

4. Journals & Manuscripts: List journals [GET /api/v1/journals] and inspect seeded manuscripts [GET /api/v1/manuscripts] across 
(draft, submitted, under_review, revision_requested, and accepted states).