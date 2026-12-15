"""HTTP API tests for Ticket 09c: PDF preflight, metadata extraction, draft auto-fill, and ORCID API."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import httpx

from app.adapters.orcid import OrcidClient, OrcidLookupAdapter, OrcidProfile
from app.api.deps import get_orcid_client
from tests.pdf_helpers import build_blank_pdf, build_searchable_pdf


class StubOrcidLookupAdapter(OrcidLookupAdapter):
    """Deterministic stub adapter avoiding live HTTP calls during API tests."""

    def __init__(self, profiles: dict[str, OrcidProfile]) -> None:
        self._profiles = profiles

    def lookup_orcid(self, orcid: str) -> OrcidProfile:
        if orcid in self._profiles:
            return self._profiles[orcid]
        return OrcidProfile(
            orcid=orcid,
            profile_url=f"https://orcid.org/{orcid}",
            verified_online=False,
        )


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str = "Journal of Automated Screening",
    slug: str = "automated-screening",
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": title, "slug": slug},
    )
    assert resp.status_code == 201, resp.text
    cfg = client.patch(
        f"/api/v1/journals/{resp.json()['id']}/workflow-config",
        headers=admin_headers,
        json={"require_desk_review": False, "min_reviewers": 1},
    )
    assert cfg.status_code == 200, cfg.text
    return resp.json()


_STRUCTURED_MANUSCRIPT_TEXT = """\
Adaptive Consensus Protocols for Geo-Replicated Scholarly Archives
Dr. Elena Vance, Prof. Marcus Sterling

Abstract
We design a deterministic consensus protocol tailored for geo-replicated scholarly
publishing archives under asymmetric network partitions. Our evaluation demonstrates
a forty percent reduction in tail commit latency while preserving Byzantine safety.

Keywords: consensus protocols, distributed archives, fault tolerance, scholarly systems

1. Introduction
Scholarly repositories increasingly replicate metadata and full-text archives across
independent institutional regions to guarantee long-term preservation.
"""

_UNSTRUCTURED_PROSE_TEXT = """\
Federated Telemetry Analytics in Autonomous Microgrids

Autonomous solar microgrids coordinate battery dispatch, inverter frequency control,
and local demand response across residential feeders without centralized cloud servers.
Our decentralized gradient estimator tracks photovoltaic irradiance shifts in real time
while bounding communication overhead under intermittent wireless packet loss.
Hardware-in-the-loop experiments on a twelve-node testbed confirm stable voltage regulation
during rapid cloud transients and sudden transformer islanding events.
Comparative benchmarks against centralized model predictive controllers show ninety-six
percent economic efficiency with one-fifth of the telemetry bandwidth.
Field operators can deploy the controller firmware on commodity embedded microcontrollers
with deterministic sub-second control loops and verifiable safety margins.

