"""Edge-case API tests covering invalid payloads, malformed JSON, and boundary checks."""

from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient


def _assert_validation_error(response: Any) -> None:
    """Assert standard 422 validation error envelope used across the API."""
    assert response.status_code == 422, f"Expected 422, got {response.status_code}: {response.text}"
    body = response.json()
    assert set(body.keys()) == {"code", "message", "details"}
    assert body["code"] == "validation_error"


# =====================================================================
# 1. MALFORMED JSON & INVALID PAYLOAD STRUCTURES (422)
# =====================================================================


@pytest.mark.parametrize(
    "endpoint",
    [
        "/api/v1/auth/register",
        "/api/v1/auth/login",
        "/api/v1/auth/refresh",
    ],
)
def test_malformed_json_and_non_object_bodies_rejected(
    client: TestClient,
    endpoint: str,
) -> None:
    # Syntactically broken JSON
    broken_json = client.post(
        endpoint,
        content='{"email": "broken@example.edu",',
        headers={"Content-Type": "application/json"},
    )
    _assert_validation_error(broken_json)

    # JSON array instead of JSON object
    list_body = client.post(endpoint, json=["not", "an", "object"])
    _assert_validation_error(list_body)

    # Empty object {}
    empty_obj = client.post(endpoint, json={})
    _assert_validation_error(empty_obj)


# =====================================================================
# 2. AUTH & USER PROFILE BOUNDARY CHECKS
# =====================================================================


@pytest.mark.parametrize(
    ("field", "invalid_value"),
    [
        ("email", "not-an-email"),
        ("email", "missing-domain@"),
        ("password", "1234567"),          # min_length - 1 (7 chars)
        ("password", "a" * 129),        # max_length + 1 (129 chars)
        ("full_name", ""),              # min_length - 1 (0 chars)
        ("full_name", "x" * 256),       # max_length + 1 (256 chars)
        ("affiliation", "y" * 256),     # max_length + 1 (256 chars)
    ],
)
def test_register_payload_boundaries_rejected(
    client: TestClient,
    field: str,
    invalid_value: Any,
) -> None:
    payload: dict[str, Any] = {
        "email": "valid.boundary@university.edu",
        "password": "ValidPassword123!",
        "full_name": "Valid Name",
        "affiliation": "Valid Dept",
    }
    payload[field] = invalid_value

    response = client.post("/api/v1/auth/register", json=payload)
    _assert_validation_error(response)


def test_register_exact_min_and_max_boundaries_succeed(client: TestClient) -> None:
    # Exact minimum boundaries: password=8, full_name=1
    min_res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "min.bound@university.edu",
            "password": "Aa1" + "a" * 5,
            "full_name": "A",
        },
    )
    assert min_res.status_code == 201, min_res.text

    # Exact maximum boundaries: password=128, full_name=255, affiliation=255
    max_res = client.post(
        "/api/v1/auth/register",
        json={
            "email": "max.bound@university.edu",
            "password": "Bb1" + "b" * 125,
            "full_name": "N" * 255,
            "affiliation": "D" * 255,
        },
    )
    assert max_res.status_code == 201, max_res.text


@pytest.mark.parametrize(
    "payload",
    [
        {"max_active_reviews": -1},                     # below ge=0
        {"max_active_reviews": 51},                     # above le=50
        {"max_active_reviews": "not-an-integer"},       # wrong type
        {"bio": "x" * 4001},                            # max_length=4000 + 1
        {"orcid": "0" * 33},                            # max_length=32 + 1
        {"expertise_keywords": [f"kw{i}" for i in range(51)]},  # max_length=50 + 1
    ],
)
def test_user_profile_update_boundaries_rejected(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    payload: dict[str, Any],
) -> None:
    register_user(email="profile.edge@university.edu")
    headers = auth_headers_for(email="profile.edge@university.edu")

    response = client.patch("/api/v1/users/me", headers=headers, json=payload)
    _assert_validation_error(response)


def test_user_profile_exact_boundaries_succeed(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    register_user(email="profile.ok@university.edu")
    headers = auth_headers_for(email="profile.ok@university.edu")

    # Lower bound: max_active_reviews=0
    res_min = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"max_active_reviews": 0, "bio": "", "orcid": ""},
    )
    assert res_min.status_code == 200, res_min.text
    assert res_min.json()["max_active_reviews"] == 0

    # Upper bound: max_active_reviews=50, bio=4000, valid ORCID, 50 keywords
    res_max = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={
            "max_active_reviews": 50,
            "bio": "B" * 4000,
            "orcid": "0000-0002-1825-0097",
            "expertise_keywords": [f"topic-{i}" for i in range(50)],
        },
    )
    assert res_max.status_code == 200, res_max.text
    assert res_max.json()["max_active_reviews"] == 50


# =====================================================================
# 3. JOURNAL CREATION & WORKFLOW CONFIG BOUNDARIES
# =====================================================================


