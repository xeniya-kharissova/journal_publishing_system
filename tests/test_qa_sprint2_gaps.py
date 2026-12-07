"""QA Sprint 2 gap tests (SCRUM-57, SCRUM-58, SCRUM-59).

Covers acceptance criteria that the existing suites did not check directly:

* SCRUM-57 (QA 04): per-journal RBAC access matrix. Every role is checked against
  key protected endpoints, and every 401/403 uses the {code, message, details} envelope.
* SCRUM-58 (QA 05): uploaded PDF versions are immutable (no PUT/DELETE on versions).
* SCRUM-59 (QA 06): desk reject is refused without a real rationale.

No changes to app/ or to the existing tests.
"""

import io
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter

ENVELOPE_KEYS = {"code", "message", "details"}

ROLES = ["admin", "chief_editor", "handling_editor", "reviewer", "author", "outsider"]

# (endpoint template, roles that must get 200). Every other role must get 403.
RBAC_MATRIX: list[tuple[str, set[str]]] = [
    ("/api/v1/journals/{jid}/workflow-config", {"admin", "chief_editor"}),
    ("/api/v1/journals/{jid}/members", {"admin", "chief_editor", "handling_editor"}),
    ("/api/v1/journals/{jid}/manuscripts", {"admin", "chief_editor", "handling_editor"}),
    ("/api/v1/journals/{jid}/email-templates", {"admin", "chief_editor"}),
    ("/api/v1/users/search?q=ab", {"admin", "chief_editor"}),
    ("/api/v1/admin/users", {"admin"}),
    ("/api/v1/admin/journals", {"admin"}),
    ("/api/v1/admin/email-logs", {"admin"}),
]


def _blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _assert_envelope(response: Any) -> None:
    body = response.json()
    assert set(body.keys()) == ENVELOPE_KEYS, body
    assert isinstance(body["code"], str) and body["code"]
    assert isinstance(body["message"], str) and body["message"]


@pytest.fixture
def journal_with_roles(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> dict[str, Any]:
    """One journal with one user per role, plus the admin and an outsider with no role."""
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": "QA RBAC Journal", "slug": "qa-rbac-journal"},
    )
    assert resp.status_code == 201, resp.text
    journal_id = resp.json()["id"]

    headers: dict[str, dict[str, str]] = {"admin": admin_headers}
    users: dict[str, dict[str, Any]] = {}
    for role in ["chief_editor", "handling_editor", "reviewer", "author", "outsider"]:
        user = register_user(email=f"qa.{role}@uni.edu", full_name=f"QA {role}")
        users[role] = user
        if role != "outsider":
            assigned = client.post(
                f"/api/v1/journals/{journal_id}/members",
                headers=admin_headers,
                json={"user_id": user["id"], "role": role},
            )
            assert assigned.status_code == 201, assigned.text
        headers[role] = auth_headers_for(email=user["email"])

    return {"journal_id": journal_id, "headers": headers, "users": users}


# ---------------------------------------------------------------------------
# SCRUM-57 (QA 04): RBAC access matrix
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("endpoint,allowed", RBAC_MATRIX, ids=[e for e, _ in RBAC_MATRIX])
def test_rbac_matrix_each_role_against_key_endpoints(
    client: TestClient,
    journal_with_roles: dict[str, Any],
    endpoint: str,
    allowed: set[str],
) -> None:
    url = endpoint.format(jid=journal_with_roles["journal_id"])
    for role in ROLES:
        response = client.get(url, headers=journal_with_roles["headers"][role])
        if role in allowed:
            assert response.status_code == 200, f"{role} -> {url}: {response.status_code} {response.text}"
        else:
            assert response.status_code == 403, f"{role} -> {url}: {response.status_code} {response.text}"
            _assert_envelope(response)


@pytest.mark.parametrize("endpoint,allowed", RBAC_MATRIX, ids=[e for e, _ in RBAC_MATRIX])
def test_rbac_matrix_unauthenticated_gets_401_envelope(
    client: TestClient,
    journal_with_roles: dict[str, Any],
    endpoint: str,
    allowed: set[str],
) -> None:
    url = endpoint.format(jid=journal_with_roles["journal_id"])
    response = client.get(url)
    assert response.status_code == 401, response.text
    _assert_envelope(response)


