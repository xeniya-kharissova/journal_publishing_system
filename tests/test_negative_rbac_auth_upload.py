"""Isolated negative HTTP tests for Auth, RBAC, File Uploads, and Pagination Boundaries (Ticket 07d)."""

import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any


import pytest
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.manuscript import ManuscriptVersion


def _build_valid_pdf() -> bytes:
    """Create a minimal valid single-page PDF byte payload."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str = "Journal of Negative Testing",
    slug: str = "journal-negative-testing",
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": title,
            "slug": slug,
            "description": "Journal for isolated negative RBAC and upload tests.",
            "scope_keywords": ["software testing", "security"],
        },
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


def _assert_error_envelope(
    resp: Any,
    *,
    status_code: int,
    code: str | None = None,
    detail_substring: str | None = None,
) -> dict[str, Any]:
    """Assert HTTP status code and the uniform {code, message, details} error envelope."""
    assert resp.status_code == status_code, (
        f"Expected HTTP {status_code}, got {resp.status_code}: {resp.text}"
    )
    payload = resp.json()
    assert isinstance(payload, dict), f"Expected JSON object error envelope, got {type(payload)!r}"
    assert set(payload.keys()) == {"code", "message", "details"}, (
        f"Unexpected error envelope keys: {set(payload.keys())}"
    )
    assert isinstance(payload["code"], str) and payload["code"].strip(), (
        f"Expected non-empty string 'code', got {payload['code']!r}"
    )
    if code is not None:
        assert payload["code"] == code, f"Expected error code {code!r}, got {payload['code']!r}"
    assert isinstance(payload["message"], str) and payload["message"].strip(), (
        f"Expected non-empty string 'message', got {payload['message']!r}"
    )
    assert payload["details"] is None or isinstance(payload["details"], (list, dict)), (
        f"Expected None, list, or dict 'details', got {type(payload['details'])!r}"
    )
    if detail_substring is not None:
        assert payload["details"] is not None, (
            f"Expected structured 'details' containing {detail_substring!r}, got None"
        )
        serialized_details = json.dumps(payload["details"])
        assert detail_substring in serialized_details, (
            f"Expected {detail_substring!r} in error details, got {serialized_details}"
        )
    return payload


def _create_draft(
    client: TestClient,
    headers: dict[str, str],
    *,
    journal_id: int,
    title: str,
    abstract: str,
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/manuscripts",
        headers=headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": abstract,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# 1. Authentication Negative Cases (401)
# ---------------------------------------------------------------------------


def test_invalid_login_credentials_return_401(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
) -> None:
    register_user(email="alice.auth@university.edu", password="CorrectPassword123!")

    wrong_password = client.post(
        "/api/v1/auth/login",
        json={"email": "alice.auth@university.edu", "password": "WrongPassword999!"},
    )
    _assert_error_envelope(wrong_password, status_code=401)

    unknown_email = client.post(
        "/api/v1/auth/login",
        json={"email": "nonexistent.user@university.edu", "password": "CorrectPassword123!"},
    )
    _assert_error_envelope(unknown_email, status_code=401)


def test_malformed_or_wrong_type_bearer_tokens_return_401(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    login_user: Callable[..., dict[str, Any]],
) -> None:
    register_user(email="token.user@university.edu", password="TokenPassword123!")
    tokens = login_user(email="token.user@university.edu", password="TokenPassword123!")


# Completely malformed JWT
    malformed = client.get(
        "/api/v1/users/me",
        headers={"Authorization": "Bearer not.a.valid.jwt"},
    )
    _assert_error_envelope(malformed, status_code=401)

# Refresh token presented where an access token is required
    wrong_token_type = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
    )
    _assert_error_envelope(wrong_token_type, status_code=401)

# Access token presented to the refresh endpoint
    access_on_refresh = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["access_token"]},
    )
    _assert_error_envelope(access_on_refresh, status_code=401)


# ---------------------------------------------------------------------------
# 2. Deactivated User Login, Refresh & Session Denial (403)
# ---------------------------------------------------------------------------


def test_deactivated_user_login_refresh_and_bearer_access_return_403(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    login_user: Callable[..., dict[str, Any]],
    admin_headers: dict[str, str],
) -> None:
    user = register_user(email="suspended@university.edu", password="ValidPassword123!")
    tokens = login_user(email="suspended@university.edu", password="ValidPassword123!")

    deactivate = client.patch(
        f"/api/v1/admin/users/{user['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deactivate.status_code == 200
    assert deactivate.json()["is_active"] is False

    # 1) Login blocked with 403
    login_res = client.post(
        "/api/v1/auth/login",
        json={"email": "suspended@university.edu", "password": "ValidPassword123!"},
    )
    _assert_error_envelope(login_res, status_code=403, code="account_deactivated")

    # 2) Refresh blocked with 403
    refresh_res = client.post(
        "/api/v1/auth/refresh",
        json={"refresh_token": tokens["refresh_token"]},
    )
    _assert_error_envelope(refresh_res, status_code=403, code="account_deactivated")

    # 3) Existing access token blocked with 403
    me_res = client.get(
        "/api/v1/users/me",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    _assert_error_envelope(me_res, status_code=403, code="account_deactivated")


# ---------------------------------------------------------------------------
# 3. Unauthorized PDF Download Denials (401 & 403)
# ---------------------------------------------------------------------------


def test_unauthorized_pdf_download_returns_403_for_unrelated_users_and_401_for_anonymous(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_1 = _create_journal(client, admin_headers, title="Journal One", slug="journal-one")
    journal_2 = _create_journal(client, admin_headers, title="Journal Two", slug="journal-two")

    submitter = register_user(email="submitter.dl@university.edu")
    unrelated_author = register_user(email="outsider.dl@university.edu")
    unassigned_he = register_user(email="he.unassigned@university.edu")
    other_journal_chief = register_user(email="chief.j2@university.edu")

    _assign_role(
        client,
        admin_headers,
        journal_id=journal_1["id"],
        user_id=unassigned_he["id"],
        role="handling_editor",
    )
    _assign_role(
        client,
        admin_headers,
        journal_id=journal_2["id"],
        user_id=other_journal_chief["id"],
        role="chief_editor",
    )

    submitter_headers = auth_headers_for(email=submitter["email"])
    draft = _create_draft(
        client,
        submitter_headers,
        journal_id=journal_1["id"],
        title="Restricted Manuscript PDF",
        abstract="Testing strict PDF download authorization.",
    )
    manuscript_id = draft["id"]

    upload = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=submitter_headers,
        files={"file": ("restricted.pdf", _build_valid_pdf(), "application/pdf")},
    )
    assert upload.status_code == 201

    download_url = f"/api/v1/manuscripts/{manuscript_id}/versions/1/download"

    # Unauthenticated request -> 401
    anon_resp = client.get(download_url)
    _assert_error_envelope(anon_resp, status_code=401)

    # Unrelated author, unassigned handling editor in same journal, and chief editor of another journal -> 403
    for label, headers in [
        ("unrelated_author", auth_headers_for(email=unrelated_author["email"])),
        ("unassigned_handling_editor", auth_headers_for(email=unassigned_he["email"])),
        ("other_journal_chief_editor", auth_headers_for(email=other_journal_chief["email"])),
    ]:
        resp = client.get(download_url, headers=headers)
        _assert_error_envelope(resp, status_code=403, code="manuscript_access_forbidden")


# ---------------------------------------------------------------------------
# 4. Non-PDF Upload Rejection (415 Unsupported Media Type)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("filename", "payload", "declared_mime"),
    [
        ("manuscript.txt", b"Plain text manuscript body.", "text/plain"),
        ("manuscript.docx", b"PK\x03\x04fake-docx-archive", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ("figure.png", b"\x89PNG\r\n\x1a\nfake-png-bytes", "image/png"),
        ("script.exe", b"MZ\x90\x00fake-binary", "application/octet-stream"),
    ],
)
def test_non_pdf_upload_returns_415_and_persists_nothing(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    db_session: Session,
    storage_dir: Path,
    filename: str,
    payload: bytes,
    declared_mime: str,
) -> None:
    journal = _create_journal(client, admin_headers, slug="upload-validation-journal")
    author = register_user(email="uploader@university.edu")
    headers = auth_headers_for(email=author["email"])

    draft = _create_draft(
        client,
        headers,
        journal_id=journal["id"],
        title="Upload Validation Test Manuscript",
        abstract="Testing rejection of non-PDF uploads.",
    )
    manuscript_id = draft["id"]

    resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=headers,
        files={"file": (filename, payload, declared_mime)},
    )
    _assert_error_envelope(resp, status_code=415)

    # Verify no version record or orphaned file was written
    versions = db_session.scalars(
        select(ManuscriptVersion).where(ManuscriptVersion.manuscript_id == manuscript_id)
    ).all()
    assert versions == []
    assert list(storage_dir.rglob("*")) == []


# ---------------------------------------------------------------------------
# 5. Pagination Boundary Validation (page_size=101 -> 422)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("endpoint", "needs_admin"),
    [
        ("/api/v1/journals", False),
        ("/api/v1/admin/users", True),
        ("/api/v1/manuscripts", True),
    ],
)
def test_pagination_page_size_above_100_returns_422(
    client: TestClient,
    admin_headers: dict[str, str],
    endpoint: str,
    needs_admin: bool,
) -> None:
    headers = admin_headers if needs_admin else {}

    over_max = client.get(f"{endpoint}?page=1&page_size=101", headers=headers)
    _assert_error_envelope(over_max, status_code=422, detail_substring="page_size")

    zero_size = client.get(f"{endpoint}?page=1&page_size=0", headers=headers)
    _assert_error_envelope(zero_size, status_code=422, detail_substring="page_size")

    zero_page = client.get(f"{endpoint}?page=0&page_size=20", headers=headers)
    _assert_error_envelope(zero_page, status_code=422, detail_substring="page")


# ---------------------------------------------------------------------------
# 6. Cross-Role & Cross-Journal Access Denials (403)
# ---------------------------------------------------------------------------


def test_cross_role_journal_management_and_membership_denials_return_403(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(client, admin_headers, title="Journal Alpha", slug="journal-alpha")
    journal_b = _create_journal(client, admin_headers, title="Journal Beta", slug="journal-beta")

    chief_a = register_user(email="chief.alpha@university.edu")
    he_a = register_user(email="he.alpha@university.edu")
    reviewer_a = register_user(email="rev.alpha@university.edu")
    author_a = register_user(email="author.alpha@university.edu")
    candidate = register_user(email="candidate@university.edu")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=he_a["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=reviewer_a["id"], role="reviewer")
    author_membership = _assign_role(
        client, admin_headers, journal_id=journal_a["id"], user_id=author_a["id"], role="author"
    )

    chief_a_headers = auth_headers_for(email=chief_a["email"])
    he_a_headers = auth_headers_for(email=he_a["email"])
    rev_a_headers = auth_headers_for(email=reviewer_a["email"])
    author_a_headers = auth_headers_for(email=author_a["email"])

    # 1) Handling Editor, Reviewer, and Author cannot assign roles or modify workflow config in Journal A
    for label, headers in [
        ("handling_editor", he_a_headers),
        ("reviewer", rev_a_headers),
        ("author", author_a_headers),
    ]:
        add_member = client.post(
            f"/api/v1/journals/{journal_a['id']}/members",
            headers=headers,
            json={"user_id": candidate["id"], "role": "reviewer"},
        )
        _assert_error_envelope(add_member, status_code=403)

        del_member = client.delete(
            f"/api/v1/journals/{journal_a['id']}/members/{author_membership['id']}",
            headers=headers,
        )
        _assert_error_envelope(del_member, status_code=403)

        patch_wf = client.patch(
            f"/api/v1/journals/{journal_a['id']}/workflow-config",
            headers=headers,
            json={"min_reviewers": 1},
        )
        _assert_error_envelope(patch_wf, status_code=403)

    # 2) Chief Editor of Journal A cannot manage members or workflow config in Journal B
    cross_add = client.post(
        f"/api/v1/journals/{journal_b['id']}/members",
        headers=chief_a_headers,
        json={"user_id": candidate["id"], "role": "reviewer"},
    )
    _assert_error_envelope(cross_add, status_code=403)

    cross_wf = client.patch(
        f"/api/v1/journals/{journal_b['id']}/workflow-config",
        headers=chief_a_headers,
        json={"min_reviewers": 1},
    )
    _assert_error_envelope(cross_wf, status_code=403)

    # 3) Non-admin roles (including Chief Editor) cannot access platform /admin/users endpoints
    for label, headers in [
        ("chief_editor", chief_a_headers),
        ("handling_editor", he_a_headers),
        ("reviewer", rev_a_headers),
        ("author", author_a_headers),
    ]:
        admin_list = client.get("/api/v1/admin/users", headers=headers)
        _assert_error_envelope(admin_list, status_code=403, code="admin_required")


def test_cross_role_manuscript_version_upload_denied_for_non_submitter(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="upload-rbac-journal")
    author = register_user(email="owner.upload@university.edu")
    chief = register_user(email="chief.upload@university.edu")
    other_author = register_user(email="other.upload@university.edu")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")

    author_headers = auth_headers_for(email=author["email"])
    draft = _create_draft(
        client,
        author_headers,
        journal_id=journal["id"],
        title="Author-Only Version Upload Manuscript",
        abstract="Only the submitting author may upload new manuscript versions.",
    )
    manuscript_id = draft["id"]

    for label, headers in [
        ("chief_editor", auth_headers_for(email=chief["email"])),
        ("other_author", auth_headers_for(email=other_author["email"])),
    ]:
        resp = client.post(
            f"/api/v1/manuscripts/{manuscript_id}/versions",
            headers=headers,
            files={"file": ("hijack.pdf", _build_valid_pdf(), "application/pdf")},
        )
        _assert_error_envelope(resp, status_code=403)



def test_spoofed_pdf_magic_bytes_returns_400_and_persists_nothing(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    db_session: Session,
    storage_dir: Path,
) -> None:
    journal = _create_journal(client, admin_headers, slug="spoofed-pdf-journal")
    author = register_user(email="spoof.author@university.edu")
    headers = auth_headers_for(email=author["email"])

    draft = _create_draft(
        client,
        headers,
        journal_id=journal["id"],
        title="Spoofed PDF Header Test Manuscript",
        abstract="Testing rejection of fake PDF magic bytes.",
    )
    manuscript_id = draft["id"]

    resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=headers,
        files={"file": ("spoofed.pdf", b"NOT_A_REAL_PDF_HEADER_12345", "application/pdf")},
    )
    _assert_error_envelope(resp, status_code=400, code="invalid_pdf_signature")

    versions = db_session.scalars(
        select(ManuscriptVersion).where(ManuscriptVersion.manuscript_id == manuscript_id)
    ).all()
    assert versions == []
    assert list(storage_dir.rglob("*")) == []