References
1. Smith et al., Microgrid Control Systems, 2024.
"""


def test_stateless_extract_metadata_section_parser_and_no_persistence(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    storage_dir: Path,
) -> None:
    user = register_user(email="extract.section@uni.edu")
    headers = auth_headers_for(email=user["email"])

    # Unauthenticated request rejected with 401
    pdf_bytes = build_searchable_pdf(_STRUCTURED_MANUSCRIPT_TEXT)
    unauth = client.post(
        "/api/v1/manuscripts/extract-metadata",
        files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
    )
    assert unauth.status_code == 401

    resp = client.post(
        "/api/v1/manuscripts/extract-metadata",
        headers=headers,
        files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["extraction_method"] == "section_parser"
    assert body["title"] == "Adaptive Consensus Protocols for Geo-Replicated Scholarly Archives"
    assert "deterministic consensus protocol" in body["abstract"]
    assert "forty percent reduction" in body["abstract"]
    assert "1. Introduction" not in body["abstract"]
    assert body["keywords"] == [
        "consensus protocols",
        "distributed archives",
        "fault tolerance",
        "scholarly systems",
    ]
    assert body["confidence"] >= 0.85
    assert body["extracted_word_count"] >= 40

    # Stateless guarantee: zero files written to storage and zero manuscripts created in DB
    assert list(storage_dir.rglob("*")) == []
    my_manuscripts = client.get("/api/v1/manuscripts", headers=headers)
    assert my_manuscripts.status_code == 200
    assert my_manuscripts.json()["total"] == 0


def test_stateless_extract_metadata_tfidf_extractive_summary_fallback(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    user = register_user(email="extract.tfidf@uni.edu")
    headers = auth_headers_for(email=user["email"])

    pdf_bytes = build_searchable_pdf(
        _UNSTRUCTURED_PROSE_TEXT,
        title_metadata="Federated Telemetry Analytics in Autonomous Microgrids",
    )
    resp = client.post(
        "/api/v1/manuscripts/extract-metadata",
        headers=headers,
        files={"file": ("microgrid.pdf", pdf_bytes, "application/pdf")},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["extraction_method"] == "tfidf_extractive_summary"
    assert body["title"] == "Federated Telemetry Analytics in Autonomous Microgrids"
    assert body["abstract"] is not None
    assert len(body["abstract"]) >= 80
    assert "Smith et al." not in body["abstract"]
    assert any("Abstract" in warning for warning in body["warnings"])
    assert body["extracted_word_count"] >= 50


def test_extract_metadata_rejects_publisher_id_titles_and_skips_running_headers(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    user = register_user(email="extract.publisher@uni.edu")
    headers = auth_headers_for(email=user["email"])

    plos_like_text = """\
PLOS ONE | www.plosone.org
OPEN ACCESS
RESEARCH ARTICLE
doi:10.1371/journal.pone.0000217
Vol. 2, No. 3
Page 1 of 8
Comparative Genomics of Horizontal Gene Transfer in Marine Bacteria
Jane Doe, John Smith
Department of Marine Biology, Coastal University

Abstract
We analyze horizontal gene transfer across coastal marine bacterial genomes and identify
conserved metabolic islands driving nutrient adaptation across salinity gradients.

Keywords: marine genomics, horizontal gene transfer, bacterial adaptation

1. Introduction
Horizontal gene transfer shapes microbial genome plasticity across marine ecosystems.
"""

    for junk_pdf_title in (
        "pone.0000217 1..8",
        "arXiv:2301.12345v2 [cs.LG]",
        "doi:10.1371/journal.pone.0000217",
        "PLOS ONE | www.plosone.org",
        "Vol. 2, No. 3",
        "Page 1 of 8",
    ):
        pdf_bytes = build_searchable_pdf(plos_like_text, title_metadata=junk_pdf_title)
        resp = client.post(
            "/api/v1/manuscripts/extract-metadata",
            headers=headers,
            files={"file": ("published_article.pdf", pdf_bytes, "application/pdf")},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["title"] == "Comparative Genomics of Horizontal Gene Transfer in Marine Bacteria", (
            f"Expected real document title when /Title={junk_pdf_title!r}, got {body['title']!r}"
        )

    # Legitimate scholarly titles with numbers, colons, hyphens, or words like "Citation" must be accepted
    for valid_title in (
        "COVID-19 Vaccine Efficacy in 2024: A Multicenter Cohort Analysis",
        "Citation Networks in Distributed Systems",
    ):
        valid_pdf = build_searchable_pdf(
            f"\u00a9 2024 Open Publisher\n{valid_title}\n\nAbstract\nWe evaluate {valid_title.lower()} across multicenter cohorts.\n\nKeywords: covid-19, vaccine efficacy\n",
            title_metadata=valid_title,
        )
        valid_resp = client.post(
            "/api/v1/manuscripts/extract-metadata",
            headers=headers,
            files={"file": ("valid_title.pdf", valid_pdf, "application/pdf")},
        )
        assert valid_resp.status_code == 200, valid_resp.text
        assert valid_resp.json()["title"] == valid_title


def test_extract_metadata_tfidf_keyword_fallback_and_explicit_keywords_priority(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    user = register_user(email="extract.keywords@uni.edu")
    headers = auth_headers_for(email=user["email"])

    no_keywords_text = """\
Proteomic Biomarkers for Early Glioblastoma Stratification

