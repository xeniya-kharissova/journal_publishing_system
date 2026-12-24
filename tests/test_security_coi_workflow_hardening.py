"""HTTP API tests for SCRUM-65 (07b): Self-COI recusal, invitation cancellation, and security hardening."""

import io
from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_sample_manuscript_pdf


def _blank_pdf() -> bytes:
    return build_sample_manuscript_pdf()


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str,
    slug: str,
    anonymity_mode: str = "double_anonymous",
    min_reviewers: int = 2,
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": title, "slug": slug},
    )
    assert resp.status_code == 201, resp.text
    journal = resp.json()
    cfg = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={"anonymity_mode": anonymity_mode, "min_reviewers": min_reviewers},
    )
    assert cfg.status_code == 200, cfg.text
    return journal


def _assign_role(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    journal_id: int,
    user_id: int,
    role: str,
) -> None:
    resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert resp.status_code == 201, resp.text


def _submit_manuscript(
    client: TestClient,
    *,
    journal_id: int,
    author_headers: dict[str, str],
    title: str = "Hardened Peer Review Study",
    filename: str = "paper_v1.pdf",
    co_authors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    draft = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": "Detailed empirical study of editorial conflict-of-interest recusal.",
            "keywords": ["coi", "peer-review"],
            "co_authors": co_authors or [],
        },
    )
    assert draft.status_code == 201, draft.text
    ms_id = draft.json()["id"]

    upload = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": (filename, _blank_pdf(), "application/pdf")},
    )
    assert upload.status_code == 201, upload.text

    submitted = client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=author_headers)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


def _advance_to_under_review(
    client: TestClient,
    *,
    ms_id: int,
    assign_headers: dict[str, str],
    editor_id: int,
    editor_headers: dict[str, str],
) -> None:
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=assign_headers,
            json={"editor_id": editor_id},
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=editor_headers).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=editor_headers).status_code == 200


def test_chief_editor_submitting_own_manuscript_is_recused_from_all_editorial_actions(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """A Chief Editor who submits a manuscript cannot perform editorial actions or see reviewer identities."""
    journal = _create_journal(
        client,
        admin_headers,
        title="Journal of Self-COI Recusal",
        slug="self-coi-recusal",
        anonymity_mode="double_anonymous",
        min_reviewers=1,
    )

    chief = register_user(email="chief-author@uni.edu", full_name="Prof. Chief Author")
    handling_editor = register_user(email="neutral-he@uni.edu", full_name="Dr. Neutral Editor")
    reviewer = register_user(email="indep-rev@uni.edu", full_name="Dr. Independent Reviewer")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=handling_editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    chief_headers = auth_headers_for(email=chief["email"])
    he_headers = auth_headers_for(email=handling_editor["email"])
    rev_headers = auth_headers_for(email=reviewer["email"])

    ms = _submit_manuscript(client, journal_id=journal["id"], author_headers=chief_headers)
    ms_id = ms["id"]

    # Chief Editor is recused from editorial queue, assigning an editor, or desk review on own paper
    chief_queue = client.get(f"/api/v1/journals/{journal['id']}/manuscripts", headers=chief_headers)
    assert chief_queue.status_code == 200
    assert chief_queue.json()["items"] == []
    assert chief_queue.json()["total"] == 0

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=chief_headers,
            json={"editor_id": handling_editor["id"]},
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=chief_headers).status_code == 403

    # System Admin assigns neutral Handling Editor and advances to under_review
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=admin_headers,
            json={"editor_id": handling_editor["id"]},
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=he_headers).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-reject", headers=chief_headers, json={"rationale": "Self reject"}).status_code == 403
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=chief_headers).status_code == 403
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=he_headers).status_code == 200

    # Chief Editor cannot invite reviewers or inspect manuscript invitations
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/invitations",
            headers=chief_headers,
            json={"reviewer_id": reviewer["id"]},
        ).status_code
        == 403
    )

    inv_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": reviewer["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    inv_id = inv_resp.json()["id"]

    assert client.get(f"/api/v1/manuscripts/{ms_id}/invitations", headers=chief_headers).status_code == 403
    assert client.get(f"/api/v1/review-invitations/{inv_id}", headers=chief_headers).status_code == 403

    # Reviewer accepts and submits a review with confidential comments
    assert client.post(f"/api/v1/review-invitations/{inv_id}/accept", headers=rev_headers).status_code == 200
    review_resp = client.post(
        f"/api/v1/review-invitations/{inv_id}/review",
        headers=rev_headers,
        json={
            "originality_score": 4,
            "methodology_score": 4,
            "clarity_score": 5,
            "significance_score": 4,
            "recommendation": "accept",
            "comments_to_author": "Solid contribution.",
            "confidential_comments_to_editor": "Secret note for neutral editor only.",
        },
    )
    assert review_resp.status_code == 201, review_resp.text

    # Before a decision, Chief Editor (as author) sees no reviews and cannot issue decision or override
    pre_decision_reviews = client.get(f"/api/v1/manuscripts/{ms_id}/reviews", headers=chief_headers)
    assert pre_decision_reviews.status_code == 200
    assert pre_decision_reviews.json() == []

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/decisions",
            headers=chief_headers,
            json={
                "decision": "accept",
                "decision_letter": "Self-accepting my own paper.",
                "override_reason": "Trying chief override on own paper.",
            },
        ).status_code
        == 403
    )

    # Neutral Handling Editor issues accept decision
    dec = client.post(
        f"/api/v1/manuscripts/{ms_id}/decisions",
        headers=he_headers,
        json={"decision": "accept", "decision_letter": "Accepted after independent review."},
    )
    assert dec.status_code == 201, dec.text

    # Chief Editor retains standard author view: sees masked reviews (no reviewer identity, no confidential note)
    author_reviews = client.get(f"/api/v1/manuscripts/{ms_id}/reviews", headers=chief_headers)
    assert author_reviews.status_code == 200
    reviews_body = author_reviews.json()
    assert len(reviews_body) == 1
    assert reviews_body[0]["reviewer_id"] is None
    assert reviews_body[0]["reviewer_name"] is None
    assert reviews_body[0]["reviewer_email"] is None
    assert reviews_body[0]["confidential_comments_to_editor"] is None

    # Chief Editor still has standard author read access to own manuscript, versions, and decisions
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=chief_headers).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=chief_headers).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/decisions", headers=chief_headers).status_code == 200


