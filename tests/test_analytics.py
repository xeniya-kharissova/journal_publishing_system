"""HTTP API tests for anonymous article metrics and Chief Editor journal analytics."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.analytics import ArticleMetricEvent
from app.models.decision import EditorialDecision
from app.models.manuscript import Manuscript, ManuscriptStatusHistory
from tests.pdf_helpers import build_searchable_pdf


def _setup_journal_with_roles(
    client: TestClient,
    *,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
    slug: str = "analytics-jcs",
    title: str = "Journal of Analytics & Computing",
    require_desk_review: bool = True,
) -> dict[str, Any]:
    journal_resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "issn": "2049-9001",
            "description": "Peer-reviewed computing journal for analytics testing.",
            "scope_keywords": ["analytics", "distributed systems", "publishing"],
            "publisher_name": "Open Academic Press",
            "doi_prefix": "10.5555",
        },
    )
    assert journal_resp.status_code == 201, journal_resp.text
    journal = journal_resp.json()

    cfg_resp = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": "double_anonymous",
            "min_reviewers": 1,
            "require_desk_review": require_desk_review,
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
        },
    )
    assert cfg_resp.status_code == 200, cfg_resp.text

    chief = register_user(email=f"chief.{slug}@uni.edu", full_name="Prof. Chief Editor")
    editor = register_user(email=f"editor.{slug}@uni.edu", full_name="Dr. Handling Editor")
    reviewer = register_user(
        email=f"reviewer.{slug}@other-uni.edu",
        full_name="Dr. External Reviewer",
        affiliation="External Institute",
    )
    author = register_user(
        email=f"author.{slug}@author-uni.edu",
        full_name="Dr. Lead Author",
        affiliation="Author University",
    )

    for user, role in (
        (chief, "chief_editor"),
        (editor, "handling_editor"),
        (reviewer, "reviewer"),
        (author, "author"),
    ):
        mem_resp = client.post(
            f"/api/v1/journals/{journal['id']}/members",
            headers=admin_headers,
            json={"user_id": user["id"], "role": role},
        )
        assert mem_resp.status_code == 201, mem_resp.text

    return {
        "journal": journal,
        "chief": chief,
        "editor": editor,
        "reviewer": reviewer,
        "author": author,
        "chief_headers": auth_headers_for(email=chief["email"]),
        "editor_headers": auth_headers_for(email=editor["email"]),
        "reviewer_headers": auth_headers_for(email=reviewer["email"]),
        "author_headers": auth_headers_for(email=author["email"]),
    }


def _create_published_issue(
    client: TestClient,
    *,
    journal_id: int,
    chief_headers: dict[str, str],
) -> dict[str, Any]:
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
        json={"number": 1, "title": "Issue 1", "status": "published"},
    )
    assert issue_resp.status_code == 201, issue_resp.text
    return issue_resp.json()


def _create_and_submit_manuscript(
    client: TestClient,
    *,
    journal_id: int,
    author: dict[str, Any],
    author_headers: dict[str, str],
    title: str,
    submit: bool = True,
) -> dict[str, Any]:
    create_resp = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": f"Detailed scholarly abstract for {title}.",
            "keywords": ["analytics", "publishing"],
            "subject_area": "Computer Science",
            "co_authors": [
                {
                    "full_name": author["full_name"],
                    "email": author["email"],
                    "affiliation": author["affiliation"],
                    "is_corresponding": True,
                }
            ],
        },
    )
    assert create_resp.status_code == 201, create_resp.text
    ms = create_resp.json()

    pdf_bytes = build_searchable_pdf(
        f"{title}\n\nAbstract\nDetailed scholarly abstract for {title}.\n\n"
        "1. Introduction\nThis paper evaluates analytics and reproducible workflows.\n\n"
        "References\n[1] Doe, J. (2025). Open Publishing Systems."
    )
    upload_resp = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions",
        headers=author_headers,
        files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    if submit:
        sub_resp = client.post(
            f"/api/v1/manuscripts/{ms['id']}/submit",
            headers=author_headers,
            json={"note": "Initial submission"},
        )
        assert sub_resp.status_code == 200, sub_resp.text
        return sub_resp.json()
    return ms


def _publish_manuscript_full_flow(
    client: TestClient,
    *,
    ctx: dict[str, Any],
    issue_id: int,
    title: str,
    with_revision_round: bool = False,
) -> dict[str, Any]:
    ms = _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author=ctx["author"],
        author_headers=ctx["author_headers"],
        title=title,
        submit=True,
    )
    ms_id = ms["id"]

    # Assign editor -> desk review -> under review
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=ctx["chief_headers"],
            json={"editor_id": ctx["editor"]["id"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/desk-review",
            headers=ctx["editor_headers"],
            json={"note": "Starting desk review"},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/advance-to-review",
            headers=ctx["editor_headers"],
            json={"note": "Sending to peer review"},
        ).status_code
        == 200
    )

    def _complete_one_review() -> None:
        inv_resp = client.post(
            f"/api/v1/manuscripts/{ms_id}/invitations",
            headers=ctx["editor_headers"],
            json={"reviewer_id": ctx["reviewer"]["id"]},
        )
        assert inv_resp.status_code == 201, inv_resp.text
        inv_id = inv_resp.json()["id"]
        assert (
            client.post(
                f"/api/v1/review-invitations/{inv_id}/accept",
                headers=ctx["reviewer_headers"],
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/review-invitations/{inv_id}/review",
                headers=ctx["reviewer_headers"],
                json={
                    "originality_score": 5,
                    "methodology_score": 4,
                    "clarity_score": 5,
                    "significance_score": 4,
                    "recommendation": "accept",
                    "comments_to_author": "Solid contribution.",
                    "confidential_comments_to_editor": "Ready for publication.",
                },
            ).status_code
            == 201
        )

    _complete_one_review()

    if with_revision_round:
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/decisions",
                headers=ctx["editor_headers"],
                json={
                    "decision": "minor_revision",
                    "decision_letter": "Please clarify experimental metrics.",
                },
            ).status_code
            == 201
        )
        rev_pdf = build_searchable_pdf(f"{title} Revised\n\nAbstract\nClarified version.")
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/versions",
                headers=ctx["author_headers"],
                files={"file": ("paper_v2.pdf", rev_pdf, "application/pdf")},
                data={"response_to_reviewers": "Addressed all comments."},
            ).status_code
            == 201
        )
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/resubmit",
                headers=ctx["author_headers"],
                json={"note": "Resubmitted revision"},
            ).status_code
            == 200
        )
        _complete_one_review()

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/decisions",
            headers=ctx["editor_headers"],
            json={
                "decision": "accept",
                "decision_letter": "Accepted for publication.",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/production",
            headers=ctx["chief_headers"],
            json={"issue_id": issue_id, "page_range": "1-12"},
        ).status_code
        == 200
    )
    pub_resp = client.post(
        f"/api/v1/manuscripts/{ms_id}/publish",
        headers=ctx["chief_headers"],
        json={"note": "Published"},
    )
    assert pub_resp.status_code == 200, pub_resp.text
    return pub_resp.json()


def test_public_html_views_and_pdf_downloads_record_metrics_and_expose_counts(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal_with_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="metrics-pub",
    )
    issue = _create_published_issue(
        client,
        journal_id=ctx["journal"]["id"],
        chief_headers=ctx["chief_headers"],
    )
    published = _publish_manuscript_full_flow(
        client,
        ctx=ctx,
        issue_id=issue["id"],
        title="Observable Open Access Telemetry",
    )
    article_id = published["id"]

    # Initially zero views and downloads on detail, search, and issue TOC
    detail_0 = client.get(f"/api/v1/public/articles/{article_id}")
    assert detail_0.status_code == 200
    assert detail_0.json()["view_count"] == 0
    assert detail_0.json()["download_count"] == 0

    # Two anonymous HTML views
    for _ in range(2):
        html_resp = client.get(f"/api/v1/public/articles/{article_id}/html")
        assert html_resp.status_code == 200
        assert "text/html" in html_resp.headers["content-type"]

    # Three anonymous PDF downloads
    for _ in range(3):
        pdf_resp = client.get(f"/api/v1/public/articles/{article_id}/pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.content.startswith(b"%PDF-")

    # Unpublished / non-existent 404 requests do NOT record events
    assert client.get("/api/v1/public/articles/999999/html").status_code == 404
    assert client.get("/api/v1/public/articles/999999/pdf").status_code == 404

    # Detail metadata reflects exact counts and does NOT increment view_count on metadata read
    detail_1 = client.get(f"/api/v1/public/articles/{article_id}")
    assert detail_1.status_code == 200
    assert detail_1.json()["view_count"] == 2
    assert detail_1.json()["download_count"] == 3

    detail_2 = client.get(f"/api/v1/public/articles/{article_id}")
    assert detail_2.json()["view_count"] == 2
    assert detail_2.json()["download_count"] == 3

    # Search and Issue TOC also expose aggregate view_count and download_count
    search_resp = client.get("/api/v1/public/articles?journal_slug=metrics-pub")
    assert search_resp.status_code == 200
    assert search_resp.json()["items"][0]["view_count"] == 2
    assert search_resp.json()["items"][0]["download_count"] == 3

    toc_resp = client.get(f"/api/v1/public/journals/metrics-pub/issues/{issue['id']}")
    assert toc_resp.status_code == 200
    assert toc_resp.json()["articles"][0]["view_count"] == 2
    assert toc_resp.json()["articles"][0]["download_count"] == 3

    # Verify exact event rows in DB
    db_session.expire_all()
    events = list(
        db_session.scalars(
            select(ArticleMetricEvent).where(ArticleMetricEvent.manuscript_id == article_id)
        ).all()
    )
    assert len(events) == 5


def test_empty_journal_analytics_is_zero_division_safe_and_excludes_drafts(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal_with_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="empty-journal",
    )
    # Create a draft manuscript (not yet submitted)
    _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author=ctx["author"],
        author_headers=ctx["author_headers"],
        title="Unfinished Draft Paper",
        submit=False,
    )

    resp = client.get(
        f"/api/v1/journals/{ctx['journal']['id']}/analytics",
        headers=ctx["chief_headers"],
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["journal_id"] == ctx["journal"]["id"]
    assert data["journal_slug"] == "empty-journal"
    assert data["total_submissions"] == 0
    assert "draft" not in data["submissions_by_status"]
    assert all(count == 0 for count in data["submissions_by_status"].values())
    assert data["decided_count"] == 0
    assert data["accepted_count"] == 0
    assert data["rejected_count"] == 0
    assert data["acceptance_rate"] == 0.0
    assert data["rejection_rate"] == 0.0
    assert data["avg_days_to_first_decision"] is None
    assert data["avg_days_to_publication"] is None
    assert data["total_views"] == 0
    assert data["total_downloads"] == 0
    assert data["top_articles"] == []


def test_journal_analytics_rates_turnaround_and_top_articles_ranking(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx = _setup_journal_with_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="metrics-calc",
    )
    issue = _create_published_issue(
        client,
        journal_id=ctx["journal"]["id"],
        chief_headers=ctx["chief_headers"],
    )

    # 1. Draft (should be excluded from analytics)
    _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author=ctx["author"],
        author_headers=ctx["author_headers"],
        title="Excluded Draft",
        submit=False,
    )

    # 2. Submitted (undecided)
    _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author=ctx["author"],
        author_headers=ctx["author_headers"],
        title="Pending Submission",
        submit=True,
    )

    # 3. Desk-rejected submission (3.0 days to first decision)
    ms_rej = _create_and_submit_manuscript(
        client,
        journal_id=ctx["journal"]["id"],
        author=ctx["author"],
        author_headers=ctx["author_headers"],
        title="Desk Rejected Paper",
        submit=True,
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_rej['id']}/assign-editor",
            headers=ctx["chief_headers"],
            json={"editor_id": ctx["editor"]["id"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_rej['id']}/desk-review",
            headers=ctx["editor_headers"],
            json={},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_rej['id']}/desk-reject",
            headers=ctx["editor_headers"],
            json={"rationale": "Out of scope"},
        ).status_code
        == 200
    )

    # 4. Published Article A (with revision round: 8.0 days to first decision, 18.0 days to publication)
    pub_a = _publish_manuscript_full_flow(
        client,
        ctx=ctx,
        issue_id=issue["id"],
        title="Article A Multi-Round",
        with_revision_round=True,
    )

    # 5. Published Article B (single round: 5.0 days to first decision, 6.0 days to publication)
    pub_b = _publish_manuscript_full_flow(
        client,
        ctx=ctx,
        issue_id=issue["id"],
        title="Article B Fast Track",
        with_revision_round=False,
    )

    # Set deterministic timestamps to verify exact turnaround arithmetic
    now = datetime.now(UTC)

    db_rej = db_session.get(Manuscript, ms_rej["id"])
    assert db_rej is not None
    db_rej.submitted_at = now - timedelta(days=4)
    db_rej.decided_at = now - timedelta(days=1)
    for hist in db_session.scalars(
        select(ManuscriptStatusHistory).where(
            ManuscriptStatusHistory.manuscript_id == ms_rej["id"],
            ManuscriptStatusHistory.to_status == "rejected",
        )
    ).all():
        hist.created_at = now - timedelta(days=1)

    db_a = db_session.get(Manuscript, pub_a["id"])
    assert db_a is not None
    db_a.submitted_at = now - timedelta(days=20)
    db_a.decided_at = now - timedelta(days=6)
    db_a.published_at = now - timedelta(days=2)
    for ed in db_session.scalars(
        select(EditorialDecision).where(EditorialDecision.manuscript_id == pub_a["id"])
    ).all():
        if ed.review_round == 1:
            ed.created_at = now - timedelta(days=12)  # 8.0 days after submission
        else:
            ed.created_at = now - timedelta(days=6)
    for hist in db_session.scalars(
        select(ManuscriptStatusHistory).where(
            ManuscriptStatusHistory.manuscript_id == pub_a["id"],
            ManuscriptStatusHistory.to_status.in_(["revision_requested", "accepted"]),
        )
    ).all():
        if hist.to_status == "revision_requested":
            hist.created_at = now - timedelta(days=12)
        else:
            hist.created_at = now - timedelta(days=6)

    db_b = db_session.get(Manuscript, pub_b["id"])
    assert db_b is not None
    db_b.submitted_at = now - timedelta(days=10)
    db_b.decided_at = now - timedelta(days=5)
    db_b.published_at = now - timedelta(days=4)
    for ed in db_session.scalars(
        select(EditorialDecision).where(EditorialDecision.manuscript_id == pub_b["id"])
    ).all():
        ed.created_at = now - timedelta(days=5)  # 5.0 days after submission
    for hist in db_session.scalars(
        select(ManuscriptStatusHistory).where(
            ManuscriptStatusHistory.manuscript_id == pub_b["id"],
            ManuscriptStatusHistory.to_status == "accepted",
        )
    ).all():
        hist.created_at = now - timedelta(days=5)

    db_session.commit()

    # Record engagement: Article A -> 2 views + 1 download (3); Article B -> 1 view + 4 downloads (5)
    for _ in range(2):
        assert client.get(f"/api/v1/public/articles/{pub_a['id']}/html").status_code == 200
    assert client.get(f"/api/v1/public/articles/{pub_a['id']}/pdf").status_code == 200

    assert client.get(f"/api/v1/public/articles/{pub_b['id']}/html").status_code == 200
    for _ in range(4):
        assert client.get(f"/api/v1/public/articles/{pub_b['id']}/pdf").status_code == 200

    resp = client.get(
        f"/api/v1/journals/{ctx['journal']['id']}/analytics",
        headers=ctx["chief_headers"],
    )
    assert resp.status_code == 200, resp.text
    data = resp.json()

    assert data["total_submissions"] == 4
    assert data["submissions_by_status"]["submitted"] == 1
    assert data["submissions_by_status"]["rejected"] == 1
    assert data["submissions_by_status"]["published"] == 2
    assert data["submissions_by_status"]["under_review"] == 0

    assert data["decided_count"] == 3
    assert data["accepted_count"] == 2
    assert data["rejected_count"] == 1
    assert data["acceptance_rate"] == 0.6667
    assert data["rejection_rate"] == 0.3333

    # Turnaround: (3.0 + 8.0 + 5.0) / 3 = 5.33; (18.0 + 6.0) / 2 = 12.0
    assert data["avg_days_to_first_decision"] == 5.33
    assert data["avg_days_to_publication"] == 12.0

    assert data["total_views"] == 3
    assert data["total_downloads"] == 5
    assert len(data["top_articles"]) == 2
    assert data["top_articles"][0]["manuscript_id"] == pub_b["id"]
    assert data["top_articles"][0]["view_count"] == 1
    assert data["top_articles"][0]["download_count"] == 4
    assert data["top_articles"][0]["total_engagement"] == 5
    assert data["top_articles"][1]["manuscript_id"] == pub_a["id"]
    assert data["top_articles"][1]["view_count"] == 2
    assert data["top_articles"][1]["download_count"] == 1
    assert data["top_articles"][1]["total_engagement"] == 3

    # top_limit query parameter bounds the returned list
    limited_resp = client.get(
        f"/api/v1/journals/{ctx['journal']['id']}/analytics?top_limit=1",
        headers=ctx["chief_headers"],
    )
    assert limited_resp.status_code == 200
    assert len(limited_resp.json()["top_articles"]) == 1
    assert limited_resp.json()["top_articles"][0]["manuscript_id"] == pub_b["id"]


def test_journal_analytics_rbac_enforcement(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    ctx_a = _setup_journal_with_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="rbac-journal-a",
    )
    ctx_b = _setup_journal_with_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="rbac-journal-b",
    )

    url_a = f"/api/v1/journals/{ctx_a['journal']['id']}/analytics"

    # Unauthenticated -> 401
    assert client.get(url_a).status_code == 401

    # Non-chief-editors in Journal A -> 403
    assert client.get(url_a, headers=ctx_a["author_headers"]).status_code == 403
    assert client.get(url_a, headers=ctx_a["reviewer_headers"]).status_code == 403
    assert client.get(url_a, headers=ctx_a["editor_headers"]).status_code == 403

    # Chief Editor of Journal B cannot view Journal A's analytics -> 403
    cross_resp = client.get(url_a, headers=ctx_b["chief_headers"])
    assert cross_resp.status_code == 403
    assert cross_resp.json()["code"] == "journal_role_required"

    # Chief Editor of Journal A and System Admin -> 200
    assert client.get(url_a, headers=ctx_a["chief_headers"]).status_code == 200
    assert client.get(url_a, headers=admin_headers).status_code == 200

    # Non-existent journal -> 404
    assert client.get("/api/v1/journals/999999/analytics", headers=admin_headers).status_code == 404