Abstract
We investigate proteomic biomarkers in cerebrospinal fluid for early glioblastoma
stratification using mass spectrometry. Quantitative glioblastoma cohorts reveal
reproducible proteomic signatures linked to tumor angiogenesis and therapeutic resistance.

1. Introduction
Early glioblastoma diagnosis remains challenging because neuroimaging frequently misses
microscopic infiltration. Mass spectrometry proteomics offers sensitive biomarker panels
for longitudinal clinical monitoring.

References
1. Doe et al., Neuro-Oncology Biomarkers, 2024.
"""
    pdf_no_kw = build_searchable_pdf(
        no_keywords_text,
        title_metadata="Proteomic Biomarkers for Early Glioblastoma Stratification",
    )
    resp1 = client.post(
        "/api/v1/manuscripts/extract-metadata",
        headers=headers,
        files={"file": ("glioblastoma.pdf", pdf_no_kw, "application/pdf")},
    )
    resp2 = client.post(
        "/api/v1/manuscripts/extract-metadata",
        headers=headers,
        files={"file": ("glioblastoma.pdf", pdf_no_kw, "application/pdf")},
    )
    assert resp1.status_code == 200, resp1.text
    assert resp2.status_code == 200, resp2.text
    body1 = resp1.json()
    body2 = resp2.json()

    assert 1 <= len(body1["keywords"]) <= 5
    assert body1["keywords"] == body2["keywords"]  # Deterministic ordering
    lowered_kw = {kw.lower() for kw in body1["keywords"]}
    # Must contain domain terms and exclude generic section/boilerplate words
    assert lowered_kw.intersection({"glioblastoma", "proteomic", "biomarkers", "spectrometry", "stratification"})
    assert not lowered_kw.intersection({"abstract", "introduction", "references", "study", "paper", "results"})
    assert any(
        "Keywords" in warning and "TF-IDF" in warning
        for warning in body1["warnings"]
    )

    # Explicit Index Terms section remains primary and emits no keyword fallback warning
    explicit_text = """\
Quantum Error Mitigation on Noisy Superconducting Processors

Abstract
We benchmark zero-noise extrapolation on superconducting qubits under realistic decoherence.

Index Terms: quantum computing, error mitigation, superconducting qubits

