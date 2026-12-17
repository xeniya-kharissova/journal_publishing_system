"""Full-lifecycle scholarly publishing E2E HTTP API integration test.

Exercises one manuscript traveling end to end across all roles and sprints:
1. Author registration (strong password), email verification, and profile check.
2. Manuscript draft with registered co-author (read-only + 403 on mutations), PDF v1 upload, and submission.
3. Journal recommendation, 3-rule COI auto-matching, automatic technical check, editor invitation acceptance, and plagiarism screening.
4. Peer-review invitation, acceptance, structured review submission, and double-anonymous masking.
5. Editorial acceptance decision, automatic APC invoice generation, and production transition triggering automated reference validation.
6. APC publication quality gate (409 before payment), simulated payment + receipt, and publication into an issue with minted DOI.
7. Open-access public reader verification (HTML views, PDF downloads, counters, BibTeX/RIS/CSL-JSON, indexing feed, Chief Editor analytics).
8. Refresh-token revocation via logout (401 token_revoked on refresh) and GET /ready returning 200 OK.
"""

from collections.abc import Callable
from dataclasses import dataclass
import re
from typing import Any

from fastapi.testclient import TestClient
import pytest

from app.adapters.email import EmailAdapter, EmailDispatchResult
from app.adapters.reference_verification import (
    ReferenceVerificationClient,
    ReferenceVerificationResult,
    compare_metadata_hints,
)
from app.api.deps import get_email_adapter, get_reference_verification_client
from app.models.notification import EmailLogStatus
from tests.pdf_helpers import build_searchable_pdf


@dataclass(frozen=True)
class _CapturedEmail:
    recipient_email: str
    subject: str
    body: str


class _InMemoryEmailAdapter(EmailAdapter):
    """Deterministic offline EmailAdapter capturing outgoing emails in memory."""

    def __init__(self) -> None:
        self.sent: list[_CapturedEmail] = []

    def send_email(
        self,
        *,
        recipient_email: str,
        subject: str,
        body: str,
    ) -> EmailDispatchResult:
        self.sent.append(
            _CapturedEmail(
                recipient_email=recipient_email,
                subject=subject,
                body=body,
            )
        )
        return EmailDispatchResult(
            status=EmailLogStatus.LOGGED,
            provider="memory",
            error_message=None,
            persist_audit_log=False,
        )


class _InMemoryCrossrefAdapter(ReferenceVerificationClient):
    """Deterministic offline Crossref verification stub for production reference checks."""

    def __init__(self, records: dict[str, dict[str, Any]]) -> None:
        self._records = records
        self.called_dois: list[str] = []

    def verify_doi(
        self,
        doi: str,
        *,
        title_hint: str | None = None,
        year_hint: int | None = None,
        first_author_hint: str | None = None,
        journal_hint: str | None = None,
    ) -> ReferenceVerificationResult:
        self.called_dois.append(doi)
        spec = self._records.get(doi)
        if spec is None:
            return ReferenceVerificationResult(
                doi=doi,
                doi_valid=False,
                verified_online=True,
            )

        checks, mismatches = compare_metadata_hints(
            title_hint=title_hint,
            year_hint=year_hint,
            first_author_hint=first_author_hint,
            journal_hint=journal_hint,
            crossref_title=spec.get("title"),
            crossref_year=spec.get("year"),
            crossref_first_author=spec.get("first_author"),
            crossref_journal=spec.get("journal"),
        )
        return ReferenceVerificationResult(
            doi=doi,
            doi_valid=True,
            verified_online=True,
            crossref_title=spec.get("title"),
            crossref_year=spec.get("year"),
            crossref_first_author=spec.get("first_author"),
            crossref_journal=spec.get("journal"),
            metadata_checks=checks,
            metadata_mismatches=mismatches,
        )


def _extract_verification_token(email_body: str) -> str:
    match = re.search(r"Verification Token:\s*(\S+)", email_body)
    assert match is not None, f"Verification token not found in email body:\n{email_body}"
    return match.group(1)