@pytest.mark.parametrize(
    ("overrides", "description"),
    [
        ({"title": ""}, "empty title"),
        ({"title": "T" * 256}, "title max_length + 1"),
        ({"slug": "a"}, "slug min_length - 1 (1 char)"),
        ({"slug": "s" * 101}, "slug max_length + 1 (101 chars)"),
        ({"slug": "invalid--double-hyphen"}, "slug invalid regex"),
        ({"slug": "invalid_underscore"}, "slug underscore not allowed"),
        ({"slug": "-leading-hyphen"}, "slug leading hyphen"),
        ({"apc_amount_cents": -1}, "negative APC amount"),
        ({"apc_amount_cents": 100_000_001}, "APC amount above 100_000_000"),
        ({"apc_currency": "US"}, "currency 2 chars"),
        ({"apc_currency": "USDD"}, "currency 4 chars"),
        ({"apc_currency": "123"}, "numeric currency"),
        ({"doi_prefix": "10."}, "doi_prefix min_length - 1 (3 chars)"),
        ({"scope_keywords": [f"k{i}" for i in range(51)]}, "51 scope keywords (>50)"),
    ],
)
def test_journal_create_invalid_and_boundary_payloads(
    client: TestClient,
    admin_headers: dict[str, str],
    overrides: dict[str, Any],
    description: str,
) -> None:
    base_payload: dict[str, Any] = {
        "title": "Journal of Edge Cases",
        "slug": "journal-edge-cases",
        "apc_enabled": True,
        "apc_amount_cents": 150000,
        "apc_currency": "USD",
    }
    base_payload.update(overrides)

    response = client.post("/api/v1/journals", headers=admin_headers, json=base_payload)
    _assert_validation_error(response)


def test_journal_workflow_config_boundaries(
    client: TestClient,
    admin_headers: dict[str, str],
) -> None:
    create_res = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": "Boundary Journal", "slug": "boundary-journal"},
    )
    assert create_res.status_code == 201, create_res.text
    journal_id = create_res.json()["id"]

    # Out-of-bounds workflow SLA & reviewer counts
    invalid_updates = [
        {"min_reviewers": 0},
        {"min_reviewers": 21},
        {"desk_review_sla_days": 0},
        {"desk_review_sla_days": 366},
        {"review_sla_days": -5},
        {"decision_sla_days": 400},
        {"revision_sla_days": 0},
        {"anonymity_mode": "unknown_mode"},
    ]
    for bad_payload in invalid_updates:
        res = client.patch(
            f"/api/v1/journals/{journal_id}/workflow-config",
            headers=admin_headers,
            json=bad_payload,
        )
        _assert_validation_error(res)

    # Exact valid min & max boundaries
    valid_min = client.patch(
        f"/api/v1/journals/{journal_id}/workflow-config",
        headers=admin_headers,
        json={
            "min_reviewers": 1,
            "desk_review_sla_days": 1,
            "review_sla_days": 1,
            "decision_sla_days": 1,
            "revision_sla_days": 1,
        },
    )
    assert valid_min.status_code == 200, valid_min.text

    valid_max = client.patch(
        f"/api/v1/journals/{journal_id}/workflow-config",
        headers=admin_headers,
        json={
            "min_reviewers": 20,
            "desk_review_sla_days": 365,
            "review_sla_days": 365,
            "decision_sla_days": 365,
            "revision_sla_days": 365,
        },
    )
    assert valid_max.status_code == 200, valid_max.text


# =====================================================================
# 4. MANUSCRIPT DRAFT CREATION & WHITESPACE / BOUNDARY CHECKS
# =====================================================================


@pytest.mark.parametrize(
    "overrides",
    [
        {"journal_id": 0},                  # below ge=1
        {"journal_id": -10},                # negative ID
        {"title": ""},                      # empty string
        {"title": "    \t\n   "},           # whitespace-only rejected by validator
        {"title": "T" * 501},               # max_length=500 + 1
        {"abstract": "A" * 20001},          # max_length=20000 + 1
        {"keywords": [f"kw{i}" for i in range(51)]},  # >50 keywords
        {
            "co_authors": [
                {"full_name": "   ", "email": "coauthor@university.edu"}
            ]
        },                                  # blank co-author name
        {
            "co_authors": [
                {"full_name": "Valid Coauthor", "email": "bad-email"}
            ]
        },                                  # invalid co-author email
    ],
)
def test_manuscript_create_invalid_and_whitespace_payloads(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    overrides: dict[str, Any],
) -> None:
    journal_res = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": "Manuscript Edge Journal", "slug": "ms-edge-journal"},
    )
    assert journal_res.status_code == 201
    journal_id = journal_res.json()["id"]

    register_user(email="ms.author@university.edu")
    author_headers = auth_headers_for(email="ms.author@university.edu")

    payload: dict[str, Any] = {
        "journal_id": journal_id,
        "title": "Valid Manuscript Title",
        "abstract": "Valid abstract text.",
        "keywords": ["testing", "boundaries"],
    }
    payload.update(overrides)

    response = client.post("/api/v1/manuscripts", headers=author_headers, json=payload)
    _assert_validation_error(response)


# =====================================================================
# 5. NON-EXISTENT RESOURCE & INVALID PATH PARAMETER CHECKS
# =====================================================================


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/journals/not-an-int",
        "/api/v1/manuscripts/abc",
        "/api/v1/admin/users/xyz",
    ],
)
def test_invalid_integer_path_parameters_return_422(
    client: TestClient,
    admin_headers: dict[str, str],
    path: str,
) -> None:
    response = client.get(path, headers=admin_headers)
    _assert_validation_error(response)