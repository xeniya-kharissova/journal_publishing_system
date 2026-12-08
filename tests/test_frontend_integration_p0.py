"""HTTP API tests for Sprint 2 frontend-unblocking endpoints, active-user guards, and anonymity fixes."""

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
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": title, "slug": slug},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def _assign_role(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    journal_id: int,
    user_id: int,
    role: str,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


def test_my_journal_roles_returns_sorted_active_roles_and_does_not_synthesize_for_admin(
    client: TestClient,
    admin_user: dict[str, Any],
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    # Unauthenticated request is rejected
    assert client.get("/api/v1/users/me/journal-roles").status_code == 401

    j1 = _create_journal(client, admin_headers, title="Journal One", slug="journal-one")
    j2 = _create_journal(client, admin_headers, title="Journal Two", slug="journal-two")
    j3 = _create_journal(client, admin_headers, title="Archived Journal", slug="archived-journal")

    user = register_user(email="multi.role@university.edu", full_name="Dr. Multi Role")
    user_headers = auth_headers_for(email="multi.role@university.edu")

    # Assign roles intentionally out of order across active and soon-to-be-inactive journals
    _assign_role(client, admin_headers, journal_id=j2["id"], user_id=user["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=user["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=j1["id"], user_id=user["id"], role="author")
    _assign_role(client, admin_headers, journal_id=j3["id"], user_id=user["id"], role="chief_editor")

    # Deactivate j3
    deact = client.patch(
        f"/api/v1/journals/{j3['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact.status_code == 200

    # User sees flat array sorted by journal_id ASC then role ASC, excluding inactive journal j3
    resp = client.get("/api/v1/users/me/journal-roles", headers=user_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == [
        {
            "journal_id": j1["id"],
            "journal_slug": "journal-one",
            "journal_title": "Journal One",
            "role": "author",
        },
        {
            "journal_id": j1["id"],
            "journal_slug": "journal-one",
            "journal_title": "Journal One",
            "role": "handling_editor",
        },
        {
            "journal_id": j2["id"],
            "journal_slug": "journal-two",
            "journal_title": "Journal Two",
            "role": "reviewer",
        },
    ]

    # System Admin with no explicit memberships receives empty list (never synthesized across all journals)
    admin_empty = client.get("/api/v1/users/me/journal-roles", headers=admin_headers)
    assert admin_empty.status_code == 200, admin_empty.text
    assert admin_empty.json() == []

    # When System Admin holds an explicit membership in an active journal, only that row is returned
    _assign_role(client, admin_headers, journal_id=j2["id"], user_id=admin_user["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=j3["id"], user_id=admin_user["id"], role="chief_editor")
    admin_actual = client.get("/api/v1/users/me/journal-roles", headers=admin_headers)
    assert admin_actual.status_code == 200, admin_actual.text
    assert admin_actual.json() == [
        {
            "journal_id": j2["id"],
            "journal_slug": "journal-two",
            "journal_title": "Journal Two",
            "role": "chief_editor",
        }
    ]


def test_journal_members_handling_editor_read_only_and_deactivated_user_rejection(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(client, admin_headers, title="Journal A", slug="members-a")
    journal_b = _create_journal(client, admin_headers, title="Journal B", slug="members-b")

    chief = register_user(email="chief.m@university.edu", full_name="Prof. Chief")
    handling = register_user(email="he.m@university.edu", full_name="Dr. Handling")
    reviewer = register_user(email="rev.m@university.edu", full_name="Dr. Reviewer")
    inactive_target = register_user(email="inactive.m@university.edu", full_name="Dr. Inactive")

    chief_headers = auth_headers_for(email="chief.m@university.edu")
    handling_headers = auth_headers_for(email="he.m@university.edu")
    reviewer_headers = auth_headers_for(email="rev.m@university.edu")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=handling["id"], role="handling_editor")
    rev_membership = _assign_role(
        client,
        admin_headers,
        journal_id=journal_a["id"],
        user_id=reviewer["id"],
        role="reviewer",
    )

    # Handling Editor CAN list members of their own journal and use ?role= filter
    he_list = client.get(
        f"/api/v1/journals/{journal_a['id']}/members",
        headers=handling_headers,
    )
    assert he_list.status_code == 200, he_list.text
    assert he_list.json()["total"] == 3

    he_filtered = client.get(
        f"/api/v1/journals/{journal_a['id']}/members?role=reviewer",
        headers=handling_headers,
    )
    assert he_filtered.status_code == 200, he_filtered.text
    assert he_filtered.json()["total"] == 1
    assert he_filtered.json()["items"][0]["user_id"] == reviewer["id"]
    assert he_filtered.json()["items"][0]["user"]["email"] == "rev.m@university.edu"

    # Handling Editor CANNOT list members of another journal
    assert (
        client.get(
            f"/api/v1/journals/{journal_b['id']}/members",
            headers=handling_headers,
        ).status_code
        == 403
    )

    # Reviewer CANNOT list members
    assert (
        client.get(
            f"/api/v1/journals/{journal_a['id']}/members",
            headers=reviewer_headers,
        ).status_code
        == 403
    )

    # Handling Editor CANNOT assign or revoke memberships
    he_post = client.post(
        f"/api/v1/journals/{journal_a['id']}/members",
        headers=handling_headers,
        json={"user_id": inactive_target["id"], "role": "reviewer"},
    )
    assert he_post.status_code == 403
    assert he_post.json()["code"] == "journal_role_required"

    he_delete = client.delete(
        f"/api/v1/journals/{journal_a['id']}/members/{rev_membership['id']}",
        headers=handling_headers,
    )
    assert he_delete.status_code == 403
    assert he_delete.json()["code"] == "journal_role_required"

    # Deactivate target user and confirm both Chief Editor and System Admin are rejected with 400 user_inactive
    deact = client.patch(
        f"/api/v1/admin/users/{inactive_target['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact.status_code == 200

    for headers in (chief_headers, admin_headers):
        res = client.post(
            f"/api/v1/journals/{journal_a['id']}/members",
            headers=headers,
            json={"user_id": inactive_target["id"], "role": "reviewer"},
        )
        assert res.status_code == 400, res.text
        body = res.json()
        assert body["code"] == "user_inactive"
        assert body["details"]["user_id"] == inactive_target["id"]


def test_user_search_rbac_query_validation_active_filter_and_minimal_fields(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    active_journal = _create_journal(client, admin_headers, title="Active J", slug="search-active-j")
    inactive_journal = _create_journal(client, admin_headers, title="Inactive J", slug="search-inactive-j")

    chief_active = register_user(
        email="chief.active@uni.edu",
        full_name="Prof. Active Chief",
        affiliation="Alpha University",
    )
    chief_inactive_only = register_user(
        email="chief.inactive@uni.edu",
        full_name="Prof. Inactive Chief",
        affiliation="Beta University",
    )
    handling = register_user(
        email="handling.s@uni.edu",
        full_name="Dr. Handling Editor",
        affiliation="Gamma University",
    )
    alice = register_user(
        email="alice.quantum@physics.org",
        full_name="Dr. Alice Wonderland",
        affiliation="Quantum Labs",
    )
    bob = register_user(
        email="bob.smith@math.org",
        full_name="Dr. Bob Quantum",
        affiliation="Math Institute",
    )
    affiliation_only = register_user(
        email="carol@history.org",
        full_name="Dr. Carol Historian",
        affiliation="Quantum Department",
    )
    deactivated_match = register_user(
        email="dave.quantum@physics.org",
        full_name="Dr. Dave Quantum",
        affiliation="Retired Lab",
    )

    _assign_role(
        client,
        admin_headers,
        journal_id=active_journal["id"],
        user_id=chief_active["id"],
        role="chief_editor",
    )
    _assign_role(
        client,
        admin_headers,
        journal_id=inactive_journal["id"],
        user_id=chief_inactive_only["id"],
        role="chief_editor",
    )
    _assign_role(
        client,
        admin_headers,
        journal_id=active_journal["id"],
        user_id=handling["id"],
        role="handling_editor",
    )

    # Deactivate inactive_journal and deactivated_match
    assert (
        client.patch(
            f"/api/v1/journals/{inactive_journal['id']}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )
    assert (
        client.patch(
            f"/api/v1/admin/users/{deactivated_match['id']}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )

    chief_active_headers = auth_headers_for(email="chief.active@uni.edu")
    chief_inactive_headers = auth_headers_for(email="chief.inactive@uni.edu")
    handling_headers = auth_headers_for(email="handling.s@uni.edu")
    author_headers = auth_headers_for(email="alice.quantum@physics.org")

    # Unauthenticated -> 401
    assert client.get("/api/v1/users/search?q=quantum").status_code == 401

    # Non-chief roles and chief of ONLY inactive journal -> 403
    for denied_headers in (author_headers, handling_headers, chief_inactive_headers):
        denied = client.get("/api/v1/users/search?q=quantum", headers=denied_headers)
        assert denied.status_code == 403, denied.text

    # Missing or too-short q (< 2 non-whitespace chars) -> 400 or 422 with error envelope
    missing_q = client.get("/api/v1/users/search", headers=chief_active_headers)
    assert missing_q.status_code in (400, 422)
    assert set(missing_q.json().keys()) == {"code", "message", "details"}

    for bad_q in ("", "   ", "a", " a "):
        bad_res = client.get("/api/v1/users/search", params={"q": bad_q}, headers=chief_active_headers)
        assert bad_res.status_code in (400, 422), f"q={bad_q!r}: {bad_res.status_code} {bad_res.text}"
        assert set(bad_res.json().keys()) == {"code", "message", "details"}

    # Chief Editor of an active journal searches case-insensitively across full_name, email, and affiliation
    # Matches alice (email), bob (full_name), and affiliation_only (carol); excludes deactivated_match (dave)
    res_chief = client.get(
        "/api/v1/users/search",
        params={"q": "  QuAnTuM  ", "page": 1, "page_size": 1},
        headers=chief_active_headers,
    )
    assert res_chief.status_code == 200, res_chief.text
    body1 = res_chief.json()
    assert body1["page"] == 1
    assert body1["page_size"] == 1
    assert body1["total"] == 3
    assert len(body1["items"]) == 1
    assert set(body1["items"][0].keys()) == {"id", "full_name", "email", "affiliation"}

    res_page2 = client.get(
        "/api/v1/users/search",
        params={"q": "quantum", "page": 2, "page_size": 1},
        headers=admin_headers,
    )
    assert res_page2.status_code == 200, res_page2.text
    body2 = res_page2.json()
    assert body2["total"] == 3
    assert len(body2["items"]) == 1

    res_page3 = client.get(
        "/api/v1/users/search",
        params={"q": "quantum", "page": 3, "page_size": 1},
        headers=admin_headers,
    )
    assert res_page3.status_code == 200, res_page3.text
    body3 = res_page3.json()
    assert body3["total"] == 3
    assert len(body3["items"]) == 1

    matched_ids = {
        body1["items"][0]["id"],
        body2["items"][0]["id"],
        body3["items"][0]["id"],
    }
    assert matched_ids == {alice["id"], bob["id"], affiliation_only["id"]}
    assert deactivated_match["id"] not in matched_ids

    # SQL LIKE wildcards are treated literally, not as catch-all wildcards
    wildcard_res = client.get(
        "/api/v1/users/search",
        params={"q": "%%"},
        headers=admin_headers,
    )
    assert wildcard_res.status_code == 200
    assert wildcard_res.json()["total"] == 0


def test_admin_journals_lists_active_and_inactive_with_filtering_and_admin_only_rbac(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    j_active_1 = _create_journal(client, admin_headers, title="Active One", slug="adm-active-1")
    j_active_2 = _create_journal(client, admin_headers, title="Active Two", slug="adm-active-2")
    j_inactive = _create_journal(client, admin_headers, title="Archived Three", slug="adm-archived-3")

    assert (
        client.patch(
            f"/api/v1/journals/{j_inactive['id']}",
            headers=admin_headers,
            json={"is_active": False},
        ).status_code
        == 200
    )

    chief = register_user(email="chief.admj@uni.edu", full_name="Prof. Chief")
    _assign_role(
        client,
        admin_headers,
        journal_id=j_active_1["id"],
        user_id=chief["id"],
        role="chief_editor",
    )
    chief_headers = auth_headers_for(email="chief.admj@uni.edu")

    # Unauthenticated -> 401; non-admin (even Chief Editor) -> 403
    assert client.get("/api/v1/admin/journals").status_code == 401
    denied = client.get("/api/v1/admin/journals", headers=chief_headers)
    assert denied.status_code == 403
    assert denied.json()["code"] == "admin_required"

    # Omitting is_active returns both active and inactive journals with standard pagination
    all_p1 = client.get("/api/v1/admin/journals?page=1&page_size=2", headers=admin_headers)
    assert all_p1.status_code == 200, all_p1.text
    p1_body = all_p1.json()
    assert p1_body["page"] == 1
    assert p1_body["page_size"] == 2
    assert p1_body["total"] == 3
    assert len(p1_body["items"]) == 2

    all_p2 = client.get("/api/v1/admin/journals?page=2&page_size=2", headers=admin_headers)
    assert all_p2.status_code == 200
    assert len(all_p2.json()["items"]) == 1
    all_ids = [item["id"] for item in p1_body["items"] + all_p2.json()["items"]]
    assert all_ids == [j_active_1["id"], j_active_2["id"], j_inactive["id"]]

    # is_active=true returns only active journals
    only_active = client.get("/api/v1/admin/journals?is_active=true", headers=admin_headers)
    assert only_active.status_code == 200
    assert only_active.json()["total"] == 2
    assert [j["id"] for j in only_active.json()["items"]] == [j_active_1["id"], j_active_2["id"]]

    # is_active=false returns only inactive journals
    only_inactive = client.get("/api/v1/admin/journals?is_active=false", headers=admin_headers)
    assert only_inactive.status_code == 200
    assert only_inactive.json()["total"] == 1
    assert only_inactive.json()["items"][0]["id"] == j_inactive["id"]
    assert only_inactive.json()["items"][0]["is_active"] is False

    # Public directory continues returning only active journals
    public = client.get("/api/v1/journals")
    assert public.status_code == 200
    assert public.json()["total"] == 2
    assert [j["id"] for j in public.json()["items"]] == [j_active_1["id"], j_active_2["id"]]


def test_double_anonymous_status_history_masks_both_changed_by_id_and_note(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, title="Blind History Journal", slug="blind-hist")

    chief = register_user(email="chief.hist@uni.edu", full_name="Prof. Chief Hist")
    editor = register_user(email="editor.hist@uni.edu", full_name="Dr. Editor Hist")
    author = register_user(email="author.hist@uni.edu", full_name="Dr. Secret Author")
    reviewer = register_user(email="rev.hist@uni.edu", full_name="Dr. Blind Reviewer")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    chief_headers = auth_headers_for(email="chief.hist@uni.edu")
    editor_headers = auth_headers_for(email="editor.hist@uni.edu")
    author_headers = auth_headers_for(email="author.hist@uni.edu")
    reviewer_headers = auth_headers_for(email="rev.hist@uni.edu")

    draft = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal["id"],
            "title": "Side-Channel Resistance in Peer Review",
            "abstract": "Testing status history note redaction under double-anonymous mode.",
            "keywords": ["anonymity", "security"],
        },
    )
    assert draft.status_code == 201, draft.text
    ms_id = draft.json()["id"]

    upload = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": ("paper_v1.pdf", _blank_pdf(), "application/pdf")},
    )
    assert upload.status_code == 201, upload.text

    author_note = "Submitted by Dr. Secret Author from MIT CSAIL"
    desk_note = "Desk check OK for Dr. Secret Author"
    advance_note = "Ready for double-blind external review"

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/submit",
            headers=author_headers,
            json={"note": author_note},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/assign-editor",
            headers=chief_headers,
            json={"editor_id": editor["id"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/desk-review",
            headers=editor_headers,
            json={"note": desk_note},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_id}/advance-to-review",
            headers=editor_headers,
            json={"note": advance_note},
        ).status_code
        == 200
    )

    inv = client.post(
        f"/api/v1/manuscripts/{ms_id}/invitations",
        headers=editor_headers,
        json={"reviewer_id": reviewer["id"]},
    )
    assert inv.status_code == 201, inv.text
    inv_id = inv.json()["id"]

    assert (
        client.post(
            f"/api/v1/review-invitations/{inv_id}/accept",
            headers=reviewer_headers,
        ).status_code
        == 200
    )

    # Under double_anonymous mode, reviewer sees changed_by_id=None AND note=None on every entry
    rev_history = client.get(
        f"/api/v1/manuscripts/{ms_id}/status-history",
        headers=reviewer_headers,
    )
    assert rev_history.status_code == 200, rev_history.text
    rev_entries = rev_history.json()
    assert len(rev_entries) == 3
    assert all(entry["changed_by_id"] is None for entry in rev_entries)
    assert all(entry["note"] is None for entry in rev_entries)

    # Author, assigned Handling Editor, Chief Editor, and System Admin retain full unmasked history
    for privileged_headers in (author_headers, editor_headers, chief_headers, admin_headers):
        hist = client.get(
            f"/api/v1/manuscripts/{ms_id}/status-history",
            headers=privileged_headers,
        )
        assert hist.status_code == 200, hist.text
        entries = hist.json()
        assert [e["note"] for e in entries] == [author_note, desk_note, advance_note]
        assert all(e["changed_by_id"] is not None for e in entries)

    # Under single_anonymous mode, author identity is not masked so reviewer sees changed_by_id and note
    switch = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=chief_headers,
        json={"anonymity_mode": "single_anonymous"},
    )
    assert switch.status_code == 200

    sa_history = client.get(
        f"/api/v1/manuscripts/{ms_id}/status-history",
        headers=reviewer_headers,
    )
    assert sa_history.status_code == 200
    sa_entries = sa_history.json()
    assert [e["note"] for e in sa_entries] == [author_note, desk_note, advance_note]
    assert all(e["changed_by_id"] is not None for e in sa_entries)
