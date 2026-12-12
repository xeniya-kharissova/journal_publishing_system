"""HTTP API tests for automated citation & reference validation in production."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from app.adapters.reference_verification import (
    ReferenceVerificationClient,
    ReferenceVerificationResult,
    compare_metadata_hints,
)
from app.api.deps import get_reference_verification_client
from tests.test_publishing_and_public_reader import (
    _build_pdf_with_lines,
    _setup_journal_and_roles,
)


class StubReferenceVerificationClient(ReferenceVerificationClient):
    """Deterministic in-memory Crossref verification stub for HTTP API tests."""

    def __init__(self, responses: dict[str, dict[str, Any]]) -> None:
        self._responses = responses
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
        spec = self._responses.get(doi)
        if spec is None:
            return ReferenceVerificationResult(
                doi=doi,
                doi_valid=False,
                verified_online=True,
            )
        if spec.get("timeout"):
            return ReferenceVerificationResult(
                doi=doi,
                doi_valid=None,
                verified_online=False,
                fallback_reason="timeout",
            )
        if spec.get("not_found"):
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


def _advance_manuscript_to_accepted(
    client: TestClient,
    *,
    ctx: dict[str, Any],
    pdf_lines: list[str],
    title: str = "Distributed Systems Citation Validation Study",
) -> dict[str, Any]:
    """Create, upload v1, submit, assign editor, review, and accept a manuscript."""
    create_resp = client.post(
        "/api/v1/manuscripts",
        headers=ctx["author_headers"],
        json={
            "journal_id": ctx["journal"]["id"],
            "title": title,
            "abstract": "We study deterministic citation and reference validation for scholarly publishing.",
            "keywords": ["citations", "publishing", "crossref"],
            "subject_area": "Computer Science",
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    manuscript = create_resp.json()
    ms_id = manuscript["id"]

    pdf_bytes = _build_pdf_with_lines(pdf_lines)
    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=ctx["author_headers"],
        files={"file": ("manuscript_v1.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    submit_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/submit",
        headers=ctx["author_headers"],
    )
    assert submit_resp.status_code == 200, submit_resp.text

    assign_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["editor"]["id"]},
    )
    assert assign_resp.status_code == 200, assign_resp.text

    advance_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/advance-to-review",
        headers=ctx["editor_headers"],
    )
    assert advance_resp.status_code == 200, advance_resp.text

    inv_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=ctx["editor_headers"],
        json={"reviewer_id": ctx["reviewer"]["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    inv_id = inv_resp.json()["id"]

    accept_inv = client.post(
        f"/api/v1/review-invitations/{inv_id}/accept",
        headers=ctx["reviewer_headers"],
    )
    assert accept_inv.status_code == 200, accept_inv.text

    review_resp = client.post(
        f"/api/v1/review-invitations/{inv_id}/review",
        headers=ctx["reviewer_headers"],
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 5,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Solid contribution ready for publication.",
            "confidential_comments_to_editor": "Recommend accept.",
        },
    )
    assert review_resp.status_code == 201, review_resp.text

    decision_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/decisions",
        headers=ctx["editor_headers"],
        json={
            "decision": "accept",
            "decision_letter": "Your manuscript has been accepted for publication.",
        },
    )
    assert decision_resp.status_code == 201, decision_resp.text
    return manuscript


def test_auto_runs_on_production_and_manual_rerun_on_author_year_camera_ready(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Entering production auto-runs validation; manual re-run works on camera-ready v2."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-ref-clean",
    )
    stub = StubReferenceVerificationClient(
        {
            "10.1145/279227.279229": {
                "title": "The Part-Time Parliament",
                "year": 1998,
                "first_author": "Lamport",
                "journal": "ACM Transactions on Computer Systems",
            },
            "10.1000/cr.2023.99": {
                "title": "Modern Citation Validation Benchmarks",
                "year": 2023,
                "first_author": "Smith",
                "journal": "Computing Review",
            },
        }
    )
    client.app.dependency_overrides[get_reference_verification_client] = lambda: stub

    manuscript = _advance_manuscript_to_accepted(
        client,
        ctx=ctx,
        pdf_lines=[
            "Introduction",
            "Consensus algorithms [1] form the backbone of replicated services.",
            "References",
            "[1] Lamport, L. (1998). The part-time parliament. ACM Transactions on Computer Systems. https://doi.org/10.1145/279227.279229",
        ],
    )
    ms_id = manuscript["id"]

    # Transition accepted -> production triggers automatic reference validation
    prod_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/production",
        headers=ctx["editor_headers"],
        json={"note": "Moving to production."},
    )
    assert prod_resp.status_code == 200, prod_resp.text
    assert prod_resp.json()["status"] == "production"

    history_resp = client.get(
        f"/api/v1/manuscripts/{ms_id}/reference-checks",
        headers=ctx["editor_headers"],
    )
    assert history_resp.status_code == 200, history_resp.text
    reports = history_resp.json()
    assert len(reports) == 1

    auto_report = reports[0]
    assert auto_report["version_number"] == 1
    assert auto_report["status"] == "clean"
    assert auto_report["checked_by_id"] is None
    assert auto_report["in_text_citations_count"] == 1
    assert auto_report["references_count"] == 1
    assert auto_report["report"]["detected_style"] == "numeric"
    assert auto_report["report"]["unmatched_in_text_citations"] == []
    assert auto_report["report"]["uncited_references"] == []
    assert auto_report["report"]["format_mismatches"] == []
    assert len(auto_report["report"]["doi_verifications"]) == 1
    assert auto_report["report"]["doi_verifications"][0]["doi_valid"] is True
    assert auto_report["report"]["doi_verifications"][0]["verified_online"] is True

    # Upload camera-ready v2 in author-year style and manually trigger reference check
    v2_pdf = _build_pdf_with_lines(
        [
            "Introduction",
            "Updated camera-ready analysis confirms recent benchmarks (Smith, 2023).",
            "Bibliography",
            "Smith, J. (2023). Modern citation validation benchmarks. Computing Review. doi:10.1000/cr.2023.99",
        ]
    )
    v2_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=ctx["editor_headers"],
        files={"file": ("camera_ready_v2.pdf", v2_pdf, "application/pdf")},
    )
    assert v2_resp.status_code == 201, v2_resp.text
    assert v2_resp.json()["version_number"] == 2

    manual_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions/2/reference-checks",
        headers=ctx["editor_headers"],
    )
    assert manual_resp.status_code == 201, manual_resp.text
    manual_report = manual_resp.json()
    assert manual_report["version_number"] == 2
    assert manual_report["status"] == "clean"
    assert manual_report["checked_by_id"] == ctx["editor"]["id"]
    assert manual_report["report"]["detected_style"] == "author_year"

    # History returns newest-first (v2 before v1)
    history2 = client.get(
        f"/api/v1/manuscripts/{ms_id}/reference-checks",
        headers=ctx["chief_headers"],
    )
    assert history2.status_code == 200
    items = history2.json()
    assert [item["version_number"] for item in items] == [2, 1]


def test_detects_citation_issues_doi_mismatches_invalid_doi_and_offline_timeout(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Verifies unmatched citations, uncited refs, format mismatches, Crossref mismatch/404, and timeout fallback."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-ref-issues",
    )
    stub = StubReferenceVerificationClient(
        {
            "10.1000/mismatch.2020": {
                "title": "Real Crossref Paper Title",
                "year": 2018,
                "first_author": "RealAuthor",
                "journal": "Real Journal",
            },
            "10.1000/invalid.404": {"not_found": True},
            "10.1000/timeout.504": {"timeout": True},
        }
    )
    client.app.dependency_overrides[get_reference_verification_client] = lambda: stub

    # Case 1: Issues manuscript (unmatched citation, uncited ref, numbering gap, metadata mismatch, invalid DOI)
    manuscript = _advance_manuscript_to_accepted(
        client,
        ctx=ctx,
        pdf_lines=[
            "Body",
            "We rely on [1] and [9] as well as (Ghost, 2022).",
            "References",
            "[1] WrongAuthor, A. (2020). Wrong Local Title. Wrong Journal. https://doi.org/10.1000/mismatch.2020",
            "[3] Uncited, B. (2021). Never cited paper in bibliography. Some Journal. doi:10.1000/invalid.404",
        ],
    )
    ms_id = manuscript["id"]

    check_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions/1/reference-checks",
        headers=ctx["editor_headers"],
    )
    assert check_resp.status_code == 201, check_resp.text
    data = check_resp.json()
    assert data["status"] == "issues_found"

    report = data["report"]
    assert "[9]" in report["unmatched_in_text_citations"]
    assert "(Ghost, 2022)" in report["unmatched_in_text_citations"]
    assert len(report["uncited_references"]) == 1
    assert report["uncited_references"][0]["label"] == 3

    mismatch_codes = {m["code"] for m in report["format_mismatches"]}
    assert "mixed_citation_styles" in mismatch_codes
    assert "numbering_gap" in mismatch_codes

    by_doi = {item["doi"]: item for item in report["doi_verifications"]}
    assert by_doi["10.1000/mismatch.2020"]["doi_valid"] is True
    assert by_doi["10.1000/mismatch.2020"]["verified_online"] is True
    assert len(by_doi["10.1000/mismatch.2020"]["metadata_mismatches"]) >= 2

    assert by_doi["10.1000/invalid.404"]["doi_valid"] is False
    assert by_doi["10.1000/invalid.404"]["verified_online"] is True

    # Case 2: Timeout fallback during automatic production trigger must NOT crash or block production
    timeout_ms = _advance_manuscript_to_accepted(
        client,
        ctx=ctx,
        title="Offline Timeout Resilience Paper",
        pdf_lines=[
            "Body",
            "This study references [1].",
            "References",
            "[1] Doe, J. (2022). Resilient production pipeline. Journal of Reliability. https://doi.org/10.1000/timeout.504",
        ],
    )
    prod_resp = client.post(
        f"/api/v1/manuscripts/{timeout_ms['id']}/production",
        headers=ctx["editor_headers"],
    )
    assert prod_resp.status_code == 200, prod_resp.text
    assert prod_resp.json()["status"] == "production"

    timeout_history = client.get(
        f"/api/v1/manuscripts/{timeout_ms['id']}/reference-checks",
        headers=ctx["editor_headers"],
    )
    assert timeout_history.status_code == 200
    timeout_report = timeout_history.json()[0]
    assert timeout_report["status"] == "warnings"
    doi_entry = timeout_report["report"]["doi_verifications"][0]
    assert doi_entry["doi"] == "10.1000/timeout.504"
    assert doi_entry["doi_valid"] is None
    assert doi_entry["verified_online"] is False
    assert doi_entry["fallback_reason"] == "timeout"


def test_reference_checks_rbac_and_self_coi_isolation(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Only assigned Handling Editor, non-COI Chief Editor, and System Admin may run or view reference checks."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-ref-rbac",
    )
    other_ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-ref-other",
    )
    unassigned_editor = register_user(
        email="unassigned.editor@uni.edu",
        full_name="Dr. Unassigned Editor",
    )
    add_mem = client.post(
        f"/api/v1/journals/{ctx['journal']['id']}/members",
        headers=admin_headers,
        json={"user_id": unassigned_editor["id"], "role": "handling_editor"},
    )
    assert add_mem.status_code == 201
    unassigned_headers = auth_headers_for(email=unassigned_editor["email"])

    manuscript = _advance_manuscript_to_accepted(
        client,
        ctx=ctx,
        pdf_lines=[
            "Body",
            "Clean reference [1].",
            "References",
            "[1] Alpha, A. (2022). Clean reference study. Journal of Science.",
        ],
    )
    ms_id = manuscript["id"]

    # Forbidden callers: author, reviewer, unassigned handling editor, editor of another journal
    for forbidden_headers in (
        ctx["author_headers"],
        ctx["reviewer_headers"],
        unassigned_headers,
        other_ctx["chief_headers"],
        other_ctx["editor_headers"],
    ):
        post_resp = client.post(
            f"/api/v1/manuscripts/{ms_id}/versions/1/reference-checks",
            headers=forbidden_headers,
        )
        assert post_resp.status_code == 403, post_resp.text

        get_resp = client.get(
            f"/api/v1/manuscripts/{ms_id}/reference-checks",
            headers=forbidden_headers,
        )
        assert get_resp.status_code == 403, get_resp.text

    # Self-COI: Chief Editor who submits their own manuscript cannot run/view its reference checks
    coi_ms_resp = client.post(
        "/api/v1/manuscripts",
        headers=ctx["chief_headers"],
        json={
            "journal_id": ctx["journal"]["id"],
            "title": "Chief Editor Self-Authored Paper",
            "abstract": "Self-authored paper testing Self-COI recusal on reference checks.",
            "keywords": ["coi"],
        },
    )
    assert coi_ms_resp.status_code == 201
    coi_ms_id = coi_ms_resp.json()["id"]
    coi_pdf = _build_pdf_with_lines(["Body [1]", "References", "[1] A. Author (2022). Title."])
    assert (
        client.post(
            f"/api/v1/manuscripts/{coi_ms_id}/versions",
            headers=ctx["chief_headers"],
            files={"file": ("coi.pdf", coi_pdf, "application/pdf")},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{coi_ms_id}/versions/1/reference-checks",
            headers=ctx["chief_headers"],
        ).status_code
        == 403
    )
    assert (
        client.get(
            f"/api/v1/manuscripts/{coi_ms_id}/reference-checks",
            headers=ctx["chief_headers"],
        ).status_code
        == 403
    )

    # Allowed callers: assigned Handling Editor, non-COI Chief Editor, System Admin
    for allowed_headers in (
        ctx["editor_headers"],
        ctx["chief_headers"],
        admin_headers,
    ):
        post_ok = client.post(
            f"/api/v1/manuscripts/{ms_id}/versions/1/reference-checks",
            headers=allowed_headers,
        )
        assert post_ok.status_code == 201, post_ok.text
        get_ok = client.get(
            f"/api/v1/manuscripts/{ms_id}/reference-checks",
            headers=allowed_headers,
        )
        assert get_ok.status_code == 200, get_ok.text

    # 404 on missing version
    missing_ver = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions/99/reference-checks",
        headers=admin_headers,
    )
    assert missing_ver.status_code == 404
