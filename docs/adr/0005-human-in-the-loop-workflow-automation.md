# ADR-0005: Human-in-the-Loop Workflow Automation, PDF Preflight & Zero-Cost Local Extraction

- **Status:** Accepted
- **Date:** 2026-12-08

## Context

Sprint 1 and Sprint 2 established the core scholarly publishing workflow, multi-journal RBAC, double-anonymous masking, notifications/email adapter, and local plagiarism screening, but left editorial screening, metadata entry, assignment, and SLA tracking manually triggered. At the same time, the platform must remain $0-cost, locally runnable on Python 3.11+ without Redis/Celery/paid LLM keys, deterministic in offline tests, and defensible against plagiarism evasion (e.g., uploading image-only scanned PDFs).

## Decision

1. **Human-in-the-Loop Editorial Boundary:** Automate operational tasks end-to-end—PDF preflight, metadata/abstract extraction, technical & anonymity screening, plagiarism screening + high-similarity alerts, journal/editor/reviewer matching, invitation dispatch & decline/expiry fallback, reviews-quorum summaries, and SLA reminders/escalations—while keeping three critical academic judgments strictly human-triggered: desk-review advancement/rejection (when `require_desk_review=true`), formal `EditorialDecision`, and final article publication (`production -> published`).
2. **Two-Tier PDF Validation:** Enforce hard **PDF Preflight Validation (`422`)** on upload and metadata extraction to reject corrupted or image-only/scanned PDFs lacking a searchable text layer (`< 20` chars / `< 5` words), closing the plagiarism-evasion loophole. Evaluate scholarly document structure (minimum word count, abstract/body/references sections) and `Double-Anonymous Leak Check` inside automated `TechnicalCheckReport` on submit/resubmit, optionally enforced as a pre-review Quality Gate (`require_technical_check_pass`, with Chief Editor override) so legitimate non-IMRaD formats (essays, commentaries, short communications) are not wrongly blocked at upload.
3. **Zero-Cost Local Metadata Extraction (`DocumentMetadataExtractor` ABC):** Implement a pluggable adapter whose default local extractor combines a structured section parser (`Abstract`, `Title`, `Keywords`) with a deterministic TF-IDF extractive-summarization fallback reusing `app/adapters/similarity.py`, supporting both stateless pre-fill (`POST /api/v1/manuscripts/extract-metadata`) and non-destructive auto-fill of blank draft `abstract`/`keywords` on `v1` upload.
4. **In-Process Automation & Out-of-the-Box Defaults:** Run event-driven hooks synchronously within service transactions and SLA sweeps via an optional in-process FastAPI `lifespan` `asyncio` task plus an explicit admin/Chief-Editor trigger endpoint (`POST /api/v1/admin/automation/run-sweep`). Default workflow automation toggles (`auto_assign_editor`, `auto_invite_reviewers`, `auto_run_plagiarism_on_submit`) to `True` for newly created journals so live workflows are automated out of the box, while isolating legacy manual-workflow tests via explicit `workflow-config` overrides.

## Considered Options

- **External LLM / GROBID for abstract extraction & Celery/Redis for SLA sweeps:** Rejected due to $0 operating cost, zero-container local setup, and offline deterministic testing constraints.
- **Permissive upload of image-only PDFs with silent fallback:** Rejected because rasterized PDFs allow authors to bypass body-text plagiarism screening and break downstream extraction, reference checking, and HTML rendering.
- **Defaulting automation flags to `False` in the database:** Rejected because newly created journals during live usage and demos would silently behave as manual-only unless manually reconfigured.

## Consequences

- Every newly created journal provides immediate out-of-the-box automation while preserving manual override endpoints and Chief Editor quality-gate overrides.
- Legacy tests that previously uploaded blank/corrupted PDFs or exercised purely manual assignment require targeted updates to reflect the stricter PDF preflight rule and explicit `workflow-config` overrides.
- Swapping in an external LLM/GROBID extractor or a real job queue later only requires implementing `DocumentMetadataExtractor` or invoking the idempotent `run_sla_sweep` service from an external worker.