def _build_e2e_scholarly_pdf(title: str) -> bytes:
    """Build a deterministic searchable PDF that passes technical checks and reference validation."""
    paragraph = (
        "Modern distributed systems require deterministic fault tolerance, reproducible "
        "benchmarking, bounded tail latency, and verifiable state machine replication across "
        "geographically dispersed clusters. Our experimental architecture evaluates quorum "
        "reconfiguration, throughput scaling, memory overhead, and message complexity under "
        "realistic network partition scenarios across heterogeneous compute nodes. Empirical "
        "results confirm substantial latency reductions while preserving strict safety and "
        "liveness invariants under adversarial packet reordering and node churn."
    )
    text = (
        f"{title}\n\n"
        "Abstract\n"
        "This paper presents a deterministic consensus protocol for fault-tolerant distributed "
        "systems and demonstrates measurable latency and throughput improvements.\n\n"
        "Keywords: distributed systems, consensus, fault tolerance\n\n"
        "1. Introduction\n"
        f"Consensus protocols [1] underpin modern replicated state machines. {paragraph}\n\n"
        f"{paragraph}\n\n"
        "References\n"
        "[1] Lamport, L. (1998). The Part-Time Parliament. ACM Transactions on Computer Systems. "
        "https://doi.org/10.1145/279227.279229\n"
    )
    return build_searchable_pdf(text, title_metadata=title)


@pytest.fixture
def email_adapter() -> _InMemoryEmailAdapter:
    return _InMemoryEmailAdapter()


@pytest.fixture
def crossref_adapter() -> _InMemoryCrossrefAdapter:
    return _InMemoryCrossrefAdapter(
        {
            "10.1145/279227.279229": {
                "title": "The Part-Time Parliament",
                "year": 1998,
                "first_author": "Lamport",
                "journal": "ACM Transactions on Computer Systems",
            }
        }
    )


@pytest.fixture
def client(
    client: TestClient,
    email_adapter: _InMemoryEmailAdapter,
    crossref_adapter: _InMemoryCrossrefAdapter,
) -> TestClient:
    """Wire in-memory email and Crossref adapters before any fixture registers users."""
    client.app.dependency_overrides[get_email_adapter] = lambda: email_adapter
    client.app.dependency_overrides[get_reference_verification_client] = lambda: crossref_adapter
    return client


