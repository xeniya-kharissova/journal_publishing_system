"""Unit tests for the pluggable Crossref ReferenceVerificationClient adapter."""

import httpx

from app.adapters.reference_verification import (
    CrossrefReferenceVerificationClient,
    ReferenceVerificationResult,
)


def _make_client(handler, *, enabled: bool = True) -> CrossrefReferenceVerificationClient:
    transport = httpx.MockTransport(handler)
    http_client = httpx.Client(transport=transport)
    return CrossrefReferenceVerificationClient(
        enabled=enabled,
        base_url="https://api.crossref.org/works",
        timeout_seconds=5.0,
        http_client=http_client,
    )


def test_disabled_by_default_returns_offline_fallback_without_http_call() -> None:
    """When lookup is disabled, no HTTP request is sent and an offline fallback is returned."""
    called = False

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, json={})

    client = CrossrefReferenceVerificationClient(
        http_client=httpx.Client(transport=httpx.MockTransport(handler))
    )
    result = client.verify_doi("10.1145/279227.279229")

    assert called is False
    assert isinstance(result, ReferenceVerificationResult)
    assert result.doi == "10.1145/279227.279229"
    assert result.doi_valid is None
    assert result.verified_online is False
    assert result.fallback_reason == "lookup_disabled"


def test_valid_doi_matches_crossref_metadata() -> None:
    """Crossref 200 response validates DOI and confirms matching title, year, author, and journal."""
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/works/10.1145/279227.279229"
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "message": {
                    "title": ["The Part-Time Parliament"],
                    "author": [{"given": "Leslie", "family": "Lamport"}],
                    "issued": {"date-parts": [[1998, 5]]},
                    "container-title": ["ACM Transactions on Computer Systems"],
                },
            },
        )

    client = _make_client(handler, enabled=True)
    result = client.verify_doi(
        "10.1145/279227.279229",
        title_hint="The part-time parliament",
        year_hint=1998,
        first_author_hint="Lamport",
        journal_hint="ACM Transactions on Computer Systems",
    )

    assert result.doi_valid is True
    assert result.verified_online is True
    assert result.crossref_title == "The Part-Time Parliament"
    assert result.crossref_year == 1998
    assert result.crossref_first_author == "Lamport"
    assert result.crossref_journal == "ACM Transactions on Computer Systems"
    assert result.metadata_mismatches == []
    assert result.metadata_checks == {
        "title": True,
        "year": True,
        "first_author": True,
        "journal": True,
    }


def test_valid_doi_reports_metadata_mismatches() -> None:
    """Crossref 200 response flags year, first author, and title discrepancies."""
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "message": {
                    "title": ["Practical Byzantine Fault Tolerance"],
                    "author": [{"given": "Miguel", "family": "Castro"}],
                    "published-print": {"date-parts": [[1999]]},
                    "container-title": ["OSDI"],
                },
            },
        )

    client = _make_client(handler, enabled=True)
    result = client.verify_doi(
        "10.1145/357172.357176",
        title_hint="Completely Different Paper Title",
        year_hint=2021,
        first_author_hint="Smith",
        journal_hint="Nature",
    )

    assert result.doi_valid is True
    assert result.verified_online is True
    assert result.metadata_checks["title"] is False
    assert result.metadata_checks["year"] is False
    assert result.metadata_checks["first_author"] is False
    assert result.metadata_checks["journal"] is False
    assert len(result.metadata_mismatches) == 4


def test_nonexistent_doi_returns_invalid_online_result() -> None:
    """Crossref 404 response reports doi_valid=False with verified_online=True."""
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, text="Resource not found.")

    client = _make_client(handler, enabled=True)
    result = client.verify_doi("10.9999/does.not.exist")

    assert result.doi_valid is False
    assert result.verified_online is True
    assert result.fallback_reason is None


def test_timeout_and_upstream_errors_fallback_gracefully() -> None:
    """Timeouts, 503s, and malformed JSON return offline fallback without raising."""
    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("Timed out", request=request)

    timeout_result = _make_client(timeout_handler, enabled=True).verify_doi("10.1000/timeout")
    assert timeout_result.doi_valid is None
    assert timeout_result.verified_online is False
    assert timeout_result.fallback_reason == "timeout"

    def unavailable_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    unavailable_result = _make_client(unavailable_handler, enabled=True).verify_doi("10.1000/503")
    assert unavailable_result.doi_valid is None
    assert unavailable_result.verified_online is False
    assert unavailable_result.fallback_reason == "http_503"

    def bad_json_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=b"{invalid-json")

    bad_json_result = _make_client(bad_json_handler, enabled=True).verify_doi("10.1000/badjson")
    assert bad_json_result.doi_valid is None
    assert bad_json_result.verified_online is False
    assert bad_json_result.fallback_reason == "invalid_json"