def test_chief_editor_listed_as_coauthor_by_user_id_or_email_is_recused(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """A Chief Editor listed as co-author by user_id or case-insensitive email has no editorial access."""
    journal = _create_journal(
        client,
        admin_headers,
        title="Journal of Coauthor Recusal",
        slug="coauthor-recusal",
        min_reviewers=1,
    )

    submitter = register_user(email="lead-author@uni.edu", full_name="Lead Author")
    chief_by_id = register_user(email="chief-id@uni.edu", full_name="Chief By ID")
    chief_by_email = register_user(email="chief-email@uni.edu", full_name="Chief By Email")
    neutral_he = register_user(email="neutral-he2@uni.edu", full_name="Neutral HE")
    reviewer = register_user(email="rev2@uni.edu", full_name="Reviewer Two")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief_by_id["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief_by_email["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=neutral_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    submitter_headers = auth_headers_for(email=submitter["email"])
    chief_id_headers = auth_headers_for(email=chief_by_id["email"])
    chief_email_headers = auth_headers_for(email=chief_by_email["email"])
    he_headers = auth_headers_for(email=neutral_he["email"])

    ms = _submit_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=submitter_headers,
        co_authors=[
            {
                "full_name": "Chief By ID",
                "email": "different-alias@uni.edu",
                "user_id": chief_by_id["id"],
            },
            {
                "full_name": "Chief By Email",
                "email": "CHIEF-EMAIL@UNI.EDU",
            },
        ],
    )
    ms_id = ms["id"]

    # Both conflicted Chief Editors are strictly recused from all editorial actions.
    for conflicted_headers in (chief_id_headers, chief_email_headers):
        q_resp = client.get(f"/api/v1/journals/{journal['id']}/manuscripts", headers=conflicted_headers)
        assert q_resp.status_code == 200
        assert q_resp.json()["items"] == []
        assert q_resp.json()["total"] == 0
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/assign-editor",
                headers=conflicted_headers,
                json={"editor_id": neutral_he["id"]},
            ).status_code
            == 403
        )
        assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=conflicted_headers).status_code == 403
        assert client.get(f"/api/v1/manuscripts/{ms_id}/invitations", headers=conflicted_headers).status_code == 403

    # Email-only co-author (no user_id link) has neither editorial nor registered co-author read access.
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=chief_email_headers).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{ms_id}/reviews", headers=chief_email_headers).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{ms_id}/decisions", headers=chief_email_headers).status_code == 403

    # Registered co-author (linked by user_id) retains read-only author access (14c) without editorial access.
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=chief_id_headers).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/reviews", headers=chief_id_headers).json() == []
    assert client.get(f"/api/v1/manuscripts/{ms_id}/decisions", headers=chief_id_headers).json() == []

    # System Admin can still see it in the editorial queue and assign neutral HE
    admin_queue = client.get(f"/api/v1/journals/{journal['id']}/manuscripts", headers=admin_headers)
    assert admin_queue.status_code == 200
    assert [m["id"] for m in admin_queue.json()["items"]] == [ms_id]

    _advance_to_under_review(
        client,
        ms_id=ms_id,
        assign_headers=admin_headers,
        editor_id=neutral_he["id"],
        editor_headers=he_headers,
    )

    for conflicted_headers in (chief_id_headers, chief_email_headers):
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/invitations",
                headers=conflicted_headers,
                json={"reviewer_id": reviewer["id"]},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/decisions",
                headers=conflicted_headers,
                json={"decision": "accept", "decision_letter": "Self-decision", "override_reason": "Override"},
            ).status_code
            == 403
        )