1. Introduction
Near-term quantum processors suffer from gate errors and readout noise.
"""
    pdf_explicit = build_searchable_pdf(explicit_text)
    explicit_resp = client.post(
        "/api/v1/manuscripts/extract-metadata",
        headers=headers,
        files={"file": ("quantum.pdf", pdf_explicit, "application/pdf")},
    )
    assert explicit_resp.status_code == 200, explicit_resp.text
    explicit_body = explicit_resp.json()
    assert explicit_body["keywords"] == [
        "quantum computing",
        "error mitigation",
        "superconducting qubits",
    ]
    assert not any("Keywords" in warning or "TF-IDF" in warning for warning in explicit_body["warnings"])


def test_hard_pdf_preflight_rejects_corrupt_and_image_only_pdfs_on_both_endpoints(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    storage_dir: Path,
) -> None:
    journal = _create_journal(client, admin_headers, slug="preflight-journal")
    author = register_user(email="preflight.author@uni.edu")
    headers = auth_headers_for(email=author["email"])

    draft = client.post(
        "/api/v1/manuscripts",
        headers=headers,
        json={
            "journal_id": journal["id"],
            "title": "Preflight Validation Manuscript",
            "abstract": "Testing strict PDF preflight validation.",
        },
    )
    assert draft.status_code == 201, draft.text
    manuscript_id = draft.json()["id"]

    corrupt_pdf = b"%PDF-1.4\nthis-is-corrupted-and-unparseable-xref-data"
    blank_pdf = build_blank_pdf()
    too_short_pdf = build_searchable_pdf("Hi there")  # < 20 chars and < 5 words

    for endpoint in (
        "/api/v1/manuscripts/extract-metadata",
        f"/api/v1/manuscripts/{manuscript_id}/versions",
    ):
        corrupt_resp = client.post(
            endpoint,
            headers=headers,
            files={"file": ("corrupt.pdf", corrupt_pdf, "application/pdf")},
        )
        assert corrupt_resp.status_code == 422, corrupt_resp.text
        assert corrupt_resp.json()["code"] == "invalid_pdf_structure"
        assert "searchable text-based PDF" in corrupt_resp.json()["message"]

        blank_resp = client.post(
            endpoint,
            headers=headers,
            files={"file": ("scanned_image_only.pdf", blank_pdf, "application/pdf")},
        )
        assert blank_resp.status_code == 422, blank_resp.text
        assert blank_resp.json()["code"] == "unextractable_pdf_text"
        assert "searchable text-based PDF" in blank_resp.json()["message"]

        short_resp = client.post(
            endpoint,
            headers=headers,
            files={"file": ("tiny_text.pdf", too_short_pdf, "application/pdf")},
        )
        assert short_resp.status_code == 422, short_resp.text
        assert short_resp.json()["code"] == "unextractable_pdf_text"

    # Rejected uploads must not write any files or bump version_number
    assert list(storage_dir.rglob("*")) == []
    ms_state = client.get(f"/api/v1/manuscripts/{manuscript_id}", headers=headers).json()
    assert ms_state["current_version_number"] == 0


def test_optional_draft_abstract_autofill_non_destructive_and_submit_guard(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="autofill-journal")
    chief = register_user(email="chief.autofill@uni.edu")
    author = register_user(email="author.autofill@uni.edu")
    assert (
        client.post(
            f"/api/v1/journals/{journal['id']}/members",
            headers=admin_headers,
            json={"user_id": chief["id"], "role": "chief_editor"},
        ).status_code
        == 201
    )

    chief_headers = auth_headers_for(email=chief["email"])
    author_headers = auth_headers_for(email=author["email"])

    # 1. Create draft with omitted abstract and empty keywords -> succeeds with abstract=""
    draft_blank = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal["id"],
            "title": "Auto-Fill Draft Title",
        },
    )
    assert draft_blank.status_code == 201, draft_blank.text
    ms1_id = draft_blank.json()["id"]
    assert draft_blank.json()["abstract"] == ""
    assert draft_blank.json()["keywords"] == []

    # Upload v1 -> auto-fills blank abstract and empty keywords
    pdf_v1 = build_searchable_pdf(_STRUCTURED_MANUSCRIPT_TEXT)
    upload_v1 = client.post(
        f"/api/v1/manuscripts/{ms1_id}/versions",
        headers=author_headers,
        files={"file": ("v1.pdf", pdf_v1, "application/pdf")},
    )
    assert upload_v1.status_code == 201, upload_v1.text
    v1_body = upload_v1.json()
    assert v1_body["auto_filled_fields"] == ["abstract", "keywords"]
    assert v1_body["extracted_metadata"]["extraction_method"] == "section_parser"

    refreshed_ms1 = client.get(f"/api/v1/manuscripts/{ms1_id}", headers=author_headers).json()
    assert "deterministic consensus protocol" in refreshed_ms1["abstract"]
    assert refreshed_ms1["keywords"] == [
        "consensus protocols",
        "distributed archives",
        "fault tolerance",
        "scholarly systems",
    ]

    # Clear abstract back to "" in draft -> POST /submit must reject with abstract_required_for_submission
    cleared = client.patch(
        f"/api/v1/manuscripts/{ms1_id}",
        headers=author_headers,
        json={"abstract": ""},
    )
    assert cleared.status_code == 200, cleared.text
    assert cleared.json()["abstract"] == ""

    submit_blank = client.post(f"/api/v1/manuscripts/{ms1_id}/submit", headers=author_headers)
    assert submit_blank.status_code == 400, submit_blank.text
    assert submit_blank.json()["code"] == "abstract_required_for_submission"

    # Restore manual abstract and submit -> succeeds
    manual_abstract = "Author-written manual abstract that must never be overwritten."
    manual_keywords = ["manual-tag"]
    restored = client.patch(
        f"/api/v1/manuscripts/{ms1_id}",
        headers=author_headers,
        json={"abstract": manual_abstract, "keywords": manual_keywords},
    )
    assert restored.status_code == 200
    assert client.post(f"/api/v1/manuscripts/{ms1_id}/submit", headers=author_headers).status_code == 200

    # Advance -> revision_requested -> upload v2 -> MUST NOT mutate manuscript abstract/keywords
    assert client.post(f"/api/v1/manuscripts/{ms1_id}/advance-to-review", headers=chief_headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms1_id}/decisions",
            headers=chief_headers,
            json={"decision": "minor_revision", "decision_letter": "Please revise."},
        ).status_code
        == 201
    )
    pdf_v2 = build_searchable_pdf(_UNSTRUCTURED_PROSE_TEXT)
    upload_v2 = client.post(
        f"/api/v1/manuscripts/{ms1_id}/versions",
        headers=author_headers,
        files={"file": ("v2.pdf", pdf_v2, "application/pdf")},
        data={"response_to_reviewers": "Revised per feedback."},
    )
    assert upload_v2.status_code == 201, upload_v2.text
    v2_body = upload_v2.json()
    assert v2_body["version_number"] == 2
    assert v2_body["auto_filled_fields"] == []
    assert v2_body["extracted_metadata"]["extraction_method"] == "tfidf_extractive_summary"

    after_v2 = client.get(f"/api/v1/manuscripts/{ms1_id}", headers=author_headers).json()
    assert after_v2["abstract"] == manual_abstract
    assert after_v2["keywords"] == manual_keywords

    # 2. Create draft WITH manual abstract -> v1 upload protects manual abstract, auto-fills only empty keywords
    draft_manual = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal["id"],
            "title": "Manual Abstract Protected",
            "abstract": manual_abstract,
        },
    ).json()
    upload_manual = client.post(
        f"/api/v1/manuscripts/{draft_manual['id']}/versions",
        headers=author_headers,
        files={"file": ("v1_manual.pdf", pdf_v1, "application/pdf")},
    )
    assert upload_manual.status_code == 201, upload_manual.text
    assert upload_manual.json()["auto_filled_fields"] == ["keywords"]
    after_manual = client.get(f"/api/v1/manuscripts/{draft_manual['id']}", headers=author_headers).json()
    assert after_manual["abstract"] == manual_abstract
    assert after_manual["keywords"] == [
        "consensus protocols",
        "distributed archives",
        "fault tolerance",
        "scholarly systems",
    ]


def test_orcid_iso7064_validation_on_profiles_and_co_authors(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, slug="orcid-journal")
    author = register_user(email="orcid.author@uni.edu")
    headers = auth_headers_for(email=author["email"])

    # Valid ORCID URL with lowercase 'x' check digit -> normalized to canonical uppercase 'X'
    ok_profile = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"orcid": "https://orcid.org/0000-0002-1694-233x"},
    )
    assert ok_profile.status_code == 200, ok_profile.text
    assert ok_profile.json()["orcid"] == "0000-0002-1694-233X"

    # Bad checksum on profile -> 422
    bad_profile = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"orcid": "0000-0002-1825-0098"},
    )
    assert bad_profile.status_code == 422
    assert bad_profile.json()["code"] == "validation_error"

    # Malformed ORCID on profile -> 422
    malformed_profile = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"orcid": "not-an-orcid"},
    )
    assert malformed_profile.status_code == 422

    # Clearing ORCID with empty string -> sets to None
    cleared_profile = client.patch(
        "/api/v1/users/me",
        headers=headers,
        json={"orcid": ""},
    )
    assert cleared_profile.status_code == 200
    assert cleared_profile.json()["orcid"] is None

    # Co-author with bad checksum on POST /manuscripts -> 422
    bad_coauthor = client.post(
        "/api/v1/manuscripts",
        headers=headers,
        json={
            "journal_id": journal["id"],
            "title": "Invalid Co-Author ORCID",
            "co_authors": [
                {
                    "full_name": "Bad Checksum Author",
                    "email": "bad.coauthor@uni.edu",
                    "orcid": "0000-0002-1825-0090",
                }
            ],
        },
    )
    assert bad_coauthor.status_code == 422

    # Co-author with valid URL ORCID ending in 'X' -> normalized on create and update
    good_coauthor = client.post(
        "/api/v1/manuscripts",
        headers=headers,
        json={
            "journal_id": journal["id"],
            "title": "Valid Co-Author ORCID",
            "co_authors": [
                {
                    "full_name": "Valid X Checksum Author",
                    "email": "valid.coauthor@uni.edu",
                    "orcid": "https://orcid.org/0000-0002-1694-233x/",
                }
            ],
        },
    )
    assert good_coauthor.status_code == 201, good_coauthor.text
    assert good_coauthor.json()["co_authors"][0]["orcid"] == "0000-0002-1694-233X"

    ms_id = good_coauthor.json()["id"]
    bad_patch = client.patch(
        f"/api/v1/manuscripts/{ms_id}",
        headers=headers,
        json={
            "co_authors": [
                {
                    "full_name": "Bad Patch Author",
                    "email": "bad.patch@uni.edu",
                    "orcid": "0000-0002-1694-2331",
                }
            ]
        },
    )
    assert bad_patch.status_code == 422


def test_get_orcid_lookup_endpoint_auth_validation_offline_and_stubbed_online(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    user = register_user(email="orcid.lookup@uni.edu")
    headers = auth_headers_for(email=user["email"])

    # Unauthenticated -> 401
    assert client.get("/api/v1/orcid/0000-0002-1825-0097").status_code == 401

    # Invalid checksum -> 422 with code="invalid_orcid"
    bad_resp = client.get("/api/v1/orcid/0000-0002-1825-0098", headers=headers)
    assert bad_resp.status_code == 422, bad_resp.text
    assert bad_resp.json()["code"] == "invalid_orcid"

    # Default offline-safe fallback (ORCID_LOOKUP_ENABLED=false)
    offline_resp = client.get("/api/v1/orcid/0000-0002-1694-233x", headers=headers)
    assert offline_resp.status_code == 200, offline_resp.text
    offline_body = offline_resp.json()
    assert offline_body["orcid"] == "0000-0002-1694-233X"
    assert offline_body["profile_url"] == "https://orcid.org/0000-0002-1694-233X"
    assert offline_body["verified_online"] is False
    assert offline_body["name"] is None
    assert offline_body["affiliations"] == []

    # Stubbed online lookup via DI override
    stub = StubOrcidLookupAdapter(
        {
            "0000-0002-1825-0097": OrcidProfile(
                orcid="0000-0002-1825-0097",
                profile_url="https://orcid.org/0000-0002-1825-0097",
                verified_online=True,
                name="Josiah Carberry",
                given_name="Josiah",
                family_name="Carberry",
                affiliation="Brown University",
                affiliations=["Brown University", "Wesleyan University"],
                keywords=["Psychoceramics", "Epistemology"],
            )
        }
    )
    client.app.dependency_overrides[get_orcid_client] = lambda: stub
    try:
        online_resp = client.get("/api/v1/orcid/0000000218250097", headers=headers)
        assert online_resp.status_code == 200, online_resp.text
        online_body = online_resp.json()
        assert online_body["orcid"] == "0000-0002-1825-0097"
        assert online_body["verified_online"] is True
        assert online_body["name"] == "Josiah Carberry"
        assert online_body["affiliation"] == "Brown University"
        assert online_body["affiliations"] == ["Brown University", "Wesleyan University"]
        assert online_body["keywords"] == ["Psychoceramics", "Epistemology"]

        # Enabled OrcidClient with simulated network failure degrades gracefully to offline fallback
        def _timeout_handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("Upstream ORCID timeout", request=request)

        failing_http_client = httpx.Client(transport=httpx.MockTransport(_timeout_handler))
        failing_adapter = OrcidClient(enabled=True, http_client=failing_http_client)
        client.app.dependency_overrides[get_orcid_client] = lambda: failing_adapter
        timeout_resp = client.get("/api/v1/orcid/0000-0002-1825-0097", headers=headers)
        assert timeout_resp.status_code == 200, timeout_resp.text
        timeout_body = timeout_resp.json()
        assert timeout_body["orcid"] == "0000-0002-1825-0097"
        assert timeout_body["verified_online"] is False
        assert timeout_body["name"] is None
        assert timeout_body["affiliations"] == []
    finally:
        client.app.dependency_overrides.pop(get_orcid_client, None)
