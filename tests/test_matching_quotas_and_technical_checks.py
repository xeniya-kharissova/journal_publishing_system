"""HTTP API tests for Ticket 10a: Auto-Matching, Quotas, 3-Rule COI, and Technical Checks."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.review import ReviewInvitation, ReviewInvitationStatus
from tests.pdf_helpers import build_searchable_pdf


def _make_full_scholarly_pdf(
    *,
    title: str = "Distributed Consensus Protocols for Edge Computing",
    header_extra: str = "",
    body_extra: str = "",
    references_extra: str = "[1] Lamport, L. (1998). The Part-Time Parliament. ACM TOCS.",
    author_metadata: str | None = None,
    creator_metadata: str | None = None,
) -> bytes:
    """Build a valid scholarly PDF with >= 120 words, Abstract, Introduction, and References."""
    filler = (
        "Modern distributed systems require deterministic fault tolerance, reproducible "
        "benchmarking, low tail latency, and verifiable state machine replication across "
        "geographically dispersed edge clusters. Our experimental architecture evaluates "
        "throughput scaling, quorum reconfiguration, memory overhead, and message complexity "
        "under realistic network partition scenarios across heterogeneous compute nodes. "
        "Empirical results confirm substantial latency reductions while preserving strict "
        "safety and liveness invariants under adversarial packet reordering and node churn."
    )
    text = (
        f"{title}\n"
        f"{header_extra}\n\n"
        "Abstract\n"
        "This paper investigates deterministic consensus protocols for heterogeneous edge "
        "computing environments and demonstrates measurable latency and throughput gains.\n\n"
        "Keywords: distributed systems, consensus, edge computing\n\n"
        "1. Introduction\n"
        f"{filler}\n\n"
        f"{filler}\n\n"
        f"{body_extra}\n\n"
        "References\n"
        f"{references_extra}\n"
    )
    return build_searchable_pdf(
        text,
        title_metadata=title,
        author_metadata=author_metadata,
        creator_metadata=creator_metadata,
    )


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str,
    slug: str,
    description: str,
    scope_keywords: list[str],
    anonymity_mode: str = "double_anonymous",
    require_technical_check_pass: bool = False,
) -> dict[str, Any]:
    res = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "description": description,
            "scope_keywords": scope_keywords,
        },
    )
    assert res.status_code == 201, res.text
    journal = res.json()
    cfg = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": anonymity_mode,
            "require_technical_check_pass": require_technical_check_pass,
        },
    )
    assert cfg.status_code == 200, cfg.text
    return journal


def _assign_role(
    client: TestClient,
    admin_headers: dict[str, str],
    journal_id: int,
    user_id: int,
    role: str,
) -> None:
    res = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert res.status_code == 201, res.text


def test_user_quotas_and_availability_profile_and_admin_updates(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    user = register_user(email="quotas@example.org", password="Password123!")
    headers = auth_headers_for(email="quotas@example.org", password="Password123!")

    # Defaults are backwards-compatible
    me = client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == 200
    body = me.json()
    assert body["max_active_reviews"] == 5
    assert body["max_active_edits"] == 10
    assert body["annual_edit_quota"] == 50
    assert body["annual_review_quota"] == 24
    assert body["is_available"] is True

    # Self-update quotas and availability
    patch_me = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={
            "max_active_edits": 4,
            "annual_edit_quota": 20,
            "annual_review_quota": 12,
            "is_available": False,
        },
    )
    assert patch_me.status_code == 200
    updated = patch_me.json()
    assert updated["max_active_edits"] == 4
    assert updated["annual_edit_quota"] == 20
    assert updated["annual_review_quota"] == 12
    assert updated["is_available"] is False

    # Reject non-positive quota bounds
    bad = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"max_active_edits": 0},
    )
    assert bad.status_code == 422

    bad_annual = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"annual_review_quota": -5},
    )
    assert bad_annual.status_code == 422

    # Admin can read and update quotas/availability without toggling is_active
    admin_patch = client.patch(
        f"/api/v1/admin/users/{user['id']}",
        headers=admin_headers,
        json={"max_active_edits": 8, "annual_edit_quota": 40, "is_available": True},
    )
    assert admin_patch.status_code == 200
    assert admin_patch.json()["is_active"] is True
    assert admin_patch.json()["max_active_edits"] == 8
    assert admin_patch.json()["annual_edit_quota"] == 40
    assert admin_patch.json()["is_available"] is True


def test_journal_recommendation_ranking_and_active_filtering(
    client: TestClient,
    admin_headers: dict[str, str],
) -> None:
    j_cs = _create_journal(
        client,
        admin_headers,
        title="Journal of Computing Systems",
        slug="jcs-rec",
        description="Distributed systems, consensus protocols, and cloud software architecture.",
        scope_keywords=["distributed systems", "consensus", "cloud computing"],
    )
    j_bio = _create_journal(
        client,
        admin_headers,
        title="Open Biomedical Data Journal",
        slug="bio-rec",
        description="Genomics, clinical bioinformatics, and open biomedical datasets.",
        scope_keywords=["bioinformatics", "genomics", "clinical data"],
    )
    j_inactive = _create_journal(
        client,
        admin_headers,
        title="Archived Distributed Systems Quarterly",
        slug="archived-ds",
        description="Distributed systems and consensus protocols.",
        scope_keywords=["distributed systems", "consensus"],
    )
    deact = client.patch(
        f"/api/v1/journals/{j_inactive['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact.status_code == 200

    # Public pre-submission author (no auth header)
    rec = client.post(
        "/api/v1/journals/recommend",
        json={
            "title": "Fault-Tolerant Consensus in Distributed Systems",
            "abstract": "We design a scalable consensus protocol for cloud computing clusters.",
            "keywords": ["distributed systems", "consensus", "cloud computing"],
        },
    )
    assert rec.status_code == 200, rec.text
    items = rec.json()
    assert len(items) == 2
    assert items[0]["journal_id"] == j_cs["id"]
    assert items[0]["slug"] == "jcs-rec"
    assert items[0]["similarity_percent"] > items[1]["similarity_percent"]
    assert items[1]["journal_id"] == j_bio["id"]
    assert "distributed systems" in [k.lower() for k in items[0]["matched_keywords"]]
    assert items[0]["explanation"]


def test_technical_check_pass_fail_resubmit_and_rbac(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    journal = _create_journal(
        client,
        admin_headers,
        title="Double-Blind Systems Journal",
        slug="db-tech-check",
        description="Systems research.",
        scope_keywords=["systems"],
        anonymity_mode="double_anonymous",
    )
    chief = register_user(email="chief.tc@example.org", password="Password123!")
    editor = register_user(email="editor.tc@example.org", password="Password123!")
    reviewer = register_user(email="rev.tc@example.org", password="Password123!")
    author = register_user(
        email="author.tc@example.org",
        password="Password123!",
        full_name="Dr. Clara Vance",
    )
    other_author = register_user(email="other.tc@example.org", password="Password123!")

    _assign_role(client, admin_headers, journal["id"], chief["id"], "chief_editor")
    _assign_role(client, admin_headers, journal["id"], editor["id"], "handling_editor")
    _assign_role(client, admin_headers, journal["id"], reviewer["id"], "reviewer")

    author_h = auth_headers_for(email="author.tc@example.org", password="Password123!")
    chief_h = auth_headers_for(email="chief.tc@example.org", password="Password123!")
    editor_h = auth_headers_for(email="editor.tc@example.org", password="Password123!")
    reviewer_h = auth_headers_for(email="rev.tc@example.org", password="Password123!")
    other_h = auth_headers_for(email="other.tc@example.org", password="Password123!")

    # 1. Failing draft (no keywords, no corresponding author, short PDF missing References)
    draft_fail = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": journal["id"],
            "title": "Short Essay Without References",
            "abstract": "Brief abstract for a short essay.",
            "keywords": [],
            "co_authors": [
                {
                    "full_name": "Dr. Clara Vance",
                    "email": "author.tc@example.org",
                    "is_corresponding": False,
                }
            ],
        },
    ).json()
    short_pdf = build_searchable_pdf(
        "Short Essay Without References\n\nAbstract\nBrief abstract for a short essay.\n\n"
        "Body paragraph with fewer than one hundred words discussing software systems."
    )
    up = client.post(
        f"/api/v1/manuscripts/{draft_fail['id']}/versions",
        headers=author_h,
        files={"file": ("short.pdf", short_pdf, "application/pdf")},
    )
    assert up.status_code == 201

    # Submit MUST remain non-blocking even though technical check fails
    sub = client.post(f"/api/v1/manuscripts/{draft_fail['id']}/submit", headers=author_h)
    assert sub.status_code == 200
    assert sub.json()["status"] == "submitted"

    reports_res = client.get(
        f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks",
        headers=author_h,
    )
    assert reports_res.status_code == 200
    reports = reports_res.json()
    assert len(reports) == 1
    assert reports[0]["status"] == "failed"
    assert reports[0]["version_number"] == 1
    by_rule = {c["rule"]: c for c in reports[0]["checks"]}
    assert by_rule["minimum_word_count"]["passed"] is False
    assert by_rule["scholarly_structure"]["passed"] is False
    assert "References/Bibliography" in by_rule["scholarly_structure"]["details"]["missing_sections"]
    assert by_rule["metadata_completeness"]["passed"] is False
    assert by_rule["corresponding_author"]["passed"] is False
    assert by_rule["orcid_validity"]["passed"] is True

    # RBAC checks: other author & reviewer & unassigned editor get 403; Chief Editor & Admin get 200
    assert client.get(f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks", headers=other_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks", headers=reviewer_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks", headers=editor_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks", headers=chief_h).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks", headers=admin_headers).status_code == 200

    # Assign editor -> now editor can view technical checks
    assert client.post(
        f"/api/v1/manuscripts/{draft_fail['id']}/assign-editor",
        headers=chief_h,
        json={"editor_id": editor["id"]},
    ).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{draft_fail['id']}/technical-checks", headers=editor_h).status_code == 200

    # 2. Passing manuscript + resubmit produces v2 report
    draft_pass = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": journal["id"],
            "title": "Distributed Consensus Protocols for Edge Computing",
            "abstract": "Complete scholarly abstract on distributed consensus protocols.",
            "keywords": ["distributed systems", "consensus"],
            "co_authors": [
                {
                    "full_name": "Dr. Clara Vance",
                    "email": "author.tc@example.org",
                    "orcid": "0000-0002-1825-0097",
                    "is_corresponding": True,
                    "user_id": author["id"],
                }
            ],
        },
    ).json()
    clean_pdf = _make_full_scholarly_pdf()
    assert client.post(
        f"/api/v1/manuscripts/{draft_pass['id']}/versions",
        headers=author_h,
        files={"file": ("clean_v1.pdf", clean_pdf, "application/pdf")},
    ).status_code == 201
    assert client.post(f"/api/v1/manuscripts/{draft_pass['id']}/submit", headers=author_h).status_code == 200

    pass_reports = client.get(
        f"/api/v1/manuscripts/{draft_pass['id']}/technical-checks",
        headers=author_h,
    ).json()
    assert len(pass_reports) == 1
    assert pass_reports[0]["status"] == "passed"
    assert all(c["passed"] is True for c in pass_reports[0]["checks"])

    # Move through desk_review -> under_review -> minor_revision -> upload v2 -> resubmit
    assert client.post(f"/api/v1/manuscripts/{draft_pass['id']}/desk-review", headers=chief_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{draft_pass['id']}/advance-to-review", headers=chief_h).status_code == 200
    assert client.post(
        f"/api/v1/manuscripts/{draft_pass['id']}/decisions",
        headers=chief_h,
        json={"decision": "minor_revision", "decision_letter": "Please clarify evaluation."},
    ).status_code == 201
    assert client.post(
        f"/api/v1/manuscripts/{draft_pass['id']}/versions",
        headers=author_h,
        files={"file": ("clean_v2.pdf", clean_pdf, "application/pdf")},
        data={"response_to_reviewers": "Clarified evaluation section."},
    ).status_code == 201
    assert client.post(f"/api/v1/manuscripts/{draft_pass['id']}/resubmit", headers=author_h).status_code == 200

    v2_reports = client.get(
        f"/api/v1/manuscripts/{draft_pass['id']}/technical-checks",
        headers=author_h,
    ).json()
    assert len(v2_reports) == 2
    assert v2_reports[0]["version_number"] == 2
    assert v2_reports[0]["status"] == "passed"


def test_double_anonymous_leak_check_and_false_positive_resistance(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    j_double = _create_journal(
        client,
        admin_headers,
        title="Double Anonymous Journal",
        slug="da-leak-test",
        description="Double-anonymous venue.",
        scope_keywords=["security"],
        anonymity_mode="double_anonymous",
    )
    j_single = _create_journal(
        client,
        admin_headers,
        title="Single Anonymous Journal",
        slug="sa-leak-test",
        description="Single-anonymous venue.",
        scope_keywords=["security"],
        anonymity_mode="single_anonymous",
    )
    author = register_user(
        email="elena.rostova@northbridge.edu",
        password="Password123!",
        full_name="Dr. Elena Rostova",
    )
    author_h = auth_headers_for(email="elena.rostova@northbridge.edu", password="Password123!")

    def _submit_with_pdf(journal_id: int, pdf_bytes: bytes, title: str) -> dict[str, Any]:
        ms = client.post(
            "/api/v1/manuscripts",
            headers=author_h,
            json={
                "journal_id": journal_id,
                "title": title,
                "abstract": "Evaluating security protocols in distributed systems.",
                "keywords": ["security"],
                "co_authors": [
                    {
                        "full_name": "Dr. Elena Rostova",
                        "email": "elena.rostova@northbridge.edu",
                        "is_corresponding": True,
                        "user_id": author["id"],
                    }
                ],
            },
        ).json()
        assert client.post(
            f"/api/v1/manuscripts/{ms['id']}/versions",
            headers=author_h,
            files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
        ).status_code == 201
        assert client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=author_h).status_code == 200
        reports = client.get(f"/api/v1/manuscripts/{ms['id']}/technical-checks", headers=author_h).json()
        return {c["rule"]: c for c in reports[0]["checks"]}["double_anonymous_leak_check"]

    # Case A: Leak in PDF /Author metadata
    pdf_meta_leak = _make_full_scholarly_pdf(author_metadata="Elena Rostova")
    rule_a = _submit_with_pdf(j_double["id"], pdf_meta_leak, "Metadata Leak Paper")
    assert rule_a["passed"] is False
    assert any(l["source"] == "pdf_metadata_author" for l in rule_a["details"]["leaks"])

    # Case B: Leak via exact email in body (past 1500 chars)
    long_padding = " ".join(["distributed"] * 300)
    pdf_email_leak = _make_full_scholarly_pdf(
        body_extra=f"{long_padding} Contact: elena.rostova@northbridge.edu for datasets."
    )
    rule_b = _submit_with_pdf(j_double["id"], pdf_email_leak, "Email Leak Paper")
    assert rule_b["passed"] is False
    assert any(l["source"] == "extracted_text_email" for l in rule_b["details"]["leaks"])

    # Case C: Leak via author name in leading header zone
    pdf_header_leak = _make_full_scholarly_pdf(header_extra="By Elena Rostova, Northbridge University")
    rule_c = _submit_with_pdf(j_double["id"], pdf_header_leak, "Header Leak Paper")
    assert rule_c["passed"] is False
    assert any(l["source"] == "header_full_name" for l in rule_c["details"]["leaks"])

    # Case D: NO false positive when surname/name appears ONLY in References or deep body (>1500 chars)
    pdf_clean_ref = _make_full_scholarly_pdf(
        body_extra=f"{long_padding} Prior work by Rostova et al. established baseline bounds.",
        references_extra="[1] Rostova, E. (2023). Prior Distributed Consensus Study. IEEE.",
    )
    rule_d = _submit_with_pdf(j_double["id"], pdf_clean_ref, "Clean Blind Paper With Self Citation")
    assert rule_d["passed"] is True
    assert rule_d["details"]["leaks"] == []

    # Case E: Single-anonymous mode skips leak check even if header contains author name
    rule_e = _submit_with_pdf(j_single["id"], pdf_header_leak, "Single Anonymous Paper")
    assert rule_e["passed"] is True
    assert rule_e["details"]["applicable"] is False


def test_technical_check_quality_gate_and_chief_editor_override(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    journal = _create_journal(
        client,
        admin_headers,
        title="Strict Technical Gate Journal",
        slug="strict-tc-gate",
        description="Requires technical check pass.",
        scope_keywords=["systems"],
        require_technical_check_pass=True,
    )
    chief = register_user(email="chief.gate@example.org", password="Password123!")
    editor = register_user(email="editor.gate@example.org", password="Password123!")
    author = register_user(email="author.gate@example.org", password="Password123!")

    _assign_role(client, admin_headers, journal["id"], chief["id"], "chief_editor")
    _assign_role(client, admin_headers, journal["id"], editor["id"], "handling_editor")

    chief_h = auth_headers_for(email="chief.gate@example.org", password="Password123!")
    editor_h = auth_headers_for(email="editor.gate@example.org", password="Password123!")
    author_h = auth_headers_for(email="author.gate@example.org", password="Password123!")

    # Verify workflow-config exposes require_technical_check_pass
    cfg = client.get(f"/api/v1/journals/{journal['id']}/workflow-config", headers=chief_h)
    assert cfg.status_code == 200
    assert cfg.json()["require_technical_check_pass"] is True

    # Submit a manuscript that fails technical check (short PDF, no references)
    ms = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": journal["id"],
            "title": "Short Commentary",
            "abstract": "Short commentary abstract.",
            "keywords": ["commentary"],
            "co_authors": [
                {
                    "full_name": author["full_name"],
                    "email": author["email"],
                    "is_corresponding": True,
                }
            ],
        },
    ).json()
    short_pdf = build_searchable_pdf(
        "Short Commentary\n\nAbstract\nShort commentary abstract discussing systems architecture."
    )
    assert client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions",
        headers=author_h,
        files={"file": ("commentary.pdf", short_pdf, "application/pdf")},
    ).status_code == 201
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/submit", headers=author_h).status_code == 200
    assert client.post(
        f"/api/v1/manuscripts/{ms['id']}/assign-editor",
        headers=chief_h,
        json={"editor_id": editor["id"]},
    ).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/desk-review", headers=editor_h).status_code == 200

    # Handling Editor blocked by technical_check_failed (409)
    blocked = client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=editor_h)
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "technical_check_failed"

    # Handling Editor cannot override (403)
    he_override = client.post(
        f"/api/v1/manuscripts/{ms['id']}/advance-to-review",
        headers=editor_h,
        json={"override_reason": "Invited short commentary."},
    )
    assert he_override.status_code == 403
    assert he_override.json()["code"] == "quality_gate_override_forbidden"

    # Chief Editor without override_reason is also blocked (409)
    ce_no_override = client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=chief_h)
    assert ce_no_override.status_code == 409
    assert ce_no_override.json()["code"] == "technical_check_failed"

    # Chief Editor WITH override_reason succeeds and logs audit note
    ce_override = client.post(
        f"/api/v1/manuscripts/{ms['id']}/advance-to-review",
        headers=chief_h,
        json={"override_reason": "Invited short commentary exempt from IMRaD length rule."},
    )
    assert ce_override.status_code == 200
    assert ce_override.json()["status"] == "under_review"

    history = client.get(f"/api/v1/manuscripts/{ms['id']}/status-history", headers=chief_h).json()
    assert "Invited short commentary exempt from IMRaD length rule." in (history[-1]["note"] or "")


def test_editor_and_reviewer_recommendations_coi_quotas_reliability_and_rbac(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    j1 = _create_journal(
        client,
        admin_headers,
        title="Journal of AI & Systems",
        slug="j-ai-sys",
        description="Machine learning and distributed systems.",
        scope_keywords=["machine learning", "distributed systems"],
    )
    j2 = _create_journal(
        client,
        admin_headers,
        title="Other Journal",
        slug="j-other",
        description="Unrelated journal.",
        scope_keywords=["history"],
    )

    chief_j1 = register_user(email="chief.j1@example.org", password="Password123!")
    chief_j2 = register_user(email="chief.j2@example.org", password="Password123!")
    author = register_user(
        email="author.match@alpha.edu",
        password="Password123!",
        full_name="Dr. Samira Author",
        affiliation="Alpha University",
    )

    # Handling Editors in j1
    ed_best = register_user(email="ed.best@beta.edu", password="Password123!", affiliation="Beta Tech")
    ed_busy = register_user(email="ed.busy@gamma.edu", password="Password123!", affiliation="Gamma Lab")
    ed_unavail = register_user(email="ed.unavail@delta.edu", password="Password123!", affiliation="Delta Inst")
    ed_coi_aff = register_user(
        email="ed.coi@alpha.edu",
        password="Password123!",
        affiliation="  alpha   university ",
    )

    # Reviewers in j1
    rev_top = register_user(email="rev.top@beta.edu", password="Password123!", affiliation="Beta Tech")
    rev_low = register_user(email="rev.low@gamma.edu", password="Password123!", affiliation="Gamma Lab")
    rev_coi_self = author  # Also a reviewer in j1 -> self_author_or_coauthor
    rev_coi_aff = register_user(email="rev.aff@alpha.edu", password="Password123!", affiliation="Alpha University")
    rev_coi_prior = register_user(email="rev.prior@zeta.edu", password="Password123!", affiliation="Zeta College")
    rev_quota_full = register_user(email="rev.full@eta.edu", password="Password123!", affiliation="Eta Lab")

    # Configure expertise, availability, quotas
    for email, payload in [
        ("ed.best@beta.edu", {"expertise_keywords": ["machine learning", "federated learning", "distributed systems"]}),
        ("ed.busy@gamma.edu", {"expertise_keywords": ["machine learning", "federated learning", "distributed systems"], "max_active_edits": 1}),
        ("ed.unavail@delta.edu", {"expertise_keywords": ["machine learning", "distributed systems"], "is_available": False}),
        ("ed.coi@alpha.edu", {"expertise_keywords": ["machine learning", "federated learning"]}),
        ("rev.top@beta.edu", {"expertise_keywords": ["federated learning", "differential privacy", "distributed systems"]}),
        ("rev.low@gamma.edu", {"expertise_keywords": ["compiler optimization", "assembly"]}),
        ("rev.aff@alpha.edu", {"expertise_keywords": ["federated learning", "differential privacy"]}),
        ("rev.prior@zeta.edu", {"expertise_keywords": ["federated learning", "differential privacy"]}),
        ("rev.full@eta.edu", {"expertise_keywords": ["federated learning", "differential privacy"], "max_active_reviews": 1, "annual_review_quota": 1}),
    ]:
        h = auth_headers_for(email=email, password="Password123!")
        r = client.patch("/api/v1/users/me", headers=h, json=payload)
        assert r.status_code == 200, r.text

    _assign_role(client, admin_headers, j1["id"], chief_j1["id"], "chief_editor")
    _assign_role(client, admin_headers, j2["id"], chief_j2["id"], "chief_editor")
    for ed in (ed_best, ed_busy, ed_unavail, ed_coi_aff):
        _assign_role(client, admin_headers, j1["id"], ed["id"], "handling_editor")
    for rv in (rev_top, rev_low, rev_coi_self, rev_coi_aff, rev_coi_prior, rev_quota_full):
        _assign_role(client, admin_headers, j1["id"], rv["id"], "reviewer")

    chief1_h = auth_headers_for(email="chief.j1@example.org", password="Password123!")
    chief2_h = auth_headers_for(email="chief.j2@example.org", password="Password123!")
    author_h = auth_headers_for(email="author.match@alpha.edu", password="Password123!")
    ed_best_h = auth_headers_for(email="ed.best@beta.edu", password="Password123!")
    ed_busy_h = auth_headers_for(email="ed.busy@gamma.edu", password="Password123!")

    # Prior manuscript co-authored by author + rev_coi_prior (triggers prior_coauthorship COI)
    # Also assigned to ed_busy (exhausts ed_busy's max_active_edits=1)
    # Also has an active invitation for rev_quota_full (exhausts rev_quota_full's max_active_reviews=1 & annual_review_quota=1)
    prior_ms = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": j1["id"],
            "title": "Earlier Joint Study on Privacy",
            "abstract": "Prior joint study.",
            "keywords": ["privacy"],
            "co_authors": [
                {"full_name": author["full_name"], "email": author["email"], "affiliation": "Alpha University", "is_corresponding": True, "user_id": author["id"]},
                {"full_name": rev_coi_prior["full_name"], "email": rev_coi_prior["email"], "affiliation": "Zeta College", "user_id": rev_coi_prior["id"]},
            ],
        },
    ).json()
    sample_pdf = _make_full_scholarly_pdf()
    assert client.post(
        f"/api/v1/manuscripts/{prior_ms['id']}/versions",
        headers=author_h,
        files={"file": ("prior.pdf", sample_pdf, "application/pdf")},
    ).status_code == 201
    assert client.post(f"/api/v1/manuscripts/{prior_ms['id']}/submit", headers=author_h).status_code == 200
    assert client.post(
        f"/api/v1/manuscripts/{prior_ms['id']}/assign-editor",
        headers=chief1_h,
        json={"editor_id": ed_busy["id"]},
    ).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{prior_ms['id']}/desk-review", headers=chief1_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{prior_ms['id']}/advance-to-review", headers=chief1_h).status_code == 200

    # Add historical invitations for reliability metrics (rev_top: 1 completed in 2 days; rev_quota_full: 1 pending)
    now = datetime.now(UTC)
    db_session.add(
        ReviewInvitation(
            manuscript_id=prior_ms["id"],
            reviewer_id=rev_top["id"],
            review_round=1,
            status=ReviewInvitationStatus.COMPLETED.value,
            invited_by_id=chief_j1["id"],
            due_at=now + timedelta(days=14),
            created_at=now - timedelta(days=5),
            responded_at=now - timedelta(days=3),
        )
    )
    db_session.add(
        ReviewInvitation(
            manuscript_id=prior_ms["id"],
            reviewer_id=rev_quota_full["id"],
            review_round=1,
            status=ReviewInvitationStatus.PENDING.value,
            invited_by_id=chief_j1["id"],
            due_at=now + timedelta(days=14),
            created_at=now - timedelta(days=1),
        )
    )
    db_session.commit()

    # Target manuscript for recommendations
    target_ms = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": j1["id"],
            "title": "Federated Learning with Differential Privacy in Distributed Systems",
            "abstract": "We propose a privacy-preserving federated learning framework for distributed systems.",
            "keywords": ["federated learning", "differential privacy", "distributed systems"],
            "co_authors": [
                {"full_name": author["full_name"], "email": author["email"], "affiliation": "Alpha University", "is_corresponding": True, "user_id": author["id"]},
            ],
        },
    ).json()
    assert client.post(
        f"/api/v1/manuscripts/{target_ms['id']}/versions",
        headers=author_h,
        files={"file": ("target.pdf", sample_pdf, "application/pdf")},
    ).status_code == 201
    assert client.post(f"/api/v1/manuscripts/{target_ms['id']}/submit", headers=author_h).status_code == 200

    # --- Editor recommendations ---
    # Default (include_conflicted=false): only ed_best is eligible
    ed_rec = client.get(
        f"/api/v1/manuscripts/{target_ms['id']}/recommended-editors",
        headers=chief1_h,
    )
    assert ed_rec.status_code == 200, ed_rec.text
    ed_items = ed_rec.json()
    assert [e["user_id"] for e in ed_items] == [ed_best["id"]]
    assert ed_items[0]["is_eligible"] is True
    assert ed_items[0]["topic_similarity_score"] > 0.0
    assert ed_items[0]["workload_score"] == 1.0
    assert ed_items[0]["quota_remaining"] == 50

    # With include_conflicted=true: all 4 editors appear with explicit reasons
    ed_all = client.get(
        f"/api/v1/manuscripts/{target_ms['id']}/recommended-editors?include_conflicted=true",
        headers=chief1_h,
    ).json()
    ed_by_id = {e["user_id"]: e for e in ed_all}
    assert set(ed_by_id.keys()) == {ed_best["id"], ed_busy["id"], ed_unavail["id"], ed_coi_aff["id"]}
    assert "active_edit_capacity_reached" in ed_by_id[ed_busy["id"]]["disqualification_reasons"]
    assert "unavailable" in ed_by_id[ed_unavail["id"]]["disqualification_reasons"]
    assert "shared_affiliation" in ed_by_id[ed_coi_aff["id"]]["coi_flags"]

    # RBAC on recommended-editors: Handling Editor, Author, and other journal's Chief Editor get 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-editors", headers=ed_best_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-editors", headers=author_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-editors", headers=chief2_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-editors", headers=admin_headers).status_code == 200

    # Assign ed_best to target_ms so ed_best can request reviewer recommendations
    assert client.post(
        f"/api/v1/manuscripts/{target_ms['id']}/assign-editor",
        headers=chief1_h,
        json={"editor_id": ed_best["id"]},
    ).status_code == 200

    # --- Reviewer recommendations ---
    # Default (include_conflicted=false): only rev_top and rev_low are eligible, rev_top ranked #1
    rev_rec = client.get(
        f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers",
        headers=ed_best_h,
    )
    assert rev_rec.status_code == 200, rev_rec.text
    rev_items = rev_rec.json()
    assert [r["user_id"] for r in rev_items] == [rev_top["id"], rev_low["id"]]
    assert rev_items[0]["final_score"] > rev_items[1]["final_score"]
    assert rev_items[0]["avg_response_days"] == 2.0
    assert rev_items[0]["completion_rate"] == 1.0
    assert "federated learning" in [k.lower() for k in rev_items[0]["matched_keywords"]]

    # With include_conflicted=true: all 3 COI rules + quota exhaustion are surfaced
    rev_all = client.get(
        f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers?include_conflicted=true",
        headers=ed_best_h,
    ).json()
    rev_by_id = {r["user_id"]: r for r in rev_all}
    assert "self_author_or_coauthor" in rev_by_id[rev_coi_self["id"]]["coi_flags"]
    assert "shared_affiliation" in rev_by_id[rev_coi_aff["id"]]["coi_flags"]
    assert "prior_coauthorship" in rev_by_id[rev_coi_prior["id"]]["coi_flags"]
    assert "active_review_capacity_reached" in rev_by_id[rev_quota_full["id"]]["disqualification_reasons"]
    assert "annual_review_quota_reached" in rev_by_id[rev_quota_full["id"]]["disqualification_reasons"]

    # RBAC on recommended-reviewers: unassigned Handling Editor, Author, and other journal's Chief Editor get 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers", headers=ed_busy_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers", headers=author_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers", headers=chief2_h).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers", headers=chief1_h).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{target_ms['id']}/recommended-reviewers", headers=admin_headers).status_code == 200