def test_editor_assignment_and_reviewer_invitation_coi_guards(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Assigning author/co-author as editor and inviting calling/assigned editor as reviewer return 409."""
    journal = _create_journal(
        client,
        admin_headers,
        title="Journal of COI Guards",
        slug="coi-guards",
    )

    chief = register_user(email="chief-coi@uni.edu", full_name="Chief COI")
    author_he = register_user(email="author-he@uni.edu", full_name="Author Also HE")
    coauthor_he_id = register_user(email="coauthor-he-id@uni.edu", full_name="Coauthor HE ID")
    coauthor_he_email = register_user(email="coauthor-he-email@uni.edu", full_name="Coauthor HE Email")
    neutral_he = register_user(email="neutral-he-coi@uni.edu", full_name="Neutral HE")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=author_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=coauthor_he_id["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=coauthor_he_email["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=neutral_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=neutral_he["id"], role="reviewer")

    chief_headers = auth_headers_for(email=chief["email"])
    author_headers = auth_headers_for(email=author_he["email"])
    he_headers = auth_headers_for(email=neutral_he["email"])

    ms = _submit_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_headers,
        co_authors=[
            {
                "full_name": "Coauthor By ID",
                "email": "alias-coauthor@uni.edu",
                "user_id": coauthor_he_id["id"],
            },
            {
                "full_name": "Coauthor By Email",
                "email": "COAUTHOR-HE-EMAIL@UNI.EDU",
            },
        ],
    )
    ms_id = ms["id"]

    # Assigning submitter or co-authors as Handling Editor -> 409 editor_conflict_of_interest
    for conflicted_editor_id in (author_he["id"], coauthor_he_id["id"], coauthor_he_email["id"]):
        resp = client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=chief_headers,
            json={"editor_id": conflicted_editor_id},
        )
        assert resp.status_code == 409, resp.text
        assert resp.json()["code"] == "editor_conflict_of_interest"

    # Assigning neutral Handling Editor succeeds, advance to under_review
    _advance_to_under_review(
        client,
        ms_id=ms_id,
        assign_headers=chief_headers,
        editor_id=neutral_he["id"],
        editor_headers=he_headers,
    )

    # Calling Chief Editor cannot invite themselves as reviewer -> 409 reviewer_conflict_of_interest
    chief_self = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=chief_headers,
        json={"reviewer_id": chief["id"]},
    )
    assert chief_self.status_code == 409, chief_self.text
    assert chief_self.json()["code"] == "reviewer_conflict_of_interest"

    # Assigned Handling Editor cannot invite themselves as reviewer -> 409 reviewer_conflict_of_interest
    he_self = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": neutral_he["id"]},
    )
    assert he_self.status_code == 409, he_self.text
    assert he_self.json()["code"] == "reviewer_conflict_of_interest"

    # Chief Editor (or Admin) cannot invite the assigned Handling Editor as reviewer -> 409
    chief_invites_he = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=chief_headers,
        json={"reviewer_id": neutral_he["id"]},
    )
    assert chief_invites_he.status_code == 409, chief_invites_he.text
    assert chief_invites_he.json()["code"] == "reviewer_conflict_of_interest"

    admin_invites_he = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=admin_headers,
        json={"reviewer_id": neutral_he["id"]},
    )
    assert admin_invites_he.status_code == 409, admin_invites_he.text
    assert admin_invites_he.json()["code"] == "reviewer_conflict_of_interest"


def test_cancel_review_invitation_lifecycle_revocation_reinvite_and_rbac(
    client: TestClient,
    admin_headers: dict[str, str],
    db_session: Any,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Editors can cancel pending or unreviewed accepted invitations, revoking access and allowing re-invite."""
    from app.models.review import ReviewInvitation, ReviewInvitationStatus

    journal = _create_journal(
        client,
        admin_headers,
        title="Journal of Invitation Cancellation",
        slug="cancel-invitations",
        min_reviewers=1,
    )

    chief_author = register_user(email="chief-cancel-author@uni.edu", full_name="Chief Author")
    he = register_user(email="he-cancel@uni.edu", full_name="Handling Editor")
    unassigned_he = register_user(email="unassigned-he-cancel@uni.edu", full_name="Unassigned HE")
    rev1 = register_user(email="rev-cancel-1@uni.edu", full_name="Reviewer Cancel 1")
    rev2 = register_user(email="rev-cancel-2@uni.edu", full_name="Reviewer Cancel 2")
    rev3 = register_user(email="rev-cancel-3@uni.edu", full_name="Reviewer Cancel 3")
    rev4 = register_user(email="rev-cancel-4@uni.edu", full_name="Reviewer Cancel 4")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief_author["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=unassigned_he["id"], role="handling_editor")
    for rev in (rev1, rev2, rev3, rev4):
        _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev["id"], role="reviewer")

    chief_author_headers = auth_headers_for(email=chief_author["email"])
    he_headers = auth_headers_for(email=he["email"])
    unassigned_headers = auth_headers_for(email=unassigned_he["email"])
    rev1_headers = auth_headers_for(email=rev1["email"])
    rev2_headers = auth_headers_for(email=rev2["email"])
    rev3_headers = auth_headers_for(email=rev3["email"])

    ms = _submit_manuscript(client, journal_id=journal["id"], author_headers=chief_author_headers)
    ms_id = ms["id"]

    _advance_to_under_review(
        client,
        ms_id=ms_id,
        assign_headers=admin_headers,
        editor_id=he["id"],
        editor_headers=he_headers,
    )

    # 1. Invite rev1 (pending) -> RBAC checks before valid cancel
    inv1 = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev1["id"]},
    ).json()

    # Reviewer, unassigned editor, and recused Chief Editor (submitter) get 403
    for forbidden_headers in (rev1_headers, unassigned_headers, chief_author_headers):
        assert (
            client.post(
                f"/api/v1/review-invitations/{inv1['id']}/cancel",
                headers=forbidden_headers,
            ).status_code
            == 403
        )

    # Assigned editor cancels pending invitation -> 200 status=cancelled
    cancelled_pending = client.post(
        f"/api/v1/review-invitations/{inv1['id']}/cancel",
        headers=he_headers,
    )
    assert cancelled_pending.status_code == 200, cancelled_pending.text
    assert cancelled_pending.json()["status"] == "cancelled"

    # Cancelling an already cancelled invitation -> 409
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv1['id']}/cancel",
            headers=he_headers,
        ).status_code
        == 409
    )

    # Audit record preserved in manuscript invitations list (including ?status=cancelled filter)
    cancelled_list = client.get(
        f"/api/v1/manuscripts/{ms_id}/invitations?status=cancelled",
        headers=he_headers,
    )
    assert cancelled_list.status_code == 200
    assert [item["id"] for item in cancelled_list.json()] == [inv1["id"]]

    # 2. Re-invite rev1 in the same round -> 201, rev1 accepts and can download PDF
    inv1_re = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev1["id"]},
    )
    assert inv1_re.status_code == 201, inv1_re.text
    inv1_re_id = inv1_re.json()["id"]
    assert inv1_re_id != inv1["id"]

    assert client.post(f"/api/v1/review-invitations/{inv1_re_id}/accept", headers=rev1_headers).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=rev1_headers).status_code == 200
    assert (
        client.get(f"/api/v1/manuscripts/{ms_id}/versions/1/download", headers=rev1_headers).status_code
        == 200
    )

    # Editor cancels unreviewed accepted invitation -> 200 status=cancelled, access immediately revoked
    cancelled_accepted = client.post(
        f"/api/v1/review-invitations/{inv1_re_id}/cancel",
        headers=he_headers,
    )
    assert cancelled_accepted.status_code == 200, cancelled_accepted.text
    assert cancelled_accepted.json()["status"] == "cancelled"

    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=rev1_headers).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=rev1_headers).status_code == 403
    assert (
        client.get(f"/api/v1/manuscripts/{ms_id}/versions/1/download", headers=rev1_headers).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv1_re_id}/review",
            headers=rev1_headers,
            json={
                "originality_score": 4,
                "methodology_score": 4,
                "clarity_score": 4,
                "significance_score": 4,
                "recommendation": "accept",
                "comments_to_author": "Late review after cancel.",
            },
        ).status_code
        == 409
    )

    # 3. Declined invitation cannot be cancelled -> 409
    inv2 = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev2["id"]},
    ).json()
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv2['id']}/decline",
            headers=rev2_headers,
            json={"decline_reason": "Busy"},
        ).status_code
        == 200
    )
    assert (
        client.post(f"/api/v1/review-invitations/{inv2['id']}/cancel", headers=he_headers).status_code
        == 409
    )

    # 4. Completed invitation cannot be cancelled -> 409
    inv3 = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev3["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{inv3['id']}/accept", headers=rev3_headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv3['id']}/review",
            headers=rev3_headers,
            json={
                "originality_score": 5,
                "methodology_score": 5,
                "clarity_score": 5,
                "significance_score": 5,
                "recommendation": "accept",
                "comments_to_author": "Completed review.",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(f"/api/v1/review-invitations/{inv3['id']}/cancel", headers=he_headers).status_code
        == 409
    )

    # 5. Expired invitation cannot be cancelled -> 409
    inv4 = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev4["id"]},
    ).json()
    inv4_row = db_session.get(ReviewInvitation, inv4["id"])
    assert inv4_row is not None
    inv4_row.status = ReviewInvitationStatus.EXPIRED.value
    db_session.commit()

    assert (
        client.post(f"/api/v1/review-invitations/{inv4['id']}/cancel", headers=he_headers).status_code
        == 409
    )