def test_rbac_only_admin_can_create_journals(
    client: TestClient,
    journal_with_roles: dict[str, Any],
) -> None:
    for i, role in enumerate(ROLES):
        response = client.post(
            "/api/v1/journals",
            headers=journal_with_roles["headers"][role],
            json={"title": f"Another Journal {i}", "slug": f"another-journal-{i}"},
        )
        if role == "admin":
            assert response.status_code == 201, response.text
        else:
            assert response.status_code == 403, f"{role}: {response.status_code} {response.text}"
            _assert_envelope(response)


def test_rbac_role_in_one_journal_gives_no_access_to_another_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    journal_with_roles: dict[str, Any],
) -> None:
    other = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": "Other QA Journal", "slug": "other-qa-journal"},
    )
    assert other.status_code == 201, other.text
    other_id = other.json()["id"]

    for role in ["chief_editor", "handling_editor"]:
        response = client.get(
            f"/api/v1/journals/{other_id}/members",
            headers=journal_with_roles["headers"][role],
        )
        assert response.status_code == 403, f"{role}: {response.status_code} {response.text}"
        _assert_envelope(response)
        assert response.json()["code"] == "journal_role_required"


# ---------------------------------------------------------------------------
# SCRUM-58 (QA 05): PDF versions are immutable
# ---------------------------------------------------------------------------


def test_uploaded_pdf_versions_cannot_be_replaced_or_deleted(
    client: TestClient,
    journal_with_roles: dict[str, Any],
) -> None:
    author_headers = journal_with_roles["headers"]["author"]
    draft = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_with_roles["journal_id"],
            "title": "Immutable Versions Paper",
            "abstract": "Checks that uploaded versions cannot be changed.",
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

    replace = client.put(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": ("paper_v1_changed.pdf", _blank_pdf(), "application/pdf")},
    )
    assert replace.status_code == 405, replace.text
    _assert_envelope(replace)

    delete = client.delete(f"/api/v1/manuscripts/{ms_id}/versions", headers=author_headers)
    assert delete.status_code == 405, delete.text
    _assert_envelope(delete)

    # A second upload becomes v2; v1 is still there unchanged.
    second = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_headers,
        files={"file": ("paper_v2.pdf", _blank_pdf(), "application/pdf")},
    )
    assert second.status_code == 201, second.text

    versions = client.get(f"/api/v1/manuscripts/{ms_id}/versions", headers=author_headers)
    assert versions.status_code == 200, versions.text
    body = versions.json()
    items = body["items"] if isinstance(body, dict) and "items" in body else body
    numbers = sorted(v["version_number"] for v in items)
    assert numbers == [1, 2]


# ---------------------------------------------------------------------------
# SCRUM-59 (QA 06): desk reject needs a real rationale
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [{}, {"rationale": ""}, {"rationale": "    "}],
    ids=["missing", "empty", "whitespace"],
)
def test_desk_reject_without_rationale_is_rejected_and_status_unchanged(
    client: TestClient,
    journal_with_roles: dict[str, Any],
    payload: dict[str, Any],
) -> None:
    headers = journal_with_roles["headers"]
    editor = journal_with_roles["users"]["handling_editor"]

    draft = client.post(
        "/api/v1/manuscripts",
        headers=headers["author"],
        json={
            "journal_id": journal_with_roles["journal_id"],
            "title": "Desk Reject Rationale Paper",
            "abstract": "Checks that desk reject needs a rationale.",
        },
    )
    assert draft.status_code == 201, draft.text
    ms_id = draft.json()["id"]
    upload = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=headers["author"],
        files={"file": ("paper_v1.pdf", _blank_pdf(), "application/pdf")},
    )
    assert upload.status_code == 201, upload.text
    assert client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=headers["author"]).status_code == 200
    assigned = client.post(
        f"/api/v1/manuscripts/{ms_id}/assign-editor",
        headers=headers["chief_editor"],
        json={"editor_id": editor["id"]},
    )
    assert assigned.status_code == 200, assigned.text
    in_desk = client.post(f"/api/v1/manuscripts/{ms_id}/desk-review", headers=headers["handling_editor"])
    assert in_desk.status_code == 200, in_desk.text

    rejected = client.post(
        f"/api/v1/manuscripts/{ms_id}/desk-reject",
        headers=headers["handling_editor"],
        json=payload,
    )
    assert rejected.status_code == 422, rejected.text
    _assert_envelope(rejected)

    current = client.get(f"/api/v1/manuscripts/{ms_id}", headers=headers["handling_editor"])
    assert current.status_code == 200, current.text
    assert current.json()["status"] == "desk_review"
