"""HTTP API tests for Ticket 14e: Reviewer Statistics, Prior-Rejection Detection & Edge-Case Hardening."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_searchable_pdf

_SCHOLARLY_BODY_A = (
    "Quantum error correction across fault-tolerant topological surface codes requires "
    "deterministic syndrome decoding, low-latency parity measurements, and scalable "
    "cryogenic control interconnects across superconducting qubit lattices. Our benchmark "
    "evaluates logical error suppression, decoder throughput, and qubit overhead across "
    "multiple code distances under correlated depolarizing noise channels."
)
_SCHOLARLY_BODY_B = (
    "Experimental simulations across code distances three through eleven demonstrate "
    "exponential suppression of logical failure rates below the physical threshold, "
    "predictable worst-case decoding latency, and bounded classical bandwidth overhead "
    "across heterogeneous control architectures without sacrificing fault tolerance."
)
_UNRELATED_BODY = (
    "Medieval maritime trade networks across the Mediterranean basin relied on seasonal "
    "wind patterns, standardized amphorae, port guild charters, and notarized commenda "
    "contracts. Archival ledger analysis across Venetian, Genoese, and Catalan harbor "
    "registries reveals resilient commodity routing, diversified cargo insurance, and "
    "long-term shifts in grain, spice, and textile pricing across three centuries."
)


def _build_pdf(title: str, body: str) -> bytes:
    text = (
        f"{title}\n\n"
        "Abstract\n"
        "This paper presents an empirical investigation with structured methodology "
        "and reproducible benchmark results.\n\n"
        "1. Introduction\n"
        f"{body}\n\n"
        "References\n"
        "[1] Fowler, A. G. (2012). Surface codes: Towards practical quantum computation.\n"
    )
    return build_searchable_pdf(text, title_metadata=title)


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    slug: str,
    title: str | None = None,
    min_reviewers: int = 1,
    require_technical_check_pass: bool = False,
) -> dict[str, Any]:
    res = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title or f"Journal {slug}",
            "slug": slug,
            "description": "Test journal for 14e verification.",
            "scope_keywords": ["quantum", "systems", "history"],
        },
    )
    assert res.status_code == 201, res.text
    journal = res.json()

    cfg = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "min_reviewers": min_reviewers,
            "require_technical_check_pass": require_technical_check_pass,
        },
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
    res = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert res.status_code == 201, res.text


def _create_and_submit_manuscript(
    client: TestClient,
    *,
    journal_id: int,
    author: dict[str, Any],
    author_h: dict[str, str],
    title: str,
    body: str = _SCHOLARLY_BODY_A + "\n\n" + _SCHOLARLY_BODY_B,
    co_authors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    authors_payload = co_authors if co_authors is not None else [
        {
            "full_name": author["full_name"],
            "email": author["email"],
            "affiliation": author.get("affiliation"),
            "is_corresponding": True,
            "user_id": author["id"],
        }
    ]
    draft = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": "Scholarly abstract summarizing methodology and results.",
            "keywords": ["quantum", "systems"],
            "co_authors": authors_payload,
        },
    )
    assert draft.status_code == 201, draft.text
    ms_id = draft.json()["id"]

    up = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_h,
        files={"file": ("paper.pdf", _build_pdf(title, body), "application/pdf")},
    )
    assert up.status_code == 201, up.text

    sub = client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=author_h)
    assert sub.status_code == 200, sub.text
    return sub.json()


# =====================================================================
# 1. DEDICATED REVIEWER STATISTICS ENDPOINTS
# =====================================================================


def test_my_reviewer_stats_zero_history_and_populated_history(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    # Unauthenticated rejected
    assert client.get("/api/v1/users/me/reviewer-stats").status_code == 401

    journal_a = _create_journal(client, admin_headers, slug="rev-stats-a")
    journal_b = _create_journal(client, admin_headers, slug="rev-stats-b")

    chief_a = register_user(email="chief.rstats.a@example.org")
    chief_b = register_user(email="chief.rstats.b@example.org")
    author = register_user(email="author.rstats@example.org")
    reviewer = register_user(email="reviewer.rstats@example.org", full_name="Dr. Maya Lin")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_b["id"], user_id=chief_b["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=reviewer["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal_b["id"], user_id=reviewer["id"], role="reviewer")

    chief_a_h = auth_headers_for(email=chief_a["email"])
    chief_b_h = auth_headers_for(email=chief_b["email"])
    author_h = auth_headers_for(email=author["email"])
    rev_h = auth_headers_for(email=reviewer["email"])

    # Zero-invitation edge case: clean zeros, nulls for rates/averages, no 500
    empty_res = client.get("/api/v1/users/me/reviewer-stats", headers=rev_h)
    assert empty_res.status_code == 200, empty_res.text
    empty = empty_res.json()
    assert empty["user_id"] == reviewer["id"]
    assert empty["total_invited"] == 0
    assert empty["accepted_count"] == 0
    assert empty["declined_count"] == 0
    assert empty["completed_count"] == 0
    assert empty["active_load"] == 0
    assert empty["max_active_reviews"] == 5
    assert empty["annual_load"] == 0
    assert empty["annual_review_quota"] == 24
    assert empty["completion_rate"] is None
    assert empty["avg_response_days"] is None
    assert empty["avg_review_turnaround_days"] is None

    # Create 4 manuscripts (3 in Journal A, 1 in Journal B) and move them to under_review
    ms_ids_a: list[int] = []
    for idx in range(3):
        ms = _create_and_submit_manuscript(
            client,
            journal_id=journal_a["id"],
            author=author,
            author_h=author_h,
            title=f"Stats Paper A{idx}",
        )
        assert client.post(f"/api/v1/manuscripts/{ms['id']}/desk-review", headers=chief_a_h).status_code == 200
        assert client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=chief_a_h).status_code == 200
        ms_ids_a.append(ms["id"])

    ms_b = _create_and_submit_manuscript(
        client,
        journal_id=journal_b["id"],
        author=author,
        author_h=author_h,
        title="Stats Paper B1",
    )
    assert client.post(f"/api/v1/manuscripts/{ms_b['id']}/desk-review", headers=chief_b_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_b['id']}/advance-to-review", headers=chief_b_h).status_code == 200

    # Inv 1 (Journal A): accept + complete review
    inv1 = client.post(
        f"/api/v1/manuscripts/{ms_ids_a[0]}/invitations",
        headers=chief_a_h,
        json={"reviewer_id": reviewer["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{inv1['id']}/accept", headers=rev_h).status_code == 200
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv1['id']}/review",
            headers=rev_h,
            json={
                "originality_score": 5,
                "methodology_score": 4,
                "clarity_score": 5,
                "significance_score": 4,
                "recommendation": "accept",
                "comments_to_author": "Strong reproducible work.",
            },
        ).status_code
        == 201
    )

    # Inv 2 (Journal A): accept (still active)
    inv2 = client.post(
        f"/api/v1/manuscripts/{ms_ids_a[1]}/invitations",
        headers=chief_a_h,
        json={"reviewer_id": reviewer["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{inv2['id']}/accept", headers=rev_h).status_code == 200

    # Inv 3 (Journal A): decline
    inv3 = client.post(
        f"/api/v1/manuscripts/{ms_ids_a[2]}/invitations",
        headers=chief_a_h,
        json={"reviewer_id": reviewer["id"]},
    ).json()
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv3['id']}/decline",
            headers=rev_h,
            json={"decline_reason": "Schedule conflict"},
        ).status_code
        == 200
    )

    # Inv 4 (Journal B): leave pending (active across journals)
    inv4_res = client.post(
        f"/api/v1/manuscripts/{ms_b['id']}/invitations",
        headers=chief_b_h,
        json={"reviewer_id": reviewer["id"]},
    )
    assert inv4_res.status_code == 201, inv4_res.text

    # Caller's cross-journal stats
    pop_res = client.get("/api/v1/users/me/reviewer-stats", headers=rev_h)
    assert pop_res.status_code == 200, pop_res.text
    stats = pop_res.json()
    assert stats["total_invited"] == 4
    assert stats["accepted_count"] == 2  # inv1 (completed) + inv2 (accepted)
    assert stats["declined_count"] == 1
    assert stats["completed_count"] == 1
    assert stats["active_load"] == 2  # inv2 (accepted) + inv4 (pending)
    assert stats["annual_load"] == 3  # inv1 (completed) + inv2 (accepted) + inv4 (pending)
    assert stats["completion_rate"] == round(1 / 3, 4)  # 1 completed / 3 tracked (completed+accepted+declined)
    assert stats["avg_response_days"] is not None and stats["avg_response_days"] >= 0.0
    assert stats["avg_review_turnaround_days"] is not None and stats["avg_review_turnaround_days"] >= 0.0


def test_journal_reviewer_stats_rbac_and_per_journal_scoping(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(client, admin_headers, slug="j-revstats-a")
    journal_b = _create_journal(client, admin_headers, slug="j-revstats-b")

    chief_a = register_user(email="chief.jrs.a@example.org")
    he_a = register_user(email="he.jrs.a@example.org")
    chief_b = register_user(email="chief.jrs.b@example.org")
    author = register_user(email="author.jrs@example.org")
    rev1 = register_user(email="rev1.jrs@example.org", full_name="Dr. First Reviewer")
    rev2 = register_user(email="rev2.jrs@example.org", full_name="Dr. Second Reviewer")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=he_a["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal_b["id"], user_id=chief_b["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=rev1["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=rev2["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal_b["id"], user_id=rev1["id"], role="reviewer")

    chief_a_h = auth_headers_for(email=chief_a["email"])
    he_a_h = auth_headers_for(email=he_a["email"])
    chief_b_h = auth_headers_for(email=chief_b["email"])
    author_h = auth_headers_for(email=author["email"])
    rev1_h = auth_headers_for(email=rev1["email"])

    # RBAC: author, reviewer, and other journal's chief editor get 403 Forbidden
    url_a = f"/api/v1/journals/{journal_a['id']}/reviewer-stats"
    assert client.get(url_a).status_code == 401
    assert client.get(url_a, headers=author_h).status_code == 403
    assert client.get(url_a, headers=rev1_h).status_code == 403
    assert client.get(url_a, headers=chief_b_h).status_code == 403

    # Invite rev1 in Journal B only (to verify Journal A scopes invitation counts to Journal A)
    ms_b = _create_and_submit_manuscript(
        client,
        journal_id=journal_b["id"],
        author=author,
        author_h=author_h,
        title="Cross-Journal Paper B",
    )
    assert client.post(f"/api/v1/manuscripts/{ms_b['id']}/desk-review", headers=chief_b_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_b['id']}/advance-to-review", headers=chief_b_h).status_code == 200
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_b['id']}/invitations",
            headers=chief_b_h,
            json={"reviewer_id": rev1["id"]},
        ).status_code
        == 201
    )

    # Allowed for Chief Editor, Handling Editor, and System Admin
    for headers in (chief_a_h, he_a_h, admin_headers):
        res = client.get(url_a, headers=headers)
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["journal_id"] == journal_a["id"]
        assert body["total_reviewers"] == 2
        by_id = {item["user_id"]: item for item in body["reviewers"]}
        assert set(by_id.keys()) == {rev1["id"], rev2["id"]}
        # Journal A invitation counts for rev1 are 0, while platform active_load is 1
        assert by_id[rev1["id"]]["total_invited"] == 0
        assert by_id[rev1["id"]]["active_load"] == 1
        assert by_id[rev2["id"]]["total_invited"] == 0
        assert by_id[rev2["id"]]["active_load"] == 0


# =====================================================================
# 2. PRIOR REJECTED MANUSCRIPT RESUBMISSION DETECTION & ISOLATION
# =====================================================================


def test_prior_rejected_resubmission_warning_and_cross_journal_isolation(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(
        client,
        admin_headers,
        slug="prior-rej-a",
        require_technical_check_pass=True,
    )
    journal_b = _create_journal(
        client,
        admin_headers,
        slug="prior-rej-b",
        require_technical_check_pass=True,
    )

    chief_a = register_user(email="chief.prej.a@example.org")
    chief_b = register_user(email="chief.prej.b@example.org")
    author = register_user(email="author.prej@example.org", full_name="Dr. Elena Vance")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_b["id"], user_id=chief_b["id"], role="chief_editor")

    chief_a_h = auth_headers_for(email=chief_a["email"])
    author_h = auth_headers_for(email=author["email"])

    # Submit original manuscript to Journal A and desk-reject it
    original_ms = _create_and_submit_manuscript(
        client,
        journal_id=journal_a["id"],
        author=author,
        author_h=author_h,
        title="Topological Surface Codes Original Secret Title",
    )
    assert client.post(f"/api/v1/manuscripts/{original_ms['id']}/desk-review", headers=chief_a_h).status_code == 200
    assert (
        client.post(
            f"/api/v1/manuscripts/{original_ms['id']}/desk-reject",
            headers=chief_a_h,
            json={"rationale": "Out of scope for this issue."},
        ).status_code
        == 200
    )

    # 1) Resubmit closely matching manuscript to the SAME journal -> non-blocking warning
    resub_ms = _create_and_submit_manuscript(
        client,
        journal_id=journal_a["id"],
        author=author,
        author_h=author_h,
        title="Topological Surface Codes Resubmission",
    )
    resub_reports = client.get(
        f"/api/v1/manuscripts/{resub_ms['id']}/technical-checks",
        headers=chief_a_h,
    ).json()
    assert len(resub_reports) == 1
    assert resub_reports[0]["status"] == "passed"  # Non-blocking!
    by_rule = {c["rule"]: c for c in resub_reports[0]["checks"]}
    prior_rule = by_rule["prior_rejected_resubmission"]
    assert prior_rule["passed"] is False
    assert prior_rule["severity"] == "warning"
    assert prior_rule["details"]["prior_rejected_manuscript_id"] == original_ms["id"]
    assert prior_rule["details"]["highest_similarity_score"] >= 30.0

    # Confirm non-blocking warning does NOT prevent advancing under require_technical_check_pass=True
    assert client.post(f"/api/v1/manuscripts/{resub_ms['id']}/desk-review", headers=chief_a_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{resub_ms['id']}/advance-to-review", headers=chief_a_h).status_code == 200

    # 2) Submit identical text to Journal B -> MUST NOT leak Journal A's rejected manuscript
    cross_ms = _create_and_submit_manuscript(
        client,
        journal_id=journal_b["id"],
        author=author,
        author_h=author_h,
        title="Topological Surface Codes Submitted Elsewhere",
    )
    cross_reports = client.get(
        f"/api/v1/manuscripts/{cross_ms['id']}/technical-checks",
        headers=author_h,
    ).json()
    cross_rule = {c["rule"]: c for c in cross_reports[0]["checks"]}["prior_rejected_resubmission"]
    assert cross_rule["passed"] is True
    assert cross_rule["severity"] == "info"
    assert cross_rule["details"]["prior_rejected_manuscript_id"] is None
    assert cross_rule["details"]["matches"] == []
    assert "Original Secret Title" not in cross_rule["message"]

    # 3) Submit unrelated manuscript to Journal A -> clean info rule
    unrelated_ms = _create_and_submit_manuscript(
        client,
        journal_id=journal_a["id"],
        author=author,
        author_h=author_h,
        title="Medieval Maritime Trade Networks",
        body=_UNRELATED_BODY,
    )
    unrelated_reports = client.get(
        f"/api/v1/manuscripts/{unrelated_ms['id']}/technical-checks",
        headers=chief_a_h,
    ).json()
    unrelated_rule = {c["rule"]: c for c in unrelated_reports[0]["checks"]}["prior_rejected_resubmission"]
    assert unrelated_rule["passed"] is True
    assert unrelated_rule["severity"] == "info"
    assert unrelated_rule["details"]["prior_rejected_manuscript_id"] is None


# =====================================================================
# 3. COI AFFILIATION NORMALIZATION
# =====================================================================


def test_shared_affiliation_coi_normalization_case_and_whitespace(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="coi-aff-norm")

    chief = register_user(email="chief.aff@example.org", affiliation="Oxford University")
    author = register_user(email="author.aff@example.org", affiliation="MIT")
    rev_mit_spaces = register_user(email="rev.mit.spaces@example.org", affiliation="   mit  ")
    rev_mit_trailing = register_user(email="rev.mit.trailing@example.org", affiliation="MIT   ")
    rev_internal_ws = register_user(
        email="rev.internal.ws@example.org",
        affiliation="  massachusetts   institute\tof  technology ",
    )
    rev_clean = register_user(email="rev.clean.aff@example.org", affiliation="ETH Zurich")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    for rev in (rev_mit_spaces, rev_mit_trailing, rev_internal_ws, rev_clean):
        _assign_role(client, admin_headers, journal_id=journal["id"], user_id=rev["id"], role="reviewer")

    chief_h = auth_headers_for(email=chief["email"])
    author_h = auth_headers_for(email=author["email"])

    ms = _create_and_submit_manuscript(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Affiliation Normalization Study",
        co_authors=[
            {
                "full_name": author["full_name"],
                "email": author["email"],
                "affiliation": "  MIT  ",
                "is_corresponding": True,
                "user_id": author["id"],
            },
            {
                "full_name": "Dr. Co Author",
                "email": "coauthor.aff@example.org",
                "affiliation": "Massachusetts Institute of Technology",
                "is_corresponding": False,
            },
        ],
    )

    rec_res = client.get(
        f"/api/v1/manuscripts/{ms['id']}/recommended-reviewers?include_conflicted=true",
        headers=chief_h,
    )
    assert rec_res.status_code == 200, rec_res.text
    by_id = {item["user_id"]: item for item in rec_res.json()}

    for conflicted in (rev_mit_spaces, rev_mit_trailing, rev_internal_ws):
        assert "shared_affiliation" in by_id[conflicted["id"]]["coi_flags"]
        assert by_id[conflicted["id"]]["is_eligible"] is False

    assert by_id[rev_clean["id"]]["coi_flags"] == []
    assert by_id[rev_clean["id"]]["is_eligible"] is True


# =====================================================================
# 4. TERMINAL STATUS MUTATION BOUNDARIES (REJECTED, WITHDRAWN, PUBLISHED)
# =====================================================================


def test_terminal_manuscript_statuses_reject_forbidden_mutations(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="terminal-bounds", min_reviewers=1)

    chief = register_user(email="chief.term@example.org")
    he = register_user(email="he.term@example.org")
    reviewer = register_user(email="rev.term@example.org")
    author = register_user(email="author.term@example.org")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    chief_h = auth_headers_for(email=chief["email"])
    rev_h = auth_headers_for(email=reviewer["email"])
    author_h = auth_headers_for(email=author["email"])

    # Create a volume + issue for publishing
    vol_res = client.post(
        f"/api/v1/journals/{journal['id']}/volumes",
        headers=chief_h,
        json={"number": 1, "year": 2026, "title": "Volume 1"},
    )
    assert vol_res.status_code == 201, vol_res.text
    vol = vol_res.json()
    issue_res = client.post(
        f"/api/v1/journals/{journal['id']}/volumes/{vol['id']}/issues",
        headers=chief_h,
        json={"number": 1, "title": "Issue 1"},
    )
    assert issue_res.status_code == 201, issue_res.text
    issue = issue_res.json()

    # 1. REJECTED manuscript
    ms_rej = _create_and_submit_manuscript(
        client, journal_id=journal["id"], author=author, author_h=author_h, title="Terminal Rejected Paper"
    )
    assert client.post(f"/api/v1/manuscripts/{ms_rej['id']}/desk-review", headers=chief_h).status_code == 200
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_rej['id']}/desk-reject",
            headers=chief_h,
            json={"rationale": "Rejected"},
        ).status_code
        == 200
    )

    # 2. WITHDRAWN manuscript (also test accepted review invitation blocked after withdraw)
    ms_withdrawn = _create_and_submit_manuscript(
        client, journal_id=journal["id"], author=author, author_h=author_h, title="Terminal Withdrawn Paper"
    )
    assert client.post(f"/api/v1/manuscripts/{ms_withdrawn['id']}/desk-review", headers=chief_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_withdrawn['id']}/advance-to-review", headers=chief_h).status_code == 200
    inv_w = client.post(
        f"/api/v1/manuscripts/{ms_withdrawn['id']}/invitations",
        headers=chief_h,
        json={"reviewer_id": reviewer["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{inv_w['id']}/accept", headers=rev_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_withdrawn['id']}/withdraw", headers=author_h).status_code == 200

    # Submitting a review on a withdrawn manuscript must fail with 409 Conflict
    late_review = client.post(
        f"/api/v1/review-invitations/{inv_w['id']}/review",
        headers=rev_h,
        json={
            "originality_score": 4,
            "methodology_score": 4,
            "clarity_score": 4,
            "significance_score": 4,
            "recommendation": "accept",
            "comments_to_author": "Late review after withdrawal.",
        },
    )
    assert late_review.status_code == 409

    # 3. PUBLISHED manuscript
    ms_pub = _create_and_submit_manuscript(
        client, journal_id=journal["id"], author=author, author_h=author_h, title="Terminal Published Paper"
    )
    assert client.post(f"/api/v1/manuscripts/{ms_pub['id']}/desk-review", headers=chief_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_pub['id']}/advance-to-review", headers=chief_h).status_code == 200
    inv_p = client.post(
        f"/api/v1/manuscripts/{ms_pub['id']}/invitations",
        headers=chief_h,
        json={"reviewer_id": reviewer["id"]},
    ).json()
    assert client.post(f"/api/v1/review-invitations/{inv_p['id']}/accept", headers=rev_h).status_code == 200
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv_p['id']}/review",
            headers=rev_h,
            json={
                "originality_score": 5,
                "methodology_score": 5,
                "clarity_score": 5,
                "significance_score": 5,
                "recommendation": "accept",
                "comments_to_author": "Publish as is.",
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_pub['id']}/decisions",
            headers=chief_h,
            json={"decision": "accept", "decision_letter": "Accepted."},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_pub['id']}/production",
            headers=chief_h,
            json={"issue_id": issue["id"], "page_range": "1-12"},
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/manuscripts/{ms_pub['id']}/publish", headers=chief_h).status_code == 200

    # Assert ALL forbidden mutations return 409 Conflict across all 3 terminal statuses
    for ms_id in (ms_rej["id"], ms_withdrawn["id"], ms_pub["id"]):
        # Draft edit
        assert (
            client.patch(
                f"/api/v1/manuscripts/{ms_id}",
                headers=author_h,
                json={"title": "Mutated Title"},
            ).status_code
            == 409
        )
        # Version upload
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/versions",
                headers=author_h,
                files={"file": ("v2.pdf", _build_pdf("V2", _SCHOLARLY_BODY_A), "application/pdf")},
            ).status_code
            == 409
        )
        # Editor invitation
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/editor-invitations",
                headers=chief_h,
                json={"editor_id": he["id"]},
            ).status_code
            == 409
        )
        # Reviewer invitation
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/invitations",
                headers=chief_h,
                json={"reviewer_id": reviewer["id"]},
            ).status_code
            == 409
        )
        # Editorial decision
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/decisions",
                headers=chief_h,
                json={"decision": "reject", "decision_letter": "Duplicate decision"},
            ).status_code
            == 409
        )
        # Production start (even with bogus issue_id -> 409, not 404)
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/production",
                headers=chief_h,
                json={"issue_id": 999999, "page_range": "99-100"},
            ).status_code
            == 409
        )
        # Production/issue metadata update
        assert (
            client.patch(
                f"/api/v1/manuscripts/{ms_id}/production",
                headers=chief_h,
                json={"issue_id": issue["id"], "page_range": "20-30"},
            ).status_code
            == 409
        )
        # Publish
        assert client.post(f"/api/v1/manuscripts/{ms_id}/publish", headers=chief_h).status_code == 409


# =====================================================================
# 5. SELF-COI RECUSAL WHEN REGISTERED CO-AUTHOR IS CHIEF OR HANDLING EDITOR
# =====================================================================


def test_self_coi_recusal_when_registered_coauthor_is_chief_or_handling_editor(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="coauthor-self-coi", min_reviewers=1)

    submitter = register_user(email="submitter.scoi@example.org", full_name="Dr. Lead Submitter")
    coauthor_chief = register_user(email="coauthor.chief@example.org", full_name="Prof. Coauthor Chief")
    coauthor_he = register_user(email="coauthor.he@example.org", full_name="Dr. Coauthor HE")
    neutral_he = register_user(email="neutral.he.scoi@example.org", full_name="Dr. Neutral HE")
    reviewer = register_user(email="reviewer.scoi@example.org", full_name="Dr. Independent Rev")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=coauthor_chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=coauthor_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=neutral_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    submitter_h = auth_headers_for(email=submitter["email"])
    co_chief_h = auth_headers_for(email=coauthor_chief["email"])
    co_he_h = auth_headers_for(email=coauthor_he["email"])
    neutral_he_h = auth_headers_for(email=neutral_he["email"])

    ms = _create_and_submit_manuscript(
        client,
        journal_id=journal["id"],
        author=submitter,
        author_h=submitter_h,
        title="Collaborative Paper With Conflicted Editors",
        co_authors=[
            {
                "full_name": submitter["full_name"],
                "email": submitter["email"],
                "is_corresponding": True,
                "user_id": submitter["id"],
            },
            {
                "full_name": coauthor_chief["full_name"],
                "email": coauthor_chief["email"],
                "is_corresponding": False,
                "user_id": coauthor_chief["id"],
            },
            {
                "full_name": coauthor_he["full_name"],
                "email": coauthor_he["email"],
                "is_corresponding": False,
                "user_id": coauthor_he["id"],
            },
        ],
    )
    ms_id = ms["id"]

    # Both registered co-authors retain read-only manuscript access
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=co_chief_h).status_code == 200
    assert client.get(f"/api/v1/manuscripts/{ms_id}", headers=co_he_h).status_code == 200

    # Conflicted Chief Editor is hidden from editorial queue
    queue = client.get(f"/api/v1/journals/{journal['id']}/manuscripts", headers=co_chief_h)
    assert queue.status_code == 200
    assert queue.json()["items"] == []

    # Conflicted Chief Editor is recused from all editorial actions (403)
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=co_chief_h,
            json={"editor_id": neutral_he["id"]},
        ).status_code
        == 403
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/editor-invitations",
            headers=co_chief_h,
            json={"editor_id": neutral_he["id"]},
        ).status_code
        == 403
    )
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=co_chief_h).status_code == 403
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=co_chief_h).status_code == 403

    # Neither conflicted co-author can be assigned or invited as Handling Editor even by Admin (409 COI)
    for conflicted_user in (coauthor_chief, coauthor_he):
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/assign-editor",
                headers=admin_headers,
                json={"editor_id": conflicted_user["id"]},
            ).status_code
            == 409
        )
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/editor-invitations",
                headers=admin_headers,
                json={"editor_id": conflicted_user["id"]},
            ).status_code
            == 409
        )

    # Admin assigns neutral Handling Editor and advances to under_review
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=admin_headers,
            json={"editor_id": neutral_he["id"]},
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=neutral_he_h).status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms_id}/advance-to-review", headers=neutral_he_h).status_code == 200

    # Neither conflicted co-author can invite reviewers or issue decisions (403)
    for headers in (co_chief_h, co_he_h):
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/invitations",
                headers=headers,
                json={"reviewer_id": reviewer["id"]},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms_id}/decisions",
                headers=headers,
                json={"decision": "accept", "decision_letter": "Self-accept attempt"},
            ).status_code
            == 403
        )