def test_double_anonymous_download_masks_pdf_filename_for_reviewer_only(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """In double_anonymous mode, reviewer PDF download emits manuscript_{id}_v{v}.pdf instead of original filename."""
    da_journal = _create_journal(
        client,
        admin_headers,
        title="Double Anon Filename Journal",
        slug="da-filename-journal",
        anonymity_mode="double_anonymous",
    )
    sa_journal = _create_journal(
        client,
        admin_headers,
        title="Single Anon Filename Journal",
        slug="sa-filename-journal",
        anonymity_mode="single_anonymous",
    )

    author = register_user(email="dr.smith.author@uni.edu", full_name="Dr. Jane Smith")
    he = register_user(email="he-fn@uni.edu", full_name="HE Filename")
    rev = register_user(email="rev-fn@uni.edu", full_name="Rev Filename")

    for j in (da_journal, sa_journal):
        _assign_role(client, admin_headers, journal_id=j["id"], user_id=he["id"], role="handling_editor")
        _assign_role(client, admin_headers, journal_id=j["id"], user_id=rev["id"], role="reviewer")

    author_headers = auth_headers_for(email=author["email"])
    he_headers = auth_headers_for(email=he["email"])
    rev_headers = auth_headers_for(email=rev["email"])

    identifying_filename = "Jane_Smith_Identifying_Draft_2026.pdf"

    # Double-anonymous manuscript
    da_ms = _submit_manuscript(
        client,
        journal_id=da_journal["id"],
        author_headers=author_headers,
        filename=identifying_filename,
    )
    da_id = da_ms["id"]
    _advance_to_under_review(
        client,
        ms_id=da_id,
        assign_headers=admin_headers,
        editor_id=he["id"],
        editor_headers=he_headers,
    )
    da_inv = client.post(f"/api/v1/manuscripts/{da_id}/invitations", headers=he_headers, json={"reviewer_id": rev["id"]}).json()
    assert client.post(f"/api/v1/review-invitations/{da_inv['id']}/accept", headers=rev_headers).status_code == 200

    # Double-anonymous reviewer gets neutral filename in Content-Disposition and version list
    rev_dl = client.get(f"/api/v1/manuscripts/{da_id}/versions/1/download", headers=rev_headers)
    assert rev_dl.status_code == 200
    assert rev_dl.headers["content-disposition"] == f'attachment; filename="manuscript_{da_id}_v1.pdf"'
    assert identifying_filename not in rev_dl.headers["content-disposition"]

    rev_versions = client.get(f"/api/v1/manuscripts/{da_id}/versions", headers=rev_headers)
    assert rev_versions.status_code == 200
    assert rev_versions.json()[0]["original_filename"] == f"manuscript_{da_id}_v1.pdf"

    # Author, Handling Editor, and System Admin still receive original filename
    for hdrs in (author_headers, he_headers, admin_headers):
        dl = client.get(f"/api/v1/manuscripts/{da_id}/versions/1/download", headers=hdrs)
        assert dl.status_code == 200
        assert dl.headers["content-disposition"] == f'attachment; filename="{identifying_filename}"'

    # Single-anonymous reviewer receives original filename (author identity is not masked)
    sa_ms = _submit_manuscript(
        client,
        journal_id=sa_journal["id"],
        author_headers=author_headers,
        filename=identifying_filename,
    )
    sa_id = sa_ms["id"]
    _advance_to_under_review(
        client,
        ms_id=sa_id,
        assign_headers=admin_headers,
        editor_id=he["id"],
        editor_headers=he_headers,
    )
    sa_inv = client.post(f"/api/v1/manuscripts/{sa_id}/invitations", headers=he_headers, json={"reviewer_id": rev["id"]}).json()
    assert client.post(f"/api/v1/review-invitations/{sa_inv['id']}/accept", headers=rev_headers).status_code == 200

    sa_rev_dl = client.get(f"/api/v1/manuscripts/{sa_id}/versions/1/download", headers=rev_headers)
    assert sa_rev_dl.status_code == 200
    assert sa_rev_dl.headers["content-disposition"] == f'attachment; filename="{identifying_filename}"'


def test_round_scoped_reviewer_version_access_denies_later_round_versions(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """A Round 1 reviewer cannot view or download Round 2+ versions unless holding an accepted/completed Round 2 invitation."""
    journal = _create_journal(
        client,
        admin_headers,
        title="Journal of Round Scoped Access",
        slug="round-scoped-access",
        min_reviewers=1,
    )

    author = register_user(email="author-rounds@uni.edu", full_name="Author Rounds")
    he = register_user(email="he-rounds@uni.edu", full_name="HE Rounds")
    rev1 = register_user(email="rev1-rounds@uni.edu", full_name="Reviewer Round 1")
    rev2 = register_user(email="rev2-rounds@uni.edu", full_name="Reviewer Round 2")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev1["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev2["id"], role="reviewer")

    author_headers = auth_headers_for(email=author["email"])
    he_headers = auth_headers_for(email=he["email"])
    rev1_headers = auth_headers_for(email=rev1["email"])
    rev2_headers = auth_headers_for(email=rev2["email"])

    ms = _submit_manuscript(client, journal_id=journal["id"], author_headers=author_headers, filename="v1.pdf")
    ms_id = ms["id"]

    _advance_to_under_review(
        client,
        ms_id=ms_id,
        assign_headers=admin_headers,
        editor_id=he["id"],
        editor_headers=he_headers,
    )

    # Round 1: rev1 accepts and completes review
    r1_inv = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev1["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{r1_inv['id']}/accept", headers=rev1_headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/review-invitations/{r1_inv['id']}/review",
            headers=rev1_headers,
            json={
                "originality_score": 4,
                "methodology_score": 3,
                "clarity_score": 4,
                "significance_score": 4,
                "recommendation": "major_revision",
                "comments_to_author": "Please add ablation experiments.",
            },
        ).status_code
        == 201
    )

    # Round 1 decision: major_revision -> author uploads v2 and resubmits (Round 2)
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/decisions",
            headers=he_headers,
            json={"decision": "major_revision", "decision_letter": "Revise and resubmit."},
        ).status_code
        == 201
    )
    upload_v2 = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": ("v2_revised.pdf", _blank_pdf(), "application/pdf")},
        data={"response_to_reviewers": "Added ablation experiments."},
    )
    assert upload_v2.status_code == 201, upload_v2.text

    # Even before resubmit (while in revision_requested), Round 1 reviewer cannot view or download v2
    assert (
        client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=rev1_headers).status_code
        == 403
    )

    assert client.post(f"/api/v1/manuscripts/{ms_id}/resubmit", headers=author_headers).status_code == 200

    # In Round 2, Round 1 reviewer still sees only v1 and gets 403 on v2 download
    rev1_versions = client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=rev1_headers)
    assert rev1_versions.status_code == 200
    assert [v["version_number"] for v in rev1_versions.json()] == [1]

    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/1/download", headers=rev1_headers).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=rev1_headers).status_code == 403

    # Inviting rev1 for Round 2 (still pending) does NOT grant v2 access yet
    r2_inv_rev1 = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev1["id"]},
    ).json()
    assert r2_inv_rev1["review_round"] == 2
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=rev1_headers).status_code == 403

    # Once rev1 accepts Round 2 invitation, rev1 can view and download v2
    assert client.post(f"/api/v1/review-invitations/{r2_inv_rev1['id']}/accept", headers=rev1_headers).status_code == 200
    rev1_versions_r2 = client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=rev1_headers)
    assert [v["version_number"] for v in rev1_versions_r2.json()] == [1, 2]
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=rev1_headers).status_code == 200

    # Cancelling rev1's Round 2 invitation revokes v2 access while preserving Round 1 v1 access
    assert client.post(f"/api/v1/review-invitations/{r2_inv_rev1['id']}/cancel", headers=he_headers).status_code == 200
    assert [v["version_number"] for v in client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=rev1_headers).json()] == [1]
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=rev1_headers).status_code == 403
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/1/download", headers=rev1_headers).status_code == 200

    # Fresh Round 2 reviewer (accepted) can view and download v2
    r2_inv_rev2 = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=he_headers,
        json={"reviewer_id": rev2["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{r2_inv_rev2['id']}/accept", headers=rev2_headers).status_code == 200
    assert [v["version_number"] for v in client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=rev2_headers).json()] == [1, 2]
    assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=rev2_headers).status_code == 200

    # Author, Handling Editor, and System Admin always retain access to all versions
    for hdrs in (author_headers, he_headers, admin_headers):
        assert [v["version_number"] for v in client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=hdrs).json()] == [1, 2]
        assert client.get(f"/api/v1/manuscripts/{ms_id}/versions/2/download", headers=hdrs).status_code == 200