def test_full_scholarly_publishing_lifecycle_e2e(
    client: TestClient,
    email_adapter: _InMemoryEmailAdapter,
    crossref_adapter: _InMemoryCrossrefAdapter,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Verify one manuscript traveling end to end through all roles, gates, and public outputs."""
    scope_keywords = ["distributed systems", "consensus", "fault tolerance"]

    # ------------------------------------------------------------------
    # Stage 1: Author registration, email verification, and profile check
    # ------------------------------------------------------------------
    author_email = "elena.rostova@northbridge.edu"
    author_password = "ScholarStrong#2026!"
    author_name = "Dr. Elena Rostova"
    author_affiliation = "Northbridge Institute"
    author_orcid = "0000-0002-1825-0097"

    reg_resp = client.post(
        "/api/v1/auth/register",
        json={
            "email": author_email,
            "password": author_password,
            "full_name": author_name,
            "affiliation": author_affiliation,
        },
    )
    assert reg_resp.status_code == 201, reg_resp.text
    author = reg_resp.json()
    assert author["is_email_verified"] is False

    verification_emails = [
        m for m in email_adapter.sent if m.recipient_email == author_email
    ]
    assert len(verification_emails) == 1
    verification_token = _extract_verification_token(verification_emails[0].body)

    confirm_resp = client.post(
        "/api/v1/auth/email-verification/confirm",
        json={"token": verification_token},
    )
    assert confirm_resp.status_code == 200, confirm_resp.text

    login_resp = client.post(
        "/api/v1/auth/login",
        json={"email": author_email, "password": author_password},
    )
    assert login_resp.status_code == 200, login_resp.text
    author_tokens = login_resp.json()
    author_headers = {"Authorization": f"Bearer {author_tokens['access_token']}"}
    author_refresh_token = author_tokens["refresh_token"]

    me_resp = client.get("/api/v1/users/me", headers=author_headers)
    assert me_resp.status_code == 200, me_resp.text
    assert me_resp.json()["is_email_verified"] is True
    assert me_resp.json()["email"] == author_email

    # ------------------------------------------------------------------
    # Bootstrap journals, published issue, and role-scoped participants
    # ------------------------------------------------------------------
    journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": "Journal of Open Distributed Systems",
            "slug": "j-open-systems",
            "issn": "2049-9001",
            "description": "Peer-reviewed open-access research on distributed systems and consensus.",
            "scope_keywords": scope_keywords,
            "publisher_name": "Open Academic Press",
            "doi_prefix": "10.5555",
            "apc_enabled": True,
            "apc_amount_cents": 75000,
            "apc_currency": "USD",
        },
    )
    assert journal_resp.status_code == 201, journal_resp.text
    journal = journal_resp.json()
    journal_id = journal["id"]

    cfg_resp = client.patch(
        f"/api/v1/journals/{journal_id}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": "double_anonymous",
            "min_reviewers": 1,
            "require_desk_review": True,
            "auto_assign_editor": True,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": True,
        },
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    other_journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": "Journal of Clinical Genomics",
            "slug": "j-clinical-genomics",
            "issn": "2049-9002",
            "description": "Genomics, clinical trials, and translational bioinformatics.",
            "scope_keywords": ["genomics", "bioinformatics", "clinical trials"],
        },
    )
    assert other_journal_resp.status_code == 201, other_journal_resp.text
    other_journal = other_journal_resp.json()

    chief = register_user(
        email="chief@openpress.org",
        full_name="Prof. Arthur Chief",
        affiliation="Open Press Board",
    )
    coauthor = register_user(
        email="marcus.chen@partner-lab.edu",
        full_name="Dr. Marcus Chen",
        affiliation="Partner Research Lab",
    )
    editor_coi_aff = register_user(
        email="editor.coi@northbridge.edu",
        full_name="Dr. Conflicted Editor",
        affiliation=author_affiliation,
    )
    editor_eligible = register_user(
        email="editor.clean@editorial-tech.edu",
        full_name="Dr. Clara Handling",
        affiliation="Editorial Tech University",
    )
    reviewer_coi_aff = register_user(
        email="reviewer.aff@northbridge.edu",
        full_name="Dr. Same-Affiliation Reviewer",
        affiliation=author_affiliation,
    )
    reviewer_coi_prior = register_user(
        email="reviewer.prior@former-collab.edu",
        full_name="Dr. Prior Collaborator",
        affiliation="Former Collaboration Lab",
    )
    reviewer_eligible = register_user(
        email="reviewer.clean@independent-sys.edu",
        full_name="Prof. Independent Reviewer",
        affiliation="Independent Systems Institute",
    )

    for user_id, role in (
        (chief["id"], "chief_editor"),
        (author["id"], "author"),
        (author["id"], "reviewer"),  # Enables self_author_or_coauthor COI verification
        (coauthor["id"], "author"),
        (editor_coi_aff["id"], "handling_editor"),
        (editor_eligible["id"], "handling_editor"),
        (reviewer_coi_aff["id"], "reviewer"),
        (reviewer_coi_prior["id"], "reviewer"),
        (reviewer_eligible["id"], "reviewer"),
    ):
        mem_resp = client.post(
            f"/api/v1/journals/{journal_id}/members",
            headers=admin_headers,
            json={"user_id": user_id, "role": role},
        )
        assert mem_resp.status_code == 201, mem_resp.text

    chief_headers = auth_headers_for(email=chief["email"])
    coauthor_headers = auth_headers_for(email=coauthor["email"])
    editor_headers = auth_headers_for(email=editor_eligible["email"])
    reviewer_headers = auth_headers_for(email=reviewer_eligible["email"])

    for email in (
        editor_coi_aff["email"],
        editor_eligible["email"],
        reviewer_coi_aff["email"],
        reviewer_coi_prior["email"],
        reviewer_eligible["email"],
    ):
        patch_resp = client.patch(
            "/api/v1/users/me",
            headers=auth_headers_for(email=email),
            json={"expertise_keywords": scope_keywords},
        )
        assert patch_resp.status_code == 200, patch_resp.text

    # Prior co-authored manuscript in the contrasting journal triggers prior_coauthorship COI
    # without affecting target journal submission analytics.
    prior_ms_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": other_journal["id"],
            "title": "Earlier Joint Work on Replicated Storage",
            "abstract": "Prior collaboration establishing co-authorship history.",
            "keywords": ["storage"],
            "co_authors": [
                {
                    "full_name": author_name,
                    "email": author_email,
                    "affiliation": author_affiliation,
                    "is_corresponding": True,
                    "user_id": author["id"],
                },
                {
                    "full_name": reviewer_coi_prior["full_name"],
                    "email": reviewer_coi_prior["email"],
                    "affiliation": reviewer_coi_prior["affiliation"],
                    "is_corresponding": False,
                    "user_id": reviewer_coi_prior["id"],
                },
            ],
        },
    )
    assert prior_ms_resp.status_code == 201, prior_ms_resp.text

    vol_resp = client.post(
        f"/api/v1/journals/{journal_id}/volumes",
        headers=chief_headers,
        json={"number": 1, "year": 2026, "title": "Volume 1 (2026)"},
    )
    assert vol_resp.status_code == 201, vol_resp.text
    volume = vol_resp.json()

    issue_resp = client.post(
        f"/api/v1/journals/{journal_id}/volumes/{volume['id']}/issues",
        headers=chief_headers,
        json={"number": 1, "title": "Issue 1: Open Distributed Systems", "status": "published"},
    )
    assert issue_resp.status_code == 201, issue_resp.text
    issue = issue_resp.json()

    # ------------------------------------------------------------------
    # Stage 2: Journal recommendation, draft with co-author RBAC, PDF v1, submit
    # ------------------------------------------------------------------
    ms_title = "Deterministic Quorum Consensus for Open Distributed Systems"
    ms_abstract = (
        "We present a fault-tolerant deterministic consensus protocol for distributed "
        "systems with reproducible latency and throughput guarantees."
    )
    ms_keywords = scope_keywords

    rec_resp = client.post(
        "/api/v1/journals/recommend",
        json={
            "title": ms_title,
            "abstract": ms_abstract,
            "keywords": ms_keywords,
        },
    )
    assert rec_resp.status_code == 200, rec_resp.text
    rec_items = rec_resp.json()
    assert len(rec_items) == 2
    assert rec_items[0]["journal_id"] == journal_id
    assert rec_items[0]["slug"] == "j-open-systems"
    assert rec_items[0]["similarity_percent"] > rec_items[1]["similarity_percent"]

    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": ms_title,
            "abstract": ms_abstract,
            "keywords": ms_keywords,
            "subject_area": "Distributed Computing",
            "co_authors": [
                {
                    "author_order": 1,
                    "full_name": author_name,
                    "email": author_email,
                    "affiliation": author_affiliation,
                    "orcid": author_orcid,
                    "is_corresponding": True,
                    "user_id": author["id"],
                },
                {
                    "author_order": 2,
                    "full_name": coauthor["full_name"],
                    "email": coauthor["email"],
                    "affiliation": coauthor["affiliation"],
                    "orcid": "0000-0001-5109-3700",
                    "is_corresponding": False,
                    "user_id": coauthor["id"],
                },
            ],
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    ms_id = draft_resp.json()["id"]

    # Co-author has read-only access and receives 403 on all mutations
    coauthor_me = client.get("/api/v1/manuscripts/me", headers=coauthor_headers)
    assert coauthor_me.status_code == 200, coauthor_me.text
    assert [item["id"] for item in coauthor_me.json()["items"]] == [ms_id]

    coauthor_detail = client.get(f"/api/v1/manuscripts/{ms_id}", headers=coauthor_headers)
    assert coauthor_detail.status_code == 200, coauthor_detail.text
    assert len(coauthor_detail.json()["co_authors"]) == 2

    pdf_v1 = _build_e2e_scholarly_pdf(ms_title)
    assert (
        client.patch(
            f"/api/v1/manuscripts/{ms_id}",
            headers=coauthor_headers,
            json={"title": "Unauthorized Co-Author Edit"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/versions",
            headers=coauthor_headers,
            files={"file": ("coauthor_v1.pdf", pdf_v1, "application/pdf")},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/submit",
            headers=coauthor_headers,
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/withdraw",
            headers=coauthor_headers,
        ).status_code
        == 403
    )

    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": ("manuscript_v1.pdf", pdf_v1, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text
    assert upload_resp.json()["version_number"] == 1

    submit_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/submit",
        headers=author_headers,
    )
    assert submit_resp.status_code == 200, submit_resp.text
    assert submit_resp.json()["status"] == "submitted"

    # ------------------------------------------------------------------
    # Stage 3: Auto-matching (3-rule COI), technical check, editor accept, plagiarism
    # ------------------------------------------------------------------
    tech_resp = client.get(
        f"/api/v1/manuscripts/{ms_id}/technical-checks",
        headers=author_headers,
    )
    assert tech_resp.status_code == 200, tech_resp.text
    tech_reports = tech_resp.json()
    assert len(tech_reports) == 1
    assert tech_reports[0]["version_number"] == 1
    assert tech_reports[0]["status"] == "passed"
    assert all(check["passed"] is True for check in tech_reports[0]["checks"])

    plag_resp = client.get(
        f"/api/v1/manuscripts/{ms_id}/plagiarism-reports",
        headers=chief_headers,
    )
    assert plag_resp.status_code == 200, plag_resp.text
    plag_reports = plag_resp.json()
    assert len(plag_reports) == 1
    assert plag_reports[0]["status"] == "clean"
    assert plag_reports[0]["checked_by_id"] is None

    # Editor recommendation filters conflicted editor by default and explains COI when included
    ed_rec_default = client.get(
        f"/api/v1/manuscripts/{ms_id}/recommended-editors",
        headers=chief_headers,
    )
    assert ed_rec_default.status_code == 200, ed_rec_default.text
    assert [e["user_id"] for e in ed_rec_default.json()] == [editor_eligible["id"]]

    ed_rec_all = client.get(
        f"/api/v1/manuscripts/{ms_id}/recommended-editors?include_conflicted=true",
        headers=chief_headers,
    )
    assert ed_rec_all.status_code == 200, ed_rec_all.text
    ed_by_id = {e["user_id"]: e for e in ed_rec_all.json()}
    assert "shared_affiliation" in ed_by_id[editor_coi_aff["id"]]["coi_flags"]

    # Reviewer recommendation enforces all 3 COI rules
    rev_rec_default = client.get(
        f"/api/v1/manuscripts/{ms_id}/recommended-reviewers",
        headers=chief_headers,
    )
    assert rev_rec_default.status_code == 200, rev_rec_default.text
    assert [r["user_id"] for r in rev_rec_default.json()] == [reviewer_eligible["id"]]

    rev_rec_all = client.get(
        f"/api/v1/manuscripts/{ms_id}/recommended-reviewers?include_conflicted=true",
        headers=chief_headers,
    )
    assert rev_rec_all.status_code == 200, rev_rec_all.text
    rev_by_id = {r["user_id"]: r for r in rev_rec_all.json()}
    assert "self_author_or_coauthor" in rev_by_id[author["id"]]["coi_flags"]
    assert "shared_affiliation" in rev_by_id[reviewer_coi_aff["id"]]["coi_flags"]
    assert "prior_coauthorship" in rev_by_id[reviewer_coi_prior["id"]]["coi_flags"]

    # Automated editor invitation was sent to editor_eligible (skipping editor_coi_aff)
    ed_invs_resp = client.get(
        "/api/v1/editor-invitations/me?status=pending",
        headers=editor_headers,
    )
    assert ed_invs_resp.status_code == 200, ed_invs_resp.text
    assert ed_invs_resp.json()["total"] == 1
    ed_inv = ed_invs_resp.json()["items"][0]
    assert ed_inv["manuscript_id"] == ms_id
    assert ed_inv["is_automated"] is True

    ed_accept_resp = client.post(
        f"/api/v1/editor-invitations/{ed_inv['id']}/respond",
        headers=editor_headers,
        json={"action": "accept"},
    )
    assert ed_accept_resp.status_code == 200, ed_accept_resp.text
    assert ed_accept_resp.json()["status"] == "accepted"

    ms_after_ed_accept = client.get(f"/api/v1/manuscripts/{ms_id}", headers=editor_headers)
    assert ms_after_ed_accept.status_code == 200, ms_after_ed_accept.text
    assert ms_after_ed_accept.json()["assigned_editor_id"] == editor_eligible["id"]
    assert ms_after_ed_accept.json()["status"] == "desk_review"

    advance_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/advance-to-review",
        headers=editor_headers,
    )
    assert advance_resp.status_code == 200, advance_resp.text
    assert advance_resp.json()["status"] == "under_review"

    # ------------------------------------------------------------------
    # Stage 4: Peer-review invitation, acceptance, double-anonymous masking, review
    # ------------------------------------------------------------------
    rev_inv_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=editor_headers,
        json={"reviewer_id": reviewer_eligible["id"]},
    )
    assert rev_inv_resp.status_code == 201, rev_inv_resp.text
    rev_inv_id = rev_inv_resp.json()["id"]

    rev_accept_resp = client.post(
        f"/api/v1/review-invitations/{rev_inv_id}/accept",
        headers=reviewer_headers,
    )
    assert rev_accept_resp.status_code == 200, rev_accept_resp.text

    # Double-anonymous masking: reviewer sees zero author/co-author identity metadata
    ms_for_reviewer = client.get(f"/api/v1/manuscripts/{ms_id}", headers=reviewer_headers)
    assert ms_for_reviewer.status_code == 200, ms_for_reviewer.text
    assert ms_for_reviewer.json()["submitter_id"] is None
    assert ms_for_reviewer.json()["co_authors"] == []
    for forbidden in (
        author_name,
        author_email,
        author_affiliation,
        author_orcid,
        coauthor["full_name"],
        coauthor["email"],
        coauthor["affiliation"],
    ):
        assert forbidden not in ms_for_reviewer.text

    versions_for_reviewer = client.get(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=reviewer_headers,
    )
    assert versions_for_reviewer.status_code == 200, versions_for_reviewer.text
    assert versions_for_reviewer.json()[0]["uploaded_by_id"] is None

    review_resp = client.post(
        f"/api/v1/review-invitations/{rev_inv_id}/review",
        headers=reviewer_headers,
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 5,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Rigorous consensus evaluation and clear reproducibility.",
            "confidential_comments_to_editor": "Confidential note: ready for immediate acceptance.",
        },
    )
    assert review_resp.status_code == 201, review_resp.text
    assert review_resp.json()["reviewer_label"] == "Reviewer #1"

    # ------------------------------------------------------------------
    # Stage 5: Acceptance decision, auto APC invoice, production + auto reference check
    # ------------------------------------------------------------------
    decision_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/decisions",
        headers=editor_headers,
        json={
            "decision": "accept",
            "decision_letter": "Congratulations, your manuscript is accepted for publication.",
        },
    )
    assert decision_resp.status_code == 201, decision_resp.text

    # Double-anonymous masking (author side): reviewer identity and confidential note stay hidden
    author_reviews = client.get(f"/api/v1/manuscripts/{ms_id}/reviews", headers=author_headers)
    assert author_reviews.status_code == 200, author_reviews.text
    assert len(author_reviews.json()) == 1
    masked_review = author_reviews.json()[0]
    assert masked_review["reviewer_id"] is None
    assert masked_review["reviewer_name"] is None
    assert masked_review["confidential_comments_to_editor"] is None
    assert masked_review["reviewer_label"] == "Reviewer #1"
    assert "Rigorous consensus evaluation" in masked_review["comments_to_author"]

    # Automatic APC invoice generated on apc_enabled journal
    invoice_resp = client.get(
        f"/api/v1/manuscripts/{ms_id}/apc-invoice",
        headers=author_headers,
    )
    assert invoice_resp.status_code == 200, invoice_resp.text
    invoice = invoice_resp.json()
    assert invoice["status"] == "pending"
    assert invoice["amount_cents"] == 75000
    assert invoice["currency"] == "USD"
    assert invoice["invoice_number"].startswith("INV-")

    # Transition to production triggers automated citation & reference validation
    prod_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/production",
        headers=editor_headers,
        json={"issue_id": issue["id"], "page_range": "1-14"},
    )
    assert prod_resp.status_code == 200, prod_resp.text
    assert prod_resp.json()["status"] == "production"

    ref_checks_resp = client.get(
        f"/api/v1/manuscripts/{ms_id}/reference-checks",
        headers=editor_headers,
    )
    assert ref_checks_resp.status_code == 200, ref_checks_resp.text
    ref_reports = ref_checks_resp.json()
    assert len(ref_reports) == 1
    ref_report = ref_reports[0]
    assert ref_report["version_number"] == 1
    assert ref_report["status"] == "clean"
    assert ref_report["checked_by_id"] is None
    assert ref_report["in_text_citations_count"] == 1
    assert ref_report["references_count"] == 1
    assert ref_report["report"]["doi_verifications"][0]["doi_valid"] is True
    assert ref_report["report"]["doi_verifications"][0]["verified_online"] is True
    assert crossref_adapter.called_dois == ["10.1145/279227.279229"]

    # ------------------------------------------------------------------
    # Stage 6: APC publication quality gate, simulated payment + receipt, publish + DOI
    # ------------------------------------------------------------------
    blocked_pub = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=editor_headers,
    )
    assert blocked_pub.status_code == 409, blocked_pub.text
    assert blocked_pub.json()["code"] == "apc_payment_required"

    pay_resp = client.post(
        f"/api/v1/apc-invoices/{invoice['id']}/pay",
        headers=author_headers,
    )
    assert pay_resp.status_code == 200, pay_resp.text
    paid_invoice = pay_resp.json()
    assert paid_invoice["status"] == "paid"
    assert paid_invoice["receipt_number"].startswith("RCPT-")

    receipt_resp = client.get(
        f"/api/v1/apc-invoices/{invoice['id']}/receipt",
        headers=author_headers,
    )
    assert receipt_resp.status_code == 200, receipt_resp.text
    receipt = receipt_resp.json()
    assert receipt["invoice_id"] == invoice["id"]
    assert receipt["receipt_number"] == paid_invoice["receipt_number"]
    assert receipt["amount_cents"] == 75000
    assert receipt["currency"] == "USD"
    assert receipt["status"] == "paid"

    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=editor_headers,
    )
    assert pub_resp.status_code == 200, pub_resp.text
    published = pub_resp.json()
    assert published["status"] == "published"
    assert published["issue_id"] == issue["id"]
    assert published["published_at"] is not None
    minted_doi = published["doi"]
    assert minted_doi is not None
    assert minted_doi.startswith("10.5555/")

    # ------------------------------------------------------------------
    # Stage 7: Public reader, counters, citations, indexing feed, Chief Editor analytics
    # ------------------------------------------------------------------
    detail_before = client.get(f"/api/v1/public/articles/{ms_id}")
    assert detail_before.status_code == 200, detail_before.text
    assert detail_before.json()["view_count"] == 0
    assert detail_before.json()["download_count"] == 0
    assert detail_before.json()["doi"] == minted_doi

    for _ in range(2):
        html_resp = client.get(f"/api/v1/public/articles/{ms_id}/html")
        assert html_resp.status_code == 200, html_resp.text
        assert html_resp.headers["content-type"].startswith("text/html")
        assert ms_title in html_resp.text
        assert minted_doi in html_resp.text

    pdf_resp = client.get(f"/api/v1/public/articles/{ms_id}/pdf")
    assert pdf_resp.status_code == 200, pdf_resp.text
    assert pdf_resp.headers["content-type"] == "application/pdf"
    assert pdf_resp.content == pdf_v1

    detail_after = client.get(f"/api/v1/public/articles/{ms_id}")
    assert detail_after.status_code == 200, detail_after.text
    assert detail_after.json()["view_count"] == 2
    assert detail_after.json()["download_count"] == 1

    bibtex_resp = client.get(f"/api/v1/public/articles/{ms_id}/citation/bibtex")
    assert bibtex_resp.status_code == 200, bibtex_resp.text
    assert bibtex_resp.headers["content-type"].startswith("application/x-bibtex")
    assert bibtex_resp.text.startswith("@article{")
    assert f"doi = {{{minted_doi}}}" in bibtex_resp.text

    ris_resp = client.get(f"/api/v1/public/articles/{ms_id}/citation/ris")
    assert ris_resp.status_code == 200, ris_resp.text
    assert ris_resp.headers["content-type"].startswith("application/x-research-info-systems")
    assert "TY  - JOUR" in ris_resp.text
    assert f"DO  - {minted_doi}" in ris_resp.text

    csl_resp = client.get(f"/api/v1/public/articles/{ms_id}/citation/csl-json")
    assert csl_resp.status_code == 200, csl_resp.text
    assert csl_resp.headers["content-type"].startswith("application/vnd.citationstyles.csl+json")
    csl_data = csl_resp.json()
    assert csl_data["type"] == "article-journal"
    assert csl_data["DOI"] == minted_doi
    assert csl_data["title"] == ms_title

    indexing_resp = client.get(
        "/api/v1/indexing/articles",
        params={"journal_slug": "j-open-systems"},
    )
    assert indexing_resp.status_code == 200, indexing_resp.text
    indexing_data = indexing_resp.json()
    assert indexing_data["total"] == 1
    assert indexing_data["items"][0]["article_id"] == ms_id
    assert indexing_data["items"][0]["doi"] == minted_doi

    analytics_resp = client.get(
        f"/api/v1/journals/{journal_id}/analytics",
        headers=chief_headers,
    )
    assert analytics_resp.status_code == 200, analytics_resp.text
    analytics = analytics_resp.json()
    assert analytics["total_submissions"] == 1
    assert analytics["decided_count"] == 1
    assert analytics["accepted_count"] == 1
    assert analytics["acceptance_rate"] == 1.0
    assert analytics["total_views"] == 2
    assert analytics["total_downloads"] == 1
    assert len(analytics["top_articles"]) == 1
    assert analytics["top_articles"][0]["manuscript_id"] == ms_id
    assert analytics["top_articles"][0]["total_engagement"] == 3

    # ------------------------------------------------------------------
    # Stage 8: Refresh-token revocation via logout + /ready probe
    # ------------------------------------------------------------------
    logout_resp = client.post(
        "/api/v1/auth/logout",
        json={"refresh_token": author_refresh_token},
    )
    assert logout_resp.status_code == 204, logout_resp.text

    revoked_refresh_resp = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": author_refresh_token},
    )
    assert revoked_refresh_resp.status_code == 401, revoked_refresh_resp.text
    assert revoked_refresh_resp.json()["code"] == "token_revoked"

    ready_resp = client.get("/ready")
    assert ready_resp.status_code == 200, ready_resp.text
    assert ready_resp.json()["status"] == "ready"
    assert ready_resp.json()["database"] == "ok"
    assert ready_resp.json()["storage"] == "ok"