def test_production_jwt_secret_startup_guard() -> None:
    """App startup fails fast in production with default dev JWT secret, but allows custom secrets and non-prod."""
    import pytest

    from app.core.config import Settings
    from app.main import create_app

    default_secret = Settings(_env_file=None).jwt_secret_key

    # Production with default development secret fails fast
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        create_app(Settings(_env_file=None, environment="production", jwt_secret_key=default_secret))

    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        create_app(Settings(_env_file=None, environment="PRODUCTION", jwt_secret_key=default_secret))

    # Even a bypassed Settings.model_construct object is rejected by create_app
    with pytest.raises(ValueError, match="JWT_SECRET_KEY"):
        create_app(Settings.model_construct(environment="production", jwt_secret_key=default_secret))

    # Production with a custom non-default secret succeeds
    prod_settings = Settings(
        _env_file=None,
        environment="production",
        jwt_secret_key="prod-unique-super-secret-signing-key-64-chars-long-0123456789",
    )
    prod_app = create_app(prod_settings)
    with TestClient(prod_app) as prod_client:
        assert prod_client.get("/health").status_code == 200

    # Non-production environments remain allowed with the default dev secret
    for env_name in ("development", "test", "staging"):
        non_prod_app = create_app(
            Settings(_env_file=None, environment=env_name, jwt_secret_key=default_secret)
        )
        assert non_prod_app is not None


def test_workflow_delays_excludes_self_coi_manuscripts_and_reviewer_names_under_double_anonymous(
    client: TestClient,
    db_session: Any,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Chief Editors who submit or co-author a manuscript never see its delays or reviewer names in workflow-delays."""
    from datetime import UTC, datetime, timedelta

    from app.models.manuscript import Manuscript
    from app.models.review import ReviewInvitation

    journal = _create_journal(
        client,
        admin_headers,
        title="Journal of Double-Anonymous Delay Privacy",
        slug="da-delay-privacy",
        anonymity_mode="double_anonymous",
        min_reviewers=1,
    )

    # Disable automation so we control editor/reviewer invitations explicitly
    cfg = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "reviewer_invitation_response_days": 5,
            "review_sla_days": 14,
        },
    )
    assert cfg.status_code == 200, cfg.text

    chief_submitter = register_user(email="chief-delay-sub@uni.edu", full_name="Chief Submitter")
    chief_coauthor_id = register_user(email="chief-delay-co-id@uni.edu", full_name="Chief Coauthor ID")
    chief_coauthor_email = register_user(email="chief-delay-co-email@uni.edu", full_name="Chief Coauthor Email")
    neutral_chief = register_user(email="chief-delay-neutral@uni.edu", full_name="Neutral Chief")
    neutral_he = register_user(email="he-delay-neutral@uni.edu", full_name="Neutral HE")
    lead_author = register_user(email="lead-delay-author@uni.edu", full_name="Lead Delay Author")
    reviewer = register_user(email="secret-delay-rev@uni.edu", full_name="Dr. Secret Blind Reviewer")

    for user_obj in (chief_submitter, chief_coauthor_id, chief_coauthor_email, neutral_chief):
        _assign_role(client, admin_headers, journal_id=journal["id"], user_id=user_obj["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=neutral_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    chief_sub_headers = auth_headers_for(email=chief_submitter["email"])
    chief_co_id_headers = auth_headers_for(email=chief_coauthor_id["email"])
    chief_co_email_headers = auth_headers_for(email=chief_coauthor_email["email"])
    neutral_chief_headers = auth_headers_for(email=neutral_chief["email"])
    he_headers = auth_headers_for(email=neutral_he["email"])
    lead_headers = auth_headers_for(email=lead_author["email"])

    # Manuscript 1: submitted by chief_submitter
    ms1 = _submit_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=chief_sub_headers,
        title="Chief Submitter Own Paper",
    )
    # Manuscript 2: submitted by lead_author with chief_coauthor_id (by user_id) and chief_coauthor_email (by uppercase email)
    ms2 = _submit_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=lead_headers,
        title="Chief Coauthored Paper",
        co_authors=[
            {
                "full_name": "Chief Coauthor ID",
                "email": "alias-coauthor-delay@uni.edu",
                "user_id": chief_coauthor_id["id"],
            },
            {
                "full_name": "Chief Coauthor Email",
                "email": "CHIEF-DELAY-CO-EMAIL@UNI.EDU",
            },
        ],
    )

    now = datetime.now(UTC)
    for ms_id in (ms1["id"], ms2["id"]):
        _advance_to_under_review(
            client,
            ms_id=ms_id,
            assign_headers=admin_headers,
            editor_id=neutral_he["id"],
            editor_headers=he_headers,
        )
        inv_resp = client.post(
            f"/api/v1/manuscripts/{ms_id}/invitations",
            headers=he_headers,
            json={"reviewer_id": reviewer["id"]},
        )
        assert inv_resp.status_code == 201, inv_resp.text
        inv_id = inv_resp.json()["id"]

        # Backdate both the manuscript stage and the pending review invitation so both are overdue
        ms_row = db_session.get(Manuscript, ms_id)
        inv_row = db_session.get(ReviewInvitation, inv_id)
        assert ms_row is not None and inv_row is not None
        ms_row.stage_entered_at = now - timedelta(days=20)
        inv_row.created_at = now - timedelta(days=8)
        inv_row.due_at = now + timedelta(days=6)
    db_session.commit()

    # 1. chief_submitter MUST NOT see ms1 or its reviewer name, but DOES see ms2
    sub_delays = client.get(f"/api/v1/journals/{journal['id']}/workflow-delays", headers=chief_sub_headers)
    assert sub_delays.status_code == 200, sub_delays.text
    sub_body = sub_delays.json()
    sub_ms_ids = {item["manuscript_id"] for item in sub_body["items"]}
    assert ms1["id"] not in sub_ms_ids
    assert ms2["id"] in sub_ms_ids
    assert all(
        item["assignee_name"] != "Dr. Secret Blind Reviewer"
        for item in sub_body["items"]
        if item["manuscript_id"] == ms1["id"]
    )

    # 2. Both co-author Chief Editors (by user_id and case-insensitive email) MUST NOT see ms2, but DO see ms1
    for co_headers in (chief_co_id_headers, chief_co_email_headers):
        co_delays = client.get(f"/api/v1/journals/{journal['id']}/workflow-delays", headers=co_headers)
        assert co_delays.status_code == 200, co_delays.text
        co_body = co_delays.json()
        co_ms_ids = {item["manuscript_id"] for item in co_body["items"]}
        assert ms2["id"] not in co_ms_ids
        assert ms1["id"] in co_ms_ids
        assert co_body["total_overdue"] == len([i for i in co_body["items"] if i["severity"] == "overdue"])

    # 3. Non-conflicted Chief Editor, assigned Handling Editor, and System Admin see BOTH manuscripts & reviewer name
    for full_headers in (neutral_chief_headers, he_headers, admin_headers):
        full_delays = client.get(f"/api/v1/journals/{journal['id']}/workflow-delays", headers=full_headers)
        assert full_delays.status_code == 200, full_delays.text
        full_body = full_delays.json()
        full_ms_ids = {item["manuscript_id"] for item in full_body["items"]}
        assert {ms1["id"], ms2["id"]}.issubset(full_ms_ids)
        reviewer_items = [
            item for item in full_body["items"] if item["assignee_name"] == "Dr. Secret Blind Reviewer"
        ]
        assert {item["manuscript_id"] for item in reviewer_items} == {ms1["id"], ms2["id"]}

